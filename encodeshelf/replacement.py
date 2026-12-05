"""A durable file switch. Unexpected filesystem evidence always preserves the artifacts."""

import ctypes
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import time
from tempfile import TemporaryDirectory

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import queue, storage
from .files import checksum, directory, fingerprint, identity, opened
from .previews import job_lock, ready
from .store import file_id

router = APIRouter(prefix="/api/jobs")
NOREPLACE, EXCHANGE = 1, 2


def rename(old_dir, old_name, new_dir, new_name, flag):
    fn = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if fn is None:
        raise ValueError("This host lacks the required renameat2 operations")
    if fn(old_dir, os.fsencode(old_name), new_dir, os.fsencode(new_name), flag):
        err = ctypes.get_errno()
        raise OSError(err, "Atomic file switch unavailable: " + os.strerror(err))


def capability(path):
    # Disposable files exercise the destination mount, including directory durability.
    with TemporaryDirectory(prefix=".encodeshelf-probe-", dir=path) as probe:
        with directory(probe) as fd:
            for name in ["a", "b"]:
                with os.fdopen(
                    os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd), "wb"
                ) as f:
                    f.write(name.encode())
                    f.flush()
                    os.fsync(f.fileno())
            rename(fd, "a", fd, "b", EXCHANGE)
            try:
                rename(fd, "a", fd, "b", NOREPLACE)
            except FileExistsError:
                pass
            else:
                raise ValueError("Mount does not enforce no-clobber rename")
            rename(fd, "a", fd, "c", NOREPLACE)
            if (Path(probe) / "b").read_bytes() != b"a" or (Path(probe) / "c").read_bytes() != b"b":
                raise ValueError("Mount failed atomic rename probe")
            os.fsync(fd)
    with directory(path) as fd:
        os.fsync(fd)


def root_location(settings, job):
    source = Path(job["path"])
    matches = [(k, r) for k, r in settings.roots.items() if source.is_relative_to(r.path)]
    if len(matches) != 1 or not matches[0][1].allow_replace:
        raise ValueError("Replacement is disabled for this library mount")
    key, root = matches[0]
    loc = dict(
        id=key,
        label=key,
        path=str(root.path),
        allocation_path=str(source.parent),
        mount_marker=root.mount_marker,
        marker_value=key,
    )
    storage.measure(loc)
    return loc


def plan_replacement(settings, store, job_id, revision):
    job, _ = ready(store, job_id, revision)
    source = Path(job["path"])
    loc = root_location(settings, job)
    suffix = Path(job["candidate_path"]).suffix.lower()
    dest = source if suffix == source.suffix.lower() else source.with_suffix(suffix)
    if dest != source and os.path.lexists(dest):
        raise ValueError("Destination already exists")
    if not 0 < job["candidate"][2] < job["original"][2]:
        raise ValueError("The conversion has no savings")
    capability(source.parent)
    nlink = source.stat(follow_symlinks=False).st_nlink
    staged_hash = job.get("original_sha256") or checksum(job["staged_path"], job["staged_identity"])
    candidate_hash = checksum(job["candidate_path"], job["candidate"])
    if checksum(source, job["original"]) != staged_hash or candidate_hash != job.get(
        "candidate_sha256", candidate_hash
    ):
        raise ValueError("The source or candidate content changed. Review expired.")
    plan = dict(
        original_sha256=staged_hash,
        candidate_sha256=candidate_hash,
        confirmation_id=secrets.token_urlsafe(32),
        revision=revision,
        title=job["title"],
        source=str(source),
        destination=str(dest),
        root=loc,
        links=nlink,
        hardlink_warning=f"{nlink} hardlinks share these original bytes." if nlink > 1 else None,
        audio_summary=job.get("profile", {}).get("audio_summary", []),
        audio_tracks=job.get("audio_tracks"),
        original=job["original"],
        candidate=job["candidate"],
        expires=time.time() + 300,
    )
    with store.transaction() as db:
        db.execute(
            "INSERT OR REPLACE INTO preferences VALUES(?,?)",
            ("confirm:" + job_id, json.dumps(plan)),
        )
    return plan


def journal(store, job_id):
    with store.transaction() as db:
        row = db.execute(
            "SELECT phase,details FROM replacement_journals WHERE job_id=?", (job_id,)
        ).fetchone()
    return (row["phase"], json.loads(row["details"])) if row else (None, None)


def save_phase(store, job_id, j, phase, *, state="replacing", reason=None):
    with store.transaction() as db:
        db.execute(
            "UPDATE replacement_journals SET phase=?,details=? WHERE job_id=?",
            (phase, json.dumps(j), job_id),
        )
        job = queue.public(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
        queue.update(
            db,
            job,
            state,
            phase=phase,
            reason=reason,
            jellyfin_verified=j.get("jellyfin_verified", False),
            recovery_paths={
                k: j[k] for k in ("source", "destination", "backup", "work", "holding")
            },
        )
        if phase == "cleanup_complete":
            db.execute("DELETE FROM path_claims WHERE job_id=?", (job_id,))
        if phase in ("conflict", "cleanup_complete", "prepared"):
            storage.release(db, job_id)


def approve_replacement(settings, store, job_id, confirmation_id, checkpoint=lambda _: None):
    with job_lock(store, job_id):
        phase, j = journal(store, job_id)
        if phase:
            if not secrets.compare_digest(j["confirmation_id"], confirmation_id):
                raise ValueError("Confirmation expired")
            return reconcile_locked(settings, store, job_id, checkpoint)
        with store.transaction() as db:
            p = storage.preference(db, "confirm:" + job_id, None)
        if (
            not p
            or p["expires"] < time.time()
            or not secrets.compare_digest(p["confirmation_id"], confirmation_id)
        ):
            raise ValueError("Confirmation expired")
        job, _ = ready(store, job_id, p["revision"])
        if (
            checksum(job["path"], job["original"]) != p["original_sha256"]
            or checksum(job["candidate_path"], job["candidate"]) != p["candidate_sha256"]
        ):
            raise ValueError("Source or candidate changed after review")
        root = root_location(settings, job)
        src = Path(p["source"])
        if src.stat(follow_symlinks=False).st_nlink != p["links"]:
            raise ValueError("Hardlink count changed. Review the file again.")
        if p["destination"] != p["source"] and os.path.lexists(p["destination"]):
            raise ValueError("Destination already exists")
        token = ".encodeshelf-" + secrets.token_hex(16)
        bound = job["bindings"]
        opdir = src.parent / token
        j = {
            **p,
            "candidate_path": job["candidate_path"],
            "work": str(opdir / "candidate"),
            "holding": str(opdir / "displaced"),
            "backup": str(Path(bound["recovery"]["path"]) / (token + ".original")),
            "opdir": str(opdir),
            "verify_jellyfin": bool(
                settings.services.get("jellyfin") and settings.services["jellyfin"].verify
            ),
        }
        with store.transaction() as db:
            current = queue.public(
                db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            )
            if current["revision"] != p["revision"] or current["state"] != "ready":
                raise ValueError("Reviewed job changed")
            row = db.execute(
                "SELECT details FROM files WHERE id=?", (current["file_id"],)
            ).fetchone()
            j["catalog"] = json.loads(row[0])
            mapped = db.execute(
                "SELECT remote_id FROM provider_mappings WHERE file_id=? AND provider='jellyfin'",
                (current["file_id"],),
            ).fetchone()
            j["jellyfin_item_id"] = mapped[0] if mapped else None
            j["jellyfin_url"] = settings.services["jellyfin"].url if j["verify_jellyfin"] else None
            storage.reserve(
                settings,
                db,
                job_id,
                {**bound, "destination": root},
                {"destination": p["candidate"][2], "recovery": p["original"][2]},
            )
            db.executemany(
                "INSERT INTO path_claims VALUES(?,?)",
                [(path, job_id) for path in set([p["source"], p["destination"]])],
            )
            db.execute(
                "INSERT INTO replacement_journals VALUES(?,?,?)",
                (job_id, "preparing", json.dumps(j)),
            )
            queue.update(db, current, "replacing", phase="preparing", reason=None)
            db.execute("DELETE FROM preferences WHERE key=?", ("confirm:" + job_id,))
        return reconcile_locked(settings, store, job_id, checkpoint)


def observed(path):
    try:
        return fingerprint(path)
    except FileNotFoundError:
        return None


def copy_remaining(source, target, size):
    while size:
        block = source.read(min(1024 * 1024, size))
        if not block:
            raise ValueError("Source shortened while preparing replacement")
        target.write(block)
        size -= len(block)


def ensure_copy(store, job_id, j, role, src, expected, mode):
    dest = Path(j[role])
    key = role + "_inode"
    with directory(dest.parent) as parent:
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        if key not in j:
            fd = os.open(dest.name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
        else:
            fd = os.open(dest.name, flags, dir_fd=parent)
        with os.fdopen(fd, "r+b") as target, opened(src) as source:
            info = os.fstat(fd)
            current = identity(info)
            if info.st_nlink != 1 or identity(os.fstat(source.fileno())) != expected:
                raise ValueError("Recovery copy or source identity changed")
            if key not in j:
                os.fsync(parent)
                j[key] = current[:2]
                save_phase(store, job_id, j, "preparing")
            if current[:2] != j[key] or current[2] > expected[2]:
                raise ValueError("Unexpected partial recovery artifact at " + str(dest))
            # Resume only a byte-for-byte prefix from the inode this operation created.
            while block := target.read(1024 * 1024):
                if source.read(len(block)) != block:
                    raise ValueError("Partial copy no longer matches its source at " + str(dest))
            copy_remaining(source, target, expected[2] - current[2])
            target.flush()
            os.fchmod(fd, mode)
            os.fsync(fd)
            fp = identity(os.fstat(fd))
            if (
                fp[2] != expected[2]
                or checksum(dest, fp)
                != j["original_sha256" if role == "backup" else "candidate_sha256"]
            ):
                raise ValueError("Recovery evidence differs at " + str(dest))
        os.fsync(parent)
        return fp


def check_installed(j):
    if (
        observed(j["destination"]) != j["work_fp"]
        or checksum(j["destination"], j["work_fp"]) != j["candidate_sha256"]
    ):
        raise ValueError("Installed file changed")
    if j["destination"] != j["source"] and os.path.lexists(j["source"]):
        raise ValueError("Another file now occupies the original path")


def erase_artifact(path, expected, digest):
    with directory(path.parent) as parent:
        if checksum(path, expected) != digest:
            raise ValueError("Unexpected recovery artifact at " + str(path))
        os.unlink(path.name, dir_fd=parent)
        os.fsync(parent)


def finish_retirement(settings, store, job_id, j):
    job = queue.get_job(store, job_id)
    root_location(settings, job)
    storage.measure(job["bindings"]["recovery"])
    check_installed(j)
    backup = Path(j["backup"])
    if os.path.lexists(backup):
        erase_artifact(backup, j["backup_fp"], j["original_sha256"])
    save_phase(store, job_id, j, "cleanup_complete", state="complete")


def reconcile_locked(settings, store, job_id, checkpoint):
    phase, j = journal(store, job_id)
    job = queue.get_job(store, job_id)
    if phase in (None, "conflict", "cleanup_complete"):
        return job
    if phase == "verified" and j.get("release_approved"):
        try:
            finish_retirement(settings, store, job_id, j)
        except (OSError, ValueError) as error:
            save_phase(
                store, job_id, j, "conflict", reason=f"Recovery retirement conflict: {error}"
            )
        return queue.get_job(store, job_id)
    source, dest, work, holding, backup = (
        Path(j[k]) for k in ("source", "destination", "work", "holding", "backup")
    )
    try:
        root = root_location(settings, job)
        storage.measure(job["bindings"]["recovery"])
        if phase == "preparing":
            if observed(source) != j["original"] or observed(j["candidate_path"]) != j["candidate"]:
                raise ValueError("Source or candidate changed before preparation")
            work.parent.mkdir(mode=0o700, exist_ok=True)
            with directory(source.parent) as parent:
                os.fsync(parent)
            mode = stat.S_IMODE(source.stat(follow_symlinks=False).st_mode) & 0o777
            j["work_fp"] = ensure_copy(
                store, job_id, j, "work", j["candidate_path"], j["candidate"], mode
            )
            checkpoint("work_created")
            j["backup_fp"] = ensure_copy(store, job_id, j, "backup", source, j["original"], 0o600)
            checkpoint("backup_created")
            save_phase(store, job_id, j, "prepared")
            phase = "prepared"
        if phase in ("prepared", "published"):
            if (
                observed(backup) != j["backup_fp"]
                or observed(j["candidate_path"]) != j["candidate"]
            ):
                raise ValueError("Verified recovery copy or converted candidate changed")
            with directory(source.parent) as live, directory(work.parent) as private:
                if source == dest:
                    if observed(source) == j["original"] and observed(work) == j["work_fp"]:
                        checkpoint("before_exchange")
                        rename(private, work.name, live, source.name, EXCHANGE)
                        checkpoint("exchanged")
                    if observed(source) != j["work_fp"] or observed(work) != j["original"]:
                        raise ValueError("Unexpected displaced file. Both paths are retained")
                else:
                    if phase == "prepared":
                        if observed(work) == j["work_fp"]:
                            if observed(source) != j["original"]:
                                raise ValueError("Source changed before publication")
                            checkpoint("before_publish")
                            rename(private, work.name, live, dest.name, NOREPLACE)
                            checkpoint("new_published")
                        if observed(dest) != j["work_fp"] or observed(work) is not None:
                            raise ValueError("Conflicting published file")
                        os.fsync(live)
                        os.fsync(private)
                        save_phase(store, job_id, j, "published")
                    if observed(dest) != j["work_fp"]:
                        raise ValueError("Published file changed")
                    if observed(source) == j["original"] and observed(holding) is None:
                        checkpoint("before_capture")
                        rename(live, source.name, private, holding.name, NOREPLACE)
                        checkpoint("old_captured")
                    if observed(holding) != j["original"] or os.path.lexists(source):
                        raise ValueError(
                            "Unexpected displaced file. All surviving paths are retained"
                        )
                displaced = work if source == dest else holding
                if checksum(displaced, j["original"]) != j["original_sha256"]:
                    raise ValueError("The displaced file content changed. All paths are retained")
                os.fsync(live)
                os.fsync(private)
            save_phase(store, job_id, j, "switched")
            phase = "switched"
        if phase == "switched":
            check_installed(j)
            if observed(backup) != j["backup_fp"]:
                raise ValueError("Verified backup changed")
            if j["verify_jellyfin"] and not j.get("jellyfin_verified"):
                if job["state"] not in ("verification_pending", "verifying"):
                    save_phase(
                        store,
                        job_id,
                        j,
                        "switched",
                        state="verifying",
                        reason="Checking the installed file in Jellyfin",
                    )
                return queue.get_job(store, job_id)
            save_phase(store, job_id, j, "verified")
            phase = "verified"
            checkpoint("verified")
        if phase == "verified":
            check_installed(j)
            if checksum(backup, j["backup_fp"]) != j["original_sha256"]:
                raise ValueError("Original backup changed before cleanup")
            displaced = work if source == dest else holding
            if os.path.lexists(displaced):
                erase_artifact(displaced, j["original"], j["original_sha256"])
                checkpoint("cleaning")
            check_installed(j)
            queue.cleanup_job(settings, store, job_id)
            with directory(source.parent) as parent:
                try:
                    os.rmdir(work.parent.name, dir_fd=parent)
                except FileNotFoundError:
                    pass
                os.fsync(parent)
            checkpoint("directory_cleaned")
            check_installed(j)
            with store.transaction() as db:
                row = db.execute("SELECT * FROM files WHERE id=?", (job["file_id"],)).fetchone()
                rel = str(dest.relative_to(root["path"]))
                info = json.loads(row["details"])
                info["technical"] = job.get("candidate_metrics", {})
                info.update(info["technical"], fingerprint=j["work_fp"], size=j["work_fp"][2])
                db.execute("UPDATE files SET available=0 WHERE id=?", (job["file_id"],))
                db.execute(
                    """INSERT INTO files(id,root_id,relative_path,details) VALUES(?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET available=1,details=excluded.details""",
                    (file_id(row["root_id"], rel), row["root_id"], rel, json.dumps(info)),
                )
            # The installed file and catalog have now been verified. Commit that decision
            # before retiring the last recovery copy, so a restart can finish retirement.
            j["release_approved"] = True
            save_phase(store, job_id, j, "verified")
            checkpoint("release_approved")
            finish_retirement(settings, store, job_id, j)
    except (ValueError, OSError) as exc:
        save_phase(
            store,
            job_id,
            j,
            "conflict",
            reason=f"Recovery conflict: {exc}. Inspect the retained paths.",
        )
    return queue.get_job(store, job_id)


def reconcile_replacement(settings, store, job_id, checkpoint=lambda _: None):
    with job_lock(store, job_id):
        return reconcile_locked(settings, store, job_id, checkpoint)


class Revision(BaseModel):
    revision: str


class Confirmation(BaseModel):
    confirmation_id: str


@router.post("/{job_id}/replacement-plan")
def plan_api(job_id: str, body: Revision, request: Request):
    try:
        return plan_replacement(
            request.app.state.settings, request.app.state.store, job_id, body.revision
        )
    except (OSError, ValueError) as error:
        raise HTTPException(409, str(error)) from error


@router.post("/{job_id}/replace")
def replace_api(job_id: str, body: Confirmation, request: Request):
    try:
        return approve_replacement(
            request.app.state.settings, request.app.state.store, job_id, body.confirmation_id
        )
    except (OSError, ValueError, sqlite3.IntegrityError) as error:
        raise HTTPException(409, str(error)) from error
