import subprocess
from encodeshelf.catalog import scan_root, get_file, list_files


def synthetic(path):
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=s=240x136:r=12", "-t", "2", "-c:v", "libx264",
                    "-threads", "1", "-qp", "0", str(path)], check=True)


def test_scan_one_exact_regular_file(site):
    settings, store = site
    path = settings.roots["movie"].path / "Evening Reel (2024).mkv"
    synthetic(path)
    path.with_name("linked.mkv").symlink_to(path)
    scan_root(settings, store, "movie")
    rows = list_files(settings, store)["items"]
    assert len(rows) == 1
    row = get_file(settings, store, rows[0]["id"])
    assert row["path"] == str(path)
    assert row["video_codec"] == "h264"
    assert row["size"] == path.stat().st_size
    assert row["video_bitrate"] is None
    assert row["width"] == 240
    scan_root(settings, store, "movie")
    assert list_files(settings, store)["items"][0]["id"] == row["id"]


def test_cache_exact_provider_match_and_fall_back_on_ambiguous_rows(site, monkeypatch):
    from dataclasses import replace
    from encodeshelf.config import Service
    from encodeshelf import providers
    import httpx
    settings,store = site
    root = settings.roots["movie"].path
    first, second = root/"one.mkv",root/"two.mkv"
    synthetic(first)
    second.write_bytes(first.read_bytes())
    first.with_suffix(".nfo").write_text("<movie><title>Local One</title></movie>")
    settings=replace(settings,roots={"movie":replace(settings.roots["movie"],provider="jellyfin")},
        services={"jellyfin":Service("http://fixture.invalid","secret",
            {"/library":root/"different", "/library/movies":root})})
    item = {"Id":"123","Name":"Provider One","ProductionYear":2025,"ProviderIds":{"Imdb":"tt123"},
            "MediaSources":[{"Path":"/library/movies/one.mkv"}], "ImageTags":{}}
    state={"items":[item]}
    def respond(request):
        assert request.url.path == "/Items"
        if state.get("down"):
            raise httpx.ConnectError("offline")
        return httpx.Response(200,json={"Items":state["items"],"TotalRecordCount":len(state["items"])})
    monkeypatch.setattr(providers,"client",lambda *a: httpx.Client(base_url="http://fixture.invalid",transport=httpx.MockTransport(respond)))
    def rows():
        scan_root(settings,store,"movie")
        return {r["relative_path"]:r for r in list_files(settings,store)["items"]}
    found=rows()
    assert found["one.mkv"]["ids"]=={"imdb":"tt123"}
    assert found["one.mkv"]["provider_item_id"]=="123"
    assert found["two.mkv"]["title"]=="two"
    state["down"]=True
    assert rows()["one.mkv"]["title"]=="Provider One"
    first.touch()
    assert rows()["one.mkv"]["title"]=="Local One"
    state["down"]=False
    state["items"].append({**item,"Id":"other"})
    assert rows()["one.mkv"]["title"]=="Local One"


def test_hash_groups_separate_conflicting_ids_editions_and_hardlinks(site):
    import os
    from encodeshelf.catalog import list_duplicates
    settings,store=site
    root=settings.roots["movie"].path
    src=root/"original.mkv"
    synthetic(src)
    contents=src.read_bytes()
    os.link(src,root/"link.mkv")
    for name in ["copy","different","conflict","edition"]:
        (root/(name+".mkv")).write_bytes(contents if name!="different" else contents[:-1]+bytes([contents[-1]^63]))
    for p in root.glob("*.mkv"):
        movie="tt9" if p.stem=="conflict" else "tt1"
        edition="<edition>Extended</edition>" if p.stem=="edition" else ""
        p.with_suffix(".nfo").write_text(f'<movie><title>Film</title><year>2026</year><uniqueid type="imdb">{movie}</uniqueid>{edition}</movie>')
    scan_root(settings,store,"movie")
    rows=list_duplicates(settings,store)["items"]
    assert len(rows)==1 and len(rows[0]["files"])==4
    assert rows[0]["total_bytes"]==len(contents)*3
    files={f["relative_path"]:f for f in rows[0]["files"]}
    assert files["link.mkv"]["copy_label"]=="Hardlink"
    assert files["copy.mkv"]["copy_label"]=="Exact copies"
    assert not files["different.mkv"]["copy_label"]
    assert list_files(settings,store,q="original",direction="desc",sort="resolution")["total"]==1


def test_scan_missing_marker_preserves_previous_inventory(site):
    import pytest
    settings,store=site
    root=settings.roots["movie"].path
    path=root/"a.mkv"
    synthetic(path)
    scan_root(settings,store,"movie")
    (root/".encodeshelf-location").unlink()
    path.unlink()
    with pytest.raises((ValueError,OSError)):
        scan_root(settings,store,"movie")
    assert list_files(settings,store)["total"]==1


def test_plex_series_exact_part_opaque_artwork_and_episode_sort(site,monkeypatch):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    import httpx
    from encodeshelf.api import create_app
    from encodeshelf.config import Service
    from encodeshelf import providers
    settings,store=site
    root=settings.roots["movie"].path
    season=root/"Morning Reel"/"Season 01"
    season.mkdir(parents=True)
    paths=[season/f"Morning Reel - S01E0{i} - Chapter {i}.mkv" for i in [1,2]]
    synthetic(paths[0])
    paths[1].write_bytes(paths[0].read_bytes())
    settings=replace(settings,roots={"movie":replace(settings.roots["movie"],kind="series",provider="plex")},
        services={"plex":Service("http://fixture.invalid","private-token",{"/shows":root})})
    image=b"\xff\xd8\xff\xe0fixture"
    def respond(request):
        route=request.url.path
        if route=="/library/sections":
            page={"Directory":[{"key":"2","type":"show"}]}
        elif route=="/library/sections/2/all":
            assert request.url.params["type"]=="4"
            page={"totalSize":1,"Metadata":[{"ratingKey":"42","title":"Early light","grandparentTitle":"Morning Reel",
                "parentIndex":1,"index":1,"thumb":"/library/metadata/42/thumb/12","Guid":[{"id":"tmdb://9"}],
                "Media":[{"Part":[{"file":"/shows/"+str(paths[0].relative_to(root))}]}]}]}
        else:
            assert route=="/library/metadata/42/thumb/12"
            return httpx.Response(200,content=image)
        return httpx.Response(200,json={"MediaContainer":page})
    monkeypatch.setattr(providers,"client",lambda *a:httpx.Client(base_url="http://fixture.invalid",transport=httpx.MockTransport(respond)))
    scan_root(settings,store,"movie")
    a=list_files(settings,store,sort="title",direction="desc",limit=1,show="Morning Reel",season=1)
    assert a["total"]==2 and a["items"][0]["title"]=="Early light"
    assert a["items"][0]["ids"]=={"tmdb":"9"}
    art_id=a["items"][0]["artwork_id"]
    with TestClient(create_app(settings)) as client:
        path="/api/artwork/"+art_id
        assert client.get(path).status_code==401
        client.post("/api/session",headers={"Origin":settings.origin},json={"password":settings.password})
        response=client.get(path)
        assert response.content==image and response.headers["Content-Type"]=="image/jpeg"
        assert "private-token" not in client.get("/api/library").text
        assert client.get("/api/library?show=Morning%20Reel&season=1&offset=1&limit=1").json()["items"][0]["episode"]==1


def test_possible_group_requires_year_and_changed_bytes_invalidate_hash(site):
    from encodeshelf.catalog import list_duplicates
    settings,store=site
    root=settings.roots["movie"].path
    a=root/"a.mkv"
    b=root/"b.mkv"
    synthetic(a)
    b.write_bytes(a.read_bytes())
    for p in (a,b):
        p.with_suffix(".nfo").write_text("<movie><title>Shared</title><year>2026</year></movie>")
    scan_root(settings,store,"movie")
    assert list_duplicates(settings,store)["items"][0]["kind"]=="Exact copies"
    with b.open("r+b") as f:
        f.seek(-1,2)
        f.write(b"Q")
    scan_root(settings,store,"movie")
    group=list_duplicates(settings,store)["items"][0]
    assert group["kind"]=="Possible match" and all(not r["copy_label"] for r in group["files"])


def test_local_art_and_nfo_follow_no_symlinks(site):
    settings,store=site
    root=settings.roots["movie"].path
    clip=root/"Test.mkv"
    synthetic(clip)
    outside=settings.database.parent/"external.nfo"
    outside.write_text("<movie><title>Foreign metadata</title></movie>")
    clip.with_suffix(".nfo").symlink_to(outside)
    (root/"poster.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    scan_root(settings,store,"movie")
    row=list_files(settings,store)["items"][0]
    assert row["title"]=="Test" and row["artwork_id"]


def test_removed_configured_root_cannot_supply_catalog_files(site):
    from dataclasses import replace
    settings,store=site
    synthetic(settings.roots["movie"].path/"A.mkv")
    scan_root(settings,store,"movie")
    removed=replace(settings,roots={})
    assert list_files(removed,store)["total"]==0


def test_duplicate_groups_sort_members_by_requested_metric(site):
    from encodeshelf.catalog import list_duplicates
    settings,store=site
    root=settings.roots["movie"].path
    a=root/"a.mkv"
    b=root/"b.mkv"
    synthetic(a)
    b.write_bytes(a.read_bytes()+b"padding")
    for path in (a,b):
        path.with_suffix(".nfo").write_text("<movie><title>The Reel</title><year>2026</year></movie>")
    scan_root(settings,store,"movie")
    assert list_duplicates(settings,store,sort="size",direction="desc")["items"][0]["files"][0]["path"]==str(b)


def test_cached_hash_expires_after_content_change_with_restored_mtime(site):
    import os
    from encodeshelf.catalog import list_duplicates
    settings,store=site
    root=settings.roots["movie"].path
    a=root/"a.mkv"
    b=root/"b.mkv"
    synthetic(a)
    b.write_bytes(a.read_bytes())
    for p in (a,b):
        p.with_suffix(".nfo").write_text("<movie><title>Film</title><year>2026</year></movie>")
    scan_root(settings,store,"movie")
    assert list_duplicates(settings,store)["items"][0]["kind"]=="Exact copies"
    before=b.stat()
    with b.open("r+b") as f:
        f.write(b"edit")
    os.utime(b,ns=(before.st_atime_ns,before.st_mtime_ns))
    assert list_duplicates(settings,store)["items"][0]["kind"]=="Possible match"
