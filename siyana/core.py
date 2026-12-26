from contextlib import closing, contextmanager
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
import os
import sqlite3
import stat
import time

from flask import current_app, g, request

SESSION_MAX_AGE = 8 * 60 * 60
SESSION_IDLE = 30 * 60


class APIError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def fail(code, status=400):
    raise APIError(code, status)


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        fail("invalid_input")
    return data


def get_db():
    if "db" not in g:
        path = Path(current_app.config["DATABASE"])
        try:
            mode = path.lstat().st_mode
        except OSError as error:
            raise sqlite3.OperationalError("Database file unavailable") from error
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise sqlite3.OperationalError("Database must be a private regular file")
        g.db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.execute("PRAGMA trusted_schema = OFF")
    return g.db


def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@contextmanager
def write():
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    try:
        authenticated = getattr(g, "auth_session", None)
        if authenticated is not None:
            user = g.user
            now = int(time.time())
            still_authorized = db.execute(
                """SELECT 1 FROM sessions s JOIN users u ON s.user_id = u.id
                   LEFT JOIN regions r ON r.id = u.region_id
                   WHERE s.token_hash = ? AND u.id = ? AND u.active = 1 AND u.role = ?
                     AND u.region_id IS ? AND (u.region_id IS NULL OR r.active = 1)
                     AND s.created_at > ? AND s.last_seen > ?""",
                (authenticated["token_hash"], user["id"], user["role"], user["region_id"],
                 now - SESSION_MAX_AGE, now - SESSION_IDLE),
            ).fetchone()
            if not still_authorized:
                fail("authentication_required", 401)
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def audit(event_type, order_id="-", details="", *, region_id=None):
    user = getattr(g, "user", None)
    get_db().execute(
        """INSERT INTO audit_log(timestamp, username, role, event_type, order_id, details, region_id)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (now_iso(), user["username"] if user else "system", user["role"] if user else "system",
         event_type, order_id, details, region_id if region_id is not None or not user else user["region_id"]),
    )


def schema_objects(db):
    return tuple(tuple(row) for row in db.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY type, name"
    ))


@cache
def schema_source():
    return "\n".join(Path(__file__).with_name(name).read_text(encoding="utf-8") for name in ("domain.sql", "auth.sql"))


@cache
def expected_schema():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(schema_source())
        return schema_objects(db)


def schema_matches(db):
    return db.execute("PRAGMA user_version").fetchone()[0] == 1 and schema_objects(db) == expected_schema()


def initialize_db():
    path = Path(current_app.config["DATABASE"])
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            raise RuntimeError("Database must be a private regular file")
    else:
        os.close(descriptor)
    db = get_db()
    if not schema_matches(db):
        if db.execute("PRAGMA user_version").fetchone()[0] != 0 or schema_objects(db):
            raise RuntimeError("Database schema is incompatible or incomplete")
        db.executescript("BEGIN IMMEDIATE;\n" + schema_source() + "\nPRAGMA user_version = 1;\nCOMMIT;")
    if db.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
        raise RuntimeError("Database storage must support SQLite WAL mode")
