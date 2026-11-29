"""CSV import for single round-robin fixture lists.

Accepted shape (header recommended; order may differ):

    home,away,home_goals,away_goals
    东港海风,西岭雪豹,2,0
    西岭雪豹,南岸星辰,,
    ...

A blank pair of goal columns means "not played yet".  A half-filled result is
rejected.  Chinese header aliases are accepted as well.

The importer is strict about the tournament shape: every unordered pair of the
listed teams must appear exactly once (a single round robin), with at most 10
teams.  Duplicate rows and reversed duplicates are rejected with row numbers so
editors can fix the file instead of silently importing a broken table.

Encoding handling
-----------------
Some GB18030 files are *also* byte-valid UTF-8 (the encodings overlap).  Reading
such a file as UTF-8 succeeds and may even pass every structural check, but the
team names come out wrong (mojibake).  :func:`parse_csv_candidates` therefore
tries every supported encoding and returns one :class:`EncodingCandidate` per
decoding that survives the full validation.  The web layer lets an editor pick
the encoding whenever two *different* candidates survive; with a single usable
result the import stays one click.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass

from .errors import ValidationError
from .league import Fixture, FixtureInput, all_pairs

MAX_TEAMS = 10
MAX_NAME_LEN = 40
MAX_GOALS = 99

SUPPORTED_ENCODINGS = ("utf-8", "gb18030")
ENCODING_LABELS = {"utf-8": "UTF-8", "gb18030": "GB18030"}

_HEADER_ALIASES = {
    "home": {"home", "home_team", "hometeam", "主队", "主队名称"},
    "away": {"away", "away_team", "awayteam", "客队", "客队名称"},
    "home_goals": {
        "home_goals",
        "homegoals",
        "home_score",
        "homescore",
        "主队进球",
        "主队比分",
    },
    "away_goals": {
        "away_goals",
        "awaygoals",
        "away_score",
        "awayscore",
        "客队进球",
        "客队比分",
    },
}

_FIELD_LABELS = {
    "home": "主队",
    "away": "客队",
    "home_goals": "主队进球",
    "away_goals": "客队进球",
}


@dataclass(frozen=True)
class ParsedReport:
    title: str
    teams: list[str]
    fixtures: list[FixtureInput]
    warnings: list[str]
    encoding: str = "utf-8"


@dataclass(frozen=True)
class EncodingCandidate:
    """One fully validated reading of the same bytes under one encoding."""

    encoding: str
    parsed: ParsedReport

    @property
    def label(self) -> str:
        return ENCODING_LABELS.get(self.encoding, self.encoding)


@dataclass(frozen=True)
class RenamePlan:
    """Old (wrong) name -> correct name mapping derived from two readings."""

    mapping: dict[str, str]
    errors: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.errors


def decode_text(raw: bytes, encoding: str) -> str:
    """Decode ``raw`` under ``encoding``; UTF-8 BOM is always stripped."""
    if encoding == "utf-8" and raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig")
    return raw.decode(encoding)


def parse_csv(raw: bytes, *, title: str = "", encoding: str | None = None) -> ParsedReport:
    """Parse a CSV, auto-detecting the encoding when ``encoding`` is not given.

    Auto-detection keeps the historical one-step behaviour: the first encoding
    that produces a fully valid report wins.  Callers that need to surface the
    ambiguity should use :func:`parse_csv_candidates` instead.
    """
    candidate = _select_single(raw, title=title, encoding=encoding)
    return candidate.parsed


def _select_single(raw: bytes, *, title: str, encoding: str | None) -> EncodingCandidate:
    if encoding is not None:
        if encoding not in SUPPORTED_ENCODINGS:
            raise ValidationError(f"不支持的编码：{encoding}")
        return _parse_one(raw, encoding, title)
    if not raw:
        raise ValidationError("上传的文件为空。")
    # Auto-detection with informative errors: a decode failure alone moves on to
    # the next encoding, but a successful decode that fails table validation is
    # remembered, so callers still get row-level validation messages.
    last_validation_error: ValidationError | None = None
    encodings = ("utf-8",) if raw.startswith(b"\xef\xbb\xbf") else SUPPORTED_ENCODINGS
    for tried in encodings:
        try:
            return _parse_one(raw, tried, title)
        except ValidationError as exc:
            last_validation_error = exc
            continue
        except UnicodeDecodeError:
            continue
    if last_validation_error is not None:
        raise last_validation_error
    raise ValidationError("文件不是有效的 UTF-8 或 GB18030 文本，请另存为 UTF-8 后重试。")


def parse_csv_candidates(raw: bytes, *, title: str = "") -> list[EncodingCandidate]:
    """Return every encoding whose reading passes the *full* table validation.

    A decoding that merely succeeds but fails the round-robin checks is dropped,
    together with the validation errors.  BOM-prefixed files can only be UTF-8.
    """
    if not raw:
        raise ValidationError("上传的文件为空。")
    encodings = ("utf-8",) if raw.startswith(b"\xef\xbb\xbf") else SUPPORTED_ENCODINGS
    candidates: list[EncodingCandidate] = []
    for encoding in encodings:
        try:
            candidates.append(_parse_one(raw, encoding, title))
        except (UnicodeDecodeError, UnicodeError, ValidationError):
            continue
    return candidates


def _parse_one(raw: bytes, encoding: str, title: str) -> EncodingCandidate:
    text = decode_text(raw, encoding)
    if "\x00" in text:
        raise ValidationError("文件包含二进制内容，请上传 CSV 文本文件。")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")

    sample = "\n".join(part for part in lines[:10] if part.strip())
    if not sample.strip():
        raise ValidationError("CSV 文件为空。")
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel

    rows = [row for row in csv.reader(io.StringIO(text), dialect)]
    # Drop fully blank rows while keeping the original line numbers.
    numbered = [
        (line_no, [cell.strip() for cell in row])
        for line_no, row in enumerate(rows, start=1)
        if any(cell.strip() for cell in row)
    ]
    if not numbered:
        raise ValidationError("CSV 文件没有数据。")

    warnings: list[str] = []
    mapping = _map_header(numbered[0][1])
    if mapping is None:
        mapping = {
            "home": 0,
            "away": 1,
            "home_goals": 2,
            "away_goals": 3,
        }
        warnings.append("未识别到表头，已按“主队, 客队, 主队进球, 客队进球”的顺序读取。")
        data_rows = numbered
    else:
        data_rows = numbered[1:]
    if not data_rows:
        raise ValidationError("CSV 只有表头，没有对阵数据。")

    fixtures: list[FixtureInput] = []
    teams: list[str] = []
    seen_pairs: dict[frozenset[str], int] = {}
    errors: list[str] = []

    width = max(mapping.values()) + 1
    for line_no, row in data_rows:
        if len(row) < width:
            errors.append(f"第 {line_no} 行：列数不足，应为 {width} 列，实际 {len(row)} 列。")
            continue
        try:
            home = _clean_team_name(row[mapping["home"]])
            away = _clean_team_name(row[mapping["away"]])
            if home == away:
                raise ValueError("主队与客队不能相同")
            hg = _parse_goals(row[mapping["home_goals"]], row_no=line_no, label="主队进球")
            ag = _parse_goals(row[mapping["away_goals"]], row_no=line_no, label="客队进球")
            if (hg is None) != (ag is None):
                raise ValidationError(
                    f"第 {line_no} 行：比分只填了一半。未赛请两列都留空，已赛请两列都填写。"
                )
        except ValidationError as exc:
            errors.append(str(exc))
            continue
        except ValueError as exc:
            errors.append(f"第 {line_no} 行：{exc}")
            continue

        pair = frozenset((home, away))
        if pair in seen_pairs:
            errors.append(
                f"第 {line_no} 行：{home} vs {away} 与第 {seen_pairs[pair]} 行重复"
                "（单循环每对球队只能交手一次）。"
            )
            continue
        seen_pairs[pair] = line_no

        for team in (home, away):
            if team not in teams:
                teams.append(team)
        fixtures.append(FixtureInput(home=home, away=away, home_goals=hg, away_goals=ag))

    if errors:
        raise ValidationError("CSV 校验未通过，未导入任何数据。", errors)

    if len(teams) > MAX_TEAMS:
        raise ValidationError(f"最多支持 {MAX_TEAMS} 支球队，文件中出现了 {len(teams)} 支。")
    if len(teams) < 2:
        raise ValidationError("至少需要 2 支球队。")

    expected = all_pairs(teams)
    missing = expected - set(seen_pairs)
    if missing:
        sample_pairs = sorted(
            " vs ".join(sorted(pair)) for pair in missing
        )[:8]
        suffix = "…" if len(missing) > 8 else ""
        raise ValidationError(
            f"不是完整的单循环赛程：缺少 {len(missing)} 场对阵（{'; '.join(sample_pairs)}{suffix}）。"
            "每个球队组合都必须恰好出现一次。"
        )

    cleaned_title = title.strip() or "未命名赛区"
    if len(cleaned_title) > 80:
        raise ValidationError("赛区名称最多 80 个字符。")

    played = sum(1 for f in fixtures if f.home_goals is not None)
    if played == 0:
        warnings.append("全部对阵均为未赛，最好/最差名次将覆盖整个赛程。")

    parsed = ParsedReport(
        title=cleaned_title,
        teams=teams,
        fixtures=fixtures,
        warnings=warnings,
        encoding=encoding,
    )
    return EncodingCandidate(encoding=encoding, parsed=parsed)


def _normalise_header(cell: str) -> str:
    return cell.strip().lower().replace(" ", "").replace("-", "_")


def _map_header(row: list[str]) -> dict[str, int] | None:
    normalised = [_normalise_header(c) for c in row]
    mapping: dict[str, int] = {}
    for field_name, aliases in _HEADER_ALIASES.items():
        for index, value in enumerate(normalised):
            if value in aliases:
                if index in mapping.values():
                    return None
                mapping[field_name] = index
                break
        else:
            return None
    return mapping


def _clean_team_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise ValueError("球队名称不能为空")
    if len(name) > MAX_NAME_LEN:
        raise ValueError(f"球队名称过长（最多 {MAX_NAME_LEN} 个字符）")
    if any(ord(ch) < 32 for ch in name):
        raise ValueError("球队名称含控制字符")
    return name


def _parse_goals(cell: str, *, row_no: int, label: str) -> int | None:
    value = cell.strip()
    if value == "":
        return None
    if not value.isdigit():
        raise ValidationError(
            f"第 {row_no} 行：{label}“{cell}”不是非负整数。"
            "未赛请将两列比分都留空。"
        )
    goals = int(value)
    if goals > MAX_GOALS:
        raise ValidationError(f"第 {row_no} 行：{label}超过上限 {MAX_GOALS}。")
    return goals


def fixtures_differ(left: list[FixtureInput], right: list[FixtureInput]) -> bool:
    """Whether two readings describe a different fixture table (names or scores)."""
    return [
        (f.home, f.away, f.home_goals, f.away_goals) for f in left
    ] != [
        (f.home, f.away, f.home_goals, f.away_goals) for f in right
    ]


def build_rename_plan(
    wrong: list[FixtureInput], correct: list[FixtureInput]
) -> RenamePlan:
    """Derive a team-name mapping from the UTF-8 reading to the GB18030 reading.

    The two readings come from the same bytes, so fixture order is identical.
    Checks performed (any failure aborts and nothing must be persisted):

    * the tables have the same number of rows;
    * the score on every row (and its played / unplayed state) is identical;
    * every team name on the UTF-8 side maps to exactly one GB18030 name and
      the mapping is one-to-one.
    """
    errors: list[str] = []
    if len(wrong) != len(correct):
        raise ValidationError(
            "两种编码读出的对阵场次不一致，无法核对原表，已保留原战报。"
        )

    mapping: dict[str, str] = {}
    reverse: dict[str, str] = {}
    for index, (bad, good) in enumerate(zip(wrong, correct), start=1):
        if (bad.home_goals, bad.away_goals) != (good.home_goals, good.away_goals):
            errors.append(
                f"第 {index} 场比分不一致：UTF-8 读出 "
                f"{bad.home_goals}–{bad.away_goals}，GB18030 读出 "
                f"{good.home_goals}–{good.away_goals}。"
            )
        for old, new in ((bad.home, good.home), (bad.away, good.away)):
            previous = mapping.get(old)
            if previous is not None and previous != new:
                errors.append(
                    f"队名“{old}”在不同场次对应了不同的 GB18030 队名"
                    f"（“{previous}”与“{new}”），无法一一对应。"
                )
                continue
            back = reverse.get(new)
            if back is not None and back != old:
                errors.append(
                    f"GB18030 队名“{new}”同时对应 UTF-8 队名“{back}”和“{old}”，"
                    "无法一一对应。"
                )
                continue
            mapping[old] = new
            reverse[new] = old

    if errors:
        return RenamePlan(mapping=mapping, errors=errors)
    return RenamePlan(mapping=mapping, errors=[])


def fixture_rows(fixtures: list[FixtureInput]) -> list[tuple[str, str, int | None, int | None]]:
    """Stable fixture ordering for persistence and display."""
    order = {name: i for i, name in enumerate(dict.fromkeys(
        [f.home for f in fixtures] + [f.away for f in fixtures]
    ))}
    return [
        (f.home, f.away, f.home_goals, f.away_goals)
        for f in sorted(fixtures, key=lambda f: (order[f.home], order[f.away]))
    ]


def sorted_teams(teams: list[str]) -> list[str]:
    return sorted(dict.fromkeys(teams))


def to_league_fixtures(rows: list[tuple]) -> list[Fixture]:
    return [
        Fixture(seq=index, home=row[1], away=row[2], home_goals=row[3], away_goals=row[4])
        for index, row in enumerate(rows)
    ]
