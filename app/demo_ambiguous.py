"""Ambiguous GB18030 / UTF-8 demo fixture.

The bytes below were chosen so that *every* team name decodes to a valid,
non-empty string under both GB18030 and UTF-8, with different readings:

    GB18030 reading -> 隆 / 垄 / 拢 / 楼   (the intended team names)
    UTF-8   reading -> ¡ / ¢ / £ / ¥      (mojibake from a wrong decode)

The whole file therefore passes the full round-robin validation under either
encoding, which is exactly the situation the encoding-choice page is for.
Importing it as UTF-8 (the old one-step behaviour) stores the wrong names;
re-uploading the same file through the "修正编码" page then restores the
GB18030 names across every version.
"""
from __future__ import annotations

import itertools

# (gb18030 character, its byte pair).  The same pair is valid UTF-8 for
# U+00A1..U+00A5.  Kept as data so the demo is reproducible without probing.
_AMBIGUOUS_CHARS: tuple[tuple[str, bytes], ...] = (
    ("隆", bytes((0xC2, 0xA1))),
    ("垄", bytes((0xC2, 0xA2))),
    ("拢", bytes((0xC2, 0xA3))),
    ("楼", bytes((0xC2, 0xA5))),
)

# (home index, away index) -> score; None means not played yet.  Covers all
# six pairs of the four teams (single round robin).
_RESULTS: dict[tuple[int, int], tuple[int, int] | None] = {
    (0, 1): (2, 0),
    (0, 2): None,
    (0, 3): (1, 1),
    (1, 2): (0, 1),
    (1, 3): None,
    (2, 3): (3, 2),
}


def gb_teams() -> list[str]:
    return [char for char, _ in _AMBIGUOUS_CHARS]


def utf8_teams() -> list[str]:
    return [pair.decode("utf-8") for _, pair in _AMBIGUOUS_CHARS]


def build_ambiguous_csv() -> bytes:
    """Return the GB18030-encoded demo CSV (also byte-valid as UTF-8)."""
    lines = ["home,away,home_goals,away_goals"]
    for (home_idx, away_idx), result in _RESULTS.items():
        home = _AMBIGUOUS_CHARS[home_idx][0]
        away = _AMBIGUOUS_CHARS[away_idx][0]
        if result is None:
            lines.append(f"{home},{away},,")
        else:
            lines.append(f"{home},{away},{result[0]},{result[1]}")
    text = "\r\n".join(lines) + "\r\n"
    raw = text.encode("gb18030")
    # Fail loudly if the invariant ever breaks: the file must decode both ways.
    raw.decode("utf-8")
    return raw


def all_pairs_checked() -> None:
    """Self-check used by tests: the structure is a complete round robin."""
    teams = gb_teams()
    expected = {frozenset(pair) for pair in itertools.combinations(teams, 2)}
    seen = {
        frozenset((teams[h], teams[a]))
        for (h, a) in _RESULTS
    }
    if expected != seen:
        raise RuntimeError("ambiguous demo is not a complete round robin")
