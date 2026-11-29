"""SQLite helpers and schema.

The database is deliberately small: every report mutation creates a new immutable
version (a full snapshot of all fixtures).  A calculation therefore reads one
version inside one read transaction and can never observe a half-written report.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager

import click
from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'upload',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS versions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id   INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    version_no  INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    action      TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    UNIQUE (report_id, version_no)
);

CREATE TABLE IF NOT EXISTS fixtures (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id  INTEGER NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    home        TEXT NOT NULL,
    away        TEXT NOT NULL,
    home_goals  INTEGER,
    away_goals  INTEGER,
    CHECK (home <> away),
    CHECK ((home_goals IS NULL) = (away_goals IS NULL)),
    CHECK (home_goals IS NULL OR (home_goals >= 0 AND home_goals <= 99)),
    CHECK (away_goals IS NULL OR (away_goals >= 0 AND away_goals <= 99)),
    UNIQUE (version_id, home, away)
);

CREATE INDEX IF NOT EXISTS idx_versions_report
    ON versions(report_id, version_no DESC);
CREATE INDEX IF NOT EXISTS idx_fixtures_version
    ON fixtures(version_id, seq);

/* Uploads whose encoding is ambiguous and await an editor's choice. */
CREATE TABLE IF NOT EXISTS pending_uploads (
    token        TEXT PRIMARY KEY,
    raw_csv      BLOB NOT NULL,
    title        TEXT NOT NULL DEFAULT '',
    filename     TEXT NOT NULL DEFAULT '',
    encodings    TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

/* Audit trail of team-name corrections (e.g. GB18030 files misread as UTF-8).
   The mapping lets pre-correction edit forms still find the original match. */
CREATE TABLE IF NOT EXISTS team_renames (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id    INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    old_name     TEXT NOT NULL,
    new_name     TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    note         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_team_renames_report
    ON team_renames(report_id);
"""


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(
        path,
        timeout=current_app.config["SQLITE_BUSY_TIMEOUT_MS"] / 1000,
        isolation_level=None,  # explicit transactions
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = _connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


@contextmanager
def write_transaction(conn: sqlite3.Connection):
    """Short, serialised write transaction (BEGIN IMMEDIATE)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


@contextmanager
def read_snapshot(conn: sqlite3.Connection):
    """One consistent read snapshot for the whole block."""
    conn.execute("BEGIN")
    try:
        yield conn
    finally:
        conn.execute("COMMIT")


def init_app(app) -> None:
    app.teardown_appcontext(close_db)
    app.cli.add_command(init_db_command)


def ensure_schema() -> None:
    """Create the schema and, when enabled, seed the bundled demo report."""
    conn = get_db()
    conn.executescript(SCHEMA)
    if current_app.config.get("SEED_DEMO", True):
        from .seed import seed_demo_if_empty

        seed_demo_if_empty()


@click.command("init-db")
def init_db_command() -> None:
    """Create the database tables."""
    ensure_schema()
    click.echo("Initialised the database.")
