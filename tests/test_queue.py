from dataclasses import replace
import json
from pathlib import Path
import subprocess
import time

import pytest

from encodeshelf.catalog import list_files, scan_root
from encodeshelf.config import Service
from tests.test_catalog import synthetic


@pytest.fixture
def conversion(site):
    settings, store = site
    locations = dict(settings.locations)
    report = settings.database.parent / "capacity.json"
    locations["scratch"] = replace(locations["scratch"], report_file=report)
    settings = replace(settings, locations=locations, services={"tdarr": Service("http://fixture.invalid", "", {}, "fixture-lib")})
    path = settings.roots["movie"].path / "Film (2026).mkv"
    synthetic(path)
    scan_root(settings, store, "movie")
    movie = list_files(settings, store)["items"][0]
    return settings, store, movie, report


def test_waiting_and_duplicate_plan_retain_id_and_do_not_stage(conversion):
    from encodeshelf.queue import plan_encode, enqueue, tick_jobs, get_job
    settings, store, movie, report = conversion
    plan = plan_encode(settings, store, movie["id"], "preserve")
    assert plan["eligible"] and plan["target_extension"] == ".mkv"
    job = enqueue(settings, store, plan["id"])
    tick_jobs(settings, store)
    same = enqueue(settings, store, plan["id"])
    assert same["id"] == job["id"]
    other = plan_encode(settings, store, movie["id"], "compact")
    assert other["eligible"]
    with pytest.raises(ValueError, match="different playback preset"):
        enqueue(settings, store, other["id"])
    assert get_job(store, job["id"])["state"] == "waiting_space"
    assert not Path(job["staged_path"]).exists()
    Path(movie["path"]).touch()
    report.write_text(json.dumps(dict(time=time.time(), worker_id="fixture", volume_id="scratch",
        worker_path="/scratch", exchanges={"/staging": "staging"}, free_bytes=10**11)))
    tick_jobs(settings, store)
    assert get_job(store,job["id"])["state"] == "failed"
    assert not Path(job["staged_path"]).exists()


def test_tdarr_only_matches_exact_library_path_and_attempt():
    from encodeshelf.tdarr import matching_rows
    alias = "/exchange/input/attempt1.mkv"
    rows = [{"_id":"real","file":alias,"DB":"library","job":{"type":"transcode","start":123}},
            {"_id":"other","file":alias,"DB":"other","job":{"type":"transcode","start":130}},
            {"_id":"near","file":alias+".bak","DB":"library","job":{"type":"transcode","start":130}},
            {"_id":"old","file":alias,"DB":"library","job":{"type":"transcode","start":110}}]
    assert [r["_id"] for r in matching_rows(rows, "jobs", "library", alias, 111)] == ["real"]


def test_candidate_requires_stable_hevc_and_matching_streams(conversion, tmp_path):
    from encodeshelf.media import inspect_source, validate_candidate
    settings, store, movie, report = conversion
    source = Path(movie["path"])
    profile = inspect_source(source, movie["fingerprint"], "preserve")
    candidate = tmp_path / "converted.mkv"
    candidate.write_bytes(source.read_bytes())
    with pytest.raises(ValueError, match="HEVC"):
        validate_candidate(candidate, profile)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y","-i",str(source),"-c:v","libx265",
                    "-x265-params","pools=1:frame-threads=1:log-level=error",str(candidate)], check=True)
    fp, metrics = validate_candidate(candidate, profile)
    assert fp[2] < movie["size"] and metrics["video_codec"] == "hevc"
    candidate.write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        validate_candidate(candidate, profile)


def test_plex_hd_checks_decoder_level_and_warns_for_audio_and_subtitles(conversion, tmp_path):
    from encodeshelf.media import validate_candidate
    from encodeshelf.queue import plan_encode

    settings, store, movie, _ = conversion
    source = Path(movie["path"])
    container = source.with_suffix(".mp4")
    subtitle = tmp_path / "captions.srt"
    subtitle.write_text("1\n00:00:00,000 --> 00:00:00,500\nHello\n")
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(source), "-f", "lavfi", "-i", "sine=d=1",
                    "-i", str(subtitle), "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
                    "-c:v", "libx264", "-level:v", "5.1", "-c:a", "ac3", "-c:s", "mov_text",
                    str(container)], check=True)
    scan_root(settings, store, "movie")
    item = next(f for f in list_files(settings, store)["items"] if f["path"] == str(container))
    plan = plan_encode(settings, store, item["id"], "plex-hd")
    assert plan["eligible"], plan["reason"]
    assert any("audio transcoding" in w for w in plan["warnings"])
    assert any("subtitle" in w for w in plan["warnings"])
    cinema = plan_encode(settings, store, item["id"], "cinema")
    assert not cinema["eligible"] and "mov_text" in cinema["reason"]
    with pytest.raises(ValueError, match="decoder level"):
        validate_candidate(container, plan["profile"])


@pytest.fixture
def mapped_worker(conversion, monkeypatch):
    settings, store, movie, _ = conversion
    locations = dict(settings.locations)
    report = locations["staging"].path / "capacity.json"
    for role in ("scratch", "staging"):
        locations[role] = replace(locations[role], worker_path=str(locations[role].path), report_file=report)
    settings = replace(settings, locations=locations)
    capacity = dict(time=time.time(), free_bytes=10**11, volume_id="scratch", worker_id="fixture",
                    worker_path=str(locations["scratch"].path), exchanges={str(locations["staging"].path): "staging"})
    report.write_text(json.dumps(capacity))
    for key, value in dict(EXCHANGE=locations["staging"].path, SCRATCH=locations["scratch"].path,
            CAPACITY_REPORT=report, LIBRARY_ID="fixture-lib", WORKER_ID="fixture").items():
        monkeypatch.setenv("ENCODESHELF_" + key, str(value))
    helper = Path(__file__).resolve().parents[1] / "tdarr/ffmpeg-encodeshelf"
    return settings, store, movie, report, capacity, helper


@pytest.mark.parametrize("preset,codec", [
    ("preserve", "hevc"), ("mp4", "hevc"), ("plex-hd", "h264"), ("hd60", "h264"),
    ("plex-uhd", "hevc"), ("uhd60", "hevc"), ("cinema", "hevc"), ("compact", "hevc"),
])
def test_worker_checks_capacity_and_encodes_selected_preset(mapped_worker, preset, codec):
    from encodeshelf.queue import plan_encode, enqueue, stage_job
    from encodeshelf.files import fingerprint

    settings, store, movie, report, capacity, helper = mapped_worker
    if preset != "preserve":
        # MP4 marks the primary track default. Use it to exercise cross-container
        # and same-container plans without changing any stream dispositions.
        src = Path(movie["path"])
        mp4 = src.with_suffix(".mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-c", "copy", str(mp4)], check=True)
        scan_root(settings, store, "movie")
        movie = next(f for f in list_files(settings, store)["items"] if f["path"] == str(mp4))
    plan = plan_encode(settings, store, movie["id"], preset)
    assert plan["eligible"], plan["reason"]
    job = enqueue(settings, store, plan["id"])
    job = stage_job(settings, store, job)
    manifest = json.loads(Path(job["staged_path"]).with_suffix(".json").read_text())
    if preset in {"preserve", "mp4"}:
        assert manifest["version"] == 1 and "encoding" not in manifest
    else:
        assert manifest["version"] == 2 and manifest["encoding"] == plan["profile"]["encoding"]
    target = settings.locations["scratch"].path / ("candidate" + plan["target_extension"])
    command = [str(helper), "ffmpeg", job["staged_path"], str(target)]
    report.write_text(json.dumps({**capacity, "free_bytes": 0}))
    denied = subprocess.run(command, capture_output=True)
    assert denied.returncode and not target.exists()
    assert b"capacity" in denied.stderr.lower()
    report.write_text(json.dumps(capacity))
    result = subprocess.run(command, capture_output=True, timeout=50)
    assert result.returncode == 0, result.stderr
    from encodeshelf.media import validate_candidate
    assert validate_candidate(target, job["profile"])[1]["video_codec"] == codec
    assert fingerprint(movie["path"]) == movie["fingerprint"]


@pytest.mark.parametrize("policy,expected_audio", [("english", ["eng", "eng"]), ("all", ["spa", "eng", "und", "eng"]),
                                                   ("custom", ["spa", "eng"])])
def test_audio_policy_preserves_selected_payloads_and_subtitle(mapped_worker, tmp_path, policy, expected_audio):
    from encodeshelf.queue import plan_encode, enqueue, stage_job, manifest
    from encodeshelf.media import validate_candidate

    settings, store, movie, _, _, helper = mapped_worker
    original = Path(movie["path"])
    source = original.with_name("Multilingual.mkv")
    sub = tmp_path / "captions.srt"
    sub.write_text("1\n00:00:00,000 --> 00:00:00,500\nHola\n")
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(original), "-f", "lavfi", "-i", "sine=f=400:d=1",
                    "-f", "lavfi", "-i", "sine=f=800:d=1", "-i", str(sub),
                    "-map", "1:a", "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "2:a", "-map", "3:s",
                    "-c", "copy", "-c:a", "aac", "-metadata:s:a:0", "language=spa", "-disposition:a:0", "default",
                    "-metadata:s:a:1", "language=eng", "-metadata:s:a:3", "language=eng", "-disposition:a:3", "comment",
                    "-metadata:s:s:0", "language=spa", str(source)], check=True)
    scan_root(settings, store, "movie")
    item = next(f for f in list_files(settings, store)["items"] if f["path"] == str(source))
    original_plan = plan_encode(settings, store, item["id"])
    plan = plan_encode(settings, store, item["id"], "preserve", policy,
                       [0, 4] if policy == "custom" else None, original_plan["id"])
    assert plan["eligible"], plan["reason"]
    job = stage_job(settings, store, enqueue(settings, store, plan["id"]))
    profile = job["profile"]
    audio = [t for t in profile["tracks"] if t["type"] == "audio"]
    assert [t["language"] for t in audio] == expected_audio
    assert "default" in audio[0]["flags"] and "comment" in audio[-1]["flags"]
    if policy == "custom":
        assert [(t["index"], t["language"]) for t in job["audio_tracks"] if not t["keep"]] == [(2, "eng"), (3, "und")]
        for selection in ([], [1], [18]):
            assert not plan_encode(settings, store, item["id"], "preserve", policy, selection, plan["id"])["eligible"]
        other = plan_encode(settings, store, item["id"], "preserve", policy, [0], plan["id"])
        with pytest.raises(ValueError, match="different audio selection"):
            enqueue(settings, store, other["id"])
        assert not plan_encode(settings, store, item["id"], "preserve", policy, [0], "expired")["eligible"]
    if policy == "english":
        assert manifest(job)["stream_map"] == [1, 2, 4, 5]
        assert any("Remove · stream 3 · untagged" in s for s in profile["audio_summary"])
        assert manifest(job)["version"] == 3
        with pytest.raises(ValueError, match="different audio selection"):
            enqueue(settings, store, plan_encode(settings, store, item["id"])["id"])
    target = settings.locations["scratch"].path / "candidate.mkv"
    subprocess.run([str(helper), "ffmpeg", job["staged_path"], str(target)], check=True, capture_output=True)
    validate_candidate(target, profile)
    def digest(path, selector):
        return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-map", selector,
                                        "-c", "copy", "-f", "hash", "-"])
    selected = {"english": [1, 3], "all": range(4), "custom": [0, 3]}[policy]
    for out, src in enumerate(selected):
        assert digest(source, f"0:a:{src}") == digest(target, f"0:a:{out}")
    assert digest(source, "0:s:0") == digest(target, "0:s:0")
    if policy == "custom":
        source.touch()
        scan_root(settings, store, "movie")
        stale = plan_encode(settings, store, item["id"], "preserve", "custom", [0, 4], plan["id"])
        assert not stale["eligible"] and "review the current tracks" in stale["reason"]


def test_english_policy_uses_language_tags_and_keeps_a_retained_default():
    from encodeshelf.media import is_english, select_audio

    def track(language, flags):
        return dict(type="audio", language=language, flags=flags, codec="aac", channels=2)

    audio = [track("und", []), track("en-gb", []), track("eng", ["default"]), track("english", [])]
    kept, selection = select_audio(audio, {i for i, t in enumerate(audio) if is_english(t["language"])})
    assert kept == audio[1:] and selection["default_audio"] is None
    with pytest.raises(ValueError, match="Select at least one"):
        select_audio(audio, set())


def test_cleanup_preserves_foreign_candidate_and_manifest(conversion):
    from encodeshelf.queue import plan_encode, enqueue, stage_job, save, cleanup_job
    from encodeshelf.files import fingerprint
    settings, store, movie, report = conversion
    report.write_text(json.dumps(dict(time=time.time(), worker_id="fixture", volume_id="scratch",
        worker_path="/scratch", exchanges={"/staging": "staging"}, free_bytes=10**11)))
    job = enqueue(settings, store, plan_encode(settings, store, movie["id"])["id"])
    job = stage_job(settings, store, job)
    stage = Path(job["staged_path"])
    out = Path(job["candidate_path"])
    out.write_bytes(b"first")
    expected = fingerprint(out)
    job = save(store, job, "discarded", candidate=expected)
    out.write_bytes(b"foreign")
    with pytest.raises(ValueError, match="changed"):
        cleanup_job(settings, store, job["id"])
    assert out.read_bytes() == b"foreign" and stage.exists()
    out.unlink()
    stage.with_suffix(".json").write_text('{"unexpected":true}')
    with pytest.raises(ValueError, match="manifest"):
        cleanup_job(settings, store, job["id"])
    assert stage.with_suffix(".json").read_text() == '{"unexpected":true}'


def test_staging_preserves_unowned_artifacts(conversion):
    from encodeshelf.queue import enqueue, plan_encode, stage_job
    settings, store, movie, report = conversion
    report.write_text(json.dumps(dict(time=time.time(), worker_id="fixture", volume_id="scratch",
        worker_path="/scratch", exchanges={"/staging": "staging"}, free_bytes=10**11)))
    job = enqueue(settings, store, plan_encode(settings, store, movie["id"])["id"])
    stage = Path(job["staged_path"])
    stage.parent.mkdir()
    stage.write_bytes(b"another file")
    with pytest.raises(ValueError, match="staged"):
        stage_job(settings, store, job)
    assert stage.read_bytes() == b"another file"


@pytest.mark.parametrize("larger", [False, True])
def test_lost_scan_reconciles_report_then_validates_stable_candidate(conversion, monkeypatch, larger):
    import httpx
    from encodeshelf import queue, tdarr
    settings, store, movie, report = conversion
    report.write_text(json.dumps(dict(time=time.time(), worker_id="fixture", volume_id="scratch",
        worker_path="/scratch", exchanges={"/staging": "staging"}, free_bytes=10**11)))
    job = queue.enqueue(settings, store, queue.plan_encode(settings, store, movie["id"])["id"])
    alias = job["input_alias"]
    scans = []
    report_rows = []
    def call(_self, endpoint, data):
        if endpoint == "scan-files":
            scans.append(data)
            raise httpx.ReadTimeout("lost response")
        return report_rows if endpoint == "client/jobs" else []
    monkeypatch.setattr(tdarr.Client, "call", call)
    queue.tick_jobs(settings,store)
    queue.tick_jobs(settings,store)
    assert scans == [{"scanConfig":{"dbID":"fixture-lib", "arrayOrPath":[alias], "mode":"scanFolderWatcher"}}]
    history = dict(_id="foreign", DB="another", file=alias, status="Transcode success",
                   job={"type":"transcode","start":123})
    report_rows.append(history)
    queue.tick_jobs(settings,store)
    assert queue.get_job(store,job["id"])["state"] == "queued"
    report_rows.append({**history, "DB":"fixture-lib", "_id":"exact-report"})
    out = Path(job["candidate_path"])
    subprocess.run(["ffmpeg","-loglevel","error","-i",movie["path"],"-c:v","libx265",
                    "-x265-params","pools=1:frame-threads=1:log-level=error",str(out)],check=True)
    queue.tick_jobs(settings, store)
    assert queue.get_job(store,job["id"])["state"] == "encoding"
    if larger:
        with out.open("ab") as f:
            f.write(bytes(movie["size"]))
    else:
        out.touch()
    queue.tick_jobs(settings,store)
    assert queue.get_job(store,job["id"])["state"] == "encoding"
    queue.tick_jobs(settings,store)
    finished = queue.get_job(store,job["id"])
    assert finished["state"] == ("no_savings" if larger else "ready")
    assert finished["report_id"] == "exact-report"
    import hashlib
    assert finished["candidate_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    assert finished["candidate_ctime_ns"] == out.stat().st_ctime_ns
    assert len(scans)==1
    assert Path(job["staged_path"]).exists()
    queue.discard(settings,store,job["id"])
    assert not out.exists() and not Path(job["staged_path"]).exists()


def test_source_change_during_copy_never_publishes_input(conversion, monkeypatch):
    from encodeshelf import queue
    settings, store, movie, report = conversion
    report.write_text(json.dumps(dict(time=time.time(), worker_id="fixture", volume_id="scratch",
        worker_path="/scratch", exchanges={"/staging": "staging"}, free_bytes=10**11)))
    job = queue.enqueue(settings,store,queue.plan_encode(settings,store,movie["id"])["id"])
    copy = queue.copy_verified
    def race(source, target, expected):
        copy(source, target, expected)
        with Path(movie["path"]).open("ab") as changed:
            changed.write(b"edit")
    monkeypatch.setattr(queue,"copy_verified",race)
    queue.tick_jobs(settings,store)
    assert queue.get_job(store,job["id"])["state"] == "failed"
    assert not Path(job["staged_path"]).exists()


def test_preflight_rejects_unverifiable_hdr_and_missing_tracks(conversion, tmp_path):
    from encodeshelf.media import inspect_source, validate_candidate
    from encodeshelf.files import fingerprint
    settings, store, movie, report = conversion
    hdr = tmp_path / "hdr.mkv"
    subprocess.run(["ffmpeg","-loglevel","error","-i", movie["path"],"-c:v","copy",
                   "-bsf:v","h264_metadata=colour_primaries=9:transfer_characteristics=16:matrix_coefficients=9",str(hdr)],check=True)
    with pytest.raises(ValueError,match="HDR"):
        inspect_source(hdr, fingerprint(hdr), "preserve")
    src = tmp_path / "sound.mkv"
    subprocess.run(["ffmpeg","-loglevel","error","-i",movie["path"],"-f","lavfi","-i","sine",
                    "-shortest","-c:v","copy","-c:a","aac",str(src)],check=True)
    profile = inspect_source(src,fingerprint(src),"preserve")
    out = tmp_path / "silent.mkv"
    subprocess.run(["ffmpeg","-loglevel","error","-i",str(src),"-an","-c:v","libx265",
                    "-x265-params","pools=1:frame-threads=1:log-level=error",str(out)],check=True)
    with pytest.raises(ValueError,match="inventory"):
        validate_candidate(out,profile)


def test_job_api_requires_session_and_duplicate_submissions_share_id(conversion):
    from fastapi.testclient import TestClient
    from encodeshelf.api import create_app
    settings, store, movie, report = conversion
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/jobs").status_code == 401
        headers = {"Origin":settings.origin}
        assert client.post("/api/session", headers=headers, json={"password":settings.password}).status_code == 204
        plan = client.post("/api/encode-plans", headers=headers, json={"file_id":movie["id"]}).json()
        first = client.post("/api/jobs",headers=headers,json={"plan_id":plan["plan_id"]}).json()
        second = client.post("/api/jobs",headers=headers,json={"plan_id":plan["plan_id"]}).json()
        assert first["id"]==second["id"]
        assert client.get("/api/jobs").json()["total"] == 1


def test_mp4_plan_explains_unpreservable_disposition(conversion):
    from encodeshelf.queue import plan_encode
    settings, store, movie, report = conversion
    plan = plan_encode(settings, store, movie["id"], "mp4")
    assert plan["eligible"] is False and "disposition" in plan["reason"]


def test_staged_verdict_requires_the_current_transcode_attempt():
    from encodeshelf.tdarr import matching_rows
    alias="/exchange/input/isolated.mkv"
    stage={"_id":alias,"originalLibraryFile":{"DB":"library","file":alias},
           "status":"transcodeSuccess","job":{"type":"transcode","start":181,"jobId":"right"}}
    rows=[stage,{**stage,"job":{"type":"transcode","start":172,"jobId":"stale"}},
          {**stage,"job":{"type":"healthcheck","start":182,"jobId":"health"}}]
    assert matching_rows(rows,"staged","library",alias,180)==[stage]


def test_restore_mtime_after_inplace_edit_invalidates_preflight(conversion):
    import os
    from encodeshelf import queue
    from encodeshelf.files import fingerprint
    settings,store,movie,report=conversion
    plan=queue.plan_encode(settings,store,movie["id"])
    path=Path(movie["path"])
    before=path.stat()
    with path.open("r+b") as f:
        f.write(b"edit")
    os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
    assert fingerprint(path)==movie["fingerprint"]
    with pytest.raises(ValueError,match="changed"):
        queue.enqueue(settings,store,plan["id"])


def test_stage_records_content_and_detects_same_stat_source_changes(conversion,monkeypatch):
    import hashlib,os
    from encodeshelf import queue
    settings,store,movie,report=conversion
    report.write_text(json.dumps(dict(time=time.time(),worker_id="fixture",volume_id="scratch",
        worker_path="/scratch",exchanges={"/staging":"staging"},free_bytes=10**11)))
    job=queue.enqueue(settings,store,queue.plan_encode(settings,store,movie["id"])["id"])
    path=Path(movie["path"])
    job=queue.stage_job(settings,store,job)
    assert job["original_sha256"]==hashlib.sha256(path.read_bytes()).hexdigest()
    assert job["staged_ctime_ns"]==Path(job["staged_path"]).stat().st_ctime_ns
    before=path.stat()
    with path.open("r+b") as f:
        f.write(b"edit")
    os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
    from encodeshelf import tdarr
    def rows(client,table,*args,**kwargs):
        return [{"_id":"report","status":"Transcode success","job":{"start":1}}] if table=="jobs" else []
    monkeypatch.setattr(tdarr.Client,"rows",rows)
    output=Path(job["candidate_path"])
    output.write_bytes(b"synthetic")
    queue.tick_jobs(settings,store)
    queue.tick_jobs(settings,store)
    failed=queue.get_job(store,job["id"])
    assert failed["state"]=="failed" and "source changed" in failed["reason"].lower()


def crash_after_discard_unlink(settings,job_id,stage):
    import os
    from encodeshelf import queue
    from encodeshelf.store import Store
    remove = queue.remove_owned
    def interrupted(path,*args,**kwargs):
        remove(path,*args,**kwargs)
        if path == stage:
            os._exit(73)
    queue.remove_owned = interrupted
    queue.discard(settings,Store(settings.database),job_id)


def test_interrupted_discard_retries_after_mount_recovers(conversion,monkeypatch):
    from encodeshelf import queue
    from encodeshelf.files import fingerprint
    from encodeshelf.store import Store
    settings,store,movie,report=conversion
    report.write_text(json.dumps(dict(time=time.time(),worker_id="fixture",volume_id="scratch",
        worker_path="/scratch",exchanges={"/staging":"staging"},free_bytes=10**11)))
    job=queue.enqueue(settings,store,queue.plan_encode(settings,store,movie["id"])["id"])
    job=queue.stage_job(settings,store,job)
    stage=Path(job["staged_path"])
    output=Path(job["candidate_path"])
    output.write_bytes(b"test candidate")
    job=queue.save(store,job,"ready",candidate=fingerprint(output))
    import multiprocessing
    process=multiprocessing.get_context("spawn").Process(target=crash_after_discard_unlink,
        args=(settings,job["id"],stage))
    process.start()
    process.join(15)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode==73
    restarted=Store(settings.database)
    assert not stage.exists() and output.exists()
    assert queue.get_job(restarted,job["id"])["cleanup_pending"]
    marker=stage.parent.parent/".encodeshelf-location"
    marker.rename(marker.with_suffix(".offline"))
    queue.retry_discard_cleanup(settings,restarted)
    paused=queue.get_job(restarted,job["id"])
    assert paused["cleanup_pending"] and "Cleanup pending" in paused["reason"]
    assert paused["cleanup_retry_at"]>time.time()
    queue.retry_discard_cleanup(settings,restarted)
    assert queue.get_job(restarted,job["id"])["revision"]==paused["revision"]
    marker.with_suffix(".offline").rename(marker)
    monkeypatch.setattr(queue.time,"time",lambda:paused["cleanup_retry_at"]+1)
    queue.retry_discard_cleanup(settings,restarted)
    final=queue.get_job(restarted,job["id"])
    assert final["state"]=="discarded" and final["cleanup_pending"] is False
    assert not output.exists() and not stage.with_suffix(".json").exists()

@pytest.mark.parametrize("options,reason", [
    ({"width": 1921}, "1920"), ({"fps": 60}, "30 fps"), ({"fps": None}, "30 fps"),
    ({"pix_fmt": "yuv420p10le"}, "8-bit"), ({"color_transfer": "arib-std-b67"}, "SDR"),
])
def test_plex_hd_preservation_limits(options, reason):
    from encodeshelf.presets import PRESETS, check_target
    picture = dict(width=1920, height=1080, pix_fmt="yuv420p")
    props = {"fps": 30, **options}
    fps = props.pop("fps")
    with pytest.raises(ValueError, match=reason):
        check_target(PRESETS["plex-hd"], {**picture, **props}, fps)
