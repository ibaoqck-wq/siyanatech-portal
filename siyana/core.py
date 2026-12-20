from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import os
import sqlite3

from flask import current_app, g, request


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
        g.db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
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
            still_authorized = db.execute(
                """SELECT 1 FROM sessions s JOIN users u ON s.user_id = u.id
                   LEFT JOIN regions r ON r.id = u.region_id
                   WHERE s.token_hash = ? AND u.id = ? AND u.active = 1 AND u.role = ?
                     AND u.region_id IS ? AND (u.region_id IS NULL OR r.active = 1)""",
                (authenticated["token_hash"], user["id"], user["role"], user["region_id"]),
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
    if db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
        raise RuntimeError("Database schema is newer than this application")
    db.execute("PRAGMA journal_mode = WAL")
    sources = [Path(__file__).with_name(name).read_text(encoding="utf-8") for name in ("domain.sql", "auth.sql")]
    db.executescript("BEGIN IMMEDIATE;\n" + "\n".join(sources) + "\nPRAGMA user_version = 1;\nCOMMIT;")
