from pathlib import Path
from urllib.parse import urlsplit
import os
import sqlite3

import click
from cryptography.fernet import Fernet
from flask import Flask, jsonify, request, send_from_directory
from flask.cli import with_appcontext
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from . import auth
from .core import APIError, close_db, get_db, initialize_db

ROOT = Path(__file__).resolve().parent.parent
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
    "font-src 'self'; connect-src 'self'; worker-src 'self'; manifest-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
PUBLIC_FILES = {
    "portal.js", "portal.css", "style.css", "pwa.js", "sw.js", "offline.html", "manifest.webmanifest",
    "favicon.ico",
}
ASSET_EXTENSIONS = {".css", ".woff2", ".woff", ".svg", ".png", ".webmanifest"}


def create_app(config=None):
    app = Flask(__name__, static_folder=None)
    app.config.from_mapping(
        DATABASE=os.environ.get("SIYANA_DATABASE"),
        PUBLIC_ORIGIN=os.environ.get("SIYANA_ORIGIN"),
        MFA_KEY=os.environ.get("SIYANA_MFA_KEY"),
        DEV=os.environ.get("SIYANA_DEV") == "1",
        TRUST_ONE_PROXY=os.environ.get("SIYANA_TRUST_ONE_PROXY") == "1",
        REQUIRE_ADMIN_MFA=True,
        MAX_CONTENT_LENGTH=3 * 1024 * 1024,
        MAX_FORM_MEMORY_SIZE=32 * 1024,
        INIT_DB=False,
    )
    if config:
        app.config.update(config)
    validate_config(app)
    if app.config["TRUST_ONE_PROXY"]:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)
    app.teardown_appcontext(close_db)
    app.before_request(auth.authorize)
    app.register_blueprint(auth.bp)

    from .domain import bp as domain_blueprint
    from .operations import register_cli

    app.register_blueprint(domain_blueprint)
    register_cli(app)
    app.cli.add_command(init_db_command)
    app.cli.add_command(create_admin_command)
    app.cli.add_command(recover_account_command)

    @app.get("/")
    def portal():
        return send_from_directory(ROOT, "index.html", max_age=0)

    @app.get("/<name>")
    def static_file(name):
        if name not in PUBLIC_FILES:
            return jsonify(error="not_found"), 404
        return send_from_directory(ROOT, name, max_age=0)

    @app.get("/assets/ui/<path:name>")
    def ui_asset(name):
        if Path(name).suffix not in ASSET_EXTENSIONS:
            return jsonify(error="not_found"), 404
        return send_from_directory(ROOT / "assets" / "ui", name, max_age=3600)

    @app.get("/health")
    def health():
        if get_db().execute("PRAGMA user_version").fetchone()[0] != 1:
            return jsonify(status="unavailable"), 503
        return jsonify(status="ok")

    @app.errorhandler(APIError)
    def api_error(error):
        return jsonify(error=error.code), error.status

    @app.errorhandler(HTTPException)
    def http_error(error):
        return jsonify(error=error.name.lower().replace(" ", "_")), error.code

    @app.errorhandler(sqlite3.Error)
    def db_error(error):
        app.logger.warning("Database operation failed (%s)", type(error).__name__)
        return jsonify(error="service_unavailable"), 503

    @app.after_request
    def security_headers(response):
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=(), payment=(), usb=()"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if app.config["COOKIE_SECURE"]:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.path == "/" or request.path.startswith("/api/") or request.path == "/health":
            response.headers["Cache-Control"] = "no-store"
        return response

    if app.config["INIT_DB"]:
        with app.app_context():
            initialize_db()
    return app


def validate_config(app):
    config = app.config
    development = config["DEV"] or config["TESTING"]
    database = config["DATABASE"]
    if not database or not Path(database).is_absolute():
        raise RuntimeError("SIYANA_DATABASE must be an absolute path")
    config["DATABASE"] = str(Path(database))
    origin = config["PUBLIC_ORIGIN"]
    if origin:
        parsed = urlsplit(origin)
        if (not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query
                or parsed.fragment or origin != f"{parsed.scheme}://{parsed.netloc}"
                or parsed.scheme not in ("https", "http")):
            raise RuntimeError("SIYANA_ORIGIN must be an origin without path or credentials")
        if parsed.scheme != "https" and (not development or parsed.hostname not in ("localhost", "127.0.0.1", "::1")):
            raise RuntimeError("SIYANA_ORIGIN must use HTTPS")
        if not config["TRUSTED_HOSTS"] and not config["TESTING"]:
            config["TRUSTED_HOSTS"] = [parsed.hostname]
    elif not development:
        raise RuntimeError("SIYANA_ORIGIN must be set in production")
    elif not config["TRUSTED_HOSTS"] and not config["TESTING"]:
        config["TRUSTED_HOSTS"] = ["localhost", "127.0.0.1", "[::1]"]
    config["COOKIE_SECURE"] = bool(origin and origin.startswith("https://"))
    key = config["MFA_KEY"]
    if not key:
        if config["TESTING"]:
            key = Fernet.generate_key()
        else:
            raise RuntimeError("SIYANA_MFA_KEY is required")
    config["MFA_CIPHER"] = Fernet(key)


@click.command("init-db")
@with_appcontext
def init_db_command():
    initialize_db()
    click.echo("Database schema v1 initialized.")


@click.command("create-admin")
@with_appcontext
def create_admin_command():
    username = click.prompt("Username")
    name = click.prompt("Display name")
    password = click.prompt("Password", hide_input=True, confirmation_prompt=True)
    try:
        auth.create_user(username, password, name, role="admin")
    except APIError as error:
        raise click.ClickException(error.code) from error
    click.echo("Administrator created. Enroll MFA at first sign-in.")


@click.command("recover-account")
@click.argument("username")
@with_appcontext
def recover_account_command(username):
    """Revoke sessions and reset credentials from the trusted operator console."""
    from .core import audit, now_iso, write
    from werkzeug.security import generate_password_hash

    password = click.prompt("New password", hide_input=True, confirmation_prompt=True)
    try:
        password = auth.password_value(password)
        with write() as db:
            user = db.execute("SELECT id, username, region_id FROM users WHERE username = ? AND active = 1",
                              (username,)).fetchone()
            if not user:
                raise click.ClickException("Active account not found.")
            db.execute(
                "UPDATE users SET password_hash = ?, mfa_key = NULL, mfa_last_step = -1, updated_at = ? WHERE id = ?",
                (generate_password_hash(password), now_iso(), user["id"]),
            )
            db.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))
            audit("OPERATOR_RECOVERY", str(user["id"]), region_id=user["region_id"])
    except APIError as error:
        raise click.ClickException(error.code) from error
    click.echo("Credentials reset and sessions revoked.")
