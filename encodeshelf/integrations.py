"""Verify the exact installed media source before releasing a recovery copy."""

import json
import math
from pathlib import Path, PurePosixPath
import time
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Request

from . import queue, replacement
from .previews import job_lock

router = APIRouter(prefix="/api/jobs")


def request(method, url, **kwargs):
    return httpx.request(method, url, timeout=5, follow_redirects=False, trust_env=False, **kwargs)


def remote_path(service, path):
    local = Path(path)
    matches = [
        (len(prefix.parts), remote, prefix)
        for remote, prefix in service.mappings.items()
        if local.is_relative_to(prefix)
    ]
    best = [m for m in matches if m[0] == max(n[0] for n in matches)]
    if len(best) != 1:
        raise ValueError("Configure a unique Jellyfin path mapping")
    _, remote, prefix = best[0]
    return str(PurePosixPath(remote) / local.relative_to(prefix))


def jf(service, method, route, **kwargs):
    response = request(
        method, service.url + route, headers={"X-Emby-Token": service.token}, **kwargs
    )
    response.raise_for_status()
    return response


def intended(item, expected, known_id):
    kind = "Episode" if expected.get("kind") == "series" else "Movie"
    if item.get("Type") != kind:
        return False
    ids = {k.lower(): str(v) for k, v in item.get("ProviderIds", {}).items()}
    expected_ids = {k.lower(): str(v) for k, v in expected.get("ids", {}).items() if v}
    shared = ids.keys() & expected_ids.keys()
    if any(ids[k] != expected_ids[k] for k in shared):
        return False
    if kind == "Episode":
        for key, remote in [
            ("season", "ParentIndexNumber"),
            ("episode", "IndexNumber"),
            ("show", "SeriesName"),
        ]:
            if expected.get(key) is not None and expected[key] != item.get(remote):
                return False
    if shared or (known_id and item.get("Id") == known_id):
        return True
    if expected.get("title", "").casefold() != item.get("Name", "").casefold():
        return False
    if kind == "Movie":
        return bool(expected.get("year") and expected["year"] == item.get("ProductionYear"))
    return all(expected.get(k) is not None for k in ("season", "episode", "show"))


def matching_source(service, job, j):
    dest = remote_path(service, j["destination"])
    catalog = j["catalog"]
    start = 0
    matches = []
    while start < 10000:
        reply = jf(
            service,
            "GET",
            "/Items",
            params=dict(
                Recursive="true",
                IncludeItemTypes="Movie,Episode",
                SearchTerm=catalog["title"],
                Fields="MediaSources,MediaStreams,ProviderIds,Path",
                StartIndex=start,
                Limit=100,
            ),
        ).json()
        items = reply["Items"]
        for item in items:
            if not intended(item, catalog, j.get("jellyfin_item_id")):
                continue
            for source in item.get("MediaSources", []):
                if source.get("Path") == dest:
                    matches.append((item, source))
        start += len(items)
        if not items or start >= reply.get("TotalRecordCount", start):
            break
    else:
        raise ValueError("Jellyfin lookup exceeded its page limit")
    if len(matches) != 1:
        raise ValueError("Waiting for one matching Jellyfin movie or episode at " + dest)
    item, source = matches[0]
    video = next(
        (
            s
            for s in source.get("MediaStreams", [])
            if s.get("Type") == "Video" and not s.get("IsExternal") and not s.get("IsAttachedPic")
        ),
        {},
    )
    metrics = job.get("candidate_metrics", {})
    if source.get("Size") != j["work_fp"][2] or video.get("Codec", "").lower() != metrics.get(
        "video_codec", "hevc"
    ):
        raise ValueError("Jellyfin still reports different size or video codec")
    duration = metrics.get("duration", catalog.get("duration"))
    if duration:
        ticks = source.get("RunTimeTicks")
        if (
            not isinstance(ticks, (int, float))
            or not math.isfinite(ticks)
            or abs(ticks / 10_000_000 - duration) > 1
        ):
            raise ValueError("Jellyfin duration is missing or differs from the installed file")
    return item["Id"]


def broad_refresh(service, store):
    key = "jellyfin-broad-refresh"
    with store.transaction() as db:
        last = db.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
        if last and time.time() - float(last[0]) < 120:
            return
        db.execute("INSERT OR REPLACE INTO preferences VALUES(?,?)", (key, str(time.time())))
    jf(service, "POST", "/Library/Refresh")


def verify_jellyfin(settings, store, job_id, timeout=12):
    with job_lock(store, job_id):
        job = queue.get_job(store, job_id)
        phase, j = replacement.journal(store, job_id)
        if job["state"] == "complete" and j and j.get("jellyfin_verified"):
            return job
        if phase != "switched" or not j["verify_jellyfin"]:
            raise ValueError("No pending Jellyfin verification")
        try:
            replacement.check_installed(j)
            service = settings.services.get("jellyfin")
            if not service or service.url != j["jellyfin_url"]:
                raise ValueError("Restore the job's configured Jellyfin connection")
            new = remote_path(service, j["destination"])
            old = remote_path(service, j["source"])
            if old != new or not j["jellyfin_item_id"]:
                updates = [dict(Path=new, UpdateType="Created" if new != old else "Modified")]
                if old != new:
                    updates.append(dict(Path=old, UpdateType="Deleted"))
                jf(service, "POST", "/Library/Media/Updated", json={"Updates": updates})
            if j["jellyfin_item_id"]:
                response = request(
                    "POST",
                    service.url + "/Items/" + quote(j["jellyfin_item_id"], safe="") + "/Refresh",
                    headers={"X-Emby-Token": service.token},
                    params={"Recursive": "false"},
                )
                if response.status_code != 404:
                    response.raise_for_status()
            deadline = time.monotonic() + timeout
            while True:
                try:
                    verified_id = matching_source(service, job, j)
                    break
                except ValueError:
                    broad_refresh(service, store)
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(min(2, max(0, deadline - time.monotonic())))
            replacement.check_installed(j)
        except (httpx.HTTPError, ValueError, OSError, TypeError, KeyError) as error:
            reason = str(error) if isinstance(error, ValueError) else type(error).__name__
            replacement.save_phase(
                store,
                job_id,
                j,
                "switched",
                state="verification_pending",
                reason="File replaced · Jellyfin verification pending. " + reason,
            )
            return queue.get_job(store, job_id)
        j.update(jellyfin_verified=True, verified_item_id=verified_id)
        replacement.save_phase(store, job_id, j, "switched")
        return replacement.reconcile_locked(settings, store, job_id, lambda _: None)


def retry_verification(settings, store, job_id, timeout=12):
    if queue.get_job(store, job_id)["state"] != "verification_pending":
        raise ValueError("This job is not waiting for a verification retry")
    return verify_jellyfin(settings, store, job_id, timeout)


def sync_seerr(settings, store, job_id):
    service = settings.services.get("seerr")
    job = queue.get_job(store, job_id)
    if not service or job["state"] != "complete" or not job.get("jellyfin_verified"):
        raise ValueError("Verify the installed file in Jellyfin before requesting a Seerr sync")
    with job_lock(store, "seerr-sync:" + service.url):
        with store.transaction() as db:
            row = db.execute("SELECT value FROM preferences WHERE key='seerr-full-sync'").fetchone()
            prior = json.loads(row[0]) if row else {}
            recent = prior.get("server") == service.url and time.time() - prior.get("time", 0) < 120
            if recent and prior["status"] == "requested":
                return {"status": "requested"}
        url = service.url + "/api/v1/settings/jellyfin/sync"
        headers = {"X-Api-Key": service.token}
        current = request("GET", url, headers=headers)
        current.raise_for_status()
        status = current.json()
        record = {"server": service.url, "time": time.time(), "status": "dispatching"}
        if not isinstance(status, dict) or not status.get("running"):
            if recent and prior.get("status") == "dispatching":
                raise ValueError(
                    "Seerr did not confirm the previous request. Retry in two minutes."
                )
            with store.transaction() as db:
                db.execute(
                    "INSERT OR REPLACE INTO preferences VALUES('seerr-full-sync',?)",
                    (json.dumps(record),),
                )
            response = request("POST", url, headers=headers, json={})
            if 400 <= response.status_code < 500:
                with store.transaction() as db:
                    db.execute("DELETE FROM preferences WHERE key='seerr-full-sync'")
            response.raise_for_status()
        record["status"] = "requested"
        with store.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO preferences VALUES('seerr-full-sync',?)",
                (json.dumps(record),),
            )
        return {"status": "requested"}


def run(fn, request, job_id):
    try:
        return fn(request.app.state.settings, request.app.state.store, job_id)
    except (OSError, KeyError, ValueError, httpx.HTTPError) as exc:
        raise HTTPException(
            409, str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        ) from exc


@router.post("/{job_id}/retry-verification")
def retry(request: Request, job_id: str):
    return run(retry_verification, request, job_id)


@router.post("/{job_id}/sync-seerr")
def sync(request: Request, job_id: str):
    return run(sync_seerr, request, job_id)
