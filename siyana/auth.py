import base64
from hashlib import sha256
from io import BytesIO
import re
import secrets
import time
import unicodedata

import pyotp
import qrcode
from flask import Blueprint, current_app, g, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

from .core import audit, body, fail, get_db, now_iso, write

bp = Blueprint("auth", __name__, url_prefix="/api")
ROLES = frozenset({"admin", "ops_mgr", "inspector", "supervisor", "coordinator", "tech", "auditor"})
SESSION_MAX_AGE = 8 * 60 * 60
SESSION_IDLE = 30 * 60
RATE_WINDOW = 10 * 60
PASSWORD_HASH_METHOD = "scrypt:32768:8:1"
# The dummy check keeps failed logins for unknown usernames on the same code path.
DUMMY_HASH = generate_password_hash(secrets.token_hex(32), method=PASSWORD_HASH_METHOD)
USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{2,63}\Z", re.ASCII)
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z", re.ASCII)
CODE = re.compile(r"[0-9]{6}\Z", re.ASCII)
ACCOUNT = """SELECT u.*, r.name AS region, r.active AS region_active
             FROM users u LEFT JOIN regions r ON r.id = u.region_id"""
ALLOWED_WITHOUT_MFA = {
    "auth.session", "auth.logout", "auth.setup_mfa", "auth.confirm_mfa", "auth.change_password",
}


def cookie_name():
    return "__Host-siyana_session" if current_app.config["COOKIE_SECURE"] else "siyana_session"


def hash_token(token):
    return sha256(token.encode("ascii")).hexdigest()


def public_user(row):
    return {"id": row["id"], "username": row["username"], "name": row["name"],
            "role": row["role"], "region_id": row["region_id"], "region": row["region"] or "ALL"}


def mfa_required(row):
    return bool(row["role"] == "admin" and current_app.config["REQUIRE_ADMIN_MFA"] and not row["mfa_key"])


def authorize():
    if not request.path.startswith("/api/"):
        return
    mutation = request.method not in ("GET", "HEAD", "OPTIONS")
    if mutation:
        origin = current_app.config["PUBLIC_ORIGIN"] or request.host_url.rstrip("/")
        if request.headers.get("Origin") != origin:
            fail("invalid_origin", 403)
        if not request.is_json:
            fail("json_required", 415)
    if request.endpoint == "auth.login":
        return
    if request.endpoint is None:
        return

    token = request.cookies.get(cookie_name(), "")
    if TOKEN.fullmatch(token):
        now = int(time.time())
        digest = hash_token(token)
        row = get_db().execute(
            ACCOUNT + """ JOIN sessions s ON s.user_id = u.id
                          WHERE s.token_hash = ? AND u.active = 1 AND (u.region_id IS NULL OR r.active = 1)
                            AND s.created_at > ? AND s.last_seen > ?""",
            (digest, now - SESSION_MAX_AGE, now - SESSION_IDLE),
        ).fetchone()
        if row:
            session_row = get_db().execute("SELECT * FROM sessions WHERE token_hash = ?", (digest,)).fetchone()
            if session_row is not None:
                if mutation and not secrets.compare_digest(
                    request.headers.get("X-CSRF-Token", "").encode("utf-8"), session_row["csrf_token"].encode("ascii")
                ):
                    fail("invalid_csrf", 403)
                g.account = row
                g.user = public_user(row)
                g.auth_session = session_row
                if session_row["last_seen"] < now - 60:
                    get_db().execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (now, digest))
    if not getattr(g, "user", None):
        if request.endpoint != "auth.session":
            fail("authentication_required", 401)
    elif mfa_required(g.account) and request.endpoint not in ALLOWED_WITHOUT_MFA:
        fail("mfa_setup_required", 403)


def serialize_session(row, csrf_token):
    return {"user": public_user(row), "csrfToken": csrf_token, "mfaRequired": mfa_required(row),
            "mfaEnabled": row["mfa_key"] is not None}


def add_session(db, row):
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE created_at <= ? OR last_seen <= ?",
               (now - SESSION_MAX_AGE, now - SESSION_IDLE))
    db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, NULL)", (hash_token(token), row["id"], csrf, now, now))
    response = jsonify(serialize_session(row, csrf))
    response.set_cookie(cookie_name(), token, max_age=SESSION_MAX_AGE, path="/", secure=current_app.config["COOKIE_SECURE"],
                        httponly=True, samesite="Strict")
    return response


def limit_attempts(scope, *identifiers):
    now = int(time.time())
    limited = False
    with write() as db:
        db.execute("DELETE FROM auth_attempts WHERE expires_at <= ?", (now,))
        for kind, identity, count in identifiers:
            bucket = hash_token(f"{scope}:{kind}:{identity}")
            updated = db.execute(
                """INSERT INTO auth_attempts(bucket, attempts, expires_at) VALUES (?, 1, ?)
                   ON CONFLICT (bucket) DO UPDATE SET attempts = attempts + 1 WHERE attempts < ?
                   RETURNING attempts""",
                (bucket, now + RATE_WINDOW, count),
            ).fetchone()
            limited |= updated is None
    if limited:
        fail("try_again_later", 429)


def username_value(value):
    if not isinstance(value, str) or not USERNAME.fullmatch(value.strip().lower()):
        fail("invalid_username")
    return value.strip().lower()


def password_value(value):
    if not isinstance(value, str) or not 14 <= len(value) <= 128 or not password_input(value):
        fail("invalid_password")
    return value


def password_input(value):
    return (isinstance(value, str) and 0 < len(value) <= 128
            and not any(unicodedata.category(character) == "Cs" for character in value))


def display_name(value):
    if not isinstance(value, str):
        fail("invalid_name")
    value = unicodedata.normalize("NFC", value.strip())
    if not 1 <= len(value) <= 100 or not all(character.isprintable() for character in value):
        fail("invalid_name")
    return value


def role_value(value):
    if not isinstance(value, str) or value not in ROLES:
        fail("invalid_role")
    return value


def region_identifier(db, region, role):
    if region == "ALL":
        return None
    if role == "admin" or not isinstance(region, str):
        fail("invalid_region")
    row = db.execute("SELECT id FROM regions WHERE name = ? AND active = 1", (region,)).fetchone()
    if not row:
        fail("invalid_region")
    return row["id"]


def create_user(username, password, name, role="admin", region="ALL"):
    username = username_value(username)
    name = display_name(name)
    role = role_value(role)
    password_hash = generate_password_hash(password_value(password), method=PASSWORD_HASH_METHOD)
    with write() as db:
        if db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            fail("username_taken", 409)
        region_id = region_identifier(db, region, role)
        timestamp = now_iso()
        identifier = db.execute(
            """INSERT INTO users(username, name, password_hash, role, region_id, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (username, name, password_hash, role, region_id, timestamp, timestamp),
        ).lastrowid
        audit("USER_CREATED", str(identifier), region_id=region_id)
        return public_user(db.execute(ACCOUNT + " WHERE u.id = ?", (identifier,)).fetchone())


def totp_step(key, code, last_step):
    if not isinstance(code, str) or not CODE.fullmatch(code):
        return None
    secret = current_app.config["MFA_CIPHER"].decrypt(key).decode("ascii")
    otp = pyotp.TOTP(secret)
    counter = int(time.time()) // otp.interval
    for step in (counter, counter - 1, counter + 1):
        if step > last_step and secrets.compare_digest(otp.at(step * otp.interval), code):
            return step
    return None


def reject_login():
    with write():
        audit("LOGIN_FAILED")
    fail("invalid_credentials", 401)


@bp.get("/auth/session")
def session():
    if not getattr(g, "user", None):
        return jsonify(user=None)
    return jsonify(serialize_session(g.account, g.auth_session["csrf_token"]))


@bp.post("/auth/login")
def login():
    data = body()
    username = data.get("username")
    supplied = data.get("password")
    candidate = username.strip().lower() if isinstance(username, str) and len(username) <= 64 else ""
    if not USERNAME.fullmatch(candidate):
        candidate = ""
    limit_attempts("login", ("source", request.remote_addr or "unknown", 35), ("username", candidate, 10))
    row = get_db().execute(ACCOUNT + " WHERE u.username = ?", (candidate,)).fetchone()
    valid = password_input(supplied)
    match = check_password_hash(row["password_hash"] if row and valid else DUMMY_HASH, supplied if valid else "")
    if not row or not row["active"] or (row["region_id"] is not None and not row["region_active"]) or not match:
        reject_login()
    if row["mfa_key"] and not data.get("code"):
        fail("mfa_code_required", 401)
    with write() as db:
        current = db.execute(ACCOUNT + " WHERE u.id = ? AND u.active = 1", (row["id"],)).fetchone()
        if (not current or current["password_hash"] != row["password_hash"]
                or (current["region_id"] is not None and not current["region_active"])):
            fail("invalid_credentials", 401)
        if current["mfa_key"]:
            step = totp_step(current["mfa_key"], data.get("code"), current["mfa_last_step"])
            if step is None:
                fail("invalid_mfa_code", 401)
            db.execute("UPDATE users SET mfa_last_step = ? WHERE id = ?", (step, current["id"]))
        old = request.cookies.get(cookie_name(), "")
        if TOKEN.fullmatch(old):
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(old),))
        g.user = public_user(current)
        audit("LOGIN_SUCCESS")
        return add_session(db, current)


@bp.post("/auth/logout")
def logout():
    with write() as db:
        db.execute("DELETE FROM sessions WHERE token_hash = ?", (g.auth_session["token_hash"],))
        audit("LOGOUT")
    response = jsonify(ok=True)
    response.delete_cookie(cookie_name(), path="/", secure=current_app.config["COOKIE_SECURE"], httponly=True,
                           samesite="Strict")
    return response


@bp.post("/auth/mfa/setup")
def setup_mfa():
    limit_attempts("mfa-setup", ("user", g.user["username"], 5))
    secret = pyotp.random_base32()
    with write() as db:
        row = db.execute("SELECT mfa_key FROM users WHERE id = ?", (g.user["id"],)).fetchone()
        if row["mfa_key"]:
            fail("mfa_already_enabled", 409)
        updated = db.execute("UPDATE sessions SET pending_mfa = ? WHERE token_hash = ?",
                             (current_app.config["MFA_CIPHER"].encrypt(secret.encode("ascii")),
                              g.auth_session["token_hash"]))
        if not updated.rowcount:
            fail("authentication_required", 401)
    uri = pyotp.TOTP(secret).provisioning_uri(name=g.user["username"], issuer_name="SiyanaTech Enterprise")
    output = BytesIO()
    qrcode.make(uri, box_size=5, border=4).save(output, format="PNG")
    return jsonify(secret=secret, qr="data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii"))


@bp.post("/auth/mfa/confirm")
def confirm_mfa():
    data = body()
    limit_attempts("mfa-confirm", ("user", g.user["username"], 10))
    with write() as db:
        current = db.execute(ACCOUNT + " WHERE u.id = ?", (g.user["id"],)).fetchone()
        pending = db.execute("SELECT pending_mfa FROM sessions WHERE token_hash = ?",
                             (g.auth_session["token_hash"],)).fetchone()
        if current["mfa_key"]:
            fail("mfa_already_enabled", 409)
        if not pending or not pending["pending_mfa"]:
            fail("mfa_setup_required", 403)
        step = totp_step(pending["pending_mfa"], data.get("code"), -1)
        if step is None:
            fail("invalid_mfa_code", 401)
        db.execute("UPDATE users SET mfa_key = ?, mfa_last_step = ?, updated_at = ? WHERE id = ?",
                   (pending["pending_mfa"], step, now_iso(), current["id"]))
        db.execute("DELETE FROM sessions WHERE user_id = ?", (current["id"],))
        audit("MFA_ENABLED")
        return add_session(db, db.execute(ACCOUNT + " WHERE u.id = ?", (current["id"],)).fetchone())


@bp.post("/auth/password")
def change_password():
    data = body()
    limit_attempts("password", ("user", g.user["username"], 8))
    current = data.get("currentPassword")
    if not password_input(current) or not check_password_hash(g.account["password_hash"], current):
        fail("invalid_credentials", 401)
    new_password = password_value(data.get("newPassword"))
    if secrets.compare_digest(current.encode("utf-8"), new_password.encode("utf-8")):
        fail("password_unchanged")
    updated_hash = generate_password_hash(new_password, method=PASSWORD_HASH_METHOD)
    with write() as db:
        result = db.execute("UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ? AND password_hash = ?",
                            (updated_hash, now_iso(), g.user["id"], g.account["password_hash"]))
        if not result.rowcount:
            fail("authentication_required", 401)
        db.execute("DELETE FROM sessions WHERE user_id = ?", (g.user["id"],))
        audit("PASSWORD_CHANGED")
        return add_session(db, db.execute(ACCOUNT + " WHERE u.id = ?", (g.user["id"],)).fetchone())


def require_admin():
    if g.user["role"] != "admin":
        fail("forbidden", 403)


@bp.get("/users")
def list_users():
    require_admin()
    return jsonify(users=[{**public_user(row), "active": bool(row["active"])}
                          for row in get_db().execute(ACCOUNT + " ORDER BY u.username")])


@bp.post("/users")
def add_user():
    require_admin()
    data = body()
    return jsonify(user=create_user(data.get("username"), data.get("password"), data.get("name"),
                                   data.get("role"), data.get("region", "ALL")))


def update_user(username, data):
    require_admin()
    name = username_value(username)
    fields = {"name", "password", "role", "region", "active"}
    if not data or data.keys() - fields:
        fail("invalid_input")
    if name == g.user["username"]:
        fail("cannot_change_own_account", 403)
    new_hash = generate_password_hash(password_value(data["password"]), method=PASSWORD_HASH_METHOD) if "password" in data else None
    with write() as db:
        target = db.execute(ACCOUNT + " WHERE u.username = ?", (name,)).fetchone()
        if not target:
            fail("not_found", 404)
        role = role_value(data.get("role", target["role"]))
        if "region" in data or "role" in data:
            region_id = region_identifier(db, data.get("region", target["region"] or "ALL"), role)
        else:
            region_id = target["region_id"]
        active = data.get("active", bool(target["active"]))
        if type(active) is not bool:
            fail("invalid_input")
        label = display_name(data["name"]) if "name" in data else target["name"]
        db.execute(
            """UPDATE users SET name = ?, password_hash = ?, role = ?, region_id = ?, active = ?, updated_at = ?
               WHERE id = ?""",
            (label, new_hash or target["password_hash"], role, region_id, active, now_iso(), target["id"]),
        )
        db.execute("DELETE FROM sessions WHERE user_id = ?", (target["id"],))
        audit("USER_UPDATED" if active else "USER_DEACTIVATED", str(target["id"]), region_id=region_id)
    return jsonify(ok=True)


@bp.patch("/users/<username>")
def edit_user(username):
    return update_user(username, body())


@bp.delete("/users/<username>")
def remove_user(username):
    return update_user(username, {"active": False})
