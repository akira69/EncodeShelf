"""A local SQLite database shared by the API and its single worker."""
from contextlib import closing, contextmanager
import fcntl
from hashlib import sha256
from pathlib import Path
import sqlite3


def file_id(root_id: str, relative_path: str) -> str:
    return sha256(f"{root_id}\0{relative_path}".encode()).hexdigest()


class Store:
    def __init__(self, database: Path):
        self.database = database
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 1:
                raise RuntimeError("database requires a newer EncodeShelf version")
            if version == 0:
                schema = Path(__file__).with_name("schema").joinpath("001.sql")
                for statement in schema.read_text().split(";"):
                    if statement.strip():
                        db.execute(statement)
                db.execute("PRAGMA user_version=1")
            db.commit()

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def transaction(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @contextmanager
    def worker_lock(self):
        lock_path = self.database.with_name(self.database.name + ".worker.lock")
        with lock_path.open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("another EncodeShelf worker owns this database") from exc
            yield
