"""Inspect real container process death and resume with the ordinary app factory."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import httpx


def compose(base, *args, fault=False):
    here = Path(__file__).resolve().parent
    files = ["-f", str(here / "compose.yml"), "-f", str(here / "app.yml")]
    if fault:
        files += ["-f", str(here / "crash.yml")]
    return subprocess.check_output(
        ["docker", "compose", *files, *args],
        env={**os.environ, "FIXTURE_ROOT": str(base)}, text=True,
    ).strip()


def wait_for_app(origin):
    for _ in range(60):
        try:
            if httpx.get(origin + "/", timeout=2, trust_env=False).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(1)
    raise AssertionError("EncodeShelf did not become ready")


def inject(base, origin):
    compose(base, "up", "-d", "--no-build", "--no-deps", "encodeshelf", fault=True)
    wait_for_app(origin)


def inspect_and_resume(base, origin, client, job, original_sha, candidate_sha, confirmation_id):
    pending = ThreadPoolExecutor(max_workers=1)
    try:
        container = compose(base, "ps", "-aq", "encodeshelf")
        approval = pending.submit(client.post, f"/api/jobs/{job['id']}/replace",
                                  json={"confirmation_id": confirmation_id})
        marker = base / "app-state" / ("published-" + job["id"])
        for _ in range(100):
            if marker.exists():
                break
            if approval.done():
                raise AssertionError(f"Approval returned before fault injection: {approval.result()}")
            time.sleep(.1)
        assert marker.exists(), "The fixture did not reach the publication checkpoint"
        compose(base, "kill", "-s", "SIGKILL", "encodeshelf", fault=True)
        exit_code = subprocess.check_output(["docker", "wait", container], timeout=20, text=True)
        assert exit_code.strip() == "137", f"Expected SIGKILL, observed exit {exit_code}"
        with sqlite3.connect(base / "app-state/library.db") as db:
            phase, details = db.execute(
                "SELECT phase,details FROM replacement_journals WHERE job_id=?", (job["id"],)
            ).fetchone()
            claims = {row[0] for row in db.execute(
                "SELECT path FROM path_claims WHERE job_id=?", (job["id"],)
            )}
        j = json.loads(details)
        assert phase == "prepared" and claims == {j["source"], j["destination"]}
        for field, digest, identity in [
            ("source", original_sha, "original"), ("backup", original_sha, "backup_fp"),
            ("destination", candidate_sha, "work_fp"), ("candidate_path", candidate_sha, "candidate"),
        ]:
            path = Path(j[field])
            st = path.stat()
            assert [st.st_ino, st.st_size, st.st_mtime_ns] == j[identity][1:], field
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, field
        assert not Path(j["work"]).exists()
        print("SIGKILL confirmed after publication. Journal prepared, two path claims, four matching file identities.", flush=True)
    finally:
        compose(base, "up", "-d", "--no-build", "--no-deps", "encodeshelf")
        wait_for_app(origin)
        pending.shutdown()
    for _ in range(45):
        result = client.get(f"/api/jobs/{job['id']}").raise_for_status().json()
        if result.get("phase") == "cleanup_complete":
            break
        time.sleep(1)
    assert result["state"] == "complete" and result["phase"] == "cleanup_complete"
    with sqlite3.connect(base / "app-state/library.db") as db:
        assert not db.execute("SELECT 1 FROM path_claims WHERE job_id=?", (job["id"],)).fetchone()
    assert not Path(j["source"]).exists() and not Path(j["backup"]).exists()
    assert hashlib.sha256(Path(j["destination"]).read_bytes()).hexdigest() == candidate_sha
    assert result["report_id"] == job["report_id"]
