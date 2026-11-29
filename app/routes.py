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

from . import pending, repository
from .csv_import import (
    ENCODING_LABELS,
    build_rename_plan,
    fixture_rows,
    fixtures_differ,
    parse_csv_candidates,
)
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

    conn = get_db()
    try:
        candidates = parse_csv_candidates(raw, title=title)
    except ValidationError as exc:
        return _render_upload_failed(title, exc.message, exc.details)
    if not candidates:
        return _render_upload_failed(
            title, "文件不是有效的 UTF-8 或 GB18030 文本，请另存为 UTF-8 后重试。", []
        )

    # One usable reading -> keep the historical one-step import.  Two candidates
    # that decode to the same fixture table are also unambiguous.
    if len(candidates) == 1 or not fixtures_differ(
        candidates[0].parsed.fixtures, candidates[-1].parsed.fixtures
    ):
        chosen = candidates[0]
        return _import_candidate(conn, chosen, title, upload_file.filename)

    # Both encodings validate and disagree: let the editor choose. Nothing is
    # written to the report tables until the confirmation step.
    token = pending.create_pending_upload(
        conn,
        raw_csv=raw,
        title=title,
        filename=upload_file.filename,
        encodings=tuple(candidate.encoding for candidate in candidates),
    )
    return render_template(
        "encoding_choice.html",
        token=token,
        candidates=candidates,
        title=title,
        filename=upload_file.filename,
        encoding_labels=ENCODING_LABELS,
    )


def _render_upload_failed(title: str, message: str, details: list[str]):
    return (
        render_template(
            "upload_failed.html",
            message=message,
            details=details,
            title=title,
        ),
        400,
    )


def _import_candidate(conn, candidate, title: str, filename: str):
    parsed = candidate.parsed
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
            note=f"{filename}（{candidate.label}）",
        )
    except LeagueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.index"))

    flash(
        f"已按 {candidate.label} 导入“{parsed.title}”，共 {len(parsed.teams)} 队 / "
        f"{len(rows)} 场，版号 v{version_no}。",
        "success",
    )
    for warning in parsed.warnings:
        flash(warning, "warning")
    return redirect(url_for("main.report_detail", report_id=report_id))


@bp.post("/upload/confirm")
def upload_confirm():
    token = request.form.get("token", "").strip()
    encoding = request.form.get("encoding", "").strip()
    conn = get_db()
    failure_message = ""
    failure_details: list[str] = []
    try:
        item = pending.get_pending_upload(conn, token)
        pending.require_encoding(item, encoding)
        # Re-parse from the parked bytes: the confirmation must be self-validating.
        candidate = next(
            (c for c in parse_csv_candidates(item.raw_csv, title=item.title)
             if c.encoding == encoding),
            None,
        )
        if candidate is None:
            raise ValidationError("所选编码已无法通过校验，请重新上传 CSV。")
    except ValidationError as exc:
        failure_message, failure_details = exc.message, exc.details
    except NotFoundError as exc:
        failure_message = str(exc)
    if failure_message:
        return (
            render_template(
                "upload_failed.html",
                message=failure_message,
                details=failure_details,
                title=request.form.get("title", ""),
            ),
            400,
        )

    response = _import_candidate(conn, candidate, item.title, item.filename)
    pending.delete_pending_upload(conn, token)
    return response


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
    rename_rows = conn.execute(
        "SELECT old_name, new_name, created_at FROM team_renames"
        " WHERE report_id = ? ORDER BY id DESC",
        (report_id,),
    ).fetchall()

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
        rename_rows=rename_rows,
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
        rename_rows=conn.execute(
            "SELECT old_name, new_name, created_at FROM team_renames"
            " WHERE report_id = ? ORDER BY id DESC",
            (report_id,),
        ).fetchall(),
    )


def _parse_goal_field(name: str, label: str) -> int:
    raw = request.form.get(name, "").strip()
    if not raw.isdigit():
        raise ValidationError(f"{label}必须是非负整数。")
    value = int(raw)
    if value > 99:
        raise ValidationError(f"{label}不能超过 99。")
    return value


@bp.post("/reports/<int:report_id>/encoding-fix")
def encoding_fix(report_id: int):
    """Correct team names of a GB18030 report that was misread as UTF-8.

    The editor re-uploads the original CSV.  Its UTF-8 reading must reproduce
    the stored first version match-for-match (same home / away names and same
    score on every row); the GB18030 reading supplies the correct names.  On
    success every version is renamed in place with scores and played / unplayed
    states preserved.  Any check failure keeps the original report untouched.
    """
    upload_file = request.files.get("csv_file")
    if upload_file is None or not upload_file.filename:
        flash("请选择原始 CSV 文件后再修正。", "error")
        return redirect(url_for("main.report_detail", report_id=report_id))
    raw = upload_file.read()
    if not raw:
        flash("上传的文件为空。", "error")
        return redirect(url_for("main.report_detail", report_id=report_id))

    conn = get_db()
    try:
        snapshot = repository.load_snapshot(conn, report_id, version_no=1)
    except NotFoundError as exc:
        abort(404, description=str(exc))

    try:
        candidates = {c.encoding: c for c in parse_csv_candidates(raw)}
        if "utf-8" not in candidates or "gb18030" not in candidates:
            raise ValidationError(
                "原 CSV 必须同时能按 UTF-8 和 GB18030 读出并通过整表校验，"
                "无法用于修正编码。原战报已保留。"
            )
        utf8_candidate = candidates["utf-8"]
        gb_candidate = candidates["gb18030"]
        if not fixtures_differ(utf8_candidate.parsed.fixtures, gb_candidate.parsed.fixtures):
            raise ValidationError(
                "两种编码读出的队名完全相同，没有需要修正的错名。原战报已保留。"
            )

        # 1) The UTF-8 reading must match the stored v1 match-for-match.  Both
        #    lists keep the original CSV row order (fixture_rows re-sorts, so it
        #    is deliberately not used for the row-by-row comparison).
        stored_rows = [
            (f.home, f.away, f.home_goals, f.away_goals)
            for f in snapshot.fixtures
        ]
        utf8_rows = [
            (f.home, f.away, f.home_goals, f.away_goals)
            for f in utf8_candidate.parsed.fixtures
        ]
        if len(utf8_rows) != len(stored_rows):
            raise ValidationError(
                f"原表有 {len(stored_rows)} 场，CSV（UTF-8）有 {len(utf8_rows)} 场，"
                "场次不一致，无法核对。原战报已保留。"
            )
        mismatches: list[str] = []
        for index, (stored, uploaded) in enumerate(zip(stored_rows, utf8_rows), start=1):
            if stored != uploaded:
                mismatches.append(
                    f"第 {index} 场不一致：原表 {stored[0]} vs {stored[1]} "
                    f"{stored[2]}–{stored[3]}，CSV {uploaded[0]} vs {uploaded[1]} "
                    f"{uploaded[2]}–{uploaded[3]}。"
                )
                if len(mismatches) >= 8:
                    break
        if mismatches:
            raise ValidationError(
                "按 UTF-8 读出的主客队和比分未能与首版逐场吻合，已保留原战报。",
                mismatches,
            )

        # 2) Same scores per row; UTF-8 names map one-to-one onto GB18030 names.
        plan = build_rename_plan(
            utf8_candidate.parsed.fixtures, gb_candidate.parsed.fixtures
        )
        if not plan.ok:
            raise ValidationError(
                "两种编码的队名无法一一对应或比分不一致，已保留原战报。",
                list(plan.errors),
            )
        # Drop identity entries (a name that is identical under both encodings).
        mapping = {old: new for old, new in plan.mapping.items() if old != new}
        if not mapping:
            raise ValidationError(
                "两种编码读出的队名完全相同，没有需要修正的错名。原战报已保留。"
            )

        result = repository.rename_teams(
            conn,
            report_id=report_id,
            mapping=mapping,
            note=f"按 GB18030 修正队名（来源 {upload_file.filename}）",
        )
    except ValidationError as exc:
        for detail in [exc.message, *exc.details]:
            flash(detail, "error")
        return redirect(url_for("main.report_detail", report_id=report_id))

    renamed = "、".join(f"{old} → {new}" for old, new in result.mapping.items())
    flash(
        f"已按 GB18030 修正 {len(result.mapping)} 个队名（{renamed}），"
        f"覆盖全部 {result.version_count} 个版本；各版比分与未赛状态保持不变，"
        f"当前版号仍为 v{result.latest_version_no}。",
        "success",
    )
    return redirect(url_for("main.report_detail", report_id=report_id))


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
        # Re-read the (possibly renamed) current names so the confirmation
        # names the match the score was actually written to.
        current_home = repository.resolve_team_name(conn, report_id, home)
        current_away = repository.resolve_team_name(conn, report_id, away)
        if (current_home, current_away) != (home, away):
            detail = (
                f"赛果 {current_home} {home_goals}–{away_goals} {current_away}"
                f"（原表单队名 {home} vs {away} 已按修正记录对应到本场）"
            )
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


@bp.get("/demo-gb18030.csv")
def demo_gb18030_csv():
    from flask import Response

    from .demo_ambiguous import build_ambiguous_csv

    return Response(
        build_ambiguous_csv(),
        mimetype="text/csv",
        headers={
            "Content-Disposition": "attachment; filename=demo-gb18030-ambiguous.csv"
        },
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
