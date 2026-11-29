"""Minimal CSRF protection for form posts (session-backed token)."""
from __future__ import annotations

import hmac
import secrets

from flask import abort, request, session


def csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def protect() -> None:
    if request.method != "POST":
        return
    expected = session.get("csrf_token")
    supplied = request.form.get("csrf_token", "") or request.headers.get("X-CSRF-Token", "")
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        abort(400, description="表单已过期或来源无效，请刷新页面后重试。")
