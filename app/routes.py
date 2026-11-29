"""HTTP routes for the league rank-range checker."""
from __future__ import annotations

import time
from dataclasses import dataclass

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)

from . import repository
from .csv_import import fixture_rows, parse_csv
from .db import get_db
from .errors import CalculationError, ConflictError, LeagueError, NotFoundError, ValidationError
from .league import Fixture, build_table, rank_map
from .solver import calculate_best_worst

bp = Blueprint("main", __name__)


@dataclass
class FixtureView:
    fixture: Fixture
    result_key: str
    action: str  # "add" | "correct"
    home_team: str
    away_team: str


def _fixture_views(fixtures: list[Fixture]) -> list[FixtureView]:
    return [
        FixtureView(
            fixture=fixture,
            result_key=f"{fixture.home}\u0000{fixture.away}",
            action="correct" if fixture.played else "add",
            home_team=fixture.home,
            away_team=fixture.away,
        )
        for fixture in fixtures
    ]


@bp.get("/")
def index():
    conn = get_db()
    reports = repository.list_reports(conn)
    return render_template("index.html", reports=reports, max_teams=current_app.config["MAX_TEAMS"])


@bp.post("/upload")
def upload():
    upload_file = request.files.get("csv_file")
    title = request.form.get("title", "")
    if title and len(title.strip()) > 80:
        flash("赛区名称最多 80 个字符。", "error")
        return redirect(url_for("main.index"))
    if upload_file is None or not upload_file.filename:
        flash("请选择一个 CSV 文件。", "error")
        return redirect(url_for("main.index"))

    raw = upload_file.read()
    if not raw:
        flash("上传的文件为空。", "error")
        return redirect(url_for("main.index"))

    try:
        parsed = parse_csv(raw, title=title)
    except ValidationError as exc:
        return (
            render_template(
                "upload_failed.html",
                message=exc.message,
                details=exc.details,
                title=title,
            ),
            400,
        )

    conn = get_db()
    rows = [
        (home, away, hg, ag)
        for home, away, hg, ag in fixture_rows(parsed.fixtures)
    ]
    try:
        report_id, version_no = repository.create_report(
            conn,
            title=parsed.title,
            source="upload",
            fixtures=rows,
            note=upload_file.filename,
        )
    except LeagueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.index"))

    flash(
        f"已导入“{parsed.title}”，共 {len(parsed.teams)} 队 / {len(rows)} 场，"
        f"版号 v{version_no}。",
        "success",
    )
    for warning in parsed.warnings:
        flash(warning, "warning")
    return redirect(url_for("main.report_detail", report_id=report_id))


@bp.get("/reports/<int:report_id>")
def report_detail(report_id: int):
    conn = get_db()
    try:
        snapshot = repository.load_snapshot(conn, report_id)
    except NotFoundError as exc:
        abort(404, description=str(exc))

    table = build_table(snapshot.teams, snapshot.fixtures, require_complete=False)
    ranks = rank_map(table)
    latest_no = repository.get_latest_version(conn, report_id).version_no
    versions = repository.list_versions(conn, report_id)

    return render_template(
        "report.html",
        snapshot=snapshot,
        table=table,
        ranks=ranks,
        fixtures=snapshot.fixtures,
        fixture_views=_fixture_views(snapshot.fixtures),
        versions=versions,
        is_latest=snapshot.version.version_no == latest_no,
        selected_team=request.args.get("team", ""),
        preview_version=None,
    )


@bp.get("/reports/<int:report_id>/versions/<int:version_no>")
def report_version(report_id: int, version_no: int):
    conn = get_db()
    try:
        snapshot = repository.load_snapshot(conn, report_id, version_no)
        latest_no = repository.get_latest_version(conn, report_id).version_no
        versions = repository.list_versions(conn, report_id)
    except NotFoundError as exc:
        abort(404, description=str(exc))

    table = build_table(snapshot.teams, snapshot.fixtures, require_complete=False)
    return render_template(
        "report.html",
        snapshot=snapshot,
        table=table,
        ranks=rank_map(table),
        fixtures=snapshot.fixtures,
        fixture_views=_fixture_views(snapshot.fixtures),
        versions=versions,
        is_latest=version_no == latest_no,
        selected_team=request.args.get("team", ""),
        preview_version=version_no,
    )


def _parse_goal_field(name: str, label: str) -> int:
    raw = request.form.get(name, "").strip()
    if not raw.isdigit():
        raise ValidationError(f"{label}必须是非负整数。")
    value = int(raw)
    if value > 99:
        raise ValidationError(f"{label}不能超过 99。")
    return value


@bp.post("/reports/<int:report_id>/results")
def update_result(report_id: int):
    conn = get_db()
    action = request.form.get("action", "")
    home = request.form.get("home", "").strip()
    away = request.form.get("away", "").strip()
    note = request.form.get("note", "")
    expected_raw = request.form.get("expected_version", "").strip()

    if not expected_raw.isdigit():
        flash("缺少版本号，操作未生效。请刷新页面后重试。", "error")
        return redirect(url_for("main.report_detail", report_id=report_id))

    home_goals = away_goals = None
    try:
        if action != "revoke":
            home_goals = _parse_goal_field("home_goals", "主队进球")
            away_goals = _parse_goal_field("away_goals", "客队进球")
        version = repository.apply_fixture_change(
            conn,
            report_id=report_id,
            expected_version_no=int(expected_raw),
            home=home,
            away=away,
            action=action,
            home_goals=home_goals,
            away_goals=away_goals,
            note=note,
        )
    except ConflictError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.report_detail", report_id=report_id))
    except ValidationError as exc:
        flash(str(exc), "error")
        if exc.details:
            for detail in exc.details:
                flash(detail, "error")
        return redirect(url_for("main.report_detail", report_id=report_id))
    except NotFoundError as exc:
        abort(404, description=str(exc))

    labels = {"add": "补录", "correct": "更正", "revoke": "撤销"}
    if action == "revoke":
        detail = "赛果已撤销，重新记为未赛"
    else:
        detail = f"赛果 {home} {home_goals}–{away_goals} {away}"
    flash(
        f"已{labels.get(action, action)}：{home} vs {away}，{detail}。"
        f"战报现有版号 v{version.version_no}。",
        "success",
    )
    return redirect(url_for("main.report_detail", report_id=report_id))


@bp.get("/reports/<int:report_id>/calc")
def calculate(report_id: int):
    team = request.args.get("team", "").strip()
    version_raw = request.args.get("version", "").strip()
    conn = get_db()

    # Read ONE snapshot at query start; all computation below uses only this.
    read_started = time.perf_counter()
    try:
        conn.execute("BEGIN")
        try:
            report = repository.get_report(conn, report_id)
            if version_raw:
                if not version_raw.isdigit():
                    raise ValidationError("版号格式不正确。")
                version = repository.get_version(conn, report_id, int(version_raw))
            else:
                version = repository.get_latest_version(conn, report_id)
            fixtures = repository.get_fixtures(conn, version.id)
        finally:
            conn.execute("COMMIT")
    except NotFoundError as exc:
        abort(404, description=str(exc))
    except ValidationError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.report_detail", report_id=report_id))

    teams = repository.teams_from_fixtures(fixtures)
    snapshot_read_ms = int((time.perf_counter() - read_started) * 1000)
    if not team:
        flash("请先选择一支球队再计算。", "error")
        return redirect(url_for("main.report_detail", report_id=report_id))
    if team not in teams:
        flash("所选球队不在该版战报中。", "error")
        return redirect(url_for("main.report_detail", report_id=report_id))

    delay = float(current_app.config.get("CALC_DELAY_SECONDS", 0) or 0)
    if delay > 0:
        # Demo-only hook: simulates a long calculation while editors keep editing.
        time.sleep(delay)

    try:
        calculation = calculate_best_worst(
            report_id=report.id,
            report_title=report.title,
            version_no=version.version_no,
            version_created_at=version.created_at,
            teams=teams,
            fixtures=fixtures,
            team=team,
            time_limit=current_app.config["SOLVER_TIME_LIMIT"],
        )
    except CalculationError as exc:
        return (
            render_template(
                "calc_failed.html",
                message=str(exc),
                report=report,
                version=version,
                team=team,
            ),
            503,
        )
    except ValidationError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.report_detail", report_id=report_id))

    latest_after = repository.get_latest_version(conn, report_id)
    newer_version = (
        latest_after.version_no
        if latest_after.version_no > version.version_no
        else None
    )

    return render_template(
        "calculation.html",
        calc=calculation,
        report=report,
        version=version,
        snapshot_read_ms=snapshot_read_ms,
        newer_version=newer_version,
        latest_version_no=latest_after.version_no,
    )


@bp.get("/healthz")
def healthz():
    conn = get_db()
    conn.execute("SELECT 1").fetchone()
    return {"status": "ok"}


@bp.get("/demo.csv")
def demo_csv():
    from flask import Response

    from .seed import DEMO_RESULTS

    lines = ["home,away,home_goals,away_goals"]
    for (home, away), result in DEMO_RESULTS.items():
        if result is None:
            lines.append(f"{home},{away},,")
        else:
            lines.append(f"{home},{away},{result[0]},{result[1]}")
    body = "\r\n".join(lines) + "\r\n"
    return Response(
        body.encode("utf-8-sig"),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=demo-league.csv"},
    )


@bp.app_errorhandler(404)
def not_found(error):
    return (
        render_template(
            "error.html", status=404, title="找不到页面", message=getattr(error, "description", "页面不存在。")
        ),
        404,
    )


@bp.app_errorhandler(413)
def too_large(_error):
    return (
        render_template(
            "error.html",
            status=413,
            title="文件过大",
            message="上传文件超过 1 MB 限制，请精简后重试。",
        ),
        413,
    )
