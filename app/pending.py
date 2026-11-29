"""Temporary storage for uploads whose encoding is ambiguous.

When the same bytes validate under both UTF-8 and GB18030 and yield different
team names, the raw CSV is parked here behind an unguessable token while the
editor picks an encoding on a confirmation page.  Nothing is imported until
that second step, so no half-decided report ever reaches the main tables.
"""
from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .db import write_transaction
from .errors import NotFoundError, ValidationError

PENDING_TTL_HOURS = 1


@dataclass(frozen=True)
class PendingUpload:
    token: str
    raw_csv: bytes
    title: str
    filename: str
    encodings: tuple[str, ...]
    created_at: str


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def create_pending_upload(
    conn: sqlite3.Connection,
    *,
    raw_csv: bytes,
    title: str,
    filename: str,
    encodings: tuple[str, ...],
) -> str:
    token = secrets.token_urlsafe(24)
    now = _utcnow()
    with write_transaction(conn):
        conn.execute(
            "INSERT INTO pending_uploads (token, raw_csv, title, filename, encodings, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (token, raw_csv, title, filename, ",".join(encodings), _iso(now)),
        )
        _prune_expired(conn, now)
    return token


def get_pending_upload(conn: sqlite3.Connection, token: str) -> PendingUpload:
    row = conn.execute(
        "SELECT token, raw_csv, title, filename, encodings, created_at"
        " FROM pending_uploads WHERE token = ?",
        (token,),
    ).fetchone()
    if row is None:
        raise NotFoundError("该上传选择已过期或不存在，请重新上传 CSV。")
    created = datetime.fromisoformat(row["created_at"])
    if _utcnow() - created > timedelta(hours=PENDING_TTL_HOURS):
        delete_pending_upload(conn, token)
        raise NotFoundError("编码选择已超过 1 小时，请重新上传 CSV。")
    return PendingUpload(
        token=row["token"],
        raw_csv=row["raw_csv"],
        title=row["title"],
        filename=row["filename"],
        encodings=tuple(row["encodings"].split(",")) if row["encodings"] else (),
        created_at=row["created_at"],
    )


def delete_pending_upload(conn: sqlite3.Connection, token: str) -> None:
    with write_transaction(conn):
        conn.execute("DELETE FROM pending_uploads WHERE token = ?", (token,))


def _prune_expired(conn: sqlite3.Connection, now: datetime) -> None:
    cutoff = _iso(now - timedelta(hours=PENDING_TTL_HOURS))
    conn.execute("DELETE FROM pending_uploads WHERE created_at < ?", (cutoff,))


def require_encoding(pending: PendingUpload, encoding: str) -> None:
    if encoding not in pending.encodings:
        raise ValidationError("所选编码不在该文件的可用编码范围内，请重新上传。")
