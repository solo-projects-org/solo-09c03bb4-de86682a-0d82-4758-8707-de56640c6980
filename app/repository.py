"""Persistence layer.

Every state change is append-only: a new row in ``versions`` plus a full copy of
the fixture snapshot.  Old versions are never modified, which is what makes the
"calculation uses the report version from query start" guarantee easy to keep.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

from .db import write_transaction
from .errors import ConflictError, NotFoundError, ValidationError
from .league import Fixture

ACTION_LABELS = {
    "import": "导入",
    "add": "补录",
    "correct": "更正",
    "revoke": "撤销",
}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class ReportSummary:
    id: int
    title: str
    source: str
    created_at: str
    version_no: int
    version_created_at: str
    team_count: int
    fixture_count: int
    played_count: int


@dataclass(frozen=True)
class VersionInfo:
    id: int
    report_id: int
    version_no: int
    created_at: str
    action: str
    note: str

    @property
    def action_label(self) -> str:
        return ACTION_LABELS.get(self.action, self.action)


@dataclass(frozen=True)
class Report:
    id: int
    title: str
    source: str
    created_at: str


@dataclass(frozen=True)
class Snapshot:
    report: Report
    version: VersionInfo
    fixtures: list[Fixture]
    teams: list[str]

    @property
    def played_count(self) -> int:
        return sum(1 for fixture in self.fixtures if fixture.played)

    @property
    def unplayed_count(self) -> int:
        return len(self.fixtures) - self.played_count


def _teams_from_rows(rows) -> list[str]:
    teams: list[str] = []
    for row in rows:
        for name in (row["home"], row["away"]):
            if name not in teams:
                teams.append(name)
    return teams


def teams_from_fixtures(fixtures: list[Fixture]) -> list[str]:
    teams: list[str] = []
    for fixture in fixtures:
        for name in (fixture.home, fixture.away):
            if name not in teams:
                teams.append(name)
    return teams


def insert_report_rows(
    conn: sqlite3.Connection,
    *,
    title: str,
    source: str,
    fixtures: list[tuple[str, str, int | None, int | None]],
    note: str = "",
) -> tuple[int, int]:
    """Insert a report and its first version.  Caller owns the transaction."""
    now = utcnow()
    cursor = conn.execute(
        "INSERT INTO reports (title, source, created_at) VALUES (?, ?, ?)",
        (title, source, now),
    )
    report_id = int(cursor.lastrowid)
    cursor = conn.execute(
        "INSERT INTO versions (report_id, version_no, created_at, action, note)"
        " VALUES (?, 1, ?, 'import', ?)",
        (report_id, now, note),
    )
    version_id = int(cursor.lastrowid)
    conn.executemany(
        "INSERT INTO fixtures"
        " (version_id, seq, home, away, home_goals, away_goals)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [
            (version_id, index, home, away, hg, ag)
            for index, (home, away, hg, ag) in enumerate(fixtures)
        ],
    )
    return report_id, 1


def create_report(
    conn: sqlite3.Connection,
    *,
    title: str,
    source: str,
    fixtures: list[tuple[str, str, int | None, int | None]],
    note: str = "",
) -> tuple[int, int]:
    with write_transaction(conn):
        return insert_report_rows(
            conn, title=title, source=source, fixtures=fixtures, note=note
        )


def list_reports(conn: sqlite3.Connection) -> list[ReportSummary]:
    rows = conn.execute(
        """
        SELECT r.id, r.title, r.source, r.created_at,
               v.version_no, v.created_at AS version_created_at, v.id AS version_id,
               (SELECT COUNT(*) FROM (
                    SELECT home AS team FROM fixtures WHERE version_id = v.id
                    UNION
                    SELECT away AS team FROM fixtures WHERE version_id = v.id
               )) AS team_count,
               (SELECT COUNT(*) FROM fixtures WHERE version_id = v.id) AS fixture_count,
               (SELECT COUNT(*) FROM fixtures
                 WHERE version_id = v.id AND home_goals IS NOT NULL) AS played_count
        FROM reports r
        JOIN versions v ON v.id = (
            SELECT id FROM versions WHERE report_id = r.id
            ORDER BY version_no DESC LIMIT 1
        )
        ORDER BY r.id
        """
    ).fetchall()
    return [
        ReportSummary(
            id=row["id"],
            title=row["title"],
            source=row["source"],
            created_at=row["created_at"],
            version_no=row["version_no"],
            version_created_at=row["version_created_at"],
            team_count=row["team_count"],
            fixture_count=row["fixture_count"],
            played_count=row["played_count"],
        )
        for row in rows
    ]


def _report_from_row(row) -> Report:
    return Report(
        id=row["id"], title=row["title"], source=row["source"], created_at=row["created_at"]
    )


def _version_from_row(row) -> VersionInfo:
    return VersionInfo(
        id=row["id"],
        report_id=row["report_id"],
        version_no=row["version_no"],
        created_at=row["created_at"],
        action=row["action"],
        note=row["note"],
    )


def get_report(conn: sqlite3.Connection, report_id: int) -> Report:
    row = conn.execute(
        "SELECT id, title, source, created_at FROM reports WHERE id = ?", (report_id,)
    ).fetchone()
    if row is None:
        raise NotFoundError("找不到该战报。")
    return _report_from_row(row)


def get_latest_version(conn: sqlite3.Connection, report_id: int) -> VersionInfo:
    row = conn.execute(
        "SELECT id, report_id, version_no, created_at, action, note"
        " FROM versions WHERE report_id = ? ORDER BY version_no DESC LIMIT 1",
        (report_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError("该战报没有任何版本。")
    return _version_from_row(row)


def get_version(conn: sqlite3.Connection, report_id: int, version_no: int) -> VersionInfo:
    row = conn.execute(
        "SELECT id, report_id, version_no, created_at, action, note"
        " FROM versions WHERE report_id = ? AND version_no = ?",
        (report_id, version_no),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"找不到版号 v{version_no}。")
    return _version_from_row(row)


def list_versions(conn: sqlite3.Connection, report_id: int) -> list[VersionInfo]:
    rows = conn.execute(
        "SELECT id, report_id, version_no, created_at, action, note"
        " FROM versions WHERE report_id = ? ORDER BY version_no DESC",
        (report_id,),
    ).fetchall()
    return [_version_from_row(row) for row in rows]


def get_fixtures(conn: sqlite3.Connection, version_id: int) -> list[Fixture]:
    rows = conn.execute(
        "SELECT seq, home, away, home_goals, away_goals"
        " FROM fixtures WHERE version_id = ? ORDER BY seq",
        (version_id,),
    ).fetchall()
    return [
        Fixture(
            seq=row["seq"],
            home=row["home"],
            away=row["away"],
            home_goals=row["home_goals"],
            away_goals=row["away_goals"],
        )
        for row in rows
    ]


def load_snapshot(
    conn: sqlite3.Connection, report_id: int, version_no: int | None = None
) -> Snapshot:
    """Read one consistent snapshot (a single read transaction)."""
    conn.execute("BEGIN")
    try:
        report = get_report(conn, report_id)
        if version_no is None:
            version = get_latest_version(conn, report_id)
        else:
            version = get_version(conn, report_id, version_no)
        fixtures = get_fixtures(conn, version.id)
    finally:
        conn.execute("COMMIT")
    teams = _teams_from_rows(
        [{"home": f.home, "away": f.away} for f in fixtures]
    )
    return Snapshot(report=report, version=version, fixtures=fixtures, teams=teams)


def find_fixture(fixtures: list[Fixture], home: str, away: str) -> Fixture:
    for fixture in fixtures:
        if fixture.home == home and fixture.away == away:
            return fixture
    raise NotFoundError(f"战报中没有 {home} vs {away} 这场对阵。")


def apply_fixture_change(
    conn: sqlite3.Connection,
    *,
    report_id: int,
    expected_version_no: int,
    home: str,
    away: str,
    action: str,
    home_goals: int | None = None,
    away_goals: int | None = None,
    note: str = "",
) -> VersionInfo:
    """Create a new version with one fixture added / corrected / revoked.

    Any failure raises before COMMIT, so the previous version remains the
    latest one, untouched.
    """
    if action not in {"add", "correct", "revoke"}:
        raise ValidationError("未知的赛果操作。")
    note = (note or "").strip()
    if len(note) > 200:
        raise ValidationError("备注最多 200 个字符。")

    with write_transaction(conn):
        get_report(conn, report_id)
        current = get_latest_version(conn, report_id)
        if current.version_no != expected_version_no:
            raise ConflictError(
                f"战报已被他人更新（当前为 v{current.version_no}，你提交的是 "
                f"v{expected_version_no}）。本次操作未生效，原战报保持不变，请刷新后重试。"
            )

        fixtures = get_fixtures(conn, current.id)
        target = find_fixture(fixtures, home, away)

        if action == "add":
            if target.played:
                raise ValidationError("该场已有赛果，请使用“更正”。本次操作未生效。")
            if home_goals is None or away_goals is None:
                raise ValidationError("补录赛果需要同时填写主队和客队进球。")
        elif action == "correct":
            if not target.played:
                raise ValidationError("该场尚无赛果，请使用“补录”。本次操作未生效。")
            if home_goals is None or away_goals is None:
                raise ValidationError("更正赛果需要同时填写主队和客队进球。")
        else:  # revoke
            if not target.played:
                raise ValidationError("该场本来就没有赛果，无需撤销。本次操作未生效。")
            home_goals = None
            away_goals = None

        if home_goals is not None:
            if not (0 <= home_goals <= 99 and 0 <= away_goals <= 99):
                raise ValidationError("进球数必须是 0 到 99 之间的整数。")

        next_no = current.version_no + 1
        now = utcnow()
        cursor = conn.execute(
            "INSERT INTO versions (report_id, version_no, created_at, action, note)"
            " VALUES (?, ?, ?, ?, ?)",
            (report_id, next_no, now, action, note),
        )
        new_version_id = int(cursor.lastrowid)
        conn.executemany(
            "INSERT INTO fixtures"
            " (version_id, seq, home, away, home_goals, away_goals)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    new_version_id,
                    fixture.seq,
                    fixture.home,
                    fixture.away,
                    home_goals
                    if fixture.key == (home, away)
                    else fixture.home_goals,
                    away_goals
                    if fixture.key == (home, away)
                    else fixture.away_goals,
                )
                for fixture in fixtures
            ],
        )
        return VersionInfo(
            id=new_version_id,
            report_id=report_id,
            version_no=next_no,
            created_at=now,
            action=action,
            note=note,
        )
