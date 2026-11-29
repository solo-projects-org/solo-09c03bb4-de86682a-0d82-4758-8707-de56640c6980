"""Best / worst possible final rank for one team in a single round robin.

The remaining (unplayed) matches are free variables: each is a home win, a draw
or an away win.  A team's rank is ``1 + (number of teams with strictly more
points)``.  For a chosen team we solve two lexicographic optimisation problems:

* best rank: minimise the number of teams above it, then maximise its points;
* worst rank: maximise the number of teams above it, then minimise its points.

Only points matter for the rank, so a compact 1-0 / 1-1 / 0-1 scoreline is used
for each free match.  The solver must prove optimality; if it cannot, no
partial answer is shown.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from ortools.sat.python import cp_model

from .errors import CalculationError, ValidationError
from .league import (
    DRAW_POINTS,
    WIN_POINTS,
    Fixture,
    StandingRow,
    build_table,
    rank_map,
)

# Points can never differ by more than 3*(n-1) <= 27, so this weight makes the
# rank count lexicographically dominant.
_RANK_WEIGHT = 1000
_MAX_GOALS = 20


@dataclass
class Scenario:
    kind: str  # "best" or "worst"
    rank: int
    points: int
    results: dict[tuple[str, str], tuple[int, int]]
    table: list[StandingRow]
    status: str
    elapsed_ms: int

    @property
    def label(self) -> str:
        return "最好名次" if self.kind == "best" else "最差名次"


@dataclass
class Calculation:
    report_id: int
    report_title: str
    version_no: int
    version_created_at: str
    team: str
    teams: list[str]
    fixtures: list[Fixture]
    best: Scenario
    worst: Scenario
    elapsed_ms: int

    @property
    def unplayed(self) -> list[Fixture]:
        return [fixture for fixture in self.fixtures if not fixture.played]


def _base_points(teams: list[str], fixtures: list[Fixture]) -> dict[str, int]:
    points = {team: 0 for team in teams}
    for fixture in fixtures:
        if not fixture.played:
            continue
        hg, ag = fixture.home_goals, fixture.away_goals
        if hg > ag:
            points[fixture.home] += WIN_POINTS
        elif ag > hg:
            points[fixture.away] += WIN_POINTS
        else:
            points[fixture.home] += DRAW_POINTS
            points[fixture.away] += DRAW_POINTS
    return points


def _solve_one(
    teams: list[str],
    fixtures: list[Fixture],
    target: str,
    *,
    kind: str,
    time_limit: float,
    seed: int = 0,
) -> Scenario:
    started = time.perf_counter()
    unplayed = [fixture for fixture in fixtures if not fixture.played]
    base = _base_points(teams, fixtures)
    max_points = WIN_POINTS * (len(teams) - 1)

    if not unplayed:
        table = build_table(teams, fixtures)
        rank = rank_map(table)[target]
        return Scenario(
            kind=kind,
            rank=rank,
            points=base[target],
            results={},
            table=table,
            status="FIXED",
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )

    model = cp_model.CpModel()
    outcome: list[dict[str, cp_model.IntVar]] = []
    for index, _fixture in enumerate(unplayed):
        home_win = model.NewBoolVar(f"home_win_{index}")
        draw = model.NewBoolVar(f"draw_{index}")
        away_win = model.NewBoolVar(f"away_win_{index}")
        model.Add(home_win + draw + away_win == 1)
        outcome.append({"home_win": home_win, "draw": draw, "away_win": away_win})

    point_expr = dict(base)
    for index, fixture in enumerate(unplayed):
        flags = outcome[index]
        point_expr[fixture.home] = (
            point_expr[fixture.home]
            + WIN_POINTS * flags["home_win"]
            + DRAW_POINTS * flags["draw"]
        )
        point_expr[fixture.away] = (
            point_expr[fixture.away]
            + WIN_POINTS * flags["away_win"]
            + DRAW_POINTS * flags["draw"]
        )

    points: dict[str, cp_model.IntVar] = {}
    for index, team in enumerate(teams):
        points[team] = model.NewIntVar(0, max_points, f"points_{index}")
        model.Add(points[team] == point_expr[team])
    target_points = points[target]

    above_expr = []
    for team in teams:
        if team == target:
            continue
        above = model.NewBoolVar(f"above_{team}")
        model.Add(points[team] >= target_points + 1).OnlyEnforceIf(above)
        model.Add(points[team] <= target_points).OnlyEnforceIf(above.Not())
        above_expr.append(above)

    above_count = sum(above_expr)
    if kind == "best":
        model.Minimize(_RANK_WEIGHT * above_count - target_points)
    else:
        model.Maximize(_RANK_WEIGHT * above_count - target_points)

    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = seed
    solver.parameters.max_time_in_seconds = max(1.0, time_limit)
    status = solver.Solve(model)
    status_name = solver.StatusName(status)
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise CalculationError(
            f"求解器未能在 {time_limit:g} 秒内完成（状态 {status_name}），"
            "为避免给出未经证明的结论，本次不显示结果。原战报未受影响。"
        )
    if status != cp_model.OPTIMAL:
        raise CalculationError(
            "求解器只找到可行解，尚未证明这就是最好/最差名次，因此不显示结果。"
            "请稍后重试。原战报未受影响。"
        )

    results: dict[tuple[str, str], tuple[int, int]] = {}
    for index, fixture in enumerate(unplayed):
        flags = outcome[index]
        if solver.Value(flags["home_win"]):
            results[fixture.key] = (1, 0)
        elif solver.Value(flags["draw"]):
            results[fixture.key] = (1, 1)
        else:
            results[fixture.key] = (0, 1)

    # Independent re-scoring of the solver's answer, so a modelling mistake can
    # never be shown as a result.
    table = build_table(teams, fixtures, results, require_complete=True)
    rank = rank_map(table)[target]
    solved_points = solver.Value(target_points)

    if rank != 1 + solver.Value(above_count):
        raise CalculationError("内部校验失败：积分表名次与求解目标不一致，未显示结果。")
    if solved_points != next(row.points for row in table if row.team == target):
        raise CalculationError("内部校验失败：积分与赛果不一致，未显示结果。")

    return Scenario(
        kind=kind,
        rank=rank,
        points=solved_points,
        results=results,
        table=table,
        status=status_name,
        elapsed_ms=elapsed_ms,
    )


def calculate_best_worst(
    *,
    report_id: int,
    report_title: str,
    version_no: int,
    version_created_at: str,
    teams: list[str],
    fixtures: list[Fixture],
    team: str,
    time_limit: float = 20.0,
) -> Calculation:
    if team not in teams:
        raise ValidationError("所选球队不在该战报中。")
    if len(teams) < 2:
        raise ValidationError("至少需要两支球队才能计算名次。")
    started = time.perf_counter()
    best = _solve_one(teams, fixtures, team, kind="best", time_limit=time_limit)
    worst = _solve_one(teams, fixtures, team, kind="worst", time_limit=time_limit)
    return Calculation(
        report_id=report_id,
        report_title=report_title,
        version_no=version_no,
        version_created_at=version_created_at,
        team=team,
        teams=teams,
        fixtures=fixtures,
        best=best,
        worst=worst,
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )
