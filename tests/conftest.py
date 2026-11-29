"""Shared pytest fixtures."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    application = create_app(
        {
            "TESTING": True,
            "DATABASE": str(tmp_path / "test.sqlite3"),
            "SECRET_KEY": "test-secret",
            "SEED_DEMO": False,
            "SOLVER_TIME_LIMIT": 20,
            "SQLITE_BUSY_TIMEOUT_MS": 10000,
        }
    )
    yield application


@pytest.fixture()
def demo_app(tmp_path):
    application = create_app(
        {
            "TESTING": True,
            "DATABASE": str(tmp_path / "demo.sqlite3"),
            "SECRET_KEY": "test-secret",
            "SEED_DEMO": True,
            "SOLVER_TIME_LIMIT": 20,
        }
    )
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def csrf(client):
    """Return a helper that posts with a valid CSRF token from the session."""
    def _post(url, data, **kwargs):
        client.get("/")
        with client.session_transaction() as session:
            token = session["csrf_token"]
        payload = dict(data)
        payload.setdefault("csrf_token", token)
        return client.post(url, data=payload, **kwargs)

    return _post


def csv_bytes(rows: list[tuple], header=True, encoding="utf-8") -> bytes:
    lines = []
    if header:
        lines.append("home,away,home_goals,away_goals")
    for home, away, hg, ag in rows:
        lines.append(f"{home},{away},{'' if hg is None else hg},{'' if ag is None else ag}")
    return ("\n".join(lines) + "\n").encode(encoding)
