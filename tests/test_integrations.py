from dataclasses import replace
import json

import httpx
import pytest

from encodeshelf import integrations, replacement
from encodeshelf.config import Service
from tests.test_previews import ready_fixture


@pytest.fixture
def pending(site, monkeypatch):
    settings, store = site
    source, _, candidate = ready_fixture(settings, store, ".mp4")
    settings = replace(
        settings,
        services={
            "jellyfin": Service(
                "http://jelly.fixture",
                "synthetic",
                {"/Movies": settings.roots["movie"].path},
                verify=True,
            ),
            "seerr": Service("http://seerr.fixture", "synthetic", {}),
        },
    )
    with store.transaction() as db:
        row = db.execute("SELECT id,details FROM files").fetchone()
        metadata = {**json.loads(row["details"]), "ids": {"imdb": "tt0000123"}}
        db.execute("UPDATE files SET details=? WHERE id=?", (json.dumps(metadata), row["id"]))
        db.execute(
            "INSERT INTO provider_mappings VALUES(?,?,?,?)", (row["id"], "jellyfin", "old-id", "{}")
        )
    plan = replacement.plan_replacement(settings, store, "test-job", "r1")
    job = replacement.approve_replacement(settings, store, "test-job", plan["confirmation_id"])
    assert job["state"] == "verifying"
    calls = []
    items = [
        {
            "Id": "new-id",
            "Type": "Movie",
            "ProviderIds": {"Imdb": "tt0000123"},
            "Name": "Evening Reel",
            "MediaSources": [
                {
                    "Path": "/Movies/Evening Reel.mp4",
                    "Size": candidate.stat().st_size,
                    "RunTimeTicks": 20000000,
                    "MediaStreams": [{"Type": "Video", "Codec": "hevc"}],
                }
            ],
        }
    ]

    def send(method, url, **kwargs):
        calls.append((method, url))
        payload = {"Items": items, "TotalRecordCount": len(items)} if url.endswith("/Items") else {}
        return httpx.Response(200, json=payload, request=httpx.Request(method, url))

    monkeypatch.setattr(integrations, "request", send)
    return settings, store, items, calls


@pytest.mark.parametrize(
    "fault", ["size", "path", "codec", "identity", "duration", "ambiguous", "timeout"]
)
def test_stale_refresh_retains_rollback_and_retry(pending, fault, monkeypatch):
    import copy
    from pathlib import Path

    settings, store, items, calls = pending
    correct = copy.deepcopy(items)
    source = items[0]["MediaSources"][0]
    if fault == "size":
        source["Size"] += 1
    if fault == "path":
        source["Path"] = "/Movies/other.mp4"
    if fault == "codec":
        source["MediaStreams"][0]["Codec"] = "h264"
    if fault == "identity":
        items[0]["ProviderIds"] = {"Imdb": "unrelated"}
    if fault == "duration":
        source["RunTimeTicks"] = 60000000
    if fault == "ambiguous":
        items.append(copy.deepcopy(items[0]))
    with pytest.raises(ValueError):
        integrations.sync_seerr(settings, store, "test-job")
    with monkeypatch.context() as m:
        if fault == "timeout":

            def timeout(*a, **k):
                raise httpx.ReadTimeout("fixture")

            m.setattr(integrations, "request", timeout)
        job = integrations.verify_jellyfin(settings, store, "test-job", timeout=0)
    assert job["state"] == "verification_pending"
    _, j = replacement.journal(store, "test-job")
    assert Path(j["backup"]).exists()
    assert Path(j["destination"]).exists()
    items[:] = correct
    job = integrations.retry_verification(settings, store, "test-job", timeout=0)
    assert job["state"] == "complete" and job["jellyfin_verified"]
    assert not Path(j["backup"]).exists()
    assert integrations.sync_seerr(settings, store, "test-job")["status"] == "requested"
    assert integrations.sync_seerr(settings, store, "test-job")["status"] == "requested"
    assert sum(method == "POST" and "seerr" in url for method, url in calls) == 1


def test_seerr_retries_failed_preflight_then_sends_json(pending, monkeypatch):
    settings, store, _, calls = pending
    integrations.verify_jellyfin(settings, store, "test-job", timeout=0)
    attempts = []

    def send(method, url, **kw):
        attempts.append(method)
        status = 503 if len(attempts) == 1 else 200
        if method == "POST" and kw.get("json") != {}:
            status = 415
        return httpx.Response(status, json={"running": False}, request=httpx.Request(method, url))

    monkeypatch.setattr(integrations, "request", send)
    with pytest.raises(httpx.HTTPStatusError):
        integrations.sync_seerr(settings, store, "test-job")
    assert integrations.sync_seerr(settings, store, "test-job")["status"] == "requested"
    assert attempts == ["GET", "GET", "POST"]
