"""Durable per-file encoding plans, exchange admission and Tdarr reconciliation."""
import json
import os
from pathlib import Path
import sqlite3
import time
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
import httpx
from pydantic import BaseModel, StrictInt

from .presets import PRESETS, catalog
from . import media, storage, tdarr
from .catalog import get_file
from .files import checksum, copy_verified, directory, fingerprint, identity, opened

router = APIRouter(prefix="/api")
FINISHED = {"ready", "no_savings", "failed"}


def change_time(path, expected):
    with opened(path) as stream:
        stat = os.fstat(stream.fileno())
        if identity(stat) != expected:
            raise ValueError("Reviewed file changed")
        return stat.st_ctime_ns


def verify_content(path, expected, expected_ctime=None, expected_digest=None):
    ctime = change_time(path, expected)
    if expected_ctime is not None and ctime != expected_ctime:
        raise ValueError("Reviewed file changed")
    digest = checksum(path, expected)
    if change_time(path, expected) != ctime or (expected_digest and digest != expected_digest):
        raise ValueError("Reviewed file contents changed")
    return digest, ctime


def plan_encode(settings, store, file_id, profile_id="preserve", audio_policy="all", selected_audio=None, reference_plan=None):
    item = get_file(settings, store, file_id)
    plan_id = str(uuid4())
    plan = dict(id=plan_id, plan_id=plan_id, file_id=file_id, profile_id=profile_id, audio_policy=audio_policy,
                eligible=False, warnings=[], audio_tracks=[], reason=None, target_extension=None,
                title=item["title"], root_id=item["root_id"], path=item["path"],
                original=item["fingerprint"], created=time.time(),
                artwork_id=item.get("artwork_id"), edition=item.get("edition"))
    try:
        service = settings.services.get("tdarr")
        if not service or not service.library_id:
            raise ValueError("Configure a dedicated Tdarr library before converting")
        ctime = change_time(item["path"],item["fingerprint"])
        if audio_policy == "custom":
            with store.transaction() as db:
                prior = storage.preference(db, "encode-plan:" + (reference_plan or ""), {})
            if (prior.get("file_id") != file_id or prior.get("original") != item["fingerprint"]
                    or prior.get("original_ctime_ns") != ctime):
                raise ValueError("Source changed or the track list expired. Reopen Convert to review the current tracks.")
        plan["original_ctime_ns"] = ctime
        profile = media.inspect_source(item["path"], item["fingerprint"], profile_id, audio_policy, selected_audio, plan["audio_tracks"])
        if change_time(item["path"], item["fingerprint"]) != ctime:
            raise ValueError("Source changed during preflight")
        if profile.get("default_audio") is not None:
            promoted = profile["stream_map"][profile["default_audio"]]
            for track in plan["audio_tracks"]:
                if track["index"] == promoted:
                    track["new_default"] = True
        if PRESETS[profile_id].limit:
            if (profile["tracks"][profile["video_index"]]["codec"] == profile["encoding"]["codec"]
                    and Path(item["path"]).suffix.lower() == profile["target_extension"]):
                plan["warnings"].append("This file already uses the target video codec and container. Check Plex playback information before re-encoding a file that already Direct Plays.")
            audio = [t for t in profile["tracks"] if t["type"] == "audio"]
            if any(t["codec"] != "aac" or t.get("channels", 0) > 2 for t in audio):
                plan["warnings"].append("Audio is copied. Selecting a track other than AAC mono/stereo may require Plex audio transcoding on this player.")
            if any(t["type"] == "subtitle" for t in profile["tracks"]):
                plan["warnings"].append("Subtitles are copied. Selecting an unsupported subtitle may require Plex to burn it into the video.")
        if os.stat(item["path"], follow_symlinks=False).st_nlink > 1:
            plan["warnings"].append("Other hardlinks may retain the original bytes after replacement.")
        if profile["target_extension"] != Path(item["path"]).suffix.lower():
            plan["warnings"].append("Replacement will change the library file extension.")
        plan.update(eligible=True, original_ctime_ns=ctime, profile=profile, target_extension=profile["target_extension"])
    except (OSError, ValueError) as error:
        plan["reason"] = str(error)
    with store.transaction() as db:
        db.execute("""DELETE FROM preferences WHERE key LIKE 'encode-plan:%'
                      AND json_extract(value,'$.created') < ?""", (time.time() - 86400,))
        db.execute("INSERT INTO preferences VALUES(?,?)", ("encode-plan:" + plan_id, json.dumps(plan)))
    return plan


def public(row):
    if row is None:
        raise KeyError("Unknown job")
    data = dict(row)
    details = json.loads(data.pop("details"))
    return {**details, **data}


def get_job(store, job_id):
    with store.transaction() as db:
        return public(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def enqueue(settings, store, plan_id):
    with store.transaction() as db:
        plan = storage.preference(db, "encode-plan:" + plan_id, None)
        if not plan or time.time() - plan["created"] > 86400:
            raise ValueError("Plan expired. Review the source again.")
        if not plan["eligible"]:
            raise ValueError(plan["reason"])
        if "job_id" in plan:
            return public(db.execute("SELECT * FROM jobs WHERE id=?", (plan["job_id"],)).fetchone())
        file_id = plan["file_id"]
        prior = db.execute("""SELECT * FROM jobs WHERE file_id=?
            AND state NOT IN ('complete','discarded','failed','no_savings')""", (file_id,)).fetchone()
        if prior:
            existing = public(prior)
            if existing.get("profile_id", "preserve") != plan.get("profile_id", "preserve"):
                raise ValueError("This file already has an active job with a different playback preset. Open Review Queue to inspect it.")
            if (existing.get("audio_policy", "all") != plan.get("audio_policy", "all") or
                    (plan.get("audio_policy") == "custom" and existing["profile"]["stream_map"] != plan["profile"]["stream_map"])):
                raise ValueError("This file already has an active job with a different audio selection.")
            return existing
        if db.execute("SELECT 1 FROM path_claims WHERE path=?", (plan["path"],)).fetchone():
            raise ValueError("A replacement already owns this library path")
        ctime = change_time(plan["path"], plan["original"])
        if ctime != plan.get("original_ctime_ns",ctime):
            raise ValueError("Source changed since preflight")
        bound = storage.bindings(settings, db)
        job_id = str(uuid4())
        attempt = uuid4().hex
        stem = f"{UUID(job_id).hex}-{attempt}"
        input_name = stem + Path(plan["path"]).suffix.lower()
        exchange = Path(bound["staging"]["path"])
        details = {k: plan[k] for k in ("path", "title", "root_id", "original", "profile", "profile_id",
                                          "target_extension", "warnings","artwork_id","edition","audio_policy") if k in plan}
        details.update(preset_label=PRESETS[plan.get("profile_id", "preserve")].label,
                       original_ctime_ns=ctime, bindings=bound, attempt=attempt, library=settings.services["tdarr"].library_id,
                       input_alias=str(Path(bound["staging"]["worker_path"]) / "input" / input_name),
                       staged_path=str(exchange / "input" / input_name),
                       candidate_path=str(exchange / "output" / (stem + plan["target_extension"])),
                       reason="Checking storage capacity", original_size=plan["original"][2],
                       original_metrics=plan["profile"]["metrics"], candidate=None,
                       scratch_estimate=plan["original"][2] + getattr(settings, "encoder_headroom_bytes", 0))
        if plan.get("audio_policy", "all") != "all" and "audio_tracks" in plan:
            details["audio_tracks"] = plan["audio_tracks"]
        db.execute("INSERT INTO jobs(id,file_id,state,details) VALUES(?,?,'waiting_space',?)",
                   (job_id, file_id, json.dumps(details)))
        plan["job_id"] = job_id
        db.execute("UPDATE preferences SET value=? WHERE key=?", (json.dumps(plan), "encode-plan:" + plan_id))
        return public(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def update(db, job, state, **changes):
    row = db.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
    if row["revision"] != job["revision"]:
        raise ValueError("Job changed during this operation")
    details = {**json.loads(row["details"]), **changes}
    if row["state"] == state and details == json.loads(row["details"]):
        return job
    db.execute("UPDATE jobs SET state=?, details=?, revision=? WHERE id=?",
               (state, json.dumps(details), uuid4().hex, job["id"]))
    return public(db.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone())


def save(store, job, state, **changes):
    with store.transaction() as db:
        if state in FINISHED:
            storage.release(db, job["id"])
        return update(db, job, state, **changes)


def manifest(job):
    def worker_mount(role):
        loc = job["bindings"][role]
        return {k:loc[k] for k in ("id","worker_id","volume_id","worker_path","mount_marker","marker_value","reserve_bytes") if k in loc}
    encoding = job["profile"].get("encoding")
    version_fields = dict(version=2, encoding=encoding) if encoding else dict(version=1)
    if "stream_map" in job["profile"]:
        version_fields.update(version=3, stream_map=job["profile"]["stream_map"], default_audio=job["profile"]["default_audio"])
    return dict(**version_fields, job_id=job["id"], attempt=job["attempt"], library_id=job["library"],
                input=Path(job["staged_path"]).name, size=job["original"][2],
                target_extension=job["target_extension"], video_index=job["profile"]["video_index"],
                pixel_format=job["profile"]["tracks"][job["profile"]["video_index"]]["pix_fmt"],
                scratch_estimate=job["scratch_estimate"], scratch=worker_mount("scratch"),
                staging=worker_mount("staging"), reserves=job["bindings"]["scratch"]["reserves"])


def current_identity(path):
    try:
        return fingerprint(path)
    except FileNotFoundError:
        return None


def remove_owned(path, expected, *, inode_only=False):
    with directory(path.parent) as parent:
        actual = current_identity(path)
        if actual is None:
            return
        if not expected or (actual[:2] if inode_only else actual) != expected:
            raise ValueError(f"Job artifact changed: {path.name}")
        os.unlink(path.name, dir_fd=parent)
        os.fsync(parent)


def checked_manifest(stage, job):
    path = stage.with_suffix(".json")
    before = current_identity(path)
    if before is not None:
        with opened(path) as handle:
            if json.loads(handle.read(16384)) != manifest(job) or fingerprint(path) != before:
                raise ValueError("Unexpected exchange manifest")
    return before


def publish_input(store, job):
    stage = Path(job["staged_path"])
    with directory(stage.parent.parent) as mount:
        for name in ("input", "output"):
            try:
                os.mkdir(name, 0o755, dir_fd=mount)
            except FileExistsError:
                pass
            with directory(stage.parent.parent / name):
                pass
    with directory(stage.parent) as parent:
        existing = current_identity(stage)
        manifest_identity = checked_manifest(stage, job)
        if existing and existing != job.get("pending_stage_identity"):
            raise ValueError("Unexpected staged input already exists")
        for suffix, key in ((".part","stage_part"), (".json.part","manifest_part")):
            part = stage.with_suffix(suffix)
            if current_identity(part) is not None:
                remove_owned(part, job.get(key), inode_only=True)
        if existing and manifest_identity:
            return job, existing
        if not manifest_identity:
            part = stage.with_suffix(".json.part")
            fd = os.open(part.name, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o644, dir_fd=parent)
            with os.fdopen(fd, "w") as target:
                stat = os.fstat(fd)
                job = save(store, job, job["state"], manifest_part=[stat.st_dev, stat.st_ino])
                json.dump(manifest(job), target)
                target.flush()
                os.fsync(fd)
                os.link(part.name, stage.with_suffix(".json").name, src_dir_fd=parent, dst_dir_fd=parent)
            remove_owned(part, job["manifest_part"], inode_only=True)
        if not existing:
            part = stage.with_suffix(".part")
            with opened(job["path"]) as source:
                fd = os.open(part.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644, dir_fd=parent)
                with os.fdopen(fd, "wb") as target:
                    stat = os.fstat(fd)
                    job = save(store, job, job["state"], stage_part=[stat.st_dev, stat.st_ino])
                    try:
                        copy_verified(source, target, job["original"])
                        if fingerprint(job["path"]) != job["original"]:
                            raise ValueError("Source changed while staging the copy")
                        job = save(store, job, job["state"], pending_stage_identity=fingerprint(part))
                        os.link(part.name, stage.name, src_dir_fd=parent, dst_dir_fd=parent)
                    finally:
                        remove_owned(part, job["stage_part"], inode_only=True)
        os.fsync(parent)
    return job, fingerprint(stage)


def stage_job(settings, store, job):
    size = job["original"][2]
    materialized = job.get("staged_identity")
    needs = {"staging": size if materialized else size * 2, "scratch": job["scratch_estimate"]}
    with store.transaction() as db:
        try:
            storage.reserve(settings, db, job["id"], job["bindings"], needs)
        except ValueError as error:
            return update(db, job, "waiting_space", reason=str(error))
    source_ctime = change_time(job["path"],job["original"])
    if source_ctime != job.get("original_ctime_ns",source_ctime):
        raise ValueError("Source changed before staging")
    if materialized:
        if fingerprint(job["staged_path"]) != materialized:
            raise ValueError("Staged input changed")
    else:
        job, materialized = publish_input(store, job)
    original_hash, original_ctime = verify_content(job["path"],job["original"],source_ctime,job.get("original_sha256"))
    _, staged_ctime = verify_content(job["staged_path"],materialized,job.get("staged_ctime_ns"),original_hash)
    evidence = dict(staged_identity=materialized, staged_ctime_ns=staged_ctime,
                    original_sha256=original_hash, original_ctime_ns=original_ctime)
    with store.transaction() as db:
        try:
            storage.reserve(settings, db, job["id"], job["bindings"],
                            {"staging": size, "scratch": job["scratch_estimate"]})
        except ValueError as error:
            storage.release(db, job["id"])
            return update(db, job, "waiting_space", **evidence, reason=str(error))
        return update(db, job, "queued", **evidence, reason=None)


def poll(settings, store, job):
    service = settings.services.get("tdarr")
    if not service or service.library_id != job["library"]:
        return save(store, job, job["state"], reason="Restore the job's dedicated Tdarr library mapping")
    client = tdarr.Client(service)
    alias, library = job["input_alias"], job["library"]
    after = job.get("report_after", -1)
    history = client.rows("jobs", library, alias, after)
    staged = client.rows("staged", library, alias, after)
    if len(staged) > 1:
        return save(store, job, job["state"], reason="Multiple Tdarr staged rows matched this input")
    if history:
        report = history[0]
        status = str(report.get("status", "")).casefold()
        evidence = dict(report_id=report["_id"], report_start=report["job"]["start"], tdarr_status=status)
        if status in {"success", "transcode success"}:
            path = Path(job["candidate_path"])
            try:
                current = fingerprint(path)
            except FileNotFoundError:
                return save(store, job, "encoding", **evidence, reason="Waiting for output on the exchange")
            candidate_ctime = change_time(path,current)
            if job.get("observed") != current or job.get("observed_ctime_ns") != candidate_ctime:
                return save(store, job, "encoding", observed=current, observed_ctime_ns=candidate_ctime,
                            **evidence, reason="Checking output stability")
            source_ctime = change_time(job["path"],job["original"])
            if source_ctime != job.get("original_ctime_ns", source_ctime):
                raise ValueError("Library source changed during conversion")
            staged_ctime = change_time(job["staged_path"],job["staged_identity"])
            if staged_ctime != job.get("staged_ctime_ns",staged_ctime):
                raise ValueError("Staged source changed during conversion")
            if not job.get("original_sha256"):
                original_hash, _ = verify_content(job["path"],job["original"],source_ctime)
                verify_content(job["staged_path"],job["staged_identity"],staged_ctime,original_hash)
                evidence.update(original_sha256=original_hash,original_ctime_ns=source_ctime,staged_ctime_ns=staged_ctime)
            fp, metrics = media.validate_candidate(path, job["profile"])
            candidate_hash, _ = verify_content(path,current,candidate_ctime)
            if (fp != current or change_time(job["path"],job["original"]) != source_ctime
                    or change_time(job["staged_path"],job["staged_identity"]) != staged_ctime):
                raise ValueError("Output changed during validation")
            savings = job["original"][2] - fp[2]
            return save(store, job, "ready" if savings > 0 else "no_savings", **evidence,
                        reason=None if savings > 0 else "Converted file did not reduce storage",
                        candidate=fp, candidate_sha256=candidate_hash, candidate_ctime_ns=candidate_ctime,
                        converted_size=fp[2], candidate_metrics=metrics, savings=savings)
        if status in {"transcode error", "error", "failed", "not required", "notneeded", "transcode not required"}:
            return save(store, job, "failed", **evidence, reason="Tdarr reported " + status,
                        can_retry=status == "transcode error")
    if staged:
        row = staged[0]
        stage_id = row.get("job", {}).get("jobId")
        if job.get("previous_report") and stage_id == job["previous_report"]:
            return save(store, job, job["state"], reason="Waiting for the retry to leave the prior report")
        status = row.get("status")
        if status == "transcodeSuccess":
            job = save(store, job, "encoding", verdict_intent=stage_id, reason="Awaiting exchange output")
            client.accept(row)
        elif status in {"transcodeError", "copyFailed"}:
            return save(store, job, "failed", report_id=stage_id, reason="Tdarr reported " + status,
                        can_retry=status == "transcodeError")
        return save(store, job, "encoding", tdarr_status=status, report_id=stage_id)
    if history or client.rows("status-tables", library, alias, status_table="table1"):
        return save(store, job, "encoding", reason=None)
    if job.get("retry_requested"):
        if not client.rows("status-tables", library, alias, status_table="table3"):
            return save(store, job, "queued", reason="Waiting for the confirmed Tdarr error row")
        action = client.retry
        args = (alias,)
    else:
        action = client.scan
        args = (library, alias)
    # Retain the input and reconcile reads before repeating an uncertain write.
    if time.time() - job.get("sent_at", 0) > 60:
        job = save(store, job, "queued", sent_at=time.time(), reason="Waiting for Tdarr to confirm submission")
        action(*args)
    return job


def tick_jobs(settings, store):
    with store.transaction() as db:
        jobs = [public(r) for r in db.execute("SELECT * FROM jobs WHERE state IN ('waiting_space','queued','encoding') ORDER BY created_at,id")]
    for job in jobs:
        try:
            if job["state"] == "waiting_space":
                stage_job(settings, store, job)
            else:
                poll(settings, store, job)
        except (httpx.HTTPError, TimeoutError) as error:
            latest = get_job(store, job["id"])
            save(store, latest, latest["state"], reason=f"Waiting for Tdarr ({type(error).__name__})")
        except (OSError, ValueError) as error:
            latest = get_job(store, job["id"])
            if latest["state"] in {"waiting_space", "queued", "encoding"}:
                save(store, latest, "failed", reason=str(error))


def retry_encode(settings, store, job_id):
    job = get_job(store, job_id)
    if job["state"] in {"waiting_space", "queued", "encoding"} and job.get("retry_requested"):
        return job
    if job["state"] != "failed" or not job.get("can_retry"):
        raise ValueError("This job has no confirmed failed encode to retry")
    if Path(job["candidate_path"]).exists() or fingerprint(job["staged_path"]) != job.get("staged_identity"):
        raise ValueError("Retry requires the unchanged staged input and no candidate")
    client = tdarr.Client(settings.services["tdarr"])
    history = client.rows("jobs", job["library"], job["input_alias"], job.get("report_after",-1))
    if not history or history[0].get("status", "").casefold() != "transcode error":
        raise ValueError("Tdarr has not confirmed the prior failed attempt")
    if not client.rows("status-tables", job["library"], job["input_alias"], status_table="table3"):
        raise ValueError("Tdarr has not confirmed this file in its error table")
    return save(store, job, "waiting_space", report_after=history[0]["job"]["start"],
                previous_report=history[0]["_id"], retry_requested=True, sent_at=0, can_retry=False,
                reason="Checking storage for the retry")


def cleanup_job(settings, store, job_id):
    job = get_job(store, job_id)
    if job["state"] not in {"discarded", "complete"}:
        with store.transaction() as db:
            journal = db.execute("SELECT phase FROM replacement_journals WHERE job_id=?", (job_id,)).fetchone()
        if job["state"] not in {"replacing", "verifying"} or not journal or journal["phase"] != "verified":
            return
    storage.measure(job["bindings"]["staging"])
    stage = Path(job["staged_path"])
    candidate = Path(job["candidate_path"])
    artifacts = [(stage, job.get("staged_identity") or job.get("pending_stage_identity")),
                 (candidate, job.get("candidate") or job.get("observed")),
                 (stage.with_suffix(".json"), checked_manifest(stage, job))]
    for path, expected, ctime in ((stage,artifacts[0][1],job.get("staged_ctime_ns")),
                                  (candidate,artifacts[1][1],job.get("candidate_ctime_ns") or job.get("observed_ctime_ns"))):
        if ctime is not None and current_identity(path) and change_time(path,expected) != ctime:
            raise ValueError(f"Job artifact changed: {path.name}")
    for path, expected in artifacts:
        current = current_identity(path)
        if current and current != expected:
            raise ValueError(f"Job artifact changed: {path.name}")
    for path, expected in artifacts:
        if current_identity(path):
            remove_owned(path, expected)
    for suffix, key in ((".part","stage_part"), (".json.part","manifest_part")):
        part = stage.with_suffix(suffix)
        if job.get(key) and current_identity(part):
            remove_owned(part, job[key], inode_only=True)
    from .previews import cleanup_job_previews
    cleanup_job_previews(settings, store, job_id)


def discard(settings, store, job_id):
    from .previews import job_lock
    with job_lock(store, job_id):
        job = get_job(store, job_id)
        if job["state"] not in FINISHED | {"discarded"}:
            raise ValueError("Only finished conversions can be discarded")
        if job["state"] == "discarded" and job.get("cleanup_pending") is False:
            return job
        if job.get("cleanup_pending") is not True:
            job = save(store, job, "discarded", cleanup_pending=True, cleanup_retry_at=0,
                       reason="Removing conversion files")
        try:
            cleanup_job(settings, store, job_id)
        except (OSError, ValueError, KeyError) as error:
            attempts = job.get("cleanup_attempts", 0) + 1
            delay = min(600, 5 * 2 ** min(attempts - 1, 7))
            return save(store, job, "discarded", cleanup_pending=True, cleanup_attempts=attempts,
                        cleanup_retry_at=time.time() + delay, reason=f"Cleanup pending: {error}")
        with store.transaction() as db:
            storage.release(db,job_id)
            return update(db,job,"discarded",cleanup_pending=False,cleanup_attempts=0,
                          cleanup_retry_at=None,reason=None)


def retry_discard_cleanup(settings, store):
    with store.transaction() as db:
        # A discarded job created before cleanup receipts may still retain owned files.
        due = db.execute("""SELECT id FROM jobs WHERE state='discarded'
            AND json_type(details,'$.bindings')='object'
            AND coalesce(json_extract(details,'$.cleanup_pending'),1)=1
            AND coalesce(json_extract(details,'$.cleanup_retry_at'),0)<=?
            ORDER BY coalesce(json_extract(details,'$.cleanup_retry_at'),0), created_at LIMIT 5""",
            (time.time(),)).fetchall()
    for row in due:
        discard(settings,store,row["id"])


class PlanRequest(BaseModel):
    file_id: str
    profile_id: str = "preserve"
    audio_policy: str = "all"
    selected_audio: list[StrictInt] | None = None
    reference_plan: str | None = None


class JobRequest(BaseModel):
    plan_id: str


def run(request, fn, *args):
    try:
        return fn(request.app.state.settings, request.app.state.store, *args)
    except KeyError as error:
        raise HTTPException(404, str(error)) from error
    except (ValueError, OSError, sqlite3.IntegrityError, httpx.HTTPError) as error:
        raise HTTPException(409, str(error)) from error


@router.post("/encode-plans")
def plan_api(request: Request, body: PlanRequest):
    return {**run(request, plan_encode, body.file_id, body.profile_id, body.audio_policy, body.selected_audio, body.reference_plan), "presets": catalog()}


@router.post("/jobs")
def enqueue_api(request: Request, body: JobRequest):
    return run(request, enqueue, body.plan_id)


@router.get("/jobs")
def jobs_api(request: Request):
    with request.app.state.store.transaction() as db:
        jobs = [public(row) for row in db.execute("SELECT * FROM jobs ORDER BY created_at DESC, id")]
    return {"items": jobs, "total": len(jobs)}


@router.get("/jobs/{job_id}")
def job_api(request: Request, job_id: str):
    try:
        return get_job(request.app.state.store, job_id)
    except KeyError as error:
        raise HTTPException(404, "Unknown job") from error


@router.post("/jobs/{job_id}/retry-encode")
def retry_api(request: Request, job_id: str):
    return run(request, retry_encode, job_id)


@router.post("/jobs/{job_id}/discard")
def discard_api(request: Request, job_id: str):
    return run(request, discard, job_id)


@router.get("/jobs/{job_id}/report")
def report_api(request: Request, job_id: str):
    from urllib.parse import quote
    from fastapi.responses import PlainTextResponse
    try:
        job=get_job(request.app.state.store,job_id)
        service=request.app.state.settings.services["tdarr"]
        report=job.get("report_id")
        if not report or service.library_id!=job["library"]:
            raise KeyError("Report unavailable")
        url=service.url+"/api/v2/job-reports/"+quote(report,safe="")
        with httpx.stream("GET",url,headers={"x-api-key":service.token},timeout=10,trust_env=False) as response:
            response.raise_for_status()
            data=bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                data.extend(chunk)
                if len(data)>4*1024**2:
                    raise HTTPException(413,"Report exceeds the display limit")
        return PlainTextResponse(bytes(data),headers={"X-Content-Type-Options":"nosniff"})
    except KeyError as exc:
        raise HTTPException(404,"Report unavailable") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502,"Tdarr report unavailable") from exc
