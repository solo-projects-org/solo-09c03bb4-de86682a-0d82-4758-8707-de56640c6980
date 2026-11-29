"""Web flow tests: upload, revisions, conflicts, revoke and snapshot semantics."""
from __future__ import annotations

import io
import itertools
import threading
import time

from app.db import get_db
from tests.conftest import csv_bytes


def all_unplayed(n=4):
    teams = [f"T{i}" for i in range(n)]
    return [(a, b, None, None) for a, b in itertools.combinations(teams, 2)]


def upload(client, csrf, rows, title="测试赛区", header=True):
    data = {
        "title": title,
        "csv_file": (io.BytesIO(csv_bytes(rows, header=header)), "fixtures.csv"),
    }
    return csrf("/upload", data, content_type="multipart/form-data")


def latest_version(app, report_id=1):
    with app.app_context():
        conn = get_db()
        return conn.execute(
            "SELECT MAX(version_no) AS v FROM versions WHERE report_id = ?", (report_id,)
        ).fetchone()["v"]


def test_home_lists_seeded_demo(demo_app):
    body = demo_app.test_client().get("/").get_data(as_text=True)
    assert "示例赛区" in body
    assert "8 队" in body


def test_demo_csv_download_matches_import(client, csrf):
    response = client.get("/demo.csv")
    assert response.status_code == 200
    assert response.data.startswith(b"\xef\xbb\xbf")
    from app.csv_import import parse_csv

    parsed = parse_csv(response.data, title="demo")
    assert len(parsed.teams) == 8
    assert len(parsed.fixtures) == 28


def test_upload_creates_v1_and_bad_upload_writes_nothing(client, csrf, app):
    response = upload(client, csrf, all_unplayed(4), title="新赛区")
    assert response.status_code == 302
    assert latest_version(app) == 1
    with app.app_context():
        conn = get_db()
        assert conn.execute("SELECT COUNT(*) AS n FROM reports").fetchone()["n"] == 1

    before = latest_version(app)
    bad = csrf(
        "/upload",
        {"title": "坏文件", "csv_file": (io.BytesIO(b"home,away,home_goals,away_goals\nA,B,1,\n"), "bad.csv")},
        content_type="multipart/form-data",
    )
    assert bad.status_code == 400
    assert "导入失败" in bad.get_data(as_text=True)
    assert latest_version(app) == before
    with app.app_context():
        conn = get_db()
        assert conn.execute("SELECT COUNT(*) AS n FROM reports").fetchone()["n"] == 1


def test_add_correct_revoke_flow(client, csrf, app):
    upload(client, csrf, all_unplayed(4), title="流程赛区")
    report_url = "/reports/1"
    with app.app_context():
        conn = get_db()
        version = conn.execute("SELECT MAX(version_no) AS v FROM versions").fetchone()["v"]

    response = csrf(
        "/reports/1/results",
        {
            "expected_version": version,
            "home": "T0",
            "away": "T1",
            "action": "add",
            "home_goals": "2",
            "away_goals": "0",
        },
        follow_redirects=True,
    )
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "已补录" in body
    assert "v2" in body
    assert latest_version(app) == 2

    # Correct it.
    csrf(
        "/reports/1/results",
        {
            "expected_version": 2,
            "home": "T0",
            "away": "T1",
            "action": "correct",
            "home_goals": "0",
            "away_goals": "3",
        },
    )
    assert latest_version(app) == 3

    # Revoke it.
    csrf(
        "/reports/1/results",
        {"expected_version": 3, "home": "T0", "away": "T1", "action": "revoke"},
    )
    assert latest_version(app) == 4
    body = client.get(report_url).get_data(as_text=True)
    assert "未赛" in body

    # Every version is retained.
    with app.app_context():
        conn = get_db()
        actions = [row["action"] for row in conn.execute(
            "SELECT action FROM versions WHERE report_id = 1 ORDER BY version_no"
        )]
    assert actions == ["import", "add", "correct", "revoke"]


def test_stale_edit_is_rejected_and_original_report_kept(client, csrf, app):
    upload(client, csrf, all_unplayed(4), title="冲突赛区")
    base = {  # v2
        "expected_version": 1,
        "home": "T0",
        "away": "T1",
        "action": "add",
        "home_goals": "1",
        "away_goals": "0",
    }
    csrf("/reports/1/results", base)
    assert latest_version(app) == 2

    # Replay the same stale v1 form: must be refused and leave v2 untouched.
    response = csrf(
        "/reports/1/results",
        {**base, "home_goals": "5", "away_goals": "5"},
        follow_redirects=True,
    )
    body = response.get_data(as_text=True)
    assert "已被他人更新" in body
    assert latest_version(app) == 2
    with app.app_context():
        conn = get_db()
        version_id = conn.execute(
            "SELECT id FROM versions WHERE report_id = 1 AND version_no = 2"
        ).fetchone()["id"]
        row = conn.execute(
            "SELECT home_goals, away_goals FROM fixtures"
            " WHERE version_id = ? AND home = 'T0' AND away = 'T1'",
            (version_id,),
        ).fetchone()
    assert (row["home_goals"], row["away_goals"]) == (1, 0)


def test_invalid_actions_keep_report_unchanged(client, csrf, app):
    upload(client, csrf, all_unplayed(4), title="非法操作")
    # Correct a match that has no result.
    csrf(
        "/reports/1/results",
        {
            "expected_version": 1,
            "home": "T0",
            "away": "T1",
            "action": "correct",
            "home_goals": "1",
            "away_goals": "0",
        },
    )
    assert latest_version(app) == 1
    # Revoke a match that has no result.
    csrf(
        "/reports/1/results",
        {"expected_version": 1, "home": "T0", "away": "T1", "action": "revoke"},
    )
    assert latest_version(app) == 1
    # Unknown fixture.
    csrf(
        "/reports/1/results",
        {
            "expected_version": 1,
            "home": "T0",
            "away": "ZZ",
            "action": "add",
            "home_goals": "1",
            "away_goals": "0",
        },
    )
    assert latest_version(app) == 1
    # Half-filled submit is rejected by the form parser.
    csrf(
        "/reports/1/results",
        {
            "expected_version": 1,
            "home": "T0",
            "away": "T1",
            "action": "add",
            "home_goals": "x",
            "away_goals": "0",
        },
    )
    assert latest_version(app) == 1


def test_calc_page_states_version_and_scenarios(client, csrf):
    upload(client, csrf, all_unplayed(4), title="计算赛区")
    body = client.get("/reports/1/calc?team=T0").get_data(as_text=True)
    assert "v1" in body
    assert "第 1 – 第 4 名" in body
    # All six pending matches are listed in each scenario.
    assert body.count('class="num">') >= 12
    assert body.count("<td>T0</td>") >= 2


def test_calc_requires_valid_team(client, csrf):
    upload(client, csrf, all_unplayed(4), title="校验赛区")
    response = client.get("/reports/1/calc?team=NOPE", follow_redirects=True)
    assert "不在该版战报中" in response.get_data(as_text=True)


def test_calc_uses_snapshot_and_reports_newer_version(app):
    with app.test_client() as client:
        client.get("/")
        with client.session_transaction() as session:
            token = session["csrf_token"]
        client.post(
            "/upload",
            data={"title": "快照赛区",
                  "csv_file": (io.BytesIO(csv_bytes(all_unplayed(4))), "a.csv"),
                  "csrf_token": token},
            content_type="multipart/form-data",
        )

    app.config["CALC_DELAY_SECONDS"] = 1.5
    result = {}

    def run_calc():
        with app.test_client() as calc_client:
            result["body"] = calc_client.get("/reports/1/calc?team=T0").get_data(as_text=True)

    thread = threading.Thread(target=run_calc)
    thread.start()
    time.sleep(0.4)

    with app.test_client() as edit_client:
        edit_client.get("/")
        with edit_client.session_transaction() as session:
            token = session["csrf_token"]
        edit_client.post(
            "/reports/1/results",
            data={
                "csrf_token": token,
                "expected_version": 1,
                "home": "T0",
                "away": "T1",
                "action": "add",
                "home_goals": "0",
                "away_goals": "1",
            },
        )
    thread.join()
    app.config["CALC_DELAY_SECONDS"] = 0

    body = result["body"]
    assert "依据战报 <b>v1</b>" in body
    assert "计算期间战报已更新到 <b>v2</b>" in body
    # v2 result must not leak into the calculation: the page attributes v1.
    with app.app_context():
        conn = get_db()
        assert conn.execute(
            "SELECT MAX(version_no) AS v FROM versions WHERE report_id = 1"
        ).fetchone()["v"] == 2


def test_history_version_is_read_only(client, csrf):
    upload(client, csrf, all_unplayed(4), title="历史赛区")
    csrf("/reports/1/results", {
        "expected_version": 1, "home": "T0", "away": "T1",
        "action": "add", "home_goals": "1", "away_goals": "0",
    })
    body = client.get("/reports/1/versions/1").get_data(as_text=True)
    assert "历史版本，只读" in body
    assert "历史版本不可修改" in body


def test_csrf_is_enforced(client):
    response = client.post("/reports/1/results", data={"action": "revoke"})
    assert response.status_code == 400


def test_solver_failure_keeps_report_untouched(client, csrf, app, monkeypatch):
    from app.errors import CalculationError

    upload(client, csrf, all_unplayed(4), title="求解失败赛区")

    def fail(**_kwargs):
        raise CalculationError("求解器未能在 20 秒内完成（状态 UNKNOWN）")

    monkeypatch.setattr("app.routes.calculate_best_worst", fail)
    response = client.get("/reports/1/calc?team=T0")
    body = response.get_data(as_text=True)
    assert response.status_code == 503
    import re
    text = re.sub(r"<[^>]+>", " ", body)
    text = re.sub(r"\s+", " ", text)
    assert "求解器未能在 20 秒内完成" in text
    assert "没有发生任何改动" in text
    assert latest_version(app) == 1


def test_demo_calc_on_seeded_data(demo_app):
    c = demo_app.test_client()
    body = c.get("/reports/1/calc?team=河洛青年").get_data(as_text=True)
    assert "河洛青年：第 1 – 第 3 名" in body
    body = c.get("/reports/1/calc?team=东港海风").get_data(as_text=True)
    assert "东港海风：第 2 – 第 8 名" in body
