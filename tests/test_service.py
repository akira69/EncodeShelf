import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def config_file(tmp_path):
    (tmp_path / "owner").write_text("synthetic-password\n")
    (tmp_path / "token").write_text("synthetic-token\n")
    media = tmp_path / "media"
    media.mkdir()
    config = tmp_path / "service.toml"
    config.write_text(f'''
origin = "http://testserver"
database = "{tmp_path}/state/app.db"
password_file = "{tmp_path}/owner"
[roots.films]
path = "{media}"
[locations.exchange]
path = "{tmp_path}/exchange"
roles = ["staging", "preview"]
worker_path = "/fixture-worker/exchange"
worker_id = "fixture"
[locations.archive]
path = "{tmp_path}/archive"
roles = ["recovery"]
[selections]
recovery = "archive"
[services.jellyfin]
url = "http://fixture.invalid"
token_file = "{tmp_path}/token"
mappings = [{{remote = "/films", local = "{media}"}}]
''')
    return config


def test_settings_require_session_origin_and_revocable_cookie(config_file):
    from encodeshelf.api import create_app
    from encodeshelf.config import load_config

    settings = load_config(config_file)
    origin = {"Origin": settings.origin}
    login = {"password": "synthetic-password"}
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/settings").status_code == 401
        assert client.post("/api/session", json=login).status_code == 403
        assert client.post("/api/session", headers=origin, json={"password": "wrong"}).status_code == 401
        result = client.post("/api/session", headers=origin, json=login)
        assert result.status_code == 204
        assert "httponly" in result.headers["set-cookie"].lower()
        cookie = result.headers["set-cookie"].split(";", 1)[0]
        current = client.get("/api/settings")
        assert current.json()["opening_page"] == "auto"
        assert current.json()["services"]["jellyfin"] == "configured"
        assert "synthetic-token" not in current.text and "synthetic-password" not in current.text
        assert "fixture.invalid" not in current.text
        update = {"opening_page": "queue"}
        assert client.patch("/api/preferences", headers={"Origin": "http://other.invalid"}, json=update).status_code == 403
        assert client.patch("/api/preferences", headers=origin, json=update).status_code == 200
        assert client.delete("/api/session", headers=origin).status_code == 204
        assert client.get("/api/settings", headers={"Cookie": cookie}).status_code == 401
    with TestClient(create_app(settings)) as reopened:
        reopened.post("/api/session", headers=origin, json=login)
        assert reopened.get("/api/settings").json()["opening_page"] == "queue"


@pytest.mark.parametrize("extra", [
    '[roots.other]\npath = "{media}/nested"',
    '[locations.share]\nroles = ["staging"]\npath = "{parent}"',
    '[locations.bad]\nroles = ["recovery"]\npath = "{media}/backups"',
    '[roots.other]\npath = "relative"',
    '[roots.other]\npath = "{parent}/owner"',
])
def test_invalid_and_overlapping_mounts_are_rejected(config_file, extra):
    from encodeshelf.config import load_config

    with config_file.open("a") as handle:
        handle.write(extra.format(parent=config_file.parent, media=config_file.parent / "media"))
    with pytest.raises(ValueError):
        load_config(config_file)


def test_jobs_and_reserved_bytes_survive_restart_and_rollback(config_file):
    from encodeshelf.config import load_config
    from encodeshelf.store import Store, file_id

    database = load_config(config_file).database
    store = Store(database)
    film = file_id("films", "a.mkv")
    assert film != file_id("other", "a.mkv")
    first, second = str(uuid4()), str(uuid4())
    with store.transaction() as db:
        db.execute("INSERT INTO files(id,root_id,relative_path) VALUES(?,?,?)", (film, "films", "a.mkv"))
        db.execute("INSERT INTO jobs(id,file_id,state) VALUES(?,?,'ready')", (first, film))
        db.execute("INSERT INTO reservations(job_id,volume_id,bytes) VALUES(?,'ssd',1000)", (first,))
    with pytest.raises(sqlite3.IntegrityError), store.transaction() as db:
        db.execute("DELETE FROM reservations")
        db.execute("INSERT INTO jobs(id,file_id,state) VALUES(?,?,'queued')", (second, film))
    with Store(database).transaction() as db:
        assert db.execute("SELECT state FROM jobs").fetchone()["state"] == "ready"
        assert db.execute("SELECT bytes FROM reservations").fetchone()["bytes"] == 1000
        db.execute("UPDATE jobs SET state='complete' WHERE id=?", (first,))
        db.execute("INSERT INTO jobs(id,file_id,state) VALUES(?,?,'queued')", (second, film))
    with pytest.raises(sqlite3.IntegrityError), store.transaction() as db:
        db.execute("INSERT INTO reservations(job_id,volume_id,bytes) VALUES('unknown','ssd',1)")


def test_only_one_worker_can_start_per_database(config_file):
    from encodeshelf.api import create_app
    from encodeshelf.config import load_config

    settings = load_config(config_file)
    with TestClient(create_app(settings)):
        with pytest.raises(RuntimeError, match="worker"), TestClient(create_app(settings)):
            pass
    with TestClient(create_app(settings)) as restarted:
        assert restarted.get("/api/settings").status_code == 401


def test_replacement_is_opt_in_and_claims_exclude_other_jobs(config_file):
    from encodeshelf.config import load_config
    from encodeshelf.store import Store

    settings = load_config(config_file)
    assert settings.roots["films"].allow_replace is False
    assert settings.services["jellyfin"].verify is False
    assert settings.locations["archive"].marker_value == "archive"
    changed = config_file.read_text().replace("[roots.films]", '[roots.films]\nallow_replace = true\nmount_marker = ".films"')
    changed = changed.replace("[services.jellyfin]", "[services.jellyfin]\nverify = true")
    changed = changed.replace('[locations.archive]', f'[locations.archive]\nmarker_value = "disk42"\nreport_file = "{config_file.parent}/capacity.json"')
    config_file.write_text(changed)
    settings = load_config(config_file)
    assert settings.roots["films"].allow_replace and settings.services["jellyfin"].verify
    assert settings.roots["films"].mount_marker == ".films"
    assert settings.locations["archive"].report_file == config_file.parent / "capacity.json"
    assert settings.locations["archive"].marker_value == "disk42"
    store = Store(settings.database)
    with store.transaction() as db:
        db.execute("INSERT INTO files(id,root_id,relative_path) VALUES('a','films','a.mkv'),('b','films','b.mkv')")
        db.execute("INSERT INTO jobs(id,file_id,state) VALUES('j1','a','ready'),('j2','b','ready')")
        db.execute("INSERT INTO path_claims(path,job_id) VALUES('/films/target.mkv','j1')")
    with pytest.raises(sqlite3.IntegrityError), store.transaction() as db:
        db.execute("INSERT INTO path_claims(path,job_id) VALUES('/films/target.mkv','j2')")


@pytest.mark.parametrize("field", ["database", "password_file", "token_file"])
def test_private_state_is_kept_out_of_media_and_worker_paths(config_file, field):
    from encodeshelf.config import load_config

    private = config_file.parent / "exchange" / "private"
    private.parent.mkdir()
    private.write_text("synthetic")
    lines = config_file.read_text().splitlines()
    config_file.write_text("\n".join(f'{field} = "{private}"' if line.startswith(field + " =") else line
                                      for line in lines))
    with pytest.raises(ValueError, match="private"):
        load_config(config_file)
