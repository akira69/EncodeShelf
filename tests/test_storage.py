import json
import os
import time

import pytest

from encodeshelf.storage import bindings, inspect_storage, reserve


def test_physical_roles_share_budget_and_missing_report_blocks(site):
    settings, store = site
    with store.transaction() as db:
        view = inspect_storage(settings, db)
        locs = {v["id"]: v for v in view["locations"]}
        assert locs["staging"]["filesystem"] == locs["preview"]["filesystem"]
        assert "report" in locs["scratch"]["status"].lower()
        assert locs["scratch"]["free_bytes"] is None
        bound = bindings(settings, db)
        with pytest.raises(ValueError, match="scratch"):
            reserve(settings, db, "not-started", bound, {"scratch": 1})


def test_missing_mount_does_not_fall_back_to_parent(site):
    settings, store = site
    path = settings.locations["staging"].path
    path.rename(path.with_name("unmounted-staging"))
    path.mkdir()
    with store.transaction() as db:
        loc = next(v for v in inspect_storage(settings, db)["locations"] if v["id"] == "staging")
    assert loc["free_bytes"] is None
    assert loc["status"] != "Ready"
    assert list(path.iterdir()) == []


def test_reserves_concurrent_jobs_and_limits(site):
    from encodeshelf.storage import release

    settings, store = site
    with store.transaction() as db:
        db.execute("INSERT INTO files(id,root_id,relative_path) VALUES ('file','movie','f.mkv')")
        for j in ["one", "two"]:
            db.execute("INSERT INTO jobs(id,file_id,state) VALUES (?,'file','failed')", (j,))
        bound = bindings(settings, db)
        vol = f"dev:{settings.locations['staging'].path.stat().st_dev}"
        stats = os.statvfs(settings.locations["staging"].path)
        floor = stats.f_bavail * stats.f_frsize - 32 * 1024**2
        db.execute(
            "INSERT INTO preferences VALUES('storage_reserves',?)", (json.dumps({vol: floor}),)
        )
        reserve(settings, db, "one", bound, {"staging": 20 * 1024**2, "preview": 4 * 1024**2})
        with pytest.raises(ValueError, match="staging needs"):
            reserve(settings, db, "two", bound, {"staging": 16 * 1024**2})
        release(db, "one")
        reserve(settings, db, "two", bound, {"staging": 16 * 1024**2})


def test_worker_report_checks_mapping_age_and_permissions(site):
    settings, store = site
    loc = settings.locations["scratch"]
    report = dict(
        worker_id="fixture",
        volume_id="scratch",
        free_bytes=1024**3,
        time=time.time(),
        worker_path="/scratch",
        exchanges={"/staging": "staging"},
    )

    def current():
        with store.transaction() as db:
            return next(
                l for l in inspect_storage(settings, db)["locations"] if l["id"] == "scratch"
            )

    loc.report_file.write_text(json.dumps(report))
    assert current()["status"] == "Ready"
    report["exchanges"]["/staging"] = "unrelated"
    loc.report_file.write_text(json.dumps(report))
    assert "mapping mismatch" in current()["status"]
    report["time"] -= 46
    loc.report_file.write_text(json.dumps(report))
    assert "stale" in current()["status"]
    loc.path.chmod(0o555)
    try:
        assert "Read-only" in current()["status"]
    finally:
        loc.path.chmod(0o755)


def test_report_bounds_all_roles_on_same_device(site):
    settings, store = site
    settings.locations["scratch"].report_file.write_text(
        json.dumps(
            dict(
                time=time.time(),
                worker_path="/scratch",
                worker_id="fixture",
                volume_id="scratch",
                exchanges={"/staging": "staging"},
                free_bytes=100,
            )
        )
    )
    with store.transaction() as db:
        bound = bindings(settings, db)
        with pytest.raises(ValueError, match="available"):
            reserve(settings, db, "too-big", bound, {"staging": 60, "scratch": 50})


def test_saved_selections_do_not_rebind_pending_job_or_recovery(site):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from encodeshelf.api import create_app
    from encodeshelf.store import Store

    settings, store = site
    s = settings.locations["scratch"]
    s.report_file.write_text(
        json.dumps(
            dict(
                worker_id=s.worker_id,
                volume_id=s.volume_id,
                worker_path=s.worker_path,
                exchanges={"/staging": "staging"},
                free_bytes=2**30,
                time=time.time(),
            )
        )
    )
    old = settings.locations["recovery"]
    other = old.path.with_name("second-recovery")
    other.mkdir()
    (other / old.mount_marker).write_text("second")
    settings = replace(
        settings,
        locations={
            **settings.locations,
            "second": replace(old, path=other, label="Second", marker_value="second"),
        },
    )
    with store.transaction() as db:
        before = bindings(settings, db)
        db.execute("INSERT INTO files(id,root_id,relative_path) VALUES('f','movie','one.mkv')")
        db.execute(
            "INSERT INTO jobs(id,file_id,state,details) VALUES('job','f','verification_pending',?)",
            (json.dumps({"bindings": before}),),
        )
    backup = old.path / "original"
    backup.write_bytes(b"recovery proof")
    client = TestClient(
        create_app(settings), base_url=settings.origin, headers={"Origin": settings.origin}
    )
    client.post("/api/session", json={"password": settings.password})
    changed = {**settings.selections, "recovery": "second"}
    assert client.put("/api/storage/selections", json={"selections": changed}).status_code == 200
    with Store(settings.database).transaction() as db:
        assert bindings(settings, db)["recovery"]["path"] == str(other)
        saved = json.loads(db.execute("SELECT details FROM jobs WHERE id='job'").fetchone()[0])
        assert saved["bindings"]["recovery"]["path"] == str(old.path)
    assert backup.read_bytes() == b"recovery proof"


def test_check_reports_unavailable_replacement_operation(site, monkeypatch):
    from fastapi.testclient import TestClient
    from encodeshelf.api import create_app
    from encodeshelf import replacement

    settings, store = site

    def unsupported(path):
        raise OSError(95, "Exchange is unsupported on this mount")

    monkeypatch.setattr(replacement, "capability", unsupported)
    c = TestClient(
        create_app(settings), base_url=settings.origin, headers={"Origin": settings.origin}
    )
    c.post("/api/session", json={"password": settings.password})
    root = c.post("/api/storage/check").json()["replacement_mounts"][0]
    assert root["root_id"] == "movie" and root["available"] is False
    assert "unsupported" in root["status"]


def test_minimum_free_space_travels_with_mapped_worker_role(site):
    settings, store = site
    dev = f"dev:{settings.locations['staging'].path.stat().st_dev}"
    with store.transaction() as db:
        db.execute(
            "INSERT INTO preferences VALUES('storage_reserves',?)", (json.dumps({dev: 123456}),)
        )
        bound = bindings(settings, db)
        assert bound["staging"]["reserve_bytes"] == 123456
        assert bound["scratch"]["reserve_bytes"] == 123456


def test_thin_pool_backing_report_limits_worker_even_with_free_local_scratch(site, tmp_path):
    from pathlib import Path
    import subprocess

    settings, _ = site
    base = Path(__file__).resolve().parents[1]
    scratch = settings.locations["scratch"].path
    stage = settings.locations["staging"].path
    fake = tmp_path / "dmsetup"
    fake.write_text(
        '#!/bin/sh\ncase "$1" in\ntable) echo "0 20000 thin-pool 1:1 1:2 128 0";;\nstatus) echo "0 20000 thin-pool 99 2/100 90/100 - rw";;\nesac\n'
    )
    fake.chmod(0o755)
    report = tmp_path / "pool.json"
    publisher = str(base / "tdarr/publish-storage-capacity")
    subprocess.run(
        [
            publisher,
            "--thin-pool",
            "fixture-pool",
            "--volume-id",
            "scratch",
            "--output",
            str(report),
        ],
        check=True,
        env={**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"]},
    )
    out = tmp_path / "worker.json"
    worker = [
        publisher,
        "--volume-id",
        "scratch",
        "--worker-id",
        "fixture",
        "--scratch",
        str(scratch),
        "--exchange",
        str(stage) + "=staging",
        "--output",
        str(out),
        "--backing-report",
        str(report),
    ]
    subprocess.run(worker, check=True)
    assert json.loads(out.read_text())["free_bytes"] == 10 * 128 * 512
    stale = json.loads(report.read_text())
    stale["time"] -= 60
    report.write_text(json.dumps(stale))
    assert subprocess.run(worker, capture_output=True).returncode != 0


def test_retained_output_consumes_measured_free_space_once(site, monkeypatch):
    from encodeshelf import storage
    from tests.test_previews import ready_fixture

    settings, store = site
    _, staged, candidate = ready_fixture(settings, store)
    device = f"dev:{staged.stat().st_dev}"
    occupied = staged.stat().st_size + candidate.stat().st_size
    capacity = occupied + 100

    def measure(loc, **kwargs):
        if loc.get("id") == "staging":
            # This synthetic filesystem reports free bytes after the ready job's two actual files.
            return device, {device: capacity - occupied}
        return "dev:worker", {"dev:worker": 5}

    monkeypatch.setattr(storage, "measure", measure)
    with store.transaction() as db:
        snapshot = storage.inspect_storage(settings, db)
        volume = next(row for row in snapshot["filesystems"] if row["id"] == device)
        assert volume["retained_bytes"] == occupied
        assert volume["free_bytes"] == 100
        bound = storage.bindings(settings, db)
        db.execute("INSERT INTO files(id,root_id,relative_path) VALUES('next','movie','next.mkv')")
        db.execute("INSERT INTO jobs(id,file_id,state) VALUES('next','next','waiting_space')")
        with pytest.raises(ValueError, match="staging needs 101 bytes, 100 bytes available"):
            storage.reserve(settings, db, "next", bound, {"staging": 101})
        with pytest.raises(ValueError, match="scratch needs 6 bytes, 5 bytes available"):
            storage.reserve(settings, db, "next", bound, {"staging": 100, "scratch": 6})
        storage.reserve(settings, db, "next", bound, {"staging": 100, "scratch": 5})
