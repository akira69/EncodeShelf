from collections import defaultdict
from contextlib import ExitStack
import fcntl
from hashlib import sha256
import json
import os
import re
import stat
import subprocess
from fractions import Fraction
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response

from encodeshelf import providers
from encodeshelf.providers import local
from encodeshelf.files import checksum, directory, fingerprint, identity, opened
from encodeshelf.store import file_id


def probe_fd(fd):
    result = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams",
                             "-show_chapters", "-of", "json", f"/proc/self/fd/{fd}"],
                            pass_fds=(fd,), timeout=30, capture_output=True, check=True)
    return json.loads(result.stdout)


def technical(media):
    streams = media["streams"]
    video = next(s for s in streams if s["codec_type"] == "video"
                 and not s.get("disposition", {}).get("attached_pic"))
    try:
        fps = float(Fraction(video.get("avg_frame_rate", "0/0")))
    except (ValueError, ZeroDivisionError):
        fps = None
    return dict(width=video["width"], height=video["height"], fps=fps,
                video_bitrate=int(video.get("bit_rate") or 0) or None,
                video_codec=video["codec_name"], duration=float(media["format"]["duration"]),
                audio_codecs=[s["codec_name"] for s in streams if s["codec_type"] == "audio"],
                hdr=video.get("color_transfer") if video.get("color_transfer") in ("smpte2084","arib-std-b67") else None)


VIDEO_TYPES = {".mkv", ".mp4", ".m4v", ".mov", ".avi", ".ts", ".webm", ".m2ts", ".mpg", ".mpeg"}
router = APIRouter(prefix="/api")


def verify_root(root, root_id):
    if root.mount_marker:
        with opened(root.path / root.mount_marker) as marker:
            if marker.read(513).decode().strip() != root_id:
                raise ValueError("Library mount marker differs from the configured root")
    elif not os.path.ismount(root.path):
        raise ValueError("Library mount identity unavailable. Configure a mount marker.")


def scan_root(settings, store, root_id):
    root = settings.roots[root_id]
    locks = store.database.parent / "locks"
    locks.mkdir(exist_ok=True, mode=0o700)
    lock = locks / ("scan-" + sha256(root_id.encode()).hexdigest())
    with lock.open("a") as guard, ExitStack() as stack:
        fcntl.flock(guard, fcntl.LOCK_EX)
        root_fd = stack.enter_context(directory(root.path))
        verify_root(root, root_id)
        provider = root.provider
        service = settings.services.get(provider)
        records = None
        http = None
        mapping_key = None
        if provider in {"plex", "jellyfin"} and service:
            mapping_key = sha256(repr((service.url, sorted(service.mappings.items()))).encode()).hexdigest()
            try:
                http = stack.enter_context(providers.client(service, provider))
                records = providers.records(http, service, provider, root.kind)
            except (httpx.HTTPError, KeyError, TypeError, ValueError):
                pass
        with store.transaction() as db:
            prior = {r["id"]:json.loads(r["details"]) for r in
                     db.execute("SELECT id,details FROM files WHERE root_id=?", (root_id,))}
            cached = {r["file_id"]:json.loads(r["details"]) for r in db.execute(
                """SELECT m.file_id,m.details FROM provider_mappings m JOIN files f ON f.id=m.file_id
                   WHERE f.root_id=? AND m.provider=?""", (root_id,provider))}
        found, mappings = [], []
        def fail(error):
            raise error
        for folder, dirs, names, parent in os.fwalk(".", dir_fd=root_fd, onerror=fail):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in names:
                rel = Path(folder) / name
                if name.startswith(".") or rel.suffix.lower() not in VIDEO_TYPES:
                    continue
                if not stat.S_ISREG(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
                    continue
                key = file_id(root_id, str(rel))
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                with os.fdopen(fd,"rb") as stream:
                    initial = os.fstat(stream.fileno())
                    before = identity(initial)
                    ctime = initial.st_ctime_ns
                    previous = prior.get(key, {})
                    if before == previous.get("fingerprint") and previous.get("ctime_ns")==ctime and previous.get("technical"):
                        tech = previous["technical"]
                    else:
                        try:
                            tech = technical(probe_fd(fd))
                        except (ValueError, StopIteration, KeyError, subprocess.SubprocessError):
                            tech = {"probe_error":"Cannot verify media inventory"}
                    info = local.metadata(settings,root,rel)
                    enriched = None
                    if records is not None:
                        matches = records.get(root.path / rel,{})
                        if len(matches)==1:
                            enriched = next(iter(matches.values())).copy()
                            route = enriched.pop("art_route", None)
                            if route:
                                try:
                                    enriched["artwork_id"] = providers.cache_art(settings, providers.fetch(
                                        http, route, limit=providers.ART_LIMIT))
                                except (OSError, ValueError, httpx.HTTPError):
                                    pass
                    elif mapping_key and (old := cached.get(key)) and old["fp"]==before and old.get("ctime_ns")==ctime and old["key"]==mapping_key:
                        enriched = old["metadata"]
                    if enriched:
                        info.update({k:v for k,v in enriched.items() if v is not None and v != {}})
                        info["provider"] = provider
                        mappings.append((key, provider, info["provider_item_id"],
                                         json.dumps({"fp":before,"ctime_ns":ctime,"key":mapping_key,"metadata":enriched})))
                    if os.fstat(fd).st_ctime_ns != ctime or fingerprint(root.path / rel) != before:
                        raise ValueError("Media changed during scan")
                info.update(**tech,technical=tech,fingerprint=before,ctime_ns=ctime,size=before[2],kind=root.kind)
                found.append((key,root_id,str(rel),json.dumps(info)))
        with directory(root.path) as current:
            if not os.path.samestat(os.fstat(root_fd), os.fstat(current)):
                raise ValueError("Library mount changed during scan")
            verify_root(root, root_id)
        with store.transaction() as db:
            db.execute("UPDATE files SET available=0 WHERE root_id=?", (root_id,))
            db.executemany("""INSERT INTO files(id,root_id,relative_path,details) VALUES(?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET details=excluded.details,available=1""", found)
            db.execute("DELETE FROM provider_mappings WHERE file_id IN (SELECT id FROM files WHERE root_id=?)",(root_id,))
            db.executemany("INSERT INTO provider_mappings VALUES(?,?,?,?)",mappings)
    return {"count":len(found),"provider":provider,"provider_available":records is not None if service else None}


def present(settings, row):
    return {**json.loads(row["details"]), "id":row["id"], "root_id":row["root_id"],
            "relative_path":row["relative_path"], "first_seen":row["first_seen"],
            "path":str(settings.roots[row["root_id"]].path / row["relative_path"])}


def get_file(settings, store, id):
    with store.transaction() as db:
        row = db.execute("SELECT * FROM files WHERE id=? AND available=1",(id,)).fetchone()
    if row is None:
        raise KeyError("File unavailable")
    return present(settings, row)


SORT = {"title":"json_extract(details,'$.title') COLLATE NOCASE",
        "year":"json_extract(details,'$.year')", "size":"json_extract(details,'$.size')",
        "video_bitrate":"json_extract(details,'$.video_bitrate')",
        "resolution":"json_extract(details,'$.width') * json_extract(details,'$.height')",
        "video_codec":"json_extract(details,'$.video_codec')", "duration":"json_extract(details,'$.duration')",
        "first_seen":"first_seen"}


def list_files(settings, store, q="", sort="title", direction="asc", offset=0, limit=100, show=None, season=None, kind=None):
    if sort not in SORT or direction not in {"asc","desc"} or offset < 0 or limit < 1:
        raise ValueError("Invalid library pagination or sort")
    roots = ",".join("?" for _ in settings.roots)
    clauses = ["available=1", f"root_id IN ({roots})"]
    args = list(settings.roots)
    if q:
        clauses.append("(instr(lower(json_extract(details,'$.title')),lower(?)) OR instr(lower(relative_path),lower(?)))")
        args.extend([q,q])
    for key, value in (("show",show),("season",season),("kind",kind)):
        if value is not None:
            clauses.append(f"json_extract(details,'$.{key}')=?")
            args.append(value)
    where = " AND ".join(clauses)
    order = SORT[sort]
    with store.transaction() as db:
        total = db.execute(f"SELECT COUNT(*) FROM files WHERE {where}", args).fetchone()[0]
        rows = db.execute(f"""SELECT * FROM files WHERE {where} ORDER BY ({order}) IS NULL,
            {order} {direction.upper()}, root_id,relative_path,id LIMIT ? OFFSET ?""",
            [*args,limit,offset]).fetchall()
    return {"items":[present(settings,row) for row in rows],"total":total}


def normalized(value):
    return " ".join(re.findall(r"[^\W_]+", (value or "").casefold()))


def movie_groups(files):
    """Unite compatible known IDs first. Add ambiguous title matches only when identity is unique."""
    by_id = {f["id"]:f for f in files}
    parent = {key:key for key in by_id}
    ids = {key:dict(f.get("ids") or {}) for key,f in by_id.items()}
    def root(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key
    def join(first, second):
        a, b = root(first), root(second)
        if a == b or any(ids[a][ns]!=ids[b][ns] for ns in ids[a].keys() & ids[b].keys()):
            return
        parent[b] = a
        ids[a].update(ids[b])
    tokens = defaultdict(list)
    titles = defaultdict(list)
    for f in files:
        edition = normalized(f.get("edition"))
        for ns, value in ids[f["id"]].items():
            tokens[edition,ns,value].append(f["id"])
        if f.get("year") and f.get("title"):
            titles[edition,normalized(f["title"]),f["year"]].append(f["id"])
    for keys in tokens.values():
        if any(len({ids[k][ns] for k in keys if ns in ids[k]})>1 for ns in ("imdb","tmdb")):
            continue
        for k in keys[1:]:
            join(keys[0],k)
    possible = set()
    for keys in titles.values():
        known = {root(k) for k in keys if by_id[k].get("ids")}
        missing = [k for k in keys if not by_id[k].get("ids")]
        if missing:
            head = next(iter(known)) if len(known)==1 else missing[0]
            for k in missing:
                join(head,k)
            possible.update(missing)
    groups = defaultdict(list)
    for f in files:
        groups[root(f["id"])].append(f)
    return [(rows,"Possible match" if any(f["id"] in possible for f in rows) else "Same movie")
            for rows in groups.values() if len(rows)>1]


def file_hash(store, row):
    expected, path = row["fingerprint"], Path(row["path"])
    key = "hash:" + row["id"]
    try:
        with opened(path) as f:
            stat = os.fstat(f.fileno())
            if identity(stat) != expected:
                return None
            ctime = stat.st_ctime_ns
            with store.transaction() as db:
                saved = db.execute("SELECT value FROM preferences WHERE key=?",(key,)).fetchone()
            value = json.loads(saved[0]) if saved else None
            fresh = value and value["fp"] == expected and value.get("ctime_ns") == ctime
            digest = value["digest"] if fresh else checksum(path,expected)
            if os.fstat(f.fileno()).st_ctime_ns != ctime or fingerprint(path) != expected:
                return None
        if not fresh:
            with store.transaction() as db:
                db.execute("INSERT OR REPLACE INTO preferences VALUES(?,?)",
                           (key,json.dumps({"fp":expected,"ctime_ns":ctime,"digest":digest})))
        return digest
    except (ValueError,OSError):
        return None


def list_duplicates(settings, store, q="", offset=0, limit=100, sort="title", direction="asc"):
    movies = list_files(settings,store,sort=sort,direction=direction,kind="movies",limit=2**63-1)["items"]
    groups = movie_groups(movies)
    output = []
    for files, kind in groups:
        if q and not any(q.casefold() in (f["title"]+" "+f["relative_path"]).casefold() for f in files):
            continue
        output.append({"title":files[0]["title"],"kind":kind,"files":files})
    page = output[offset:offset+limit]
    for group in page:
        rows = group["files"]
        sizes, inodes, hashes = defaultdict(list), defaultdict(list), defaultdict(list)
        for f in rows:
            f["copy_label"]=None
            sizes[f["size"]].append(f)
            inodes[tuple(f["fingerprint"][:2])].append(f)
        for bucket in sizes.values():
            if len(bucket)>1:
                for f in bucket:
                    if digest := file_hash(store,f):
                        hashes[digest].append(f)
        for subset in hashes.values():
            if len(subset)>1:
                for f in subset:
                    f["copy_label"]="Exact copies"
        if len(hashes)==1 and len(next(iter(hashes.values())))==len(rows):
            group["kind"]="Exact copies"
        for linked in inodes.values():
            if len(linked)>1:
                for f in linked:
                    f["copy_label"]="Hardlink"
        if len(inodes)==1:
            group["kind"]="Hardlinks"
        group["total_bytes"] = sum(linked[0]["size"] for linked in inodes.values())
    return {"items":page,"total":len(output)}


@router.get("/library")
def library_api(request:Request,q:str="",sort:str="title",direction:str="asc",offset:int=Query(0,ge=0),
                limit:int=Query(100,ge=1,le=1000),show:str|None=None,season:int|None=None):
    try:
        return list_files(request.app.state.settings,request.app.state.store,q,sort,direction,offset,limit,show,season)
    except ValueError as error:
        raise HTTPException(422,str(error)) from error


@router.get("/library/duplicates")
def duplicates_api(request:Request,q:str="",offset:int=Query(0,ge=0),limit:int=Query(100,ge=1,le=1000),
                   sort:str="title",direction:str="asc"):
    try:
        return list_duplicates(request.app.state.settings,request.app.state.store,q,offset,limit,sort,direction)
    except ValueError as error:
        raise HTTPException(422,str(error)) from error


@router.post("/library/scan")
def scan_api(request:Request):
    settings,store = request.app.state.settings,request.app.state.store
    results = {}
    for key in settings.roots:
        try:
            results[key]=scan_root(settings,store,key)
        except (ValueError,OSError) as error:
            results[key]={"error":str(error)}
    return results


@router.get("/artwork/{artwork_id}")
def artwork_api(request:Request,artwork_id:str):
    if not re.fullmatch(r"[0-9a-f]{64}",artwork_id):
        raise HTTPException(404,"Unknown artwork")
    data = local.read(request.app.state.settings.database.parent/"artwork"/artwork_id,providers.ART_LIMIT)
    mime = providers.image_type(data)
    if not mime:
        raise HTTPException(404,"Unknown artwork")
    return Response(data,media_type=mime,headers={"X-Content-Type-Options":"nosniff"})
