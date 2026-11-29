"""Core league model: fixtures, points table and rank rules.

Scoring: win 3, draw 1, loss 0.  A team's rank is one plus the number of teams
with strictly more points (so teams on equal points share a rank).
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass

WIN_POINTS = 3
DRAW_POINTS = 1


@dataclass(frozen=True)
class Fixture:
    seq: int
    home: str
    away: str
    home_goals: int | None
    away_goals: int | None

    @property
    def played(self) -> bool:
        return self.home_goals is not None

    @property
    def key(self) -> tuple[str, str]:
        return (self.home, self.away)


@dataclass(frozen=True)
class FixtureInput:
    home: str
    away: str
    home_goals: int | None
    away_goals: int | None


@dataclass
class StandingRow:
    team: str
    played: int = 0
    won: int = 0
    drawn: int = 0
    lost: int = 0
    goals_for: int = 0
    goals_against: int = 0
    points: int = 0
    rank: int | None = None

    @property
    def goal_difference(self) -> int:
        return self.goals_for - self.goals_against


def match_points(home_goals: int, away_goals: int) -> tuple[int, int]:
    if home_goals > away_goals:
        return WIN_POINTS, 0
    if home_goals < away_goals:
        return 0, WIN_POINTS
    return DRAW_POINTS, DRAW_POINTS


def results_map(fixtures: list[Fixture]) -> dict[tuple[str, str], tuple[int, int]]:
    return {
        f.key: (f.home_goals, f.away_goals)
        for f in fixtures
        if f.home_goals is not None and f.away_goals is not None
    }


def build_table(
    teams: list[str],
    fixtures: list[Fixture],
    scenario: dict[tuple[str, str], tuple[int, int]] | None = None,
    *,
    require_complete: bool = True,
) -> list[StandingRow]:
    """Build a points table.

    ``scenario`` supplies results for matches that are not played in
    ``fixtures``.  With ``require_complete=True`` every fixture must have either
    a recorded or a supplied result; used for calculated scenarios.
    """
    scenario = scenario or {}
    rows = {team: StandingRow(team=team) for team in teams}

    for fixture in fixtures:
        if fixture.home_goals is not None:
            hg, ag = fixture.home_goals, fixture.away_goals
        else:
            result = scenario.get(fixture.key)
            if result is None:
                if require_complete:
                    raise ValueError(f"fixture {fixture.home} vs {fixture.away} has no result")
                continue
            hg, ag = result

        home, away = rows[fixture.home], rows[fixture.away]
        hp, ap = match_points(hg, ag)

        home.played += 1
        away.played += 1
        home.goals_for += hg
        home.goals_against += ag
        away.goals_for += ag
        away.goals_against += hg
        home.points += hp
        away.points += ap
        if hp == WIN_POINTS:
            home.won += 1
            away.lost += 1
        elif ap == WIN_POINTS:
            away.won += 1
            home.lost += 1
        else:
            home.drawn += 1
            away.drawn += 1

    ordered = sorted(
        rows.values(),
        key=lambda r: (-r.points, -r.goal_difference, -r.goals_for, r.team),
    )
    for row in ordered:
        row.rank = 1 + sum(1 for other in ordered if other.points > row.points)
    return ordered


def rank_map(table: list[StandingRow]) -> dict[str, int]:
    return {row.team: row.rank for row in table if row.rank is not None}


def all_pairs(teams: list[str]) -> set[frozenset[str]]:
    return {frozenset(pair) for pair in itertools.combinations(teams, 2)}
