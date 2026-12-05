"""Authenticated comparison streams pinned to reviewed file descriptors."""
from contextlib import contextmanager
import fcntl
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .catalog import probe_fd
from .files import directory, fingerprint, identity, opened
from .storage import measure, release, reserve

router = APIRouter(prefix="/api/jobs")


class ComparisonRequest(BaseModel):
    revision: str
    mode: Literal["direct","preview","auto"] = "auto"
    start_seconds: float = Field(default=0,ge=0,allow_inf_nan=False)


@contextmanager
def job_lock(store, job_id):
    import hashlib
    locks = store.database.parent / "locks"
    locks.mkdir(exist_ok=True,mode=0o700)
    with (locks / hashlib.sha256(job_id.encode()).hexdigest()).open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def ready(store, job_id, revision=None):
    with store.transaction() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?",(job_id,)).fetchone()
    if not row:
        raise HTTPException(404,"Unknown job")
    if row["state"] != "ready" or (revision is not None and revision != row["revision"]):
        raise HTTPException(409,"Review expired. Reload this comparison.")
    job = json.loads(row["details"])
    for path,fp in [("path","original"),("candidate_path","candidate"),("staged_path","staged_identity")]:
        try:
            stamp={"path":"original_ctime_ns","candidate_path":"candidate_ctime_ns","staged_path":"staged_ctime_ns"}[path]
            if (fingerprint(job[path]) != job[fp] or
                    (job.get(stamp) is not None and os.lstat(job[path]).st_ctime_ns!=job[stamp])):
                raise ValueError()
        except (OSError,ValueError,KeyError):
            raise HTTPException(409,"A reviewed file changed. Reload this comparison.") from None
    return job, row["revision"]


def clean_record(store, job_id, key, record, *, unfinished=False):
    if record["mode"] != "direct":
        with store.transaction() as db:
            details = db.execute("SELECT details FROM jobs WHERE id=?", (job_id,)).fetchone()
        location = json.loads(details[0])["bindings"]["preview"]
        root = Path(location["path"])
        measure(location)
        with directory(root) as parent:
            mount = os.fstat(parent)
            if record.get("mount", [mount.st_dev, mount.st_ino]) != [mount.st_dev, mount.st_ino]:
                raise ValueError("The recorded preview mount changed")
            names = []
            for asset in record["assets"]:
                path = Path(asset["path"])
                if path.parent != root or not path.name.startswith(".encodeshelf-preview-"):
                    raise ValueError("Unexpected preview path")
                try:
                    stat = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                current = identity(stat)
                expected = asset.get("fp")
                if ((current[:2] if unfinished else current) != expected
                        or stat.st_ctime_ns != asset.get("ctime_ns", stat.st_ctime_ns)):
                    raise ValueError(f"Preview file changed. Retaining {path}")
                names.append(path.name)
            for name in names:
                os.unlink(name, dir_fd=parent)
            os.fsync(parent)
    with store.transaction() as db:
        db.execute("DELETE FROM preferences WHERE key=?", (key,))
        if unfinished:
            release(db, job_id)


def recover_work(store, job_id):
    key = "preview-work:" + job_id
    with store.transaction() as db:
        row = db.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
    if row:
        clean_record(store, job_id, key, json.loads(row[0]), unfinished=True)


def asset_matches(asset):
    with opened(asset["path"]) as stream:
        stat = os.fstat(stream.fileno())
        return identity(stat) == asset["fp"] and stat.st_ctime_ns == asset.get("ctime_ns", stat.st_ctime_ns)


def recover_abandoned_previews(store):
    with store.transaction() as db:
        rows = db.execute("SELECT key FROM preferences WHERE key GLOB 'preview-work:*'").fetchall()
    for row in rows:
        job_id = row[0].removeprefix("preview-work:")
        try:
            with job_lock(store, job_id):
                recover_work(store, job_id)
        except (OSError, ValueError) as error:
            logging.warning("Preview cleanup pending for %s: %s", job_id, error)


def cleanup_job_previews(settings,store,job_id):
    recover_work(store, job_id)
    with store.transaction() as db:
        rows = db.execute("SELECT key,value FROM preferences WHERE key LIKE ?",("comparison:"+job_id+":%",)).fetchall()
    for row in rows:
        clean_record(store, job_id, row["key"], json.loads(row["value"]))


def make_clip(src, target, start, length):
    subprocess.run(["ffmpeg","-nostdin","-v","error","-y","-ss",str(start),"-i",f"/proc/self/fd/{src}",
                    "-t",str(length),"-map","0:V:0","-map","0:a:0?","-vf",
                    "scale=w='min(960,iw)':h=-2,setsar=1",
                    "-c:v","libx264","-threads","2","-pix_fmt","yuv420p","-preset","veryfast",
                    "-maxrate","3M","-bufsize","3M","-c:a","aac","-b:a","128k",
                    "-movflags","+faststart","-f","mp4",f"/proc/self/fd/{target}"],
                   pass_fds=(src,target),check=True,timeout=150,capture_output=True)


def comparison_duration(fd):
    metadata = probe_fd(fd)
    fmt = metadata["format"]
    if "matroska" in fmt["format_name"].split(","):
        # Matroska's Segment Duration includes any lead-in before the first packet.
        return float(fmt["duration"]) - float(fmt.get("start_time", 0))
    video = next((s for s in metadata["streams"] if s.get("codec_type")=="video"
                  and not s.get("disposition",{}).get("attached_pic")), {})
    return float(video.get("duration") or fmt["duration"])


@router.post("/{job_id}/comparison")
def comparison(job_id:str, body:ComparisonRequest, request:Request):
    store,settings=request.app.state.store,request.app.state.settings
    with job_lock(store,job_id):
        job, revision=ready(store,job_id,body.revision)
        try:
            recover_work(store, job_id)
        except (ValueError, OSError) as error:
            raise HTTPException(409,f"Preview cleanup pending: {error}") from error
        originals=[job["staged_path"],job["candidate_path"]]
        with opened(originals[0]) as a, opened(originals[1]) as b:
            duration=min(comparison_duration(s.fileno()) for s in (a,b))
            if not math.isfinite(duration) or duration<=0:
                raise HTTPException(409,"Missing comparison duration")
            mode = "preview" if body.mode=="auto" else body.mode
            start=min(body.start_seconds,max(0,duration-0.1)) if mode=="preview" else 0
            end=min(start+20,duration) if mode=="preview" else duration
            key=f"comparison:{job_id}:{revision}:{mode}:{start:.3f}"
            with store.transaction() as db:
                cached=db.execute("SELECT value FROM preferences WHERE key=?",(key,)).fetchone()
            if cached:
                pair=json.loads(cached[0])
                try:
                    if mode == "preview":
                        location = job["bindings"]["preview"]
                        measure(location)
                        root_stat = os.stat(location["path"],follow_symlinks=False)
                        mount = [root_stat.st_dev,root_stat.st_ino]
                        if pair.get("mount",mount) != mount:
                            raise ValueError("The recorded preview mount changed")
                    if all(asset_matches(x) for x in pair["assets"]):
                        return pair["public"]
                except FileNotFoundError:
                    pass
                except (OSError, ValueError) as error:
                    raise HTTPException(409,f"Comparison unavailable: {error}") from error
            paths=list(map(Path,originals))
            work_key = "preview-work:" + job_id
            work = {}
            try:
                if mode=="preview":
                    # Only one pair per job needs to survive navigation.
                    cleanup_job_previews(settings,store,job_id)
                    bound=job["bindings"]
                    root=Path(bound["preview"]["path"])
                    paths = [root / (".encodeshelf-preview-" + secrets.token_hex(16) + ".mp4") for _ in (a,b)]
                    with directory(root) as parent:
                        mount = os.fstat(parent)
                        work = {"mode":"preview", "mount":[mount.st_dev,mount.st_ino],
                                "assets":[{"path":str(path)} for path in paths]}
                        with store.transaction() as db:
                            reserve(settings,db,job_id,bound,{"preview":int((end-start+1)*1_000_000)+1024*1024})
                            db.execute("INSERT INTO preferences VALUES(?,?)", (work_key,json.dumps(work)))
                        for src, path, asset in zip((a,b),paths,work["assets"]):
                            target = os.open(path.name, os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600, dir_fd=parent)
                            try:
                                asset["fp"] = identity(os.fstat(target))[:2]
                                with store.transaction() as db:
                                    db.execute("UPDATE preferences SET value=? WHERE key=?", (json.dumps(work),work_key))
                                make_clip(src.fileno(),target,start,end-start)
                                os.fsync(target)
                            finally:
                                os.close(target)
                        os.fsync(parent)
                ready(store,job_id,revision)
                assets=[{"path":str(path),"fp":fingerprint(path),"ctime_ns":path.stat(follow_symlinks=False).st_ctime_ns,"id":secrets.token_urlsafe(24)} for path in paths]
                if work and any(asset["fp"][:2] != owned["fp"] for asset,owned in zip(assets,work["assets"])):
                    raise ValueError("Preview file changed while generating the pair")
                urls=[f"/api/jobs/{job_id}/media/{item['id']}" for item in assets]
                public=dict(original_url=urls[0],converted_url=urls[1],start_seconds=start,end_seconds=end,
                            duration=duration,mode=mode)
                pair = dict(mode=mode,revision=revision,assets=assets,public=public)
                if work:
                    pair["mount"] = work["mount"]
                with store.transaction() as db:
                    db.execute("INSERT OR REPLACE INTO preferences VALUES(?,?)",
                               (key,json.dumps(pair)))
                    if mode == "preview":
                        db.execute("DELETE FROM preferences WHERE key=?", (work_key,))
                        release(db,job_id)
                return public
            except (OSError,ValueError,subprocess.SubprocessError) as exc:
                raise HTTPException(409,f"Comparison unavailable: {exc}") from exc
            finally:
                if work:
                    try:
                        recover_work(store, job_id)
                    except (ValueError,OSError) as error:
                        raise HTTPException(409,f"Preview cleanup pending: {error}") from error


@router.get("/{job_id}/media/{asset_id}")
def stream_asset(job_id:str,asset_id:str,request:Request):
    store=request.app.state.store
    with store.transaction() as db:
        rows=db.execute("SELECT value FROM preferences WHERE key LIKE ?",("comparison:"+job_id+":%",)).fetchall()
    asset=None
    for row in rows:
        pair=json.loads(row[0])
        asset=next((a for a in pair["assets"] if a["id"] == asset_id),None)
        if asset:
            break
    if not asset:
        raise HTTPException(404,"Unknown comparison asset")
    ready(store,job_id,pair["revision"])
    try:
        with opened(asset["path"]) as f:
            stat=os.fstat(f.fileno())
            if identity(stat) != asset["fp"] or stat.st_ctime_ns!=asset.get("ctime_ns",stat.st_ctime_ns):
                raise ValueError()
            fd=os.dup(f.fileno())
    except (OSError,ValueError):
        raise HTTPException(409,"Review expired") from None
    size=asset["fp"][2]
    start,end=0,size-1
    range_header=request.headers.get("range")
    if range_header:
        match=re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})",range_header)
        if match and any(match.groups()):
            if match[1]:
                start=int(match[1])
                if match[2]:
                    end=min(end,int(match[2]))
            else:
                start=max(0,size-int(match[2]))
        else:
            start=size
        if not 0<=start<=end:
            os.close(fd)
            raise HTTPException(416,headers={"Content-Range":f"bytes */{size}"})
    def chunks():
        with os.fdopen(fd,"rb") as f:
            f.seek(start)
            remaining=end-start+1
            while remaining:
                chunk=f.read(min(remaining,256*1024))
                if not chunk:
                    break
                remaining-=len(chunk)
                yield chunk
    headers={"Accept-Ranges":"bytes","Content-Length":str(end-start+1)}
    if range_header:
        headers["Content-Range"]=f"bytes {start}-{end}/{size}"
    media_type={".mp4":"video/mp4",".m4v":"video/mp4",".mov":"video/quicktime"}.get(
        Path(asset["path"]).suffix.lower(),"video/x-matroska")
    return StreamingResponse(chunks(),status_code=206 if range_header else 200,headers=headers,media_type=media_type)
