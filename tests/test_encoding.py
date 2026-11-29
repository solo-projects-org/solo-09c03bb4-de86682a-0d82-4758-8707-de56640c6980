"""Tests for ambiguous-encoding uploads and GB18030 team-name corrections."""
from __future__ import annotations

import io
import re

import pytest

from app.csv_import import (
    ENCODING_LABELS,
    build_rename_plan,
    fixtures_differ,
    parse_csv,
    parse_csv_candidates,
)
from app.demo_ambiguous import build_ambiguous_csv, gb_teams, utf8_teams
from app.db import get_db
from app.league import FixtureInput


@pytest.fixture()
def ambiguous_raw():
    return build_ambiguous_csv()


def _post_upload(client, csrf, raw, title="赛区"):
    return csrf(
        "/upload",
        {"title": title, "csv_file": (io.BytesIO(raw), "ambiguous.csv")},
        content_type="multipart/form-data",
    )


def _choose(client, csrf, choice_page, encoding):
    token = re.search(
        r'name="token" value="([^"]+)"', choice_page.get_data(as_text=True)
    ).group(1)
    return csrf(
        "/upload/confirm",
        {"token": token, "encoding": encoding, "title": "赛区"},
        follow_redirects=True,
    )


def _names(conn, version_id):
    rows = conn.execute(
        "SELECT home, away FROM fixtures WHERE version_id = ?", (version_id,)
    ).fetchall()
    return {name for row in rows for name in (row["home"], row["away"])}


# ---------------------------------------------------------------------------
# Parser-level behaviour
# ---------------------------------------------------------------------------


def test_ambiguous_file_yields_two_candidates(ambiguous_raw):
    candidates = parse_csv_candidates(ambiguous_raw)
    assert [c.encoding for c in candidates] == ["utf-8", "gb18030"]
    by_enc = {c.encoding: c for c in candidates}
    assert by_enc["gb18030"].parsed.teams == gb_teams()
    assert by_enc["utf-8"].parsed.teams == utf8_teams()
    assert fixtures_differ(
        by_enc["utf-8"].parsed.fixtures, by_enc["gb18030"].parsed.fixtures
    )
    # Both readings carry identical scores on every row.
    for utf_fixture, gb_fixture in zip(
        by_enc["utf-8"].parsed.fixtures, by_enc["gb18030"].parsed.fixtures
    ):
        assert (utf_fixture.home_goals, utf_fixture.away_goals) == (
            gb_fixture.home_goals,
            gb_fixture.away_goals,
        )


def test_auto_detect_prefers_utf8_for_legacy_one_step(ambiguous_raw):
    parsed = parse_csv(ambiguous_raw)
    assert parsed.encoding == "utf-8"
    assert parsed.teams == utf8_teams()


def test_explicit_encoding_returns_requested_reading(ambiguous_raw):
    parsed = parse_csv(ambiguous_raw, encoding="gb18030")
    assert parsed.teams == gb_teams()


def test_gb_only_file_has_single_candidate():
    raw = "主队,客队,主队进球,客队进球\n甲,乙,1,0\n甲,丙,,\n乙,丙,,\n".encode("gb18030")
    candidates = parse_csv_candidates(raw)
    assert [c.encoding for c in candidates] == ["gb18030"]
    assert candidates[0].parsed.teams == ["甲", "乙", "丙"]


def test_build_rename_plan_detects_score_mismatch():
    wrong = [FixtureInput("A", "B", 1, 0), FixtureInput("A", "C", None, None)]
    good = [FixtureInput("甲", "乙", 2, 0), FixtureInput("甲", "丙", None, None)]
    plan = build_rename_plan(wrong, good)
    assert not plan.ok
    assert any("比分不一致" in err for err in plan.errors)
    assert plan.mapping == {"A": "甲", "B": "乙", "C": "丙"}


def test_build_rename_plan_detects_non_bijective_names():
    # Same wrong name mapping to two different correct names.
    wrong = [FixtureInput("A", "B", 1, 0), FixtureInput("A", "C", None, None)]
    good = [FixtureInput("甲", "乙", 1, 0), FixtureInput("丙", "丁", None, None)]
    plan = build_rename_plan(wrong, good)
    assert not plan.ok
    assert any("一一对应" in err for err in plan.errors)


def test_build_rename_plan_happy_path():
    wrong = [FixtureInput("A", "B", 1, 0), FixtureInput("A", "C", None, None)]
    good = [FixtureInput("甲", "乙", 1, 0), FixtureInput("甲", "丙", None, None)]
    plan = build_rename_plan(wrong, good)
    assert plan.ok
    assert plan.mapping == {"A": "甲", "B": "乙", "C": "丙"}


# ---------------------------------------------------------------------------
# Upload flow with the encoding choice page
# ---------------------------------------------------------------------------


def test_ambiguous_upload_asks_for_choice_and_writes_nothing(
    client, csrf, app, ambiguous_raw
):
    response = _post_upload(client, csrf, ambiguous_raw)
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "两种有效读法" in body
    for label in ENCODING_LABELS.values():
        assert label in body
    # Both team-name sets are shown.
    for name in gb_teams() + utf8_teams():
        assert name in body
    with app.app_context():
        conn = get_db()
        assert conn.execute("SELECT COUNT(*) AS n FROM reports").fetchone()["n"] == 0
        assert conn.execute("SELECT COUNT(*) AS n FROM pending_uploads").fetchone()["n"] == 1


def test_confirm_gb18030_imports_correct_names(client, csrf, app, ambiguous_raw):
    page = _post_upload(client, csrf, ambiguous_raw)
    response = _choose(client, csrf, page, "gb18030")
    assert "已按 GB18030 导入" in response.get_data(as_text=True)
    with app.app_context():
        conn = get_db()
        assert _names(conn, 1) == set(gb_teams())
        assert conn.execute("SELECT COUNT(*) AS n FROM pending_uploads").fetchone()["n"] == 0


def test_confirm_utf8_imports_mojibake_names(client, csrf, app, ambiguous_raw):
    page = _post_upload(client, csrf, ambiguous_raw)
    _choose(client, csrf, page, "utf-8")
    with app.app_context():
        assert _names(get_db(), 1) == set(utf8_teams())


def test_confirm_rejects_unknown_encoding(client, csrf, ambiguous_raw):
    page = _post_upload(client, csrf, ambiguous_raw)
    token = re.search(
        r'name="token" value="([^"]+)"', page.get_data(as_text=True)
    ).group(1)
    response = csrf(
        "/upload/confirm",
        {"token": token, "encoding": "shift-jis", "title": "赛区"},
    )
    assert response.status_code == 400


def test_confirm_with_unknown_token_fails(client, csrf):
    response = csrf(
        "/upload/confirm",
        {"token": "does-not-exist", "encoding": "utf-8", "title": "赛区"},
    )
    assert response.status_code == 400
    assert "重新上传" in response.get_data(as_text=True)


def test_single_encoding_upload_stays_one_step(client, csrf, app):
    raw = "主队,客队,主队进球,客队进球\n甲,乙,1,0\n甲,丙,,\n乙,丙,,\n".encode("gb18030")
    response = _post_upload(client, csrf, raw)
    assert response.status_code == 302  # direct import, no choice page
    with app.app_context():
        assert _names(get_db(), 1) == {"甲", "乙", "丙"}


# ---------------------------------------------------------------------------
# Encoding fix for an already-misnamed report
# ---------------------------------------------------------------------------


def _misnamed_report(client, csrf, ambiguous_raw):
    page = _post_upload(client, csrf, ambiguous_raw)
    _choose(client, csrf, page, "utf-8")


def test_encoding_fix_renames_all_versions_without_new_version(
    client, csrf, app, ambiguous_raw
):
    _misnamed_report(client, csrf, ambiguous_raw)
    # Make an edit first so two versions exist; it must survive the correction.
    csrf(
        "/reports/1/results",
        {
            "expected_version": 1,
            "home": utf8_teams()[0],
            "away": utf8_teams()[2],
            "action": "add",
            "home_goals": "4",
            "away_goals": "1",
        },
    )
    with app.app_context():
        before = [
            tuple(row)
            for row in get_db().execute(
                "SELECT seq, home, away, home_goals, away_goals FROM fixtures"
                " WHERE version_id = 1 ORDER BY seq"
            )
        ]

    response = csrf(
        "/reports/1/encoding-fix",
        {"csv_file": (io.BytesIO(ambiguous_raw), "original.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    body = response.get_data(as_text=True)
    assert "已按 GB18030 修正" in body
    assert "版号仍为 v2" in body

    with app.app_context():
        conn = get_db()
        # No extra version created.
        assert (
            conn.execute(
                "SELECT MAX(version_no) AS v FROM versions WHERE report_id = 1"
            ).fetchone()["v"]
            == 2
        )
        # Every version carries GB18030 names.
        assert _names(conn, 1) == set(gb_teams())
        assert _names(conn, 2) == set(gb_teams())
        # v1 scores and played/unplayed states are preserved row for row.
        after = [
            tuple(row)
            for row in conn.execute(
                "SELECT seq, home, away, home_goals, away_goals FROM fixtures"
                " WHERE version_id = 1 ORDER BY seq"
            )
        ]
        for old_row, new_row in zip(before, after):
            assert old_row[0] == new_row[0]  # seq
            assert old_row[3:] == new_row[3:]  # score / unplayed
        # The later edit is preserved under the renamed teams.
        edited = conn.execute(
            "SELECT home_goals, away_goals FROM fixtures WHERE version_id = 2"
            " AND home = ? AND away = ?",
            (gb_teams()[0], gb_teams()[2]),
        ).fetchone()
        assert tuple(edited) == (4, 1)
        # Rename audit recorded.
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM team_renames WHERE report_id = 1"
            ).fetchone()["n"]
            == 4
        )


def test_encoding_fix_failure_keeps_original_report(
    client, csrf, app, ambiguous_raw
):
    _misnamed_report(client, csrf, ambiguous_raw)
    tampered = ambiguous_raw.replace(b"2,0", b"2,1", 1)
    response = csrf(
        "/reports/1/encoding-fix",
        {"csv_file": (io.BytesIO(tampered), "tampered.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    body = response.get_data(as_text=True)
    assert "已保留原战报" in body
    with app.app_context():
        conn = get_db()
        assert _names(conn, 1) == set(utf8_teams())  # still mojibake
        assert (
            conn.execute(
                "SELECT MAX(version_no) AS v FROM versions WHERE report_id = 1"
            ).fetchone()["v"]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM team_renames WHERE report_id = 1"
            ).fetchone()["n"]
            == 0
        )


def test_encoding_fix_requires_both_readings(client, csrf):
    # A plain UTF-8-only CSV cannot be used for the correction.
    utf8_only = (
        "home,away,home_goals,away_goals\n"
        "红队,蓝队,1,0\n红队,绿队,,\n蓝队,绿队,,\n"
    ).encode("utf-8")
    # Need an existing report first.
    raw = build_ambiguous_csv()
    page = _post_upload(client, csrf, raw)
    _choose(client, csrf, page, "utf-8")
    response = csrf(
        "/reports/1/encoding-fix",
        {"csv_file": (io.BytesIO(utf8_only), "utf8-only.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert "原战报已保留" in response.get_data(as_text=True)


def test_stale_form_with_old_names_routes_to_same_fixture(
    client, csrf, app, ambiguous_raw
):
    _misnamed_report(client, csrf, ambiguous_raw)
    # Correct the names.
    csrf(
        "/reports/1/encoding-fix",
        {"csv_file": (io.BytesIO(ambiguous_raw), "original.csv")},
        content_type="multipart/form-data",
    )
    # A form opened before the fix still submits mojibake names + current version.
    response = csrf(
        "/reports/1/results",
        {
            "expected_version": 1,
            "home": utf8_teams()[1],
            "away": utf8_teams()[3],
            "action": "add",
            "home_goals": "2",
            "away_goals": "2",
        },
        follow_redirects=True,
    )
    body = response.get_data(as_text=True)
    assert "已按修正记录对应到本场" in body
    with app.app_context():
        conn = get_db()
        row = conn.execute(
            "SELECT home_goals, away_goals FROM fixtures f JOIN versions v"
            " ON f.version_id = v.id WHERE v.report_id = 1 AND v.version_no = 2"
            " AND f.home = ? AND f.away = ?",
            (gb_teams()[1], gb_teams()[3]),
        ).fetchone()
        assert tuple(row) == (2, 2)


def test_encoding_fix_does_not_bypass_version_conflict(
    client, csrf, ambiguous_raw
):
    _misnamed_report(client, csrf, ambiguous_raw)
    csrf(
        "/reports/1/encoding-fix",
        {"csv_file": (io.BytesIO(ambiguous_raw), "original.csv")},
        content_type="multipart/form-data",
    )
    # Advance to v2, then replay a stale v1 form.
    csrf(
        "/reports/1/results",
        {
            "expected_version": 1,
            "home": gb_teams()[0],
            "away": gb_teams()[2],
            "action": "add",
            "home_goals": "1",
            "away_goals": "0",
        },
    )
    response = csrf(
        "/reports/1/results",
        {
            "expected_version": 1,
            "home": utf8_teams()[0],
            "away": utf8_teams()[2],
            "action": "correct",
            "home_goals": "9",
            "away_goals": "9",
        },
        follow_redirects=True,
    )
    assert "已被他人更新" in response.get_data(as_text=True)


def test_demo_gb18030_route_serves_ambiguous_bytes(client):
    response = client.get("/demo-gb18030.csv")
    assert response.status_code == 200
    assert response.data == build_ambiguous_csv()
    # The served bytes genuinely decode both ways to different team names.
    assert response.data.decode("gb18030") != response.data.decode("utf-8")


def test_identical_readings_skip_choice_page(client, csrf, app):
    # Pure-ASCII content decodes to the same table under both encodings, so the
    # ambiguity is not user-visible and the upload must stay one step.
    raw = (
        "home,away,home_goals,away_goals\n"
        "Alpha,Beta,1,0\nAlpha,Gamma,,\nBeta,Gamma,,\n"
    ).encode("ascii")
    response = _post_upload(client, csrf, raw)
    assert response.status_code == 302
    with app.app_context():
        assert _names(get_db(), 1) == {"Alpha", "Beta", "Gamma"}


def test_chained_rename_resolves_original_names(app):
    from app import repository

    with app.app_context():
        conn = get_db()
        report_id, _ = repository.create_report(
            conn,
            title="chained",
            source="upload",
            fixtures=[
                ("A", "B", 1, 0),
                ("A", "C", None, None),
                ("B", "C", None, None),
            ],
        )
        repository.rename_teams(
            conn, report_id=report_id, mapping={"A": "甲", "B": "乙", "C": "丙"}
        )
        repository.rename_teams(
            conn, report_id=report_id, mapping={"甲": "Alpha", "丙": "Gamma"}
        )
        # The original stale name resolves through both corrections.
        assert repository.resolve_team_name(conn, report_id, "A") == "Alpha"
        assert repository.resolve_team_name(conn, report_id, "B") == "乙"
        assert repository.resolve_team_name(conn, report_id, "C") == "Gamma"
        rows = conn.execute(
            "SELECT home, away FROM fixtures WHERE version_id = 1"
        ).fetchall()
        names = {name for row in rows for name in (row["home"], row["away"])}
        assert names == {"Alpha", "乙", "Gamma"}
