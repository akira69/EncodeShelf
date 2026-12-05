import os
import json
from pathlib import Path
import subprocess
from multiprocessing import get_context
import pytest

from fastapi.testclient import TestClient

from encodeshelf.api import create_app
from encodeshelf.files import fingerprint
from encodeshelf.storage import bindings
from tests.test_catalog import synthetic


def ready_fixture(settings, store, suffix=".mkv"):
    source = settings.roots["movie"].path / "Evening Reel.mkv"
    synthetic(source)
    staged = settings.locations["staging"].path / "input.mkv"
    staged.write_bytes(source.read_bytes())
    output = settings.locations["staging"].path / ("result"+suffix)
    subprocess.run(["ffmpeg","-v","error","-i",str(staged),"-c:v","libx265","-x265-params",
                    "pools=1:frame-threads=1:log-level=error",str(output)],check=True)
    from encodeshelf.catalog import scan_root, list_files
    scan_root(settings,store,"movie")
    file = list_files(settings,store)["items"][0]
    with store.transaction() as db:
        details = dict(path=str(source),staged_path=str(staged),candidate_path=str(output),
                       staged_identity=fingerprint(staged),candidate=fingerprint(output),
                       original=fingerprint(source),title=file["title"],bindings=bindings(settings,db))
        db.execute("INSERT INTO jobs(id,file_id,state,details,revision) VALUES('test-job',?,'ready',?,'r1')",
                   (file["id"],json.dumps(details)))
    return source, staged, output


def test_authenticated_range_and_expired_asset(site):
    settings,store = site
    _, staged, output = ready_fixture(settings,store)
    client = TestClient(create_app(settings),base_url=settings.origin)
    url = "/api/jobs/test-job/comparison"
    client.headers["Origin"]=settings.origin
    assert client.get("/api/jobs/test-job/media/opaque").status_code == 401
    client.post("/api/session",json={"password":settings.password})
    assert client.post(url,json={"revision":"old","mode":"direct"}).status_code==409
    comparison=client.post(url,json={"revision":"r1","mode":"direct"}).json()
    target=comparison["original_url"]
    response=client.get(target,headers={"Range":"bytes=10-19"})
    assert response.status_code==206
    assert response.content==staged.read_bytes()[10:20]
    staged.rename(staged.with_suffix(".saved"))
    staged.write_bytes(b"other")
    assert client.get(target,headers={"Range":"bytes=0-9"}).status_code==409
    assert client.get("/api/jobs/test-job/media/unrelated").status_code==404


def test_aligned_preview_frames_and_cache_cleanup(site):
    from encodeshelf.previews import cleanup_job_previews
    settings,store=site
    ready_fixture(settings,store)
    client=TestClient(create_app(settings),base_url=settings.origin,headers={"Origin":settings.origin})
    client.post("/api/session",json={"password":settings.password})
    result=client.post("/api/jobs/test-job/comparison",json={"revision":"r1","mode":"preview","start_seconds":1})
    assert result.status_code==200,result.text
    pair=result.json()
    assert pair["start_seconds"]==1 and pair["end_seconds"]==2
    clips=list(settings.locations["preview"].path.glob("*.mp4"))
    assert len(clips)==2
    frames=[]
    for clip in clips:
        out=subprocess.check_output(["ffprobe","-v","error","-select_streams","v:0","-show_frames",
                                     "-show_entries","frame=best_effort_timestamp_time","-of","json",str(clip)])
        frames.append([f["best_effort_timestamp_time"] for f in json.loads(out)["frames"]])
    assert frames[0]==frames[1] and len(frames[0])==12
    cleanup_job_previews(settings,store,"test-job")
    assert all(not path.exists() for path in clips)


def preview_client(settings):
    client = TestClient(create_app(settings), base_url=settings.origin, headers={"Origin": settings.origin})
    client.post("/api/session", json={"password": settings.password}).raise_for_status()
    return client


def preview_request(client):
    return client.post("/api/jobs/test-job/comparison", json={"revision":"r1", "mode":"preview"})


def test_full_preview_filesystem_does_not_create_work(site):
    settings, store = site
    ready_fixture(settings, store)
    root = settings.locations["preview"].path
    with store.transaction() as db:
        db.execute("INSERT INTO preferences VALUES('storage_reserves',?)",
                   (json.dumps({f"dev:{root.stat().st_dev}": 2**62}),))
    result = preview_request(preview_client(settings))
    assert result.status_code == 409 and "available" in result.text
    assert set(p.name for p in root.iterdir()) == {".encodeshelf-location"}
    with store.transaction() as db:
        assert not db.execute("SELECT 1 FROM reservations").fetchone()


@pytest.mark.parametrize("startup",[False,True])
def test_restart_recovers_partial_clips_and_lease(site,startup):
    from encodeshelf import previews
    settings, store = site
    ready_fixture(settings, store)
    root = settings.locations["preview"].path

    def interrupted():
        make_clip = previews.make_clip
        def cut_power(*args):
            make_clip(*args)
            os._exit(73)
        previews.make_clip = cut_power
        preview_request(preview_client(settings))

    child = get_context("fork").Process(target=interrupted)
    child.start()
    child.join(20)
    assert child.exitcode == 73
    partial = set(root.glob("*.mp4"))
    assert partial
    with store.transaction() as db:
        assert db.execute("SELECT 1 FROM reservations").fetchone()
    if startup:
        previews.recover_abandoned_previews(store)
        assert not list(root.glob("*.mp4"))
    assert preview_request(preview_client(settings)).status_code == 200
    assert not partial.intersection(root.glob("*.mp4")) and len(list(root.glob("*.mp4"))) == 2
    with store.transaction() as db:
        assert not db.execute("SELECT 1 FROM reservations").fetchone()


def test_offline_preview_discard_retains_inventory_and_cleanup_can_retry(site):
    settings, store = site
    ready_fixture(settings, store)
    client = preview_client(settings)
    assert preview_request(client).status_code == 200
    mount = settings.locations["preview"].path
    offline = mount.with_name("unmounted-preview")
    mount.rename(offline)
    mount.mkdir()
    client.post("/api/jobs/test-job/discard", json={})
    with store.transaction() as db:
        assert db.execute("SELECT 1 FROM preferences WHERE key LIKE 'comparison:test-job:%'").fetchone()
    assert len(list(offline.glob("*.mp4"))) == 2
    mount.rmdir()
    offline.rename(mount)
    from encodeshelf.previews import cleanup_job_previews
    cleanup_job_previews(settings, store, "test-job")
    assert not list(mount.glob("*.mp4"))


def test_changed_preview_is_retained_with_its_pair(site):
    from encodeshelf.previews import cleanup_job_previews
    settings, store = site
    ready_fixture(settings, store)
    assert preview_request(preview_client(settings)).status_code == 200
    root = settings.locations["preview"].path
    swapped, other = root.glob("*.mp4")
    alternate = root / "another-file"
    alternate.write_bytes(b"unrelated")
    alternate.replace(swapped)
    with pytest.raises(ValueError, match="Retaining"):
        cleanup_job_previews(settings, store, "test-job")
    assert swapped.read_bytes() == b"unrelated" and other.is_file()
    with store.transaction() as db:
        assert db.execute("SELECT 1 FROM preferences WHERE key LIKE 'comparison:test-job:%'").fetchone()


def test_second_clip_failure_releases_generation_budget(site, monkeypatch):
    from encodeshelf import previews
    settings, store = site
    ready_fixture(settings, store)
    make_clip = previews.make_clip
    outputs = []
    def stop_second(*args):
        outputs.append(args[1])
        if len(outputs) == 2:
            raise OSError("encoder stopped")
        make_clip(*args)
    monkeypatch.setattr(previews,"make_clip",stop_second)
    assert preview_request(preview_client(settings)).status_code == 409
    assert len(outputs) == 2 and not list(settings.locations["preview"].path.glob("*.mp4"))
    with store.transaction() as db:
        assert not db.execute("SELECT 1 FROM reservations").fetchone()
        assert not db.execute("SELECT 1 FROM preferences WHERE key GLOB 'preview-work:*'").fetchone()
