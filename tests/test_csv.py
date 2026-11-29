"""Tests for CSV import validation."""
from __future__ import annotations

import pytest

from app.csv_import import parse_csv
from app.errors import ValidationError


def rows(n=3):
    teams = [f"T{i}" for i in range(n)]
    out = []
    for i in range(n):
        for j in range(i + 1, n):
            out.append((teams[i], teams[j], 1, 0))
    return out


def test_parses_round_robin():
    parsed = parse_csv(b"home,away,home_goals,away_goals\nT0,T1,2,1\nT0,T2,,\nT1,T2,0,0\n", title="S")
    assert parsed.title == "S"
    assert parsed.teams == ["T0", "T1", "T2"]
    assert len(parsed.fixtures) == 3
    assert parsed.fixtures[1].home_goals is None


def test_accepts_bom_crlf_and_spaces():
    raw = "﻿home,away,home_goals,away_goals\r\nT0,T1, 2 , 0 \r\nT0,T2,,\r\nT1,T2,,\r\n".encode("utf-8")
    parsed = parse_csv(raw)
    assert parsed.fixtures[0].home_goals == 2


def test_accepts_chinese_header_and_gb18030():
    raw = "主队,客队,主队进球,客队进球\n甲,乙,1,0\n甲,丙,,\n乙,丙,,\n".encode("gb18030")
    parsed = parse_csv(raw)
    assert parsed.teams == ["甲", "乙", "丙"]


def test_headerless_fallback():
    parsed = parse_csv(b"T0,T1,1,0\nT0,T2,,\nT1,T2,,\n")
    assert len(parsed.fixtures) == 3
    assert parsed.warnings


def test_half_filled_score_rejected():
    with pytest.raises(ValidationError) as exc:
        parse_csv(b"home,away,home_goals,away_goals\nT0,T1,1,\nT0,T2,,\nT1,T2,,\n")
    assert any("第 2 行" in detail for detail in exc.value.details)


def test_negative_and_non_numeric_rejected():
    with pytest.raises(ValidationError):
        parse_csv(b"home,away,home_goals,away_goals\nT0,T1,-1,0\nT0,T2,,\nT1,T2,,\n")
    with pytest.raises(ValidationError):
        parse_csv(b"home,away,home_goals,away_goals\nT0,T1,x,0\nT0,T2,,\nT1,T2,,\n")


def test_duplicate_pair_rejected():
    with pytest.raises(ValidationError) as exc:
        parse_csv(b"home,away,home_goals,away_goals\nT0,T1,1,0\nT1,T0,,\nT0,T2,,\nT1,T2,,\n")
    assert any("重复" in detail for detail in exc.value.details)


def test_missing_fixture_rejected():
    with pytest.raises(ValidationError) as exc:
        parse_csv(b"home,away,home_goals,away_goals\nT0,T1,1,0\nT0,T2,,\n")
    assert "单循环" in str(exc.value)


def test_same_team_rejected():
    with pytest.raises(ValidationError):
        parse_csv(b"home,away,home_goals,away_goals\nT0,T0,1,0\n")


def test_eleven_teams_rejected():
    with pytest.raises(ValidationError) as exc:
        parse_csv(b"home,away,home_goals,away_goals\n" + b"".join(
            f"T{i},T{j},,\n".encode() for i in range(11) for j in range(i + 1, 11)
        ))
    assert "10" in str(exc.value)


def test_ten_teams_accepted():
    body = "home,away,home_goals,away_goals\n" + "".join(
        f"T{i},T{j},,\n" for i in range(10) for j in range(i + 1, 10)
    )
    parsed = parse_csv(body.encode())
    assert len(parsed.teams) == 10
    assert len(parsed.fixtures) == 45


def test_empty_file_rejected():
    with pytest.raises(ValidationError):
        parse_csv(b"")
