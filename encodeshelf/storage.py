"""Space leases count future writes. Materialized files already reduce statvfs free space."""

import json
import os
import time
from collections import defaultdict
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from encodeshelf.files import directory, fingerprint, opened

ROLES = ("scratch", "staging", "preview", "recovery")
router = APIRouter(prefix="/api/storage")


def preference(db, key, default):
    row = db.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def snapshot(location, key):
    return {
        "id": key,
        "label": location.label,
        "path": str(location.path),
        "roles": list(location.roles),
        "worker_path": str(location.worker_path or ""),
        "worker_id": location.worker_id,
        "volume_id": location.volume_id,
        "mount_marker": str(location.mount_marker or ""),
        "marker_value": location.marker_value,
        "report_file": str(location.report_file or ""),
    }


def bindings(settings, db):
    selected = preference(db, "storage_selections", settings.selections)
    limits = preference(db, "storage_reserves", {})
    result = {}
    for role in ROLES:
        key = selected.get(role)
        if key not in settings.locations or role not in settings.locations[key].roles:
            raise ValueError(f"Select an eligible {role} location in Settings → Storage")
        loc = snapshot(settings.locations[key], key)
        loc["reserves"] = limits
        try:
            with directory(loc["path"]) as fd:
                loc["reserve_bytes"] = limits.get(f"dev:{os.fstat(fd).st_dev}", 0)
        except OSError:
            loc["reserve_bytes"] = 0
        result[role] = loc
    return result


def measure(loc, *, scratch=False, exchange=None):
    path = Path(loc["path"])
    with directory(path) as fd:
        info = os.fstat(fd)
        marker = loc["mount_marker"]
        if marker:
            with opened(path / marker) as data:
                if data.read(512).decode().strip() != loc["marker_value"]:
                    raise ValueError("Mount identity mismatch")
        elif not os.path.ismount(path):
            raise ValueError("Mount marker missing")
    allocation = Path(loc.get("allocation_path", path))
    if not allocation.is_relative_to(path):
        raise ValueError("Allocation path outside its recorded mount")
    with directory(allocation) as fd:
        info = os.fstat(fd)
        volume = f"dev:{info.st_dev}"
        if loc.get("device") is not None and info.st_dev != loc["device"]:
            raise ValueError("Mounted filesystem changed")
        stats = os.fstatvfs(fd)
        if (
            stats.f_flag & os.ST_RDONLY
            or not info.st_mode & 0o222
            or not os.access(allocation, os.W_OK | os.X_OK)
        ):
            raise ValueError("Read-only or permission denied")
        free = stats.f_bavail * stats.f_frsize
    budgets = {volume: free}
    if scratch:
        if not loc["report_file"]:
            raise ValueError("Worker capacity report missing")
        try:
            with opened(loc["report_file"]) as f:
                report = json.loads(f.read(16384))
            if not 0 <= time.time() - float(report["time"]) < 45:
                raise ValueError("Worker capacity report stale")
            if (
                report["worker_id"] != loc["worker_id"]
                or report["volume_id"] != loc["volume_id"]
                or report["worker_path"] != loc["worker_path"]
            ):
                raise ValueError("Worker scratch mapping mismatch")
            if exchange and report["exchanges"].get(exchange["worker_path"]) != exchange["id"]:
                raise ValueError("Worker exchange mapping mismatch")
            reported = int(report["free_bytes"])
            if reported < 0:
                raise ValueError("Invalid worker capacity")
            budgets[volume] = min(budgets[volume], reported)
            budgets["pool:" + str(loc["volume_id"])] = reported
        except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Worker capacity report unavailable") from exc
    return volume, budgets


def reserve(settings, db, job_id, bound, needs):
    amounts = defaultdict(int)
    limits = {}
    owners = {}
    reserves = preference(db, "storage_reserves", {})
    for role, size in needs.items():
        if size < 0:
            raise ValueError("Invalid reservation")
        if not size:
            continue
        loc = bound[role]
        try:
            _, budgets = measure(loc, scratch=role == "scratch", exchange=bound.get("staging"))
        except (OSError, ValueError) as error:
            raise ValueError(f"{loc['label']} ({role}): {error}") from error
        for key, free in budgets.items():
            limits[key] = min(limits.get(key, free), free)
            amounts[key] += size
            owners.setdefault(key, []).append(loc["label"])
    for key, size in amounts.items():
        other = db.execute(
            "SELECT coalesce(sum(bytes),0) FROM reservations WHERE volume_id=? AND job_id!=?",
            (key, job_id),
        ).fetchone()[0]
        available = max(0, limits[key] - other - reserves.get(key, 0))
        if size > available:
            raise ValueError(
                f"{', '.join(owners[key])} needs {size} bytes, {available} bytes available after reservations"
            )
    release(db, job_id)
    db.executemany(
        "INSERT INTO reservations(job_id,volume_id,bytes) VALUES(?,?,?)",
        [(job_id, key, size) for key, size in amounts.items()],
    )


def release(db, job_id):
    db.execute("DELETE FROM reservations WHERE job_id=?", (job_id,))


def inspect_storage(settings, db, selected=None):
    selected = selected or preference(db, "storage_selections", settings.selections)
    reserves = preference(db, "storage_reserves", {})
    locs = {key: snapshot(loc, key) for key, loc in settings.locations.items()}
    systems = {}
    for key, loc in locs.items():
        try:
            vol, budgets = measure(
                loc, scratch="scratch" in loc["roles"], exchange=locs.get(selected.get("staging"))
            )
            loc.update(status="Ready", filesystem=vol, free_bytes=min(budgets.values()))
            for domain, free in budgets.items():
                row = systems.setdefault(
                    domain,
                    {
                        "id": domain,
                        "free_bytes": free,
                        "locations": [],
                        "reserve_bytes": reserves.get(domain, 0),
                        "retained_bytes": 0,
                    },
                )
                row["locations"].append(loc["label"])
                row["free_bytes"] = min(row["free_bytes"], free)
        except (OSError, ValueError) as error:
            loc.update(status=str(error), filesystem=None, free_bytes=None)
    for root_id, root in settings.roots.items():
        if not root.allow_replace:
            continue
        try:
            volume, budgets = measure(
                dict(path=str(root.path), mount_marker=root.mount_marker, marker_value=root_id)
            )
        except (OSError, ValueError):
            continue
        group = systems.setdefault(
            volume,
            dict(
                id=volume,
                free_bytes=budgets[volume],
                locations=[],
                reserve_bytes=reserves.get(volume, 0),
                retained_bytes=0,
            ),
        )
        group["locations"].append(root_id + " (library)")
    for row in systems.values():
        row["reserved_bytes"] = db.execute(
            "SELECT coalesce(sum(bytes),0) FROM reservations WHERE volume_id=?", (row["id"],)
        ).fetchone()[0]
    seen = set()
    for record in db.execute("""SELECT details FROM jobs WHERE state NOT IN ('complete','discarded')
                                OR json_extract(details,'$.cleanup_pending')=1"""):
        details = json.loads(record[0])
        for key, path_key in [("candidate", "candidate_path"), ("staged_identity", "staged_path")]:
            fp = details.get(key)
            if not fp or tuple(fp[:2]) in seen or (vol := f"dev:{fp[0]}") not in systems:
                continue
            try:
                current = fingerprint(details[path_key])
            except (OSError, ValueError, KeyError):
                continue
            if current == fp:
                seen.add(tuple(fp[:2]))
                systems[vol]["retained_bytes"] += fp[2]
    return {
        "locations": list(locs.values()),
        "filesystems": list(systems.values()),
        "selections": selected,
        "reserves": reserves,
    }


class Choices(BaseModel):
    selections: dict[str, str]
    reserves: dict[str, int] = Field(default_factory=dict)


def validate_choices(settings, body):
    if set(body.selections) != set(ROLES):
        raise HTTPException(422, "Select a location for every role")
    for role, key in body.selections.items():
        if key not in settings.locations or role not in settings.locations[key].roles:
            raise HTTPException(422, f"Ineligible {role} location")
    if any(n < 0 or n >= 2**63 for n in body.reserves.values()):
        raise HTTPException(422, "Reserve must be a non-negative byte count")


@router.get("")
def status(request: Request):
    with request.app.state.store.transaction() as db:
        return inspect_storage(request.app.state.settings, db)


@router.post("/check")
def check(request: Request, body: Choices | None = None):
    settings = request.app.state.settings
    if body:
        validate_choices(settings, body)
    with request.app.state.store.transaction() as db:
        result = inspect_storage(settings, db, body.selections if body else None)
    from .replacement import capability

    mounts = []
    for key, root in settings.roots.items():
        available = False
        if root.allow_replace:
            try:
                measure(dict(path=str(root.path), mount_marker=root.mount_marker, marker_value=key))
                capability(root.path)
                available = True
                status = "Atomic replacement supported"
            except (OSError, ValueError) as error:
                status = "Replacement blocked · " + str(error)
        else:
            status = "Read-only library"
        mounts.append(dict(root_id=key, path=str(root.path), available=available, status=status))
    return {**result, "replacement_mounts": mounts}


@router.put("/selections")
def save(request: Request, body: Choices):
    settings = request.app.state.settings
    validate_choices(settings, body)
    with request.app.state.store.transaction() as db:
        view = inspect_storage(settings, db, body.selections)
        selected = set(body.selections.values())
        for loc in view["locations"]:
            if loc["id"] in selected and loc["status"] != "Ready":
                raise HTTPException(409, f"{loc['label']}: {loc['status']}")
        current = {r["id"] for r in view["filesystems"]} | set(view["reserves"])
        if not set(body.reserves) <= current:
            raise HTTPException(422, "Unknown filesystem reserve")
        for job in db.execute(
            "SELECT id,details FROM jobs WHERE state NOT IN ('complete','discarded') OR json_extract(details,'$.cleanup_pending')=1"
        ):
            saved = json.loads(job["details"]).get("bindings", {})
            for role in ("scratch", "staging"):
                old = saved.get(role)
                new = settings.locations[body.selections[role]]
                if (
                    old
                    and str(new.worker_path) == old["worker_path"]
                    and new.worker_id == old["worker_id"]
                    and str(new.path) != old["path"]
                ):
                    raise HTTPException(409, f"Mapping is in use by job {job['id']}")
        for key, value in [
            ("storage_selections", body.selections),
            ("storage_reserves", body.reserves),
        ]:
            db.execute(
                "INSERT OR REPLACE INTO preferences(key,value) VALUES(?,?)",
                (key, json.dumps(value)),
            )
        return inspect_storage(settings, db)
