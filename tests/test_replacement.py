import json
import os
from pathlib import Path
import pytest
from tests.test_previews import ready_fixture
from encodeshelf import replacement as replace
from encodeshelf.files import fingerprint


def plan(site, suffix=".mkv"):
    settings, store = site
    source, _, candidate = ready_fixture(settings, store, suffix)
    p = replace.plan_replacement(settings, store, "test-job", "r1")
    return source, candidate, p


@pytest.mark.parametrize(
    "suffix,phase",
    [
        (".mkv", "work_created"),
        (".mkv", "backup_created"),
        (".mkv", "exchanged"),
        (".mp4", "new_published"),
        (".mp4", "old_captured"),
        (".mkv", "cleaning"),
        (".mkv", "directory_cleaned"),
    ],
)
def test_restart_with_filesystem_evidence(site, suffix, phase):
    settings, store = site
    source, candidate, p = plan(site, suffix)
    expected = candidate.read_bytes()

    def crash(point):
        if point == phase:
            raise SystemExit("simulated process loss")

    with pytest.raises(SystemExit):
        replace.approve_replacement(settings, store, "test-job", p["confirmation_id"], crash)
    replace.reconcile_replacement(settings, store, "test-job")
    dest = source.with_suffix(suffix)
    assert dest.read_bytes() == expected
    assert dest == source or not source.exists()
    with store.transaction() as db:
        assert (
            db.execute("SELECT phase FROM replacement_journals").fetchone()[0] == "cleanup_complete"
        )
        assert not db.execute("SELECT * FROM path_claims").fetchall()


@pytest.mark.parametrize("suffix,point", [(".mkv", "before_exchange"), (".mp4", "before_capture")])
def test_new_file_at_switch_survives(site, suffix, point):
    settings, store = site
    source, candidate, p = plan(site, suffix)
    replacement = source.with_name("unrelated.tmp")
    replacement.write_bytes(b"newer library file")

    def swap(step):
        if step == point:
            os.replace(replacement, source)

    result = replace.approve_replacement(settings, store, "test-job", p["confirmation_id"], swap)
    assert result["phase"] == "conflict"
    with store.transaction() as db:
        row = db.execute("SELECT details FROM replacement_journals").fetchone()
    j = json.loads(row[0])
    assert any(
        Path(j[key]).is_file() and Path(j[key]).read_bytes() == b"newer library file"
        for key in ("source", "work", "holding")
    )
    assert Path(j["backup"]).exists()


def test_changed_source_candidate_and_no_authorization(site):
    settings, store = site
    source, candidate, p = plan(site)
    candidate.write_bytes(b"swapped")
    with pytest.raises(Exception, match="changed|expired"):
        replace.approve_replacement(settings, store, "test-job", p["confirmation_id"])
    assert source.exists()


def test_blocked_mount_and_capacity_never_claim_path(site, monkeypatch):
    settings, store = site
    src, _, p = plan(site)

    def unsupported(*args):
        raise OSError(95, "fixture does not support exchange")

    with monkeypatch.context() as patch:
        patch.setattr(replace, "rename", unsupported)
        with pytest.raises(OSError, match="does not support"):
            replace.plan_replacement(settings, store, "test-job", "r1")
    initial = fingerprint(src)
    with store.transaction() as db:
        db.execute(
            "INSERT INTO preferences VALUES('storage_reserves',?)",
            (json.dumps({f"dev:{src.stat().st_dev}": 2**62}),),
        )
    with pytest.raises(ValueError, match="available"):
        replace.approve_replacement(settings, store, "test-job", p["confirmation_id"])
    assert fingerprint(src) == initial
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM path_claims").fetchone()[0] == 0


def test_collision_with_dangling_symlink_and_hardlink_warning(site):
    settings, store = site
    source, _, candidate = ready_fixture(settings, store, ".mp4")
    os.link(source, source.with_name("seeded-copy"))
    dest = source.with_suffix(".mp4")
    dest.symlink_to("missing")
    with pytest.raises(ValueError, match="already exists"):
        replace.plan_replacement(settings, store, "test-job", "r1")
    dest.unlink()
    p = replace.plan_replacement(settings, store, "test-job", "r1")
    assert "2 hardlinks" in p["hardlink_warning"]


def test_process_death_after_changed_extension_publish(site):
    from multiprocessing import get_context
    from encodeshelf.store import Store

    settings, store = site
    source, candidate, approval = plan(site, ".mp4")
    encoded = candidate.read_bytes()

    def interrupted():
        def terminate(point):
            if point == "new_published":
                os._exit(57)

        replace.approve_replacement(
            settings, Store(settings.database), "test-job", approval["confirmation_id"], terminate
        )

    child = get_context("fork").Process(target=interrupted)
    child.start()
    child.join(15)
    assert child.exitcode == 57
    assert source.is_file() and source.with_suffix(".mp4").is_file()
    fresh = Store(settings.database)
    result = replace.reconcile_replacement(settings, fresh, "test-job")
    assert result["phase"] == "cleanup_complete"
    assert not source.exists()
    assert source.with_suffix(".mp4").read_bytes() == encoded


def test_concurrent_confirmations_switch_once(site):
    from concurrent.futures import ThreadPoolExecutor

    settings, store = site
    source, candidate, approval = plan(site)
    expected = candidate.read_bytes()

    def approve():
        return replace.approve_replacement(
            settings, store, "test-job", approval["confirmation_id"]
        )["phase"]

    with ThreadPoolExecutor(2) as executor:
        phases = list(executor.map(lambda _: approve(), range(2)))
    assert phases == ["cleanup_complete", "cleanup_complete"]
    assert source.read_bytes() == expected


@pytest.mark.parametrize("role", ["work", "backup"])
def test_mid_copy_process_death_resumes_only_its_verified_prefix(site, role, monkeypatch):
    settings, store = site
    src, candidate, p = plan(site)
    expected = candidate.read_bytes()

    def die(source, target, expected):
        target.write(source.read(1024))
        target.flush()
        os.fsync(target.fileno())
        raise SystemExit("copy interrupted")

    with monkeypatch.context() as m:
        original = replace.copy_remaining

        def partial(source, target, length=0):
            if (role == "work") == (os.fstat(source.fileno()).st_ino == candidate.stat().st_ino):
                die(source, target, None)
            return original(source, target, length)

        m.setattr(replace, "copy_remaining", partial)
        with pytest.raises(SystemExit):
            replace.approve_replacement(settings, store, "test-job", p["confirmation_id"])
    result = replace.reconcile_replacement(settings, store, "test-job")
    assert result["phase"] == "cleanup_complete"
    assert src.read_bytes() == expected


def test_destination_reservation_uses_source_parent_mount(site, monkeypatch):
    settings, store = site
    source, _, p = plan(site)
    seen = []
    original = replace.storage.reserve

    def observed(settings, db, j, bound, needs):
        seen.append(bound["destination"].get("allocation_path"))
        return original(settings, db, j, bound, needs)

    monkeypatch.setattr(replace.storage, "reserve", observed)
    replace.approve_replacement(settings, store, "test-job", p["confirmation_id"])
    assert seen == [str(source.parent)]


def rewrite_same_stat(path):
    info = path.stat()
    with path.open("r+b") as f:
        f.seek(-8, 2)
        f.write(b"CHANGED!")
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert fingerprint(path) == replace.identity(info)


@pytest.mark.parametrize("target", ["source", "candidate"])
def test_same_stat_change_between_plan_and_approval(site, target):
    settings, store = site
    source, candidate, p = plan(site)
    path = source if target == "source" else candidate
    rewrite_same_stat(path)
    newer = path.read_bytes()
    with pytest.raises(Exception, match="changed|expired"):
        replace.approve_replacement(settings, store, "test-job", p["confirmation_id"])
    assert path.read_bytes() == newer


def test_same_stat_displaced_bytes_survive_before_commit(site):
    settings, store = site
    source, _, p = plan(site)

    def modify(point):
        if point == "before_exchange":
            rewrite_same_stat(source)

    job = replace.approve_replacement(settings, store, "test-job", p["confirmation_id"], modify)
    assert job["phase"] == "conflict"
    _, j = replace.journal(store, "test-job")
    assert Path(j["work"]).read_bytes().endswith(b"CHANGED!")
    assert Path(j["backup"]).is_file()


def test_new_library_file_during_cleanup_preserves_original_backup(site):
    settings, store = site
    src, _, p = plan(site)
    original = src.read_bytes()

    def swap(point):
        if point == "cleaning":
            other = src.with_name("newer.tmp")
            other.write_bytes(b"unexpected")
            os.replace(other, src)

    result = replace.approve_replacement(settings, store, "test-job", p["confirmation_id"], swap)
    assert result["phase"] == "conflict"
    assert src.read_bytes() == b"unexpected"
    assert Path(result["recovery_paths"]["backup"]).read_bytes() == original


@pytest.mark.parametrize("change", ["disconnect", "newer"])
def test_final_retirement_restart_requires_both_mounts_and_installed_digest(site, change):
    settings, store = site
    src, _, p = plan(site)

    def crash(point):
        if point == "release_approved":
            raise SystemExit("last backup is still present")

    with pytest.raises(SystemExit):
        replace.approve_replacement(settings, store, "test-job", p["confirmation_id"], crash)
    j = replace.journal(store, "test-job")[1]
    backup = Path(j["backup"])
    if change == "disconnect":
        offline = backup.parent.with_name("offline-backups")
        backup.parent.rename(offline)
        backup.parent.mkdir()
        expected = offline / backup.name
    else:
        rewrite_same_stat(src)
        expected = backup
    result = replace.reconcile_replacement(settings, store, "test-job")
    assert result["phase"] == "conflict"
    assert expected.is_file()
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM path_claims").fetchone()[0]


@pytest.mark.parametrize("damage", ["missing", "same_stat"])
def test_verified_restart_checks_backup_before_removing_displaced_original(site, damage):
    settings, store = site
    source, _, p = plan(site)
    original = source.read_bytes()

    def crash(point):
        if point == "verified":
            raise SystemExit()

    with pytest.raises(SystemExit):
        replace.approve_replacement(settings, store, "test-job", p["confirmation_id"], crash)
    j = replace.journal(store, "test-job")[1]
    backup = Path(j["backup"])
    if damage == "missing":
        backup.unlink()
    else:
        rewrite_same_stat(backup)
    result = replace.reconcile_replacement(settings, store, "test-job")
    assert result["phase"] == "conflict"
    assert Path(j["work"]).read_bytes() == original


def test_recovery_claims_survive_rescan_and_protect_both_names(site):
    from dataclasses import replace as alter
    from encodeshelf import catalog, queue
    from encodeshelf.config import Service

    settings, store = site
    settings = alter(
        settings,
        services={
            "jellyfin": Service("http://jelly.fixture", "", {}, verify=True),
            "tdarr": Service("http://tdarr.fixture", "", {}, "isolated"),
        },
    )
    src, _, p = plan((settings, store), ".mp4")
    job = replace.approve_replacement(settings, store, "test-job", p["confirmation_id"])
    assert job["state"] == "verifying"
    dest = src.with_suffix(".mp4")
    # Simulate an external importer placing another file at the old path while pending.
    src.write_bytes(dest.read_bytes())
    catalog.scan_root(settings, store, "movie")
    with store.transaction() as db:
        claims = {r[0] for r in db.execute("SELECT path FROM path_claims")}
    assert claims == {str(src), str(dest)}
    for item in catalog.list_files(settings, store)["items"]:
        # An approved claim takes precedence over any rescan or newly supplied encode plan.
        queued = {
            "created": __import__("time").time(),
            "eligible": True,
            "file_id": item["id"],
            "path": item["path"],
            "original": item["fingerprint"],
        }
        with store.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO preferences VALUES('encode-plan:test',?)",
                (json.dumps(queued),),
            )
        try:
            result = queue.enqueue(settings, store, "test")
        except ValueError as exc:
            assert "owns" in str(exc)
        else:
            assert result["id"] == "test-job"
    assert src.exists()


def test_new_file_published_to_changed_extension_never_clobbered(site):
    settings, store = site
    source, _, p = plan(site, ".mp4")

    def inject(point):
        if point == "before_publish":
            source.with_suffix(".mp4").write_bytes(b"another version")

    original = source.read_bytes()
    job = replace.approve_replacement(settings, store, "test-job", p["confirmation_id"], inject)
    assert job["phase"] == "conflict"
    assert source.with_suffix(".mp4").read_bytes() == b"another version"
    assert source.read_bytes() == original


@pytest.mark.parametrize("limited", ["destination", "recovery"])
def test_each_replacement_volume_must_fit_before_creating_any_copies(site, limited, monkeypatch):
    settings, store = site
    src, candidate, p = plan(site)
    original = src.read_bytes()
    actual = replace.storage.measure

    def measured(loc, **kwargs):
        if loc["id"] in ("movie", "recovery"):
            role = "destination" if loc["id"] == "movie" else "recovery"
            key = "fixture-device:" + role
            return key, {key: 1 if role == limited else 1 << 40}
        return actual(loc, **kwargs)

    monkeypatch.setattr(replace.storage, "measure", measured)
    with pytest.raises(ValueError, match="1 bytes available"):
        replace.approve_replacement(settings, store, "test-job", p["confirmation_id"])
    assert src.read_bytes() == original
    assert list(src.parent.glob(".encodeshelf-*")) == [src.parent / ".encodeshelf-location"]
    assert not list(settings.locations["recovery"].path.glob("*.original"))


def test_conflict_releases_unwritten_capacity_and_keeps_paths_claimed(site):
    settings, store = site
    src, _, p = plan(site)

    def stop(point):
        if point == "work_created":
            raise SystemExit()

    with pytest.raises(SystemExit):
        replace.approve_replacement(settings, store, "test-job", p["confirmation_id"], stop)
    src.write_bytes(b"another cut")
    result = replace.reconcile_replacement(settings, store, "test-job")
    assert result["phase"] == "conflict"
    with store.transaction() as db:
        assert not db.execute("SELECT * FROM reservations").fetchall()
        assert db.execute("SELECT * FROM path_claims").fetchall()
