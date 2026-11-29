"""Flask application factory for the league rank-range checker."""
from __future__ import annotations

import os
import secrets

from flask import Flask

from . import db


def _secret_key(instance_path: str) -> str:
    """Use SECRET_KEY, else a key persisted next to the DB.

    All gunicorn workers must share the key or sessions break; a random
    per-process key would do exactly that.
    """
    configured = os.environ.get("SECRET_KEY")
    if configured:
        return configured
    instance_path = os.environ.get("INSTANCE_PATH") or instance_path
    path = os.path.join(instance_path, ".secret_key")
    try:
        with open(path, "r", encoding="ascii") as handle:
            existing = handle.read().strip()
        if len(existing) >= 32:
            return existing
    except FileNotFoundError:
        pass
    key = secrets.token_hex(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(key)
        return key
    except OSError:
        # Read-only filesystem (e.g. a hardened container): fall back to a
        # per-process key. Sessions then need SECRET_KEY to be set explicitly.
        return key


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)

    app.config.from_mapping(
        SECRET_KEY=_secret_key(app.instance_path),
        # One SQLite file. In Docker this lives on a named volume.
        DATABASE=os.environ.get(
            "DATABASE_PATH", os.path.join(app.instance_path, "reports.sqlite3")
        ),
        MAX_CONTENT_LENGTH=int(os.environ.get("MAX_UPLOAD_BYTES", 1 * 1024 * 1024)),
        SOLVER_TIME_LIMIT=float(os.environ.get("SOLVER_TIME_LIMIT", 20)),
        MAX_TEAMS=10,
        SEED_DEMO=os.environ.get("SEED_DEMO", "1") not in {"0", "false", "False"},
        # Demo-only: artificial delay inside the calculation, used by the tests
        # and for showing that edits during a calculation do not leak in.
        CALC_DELAY_SECONDS=float(os.environ.get("CALC_DELAY_SECONDS", 0)),
        SQLITE_BUSY_TIMEOUT_MS=int(os.environ.get("SQLITE_BUSY_TIMEOUT_MS", 10000)),
    )
    if test_config:
        app.config.update(test_config)

    db.init_app(app)
    with app.app_context():
        db.ensure_schema()

    from . import routes, security

    app.register_blueprint(routes.bp)
    app.before_request(security.protect)
    app.jinja_env.globals["csrf_token"] = security.csrf_token

    return app
