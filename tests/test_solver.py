"""Tests for the league table and the best/worst rank solver.

The brute-force reference enumerates every combination of remaining results,
so it only runs for small leagues; it is the ground truth for the optimiser.
"""
from __future__ import annotations

import itertools
import random

import pytest

from app.league import Fixture, build_table, rank_map
from app.solver import calculate_best_worst


def make_fixtures(teams, results):
    fixtures = []
    for index, (home, away) in enumerate(itertools.combinations(teams, 2)):
        hg, ag = results.get((home, away), (None, None))
        fixtures.append(Fixture(index, home, away, hg, ag))
    return fixtures


def brute_force(teams, fixtures, target):
    pending = [f for f in fixtures if not f.played]
    best = None
    worst = None
    best_result = worst_result = None
    for combo in itertools.product([(1, 0), (1, 1), (0, 1)], repeat=len(pending)):
        scenario = {f.key: c for f, c in zip(pending, combo)}
        table = build_table(teams, fixtures, scenario, require_complete=True)
        rank = rank_map(table)[target]
        if best is None or rank < best:
            best, best_result = rank, scenario
        if worst is None or rank > worst:
            worst, worst_result = rank, scenario
    return best, best_result, worst, worst_result


def test_scoring_and_ties():
    teams = ["A", "B", "C"]
    fixtures = [
        Fixture(0, "A", "B", 2, 0),
        Fixture(1, "A", "C", 0, 2),
        Fixture(2, "B", "C", 1, 1),
    ]
    table = build_table(teams, fixtures)
    by_team = {row.team: row for row in table}
    assert by_team["A"].points == 3
    assert by_team["B"].points == 1
    assert by_team["C"].points == 4
    assert by_team["A"].rank == 2
    assert by_team["B"].rank == 3
    assert by_team["C"].rank == 1


def test_tie_shares_rank_and_skips_numbers():
    teams = ["A", "B", "C", "D"]
    fixtures = [
        Fixture(0, "A", "B", 1, 1),
        Fixture(1, "C", "D", 1, 1),
        Fixture(2, "A", "C", 0, 0),
        Fixture(3, "A", "D", 0, 0),
        Fixture(4, "B", "C", 0, 0),
        Fixture(5, "B", "D", 0, 0),
    ]
    ranks = rank_map(build_table(teams, fixtures))
    assert set(ranks.values()) == {1}
    assert all(rank == 1 for rank in ranks.values())


def test_all_played_returns_exact_rank():
    teams = ["A", "B", "C"]
    fixtures = [
        Fixture(0, "A", "B", 1, 0),
        Fixture(1, "A", "C", 0, 1),
        Fixture(2, "B", "C", 0, 1),
    ]
    calc = calculate_best_worst(
        report_id=1, report_title="t", version_no=1, version_created_at="now",
        teams=teams, fixtures=fixtures, team="B",
    )
    assert calc.best.rank == calc.worst.rank == 3
    assert calc.best.results == {}
    assert calc.worst.results == {}


def test_every_pending_fixture_is_covered():
    teams = ["A", "B", "C", "D"]
    fixtures = make_fixtures(teams, {("A", "B"): (1, 0)})
    calc = calculate_best_worst(
        report_id=1, report_title="t", version_no=1, version_created_at="now",
        teams=teams, fixtures=fixtures, team="A",
    )
    pending = {f.key for f in fixtures if not f.played}
    assert set(calc.best.results) == pending
    assert set(calc.worst.results) == pending
    for scenario in (calc.best, calc.worst):
        for key, (hg, ag) in scenario.results.items():
            assert (hg, ag) in {(1, 0), (1, 1), (0, 1)}
            assert key[0] != key[1]


def test_solver_scenarios_actually_achieve_reported_ranks():
    teams = ["A", "B", "C", "D"]
    fixtures = make_fixtures(teams, {
        ("A", "B"): (3, 0),
        ("C", "D"): (0, 1),
    })
    calc = calculate_best_worst(
        report_id=1, report_title="t", version_no=1, version_created_at="now",
        teams=teams, fixtures=fixtures, team="C",
    )
    assert rank_map(
        build_table(teams, fixtures, calc.best.results, require_complete=True)
    )["C"] == calc.best.rank
    assert rank_map(
        build_table(teams, fixtures, calc.worst.results, require_complete=True)
    )["C"] == calc.worst.rank
    assert calc.best.rank <= calc.worst.rank


def test_unknown_team_rejected():
    from app.errors import ValidationError

    fixtures = make_fixtures(["A", "B"], {})
    with pytest.raises(ValidationError):
        calculate_best_worst(
            report_id=1, report_title="t", version_no=1, version_created_at="now",
            teams=["A", "B"], fixtures=fixtures, team="Z",
        )


@pytest.mark.parametrize(
    "seed",
    [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20],
)
def test_matches_brute_force_on_random_small_leagues(seed):
    rng = random.Random(seed)
    n = rng.randint(2, 4)
    teams = [f"T{i}" for i in range(n)]
    results = {}
    for pair in itertools.combinations(teams, 2):
        if rng.random() < 0.4:
            results[pair] = (rng.randint(0, 2), rng.randint(0, 2))
    fixtures = make_fixtures(teams, results)
    target = rng.choice(teams)
    expected_best, _, expected_worst, _ = brute_force(teams, fixtures, target)
    calc = calculate_best_worst(
        report_id=1, report_title="t", version_no=1, version_created_at="now",
        teams=teams, fixtures=fixtures, team=target,
    )
    assert (calc.best.rank, calc.worst.rank) == (expected_best, expected_worst)


@pytest.mark.slow
def test_ten_teams_all_pending_is_fast_and_extreme():
    import time

    teams = [f"T{i}" for i in range(10)]
    fixtures = make_fixtures(teams, {})
    started = time.perf_counter()
    calc = calculate_best_worst(
        report_id=1, report_title="t", version_no=1, version_created_at="now",
        teams=teams, fixtures=fixtures, team="T0",
    )
    assert time.perf_counter() - started < 5
    assert calc.best.rank == 1
    assert calc.worst.rank == 10
    assert len(calc.best.results) == 45


def test_proof_required_no_partial_answer(monkeypatch):
    """If the solver cannot prove optimality we must refuse, not guess."""
    import app.solver as solver_module
    from app.errors import CalculationError

    class FakeSolver:
        def __init__(self):
            self.parameters = type("P", (), {})()

        def Solve(self, _model):
            return solver_module.cp_model.UNKNOWN

        def StatusName(self, _status):
            return "UNKNOWN"

    monkeypatch.setattr(solver_module.cp_model, "CpSolver", FakeSolver)
    fixtures = make_fixtures(["A", "B", "C"], {})
    with pytest.raises(CalculationError):
        solver_module.calculate_best_worst(
            report_id=1, report_title="t", version_no=1, version_created_at="now",
            teams=["A", "B", "C"], fixtures=fixtures, team="A",
        )


def test_no_pending_matches_does_not_need_optimiser(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("optimiser must not be used when everything is played")

    import app.solver as solver_module

    monkeypatch.setattr(solver_module.cp_model, "CpSolver", boom)
    teams = ["A", "B"]
    fixtures = [Fixture(0, "A", "B", 1, 0)]
    calc = solver_module.calculate_best_worst(
        report_id=1, report_title="t", version_no=1, version_created_at="now",
        teams=teams, fixtures=fixtures, team="A",
    )
    assert calc.best.rank == 1 and calc.worst.rank == 1
