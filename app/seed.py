"""Seed a small demo league so the web app is useful on first start."""
from __future__ import annotations

from . import repository
from .db import get_db, write_transaction
from .league import all_pairs

DEMO_TITLE = "示例赛区 · 2026 秋季联赛"
DEMO_TEAMS = [
    "东港海风",
    "西岭雪豹",
    "南岸星辰",
    "北城铁骑",
    "中州联队",
    "江畔飞鸥",
    "云顶猎鹰",
    "河洛青年",
]

# None = not played yet.  (home goals, away goals) otherwise.
DEMO_RESULTS: dict[tuple[str, str], tuple[int, int] | None] = {
    ("东港海风", "西岭雪豹"): (2, 0),
    ("东港海风", "南岸星辰"): (0, 0),
    ("东港海风", "北城铁骑"): (1, 0),
    ("东港海风", "中州联队"): None,
    ("东港海风", "江畔飞鸥"): (0, 2),
    ("东港海风", "云顶猎鹰"): (1, 3),
    ("东港海风", "河洛青年"): (0, 2),
    ("西岭雪豹", "南岸星辰"): None,
    ("西岭雪豹", "北城铁骑"): (1, 0),
    ("西岭雪豹", "中州联队"): (2, 0),
    ("西岭雪豹", "江畔飞鸥"): (0, 1),
    ("西岭雪豹", "云顶猎鹰"): None,
    ("西岭雪豹", "河洛青年"): (0, 1),
    ("南岸星辰", "北城铁骑"): (0, 1),
    ("南岸星辰", "中州联队"): (0, 2),
    ("南岸星辰", "江畔飞鸥"): (1, 1),
    ("南岸星辰", "云顶猎鹰"): None,
    ("南岸星辰", "河洛青年"): (0, 2),
    ("北城铁骑", "中州联队"): (1, 0),
    ("北城铁骑", "江畔飞鸥"): None,
    ("北城铁骑", "云顶猎鹰"): (0, 1),
    ("北城铁骑", "河洛青年"): (0, 1),
    ("中州联队", "江畔飞鸥"): None,
    ("中州联队", "云顶猎鹰"): (0, 1),
    ("中州联队", "河洛青年"): None,
    ("江畔飞鸥", "云顶猎鹰"): None,
    ("江畔飞鸥", "河洛青年"): None,
    ("云顶猎鹰", "河洛青年"): None,
}


def demo_fixtures() -> list[tuple[str, str, int | None, int | None]]:
    missing = all_pairs(DEMO_TEAMS) - {frozenset(key) for key in DEMO_RESULTS}
    if missing:
        raise RuntimeError(f"demo fixture list is incomplete: {sorted(missing)}")
    rows = []
    for (home, away), result in DEMO_RESULTS.items():
        hg, ag = result if result is not None else (None, None)
        rows.append((home, away, hg, ag))
    return rows


def seed_demo_if_empty() -> None:
    conn = get_db()
    # The check and the insert share one write transaction so two gunicorn
    # workers starting at once cannot both seed the demo.
    with write_transaction(conn):
        existing = conn.execute("SELECT COUNT(*) AS n FROM reports").fetchone()["n"]
        if existing:
            return
        repository.insert_report_rows(
            conn,
            title=DEMO_TITLE,
            source="demo",
            fixtures=demo_fixtures(),
            note="内置演示数据",
        )
