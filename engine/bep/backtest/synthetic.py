"""SYNTHETIC replay data generator — for tests and demos ONLY.

Matches are simulated from a Poisson goal process and "prices" are model-derived with an
artificial margin. The output is flagged ``synthetic: true`` and ``exchange_prices: false``
so every backtest on it is labelled INCOMPLETE / SYNTHETIC. It must never be used as
evidence that a strategy is profitable.
"""
from __future__ import annotations

import json
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..models import goals as gm
from ..pricing import correct_score_selection, move_ticks

LEAGUES = [("Portugal", "Liga Portugal"), ("Spain", "Segunda División"), ("England", "Championship"),
           ("Germany", "2. Bundesliga")]


def _px(p: float, margin: float) -> tuple[float, float]:
    p = min(max(p, 0.002), 0.995)
    fair = 1 / p
    back = max(1.01, round(fair * (1 - margin), 2))
    lay = max(back + 0.01, round(fair * (1 + margin), 2))
    return back, lay


def _runner(p: float, margin: float, size: float) -> dict:
    b, l = _px(p, margin)
    return {"back": [[b, size], [move_ticks(b, -1), size * 2]], "lay": [[l, size], [move_ticks(l, 1), size * 2]]}


def _history(rng: random.Random, team: str, lam_for: float, lam_ag: float, before: datetime, home: bool) -> list[dict]:
    rows = []
    for i in range(10):
        hg, ag = _pois(rng, lam_for), _pois(rng, lam_ag)
        mins = sorted(rng.randint(1, 90) for _ in range(hg + ag))
        hh = sum(1 for m in mins[:hg] if m <= 45)
        ah = sum(1 for m in mins[hg:] if m <= 45)
        ft = [hg, ag] if home else [ag, hg]
        ht = [hh, ah] if home else [ah, hh]
        rows.append({"date": (before - timedelta(days=7 * (i + 1))).isoformat(), "home": team if home else "Opp",
                     "away": "Opp" if home else team, "ft": ft, "ht": ht, "goal_minutes": mins, "team_is_home": home})
    return rows


def _pois(rng: random.Random, lam: float) -> int:
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= L:
            return k
        k += 1


def generate(n: int = 40, seed: int = 1, start: datetime | None = None, margin: float = 0.02, size: float = 400.0) -> dict:
    rng = random.Random(seed)
    start = start or datetime(2026, 1, 3, 15, 0, tzinfo=timezone.utc)
    hz = gm.GoalHazard()
    fixtures = []
    for i in range(n):
        ko = start + timedelta(days=i // 4, hours=(i % 4) * 2)
        country, league = LEAGUES[i % len(LEAGUES)]
        lh, la = rng.uniform(1.1, 2.0), rng.uniform(0.8, 1.6)
        key = f"syn:{i}"
        home, away = f"Home{i}", f"Away{i}"
        # simulate goals
        goals = []
        for side, lam in (("h", lh), ("a", la)):
            for _ in range(_pois(rng, lam)):
                goals.append((rng.uniform(0.5, 94.0), side))
        goals.sort()
        tl = []
        for minute in list(range(0, 46)) + list(range(46, 96)):
            first = minute <= 45
            status = "1H" if first else "2H"
            if minute == 45:
                status = "HT"
            if minute == 95:
                status = "FT"
            h = sum(1 for t, s in goals if s == "h" and t <= minute)
            a = sum(1 for t, s in goals if s == "a" and t <= minute)
            hth = sum(1 for t, s in goals if s == "h" and t <= 45)
            hta = sum(1 for t, s in goals if s == "a" and t <= 45)
            t = ko + timedelta(minutes=minute + (15 if not first else 0))
            st = gm.LiveState(minute, h, a, 1 if first else 2)
            dist = gm.final_score_distribution(lh, la, st, hz, gm.InPlayParams(max_goals=7))
            books = {}
            if status in ("1H", "2H"):
                p_draw = gm.prob_draw(dist)
                p_home = sum(v for (x, y), v in dist.items() if x > y)
                books["MATCH_ODDS"] = {"status": "OPEN", "total_matched": 50000,
                                       "runners": {"HOME": _runner(p_home, margin, size), "AWAY": _runner(1 - p_home - p_draw, margin, size),
                                                   "DRAW": _runner(p_draw, margin, size)}}
                cs: dict[str, float] = {}
                for (x, y), v in dist.items():
                    cs[correct_score_selection(x, y)] = cs.get(correct_score_selection(x, y), 0) + v
                books["CORRECT_SCORE"] = {"status": "OPEN", "total_matched": 20000,
                                          "runners": {k: _runner(v, margin * 2, size / 4) for k, v in cs.items() if v > 0.003}}
                for line in (0.5, 1.5, 2.5, 3.5, 4.5, 5.5):
                    if h + a > line:
                        continue
                    po = gm.prob_over(dist, line)
                    books[f"OVER_UNDER_{int(line * 10):02d}"] = {"status": "OPEN", "total_matched": 30000,
                                                                 "runners": {"OVER": _runner(po, margin, size), "UNDER": _runner(1 - po, margin, size)}}
                if first and h + a == 0:
                    pf = gm.first_half_goal_probability(lh, la, st, hz)
                    books["FH_OVER_UNDER_05"] = {"status": "OPEN", "total_matched": 10000,
                                                 "runners": {"OVER": _runner(pf, margin, size), "UNDER": _runner(1 - pf, margin, size)}}
            tl.append({"t": t.isoformat(), "snapshot": {"status": status, "minute": minute if status != "FT" else 90,
                                                        "half": 1 if status == "1H" else 2 if status == "2H" else 0,
                                                        "home": h, "away": a, "ht": [hth, hta] if not first or status == "HT" else None}, "books": books})
        po25 = 1 - sum(v for (x, y), v in gm.score_matrix(lh, la).items() if x + y <= 2)
        fixtures.append({
            "key": key, "league": league, "country": country, "home": home, "away": away, "kickoff": ko.isoformat(),
            "home_history": _history(rng, home, lh, la, ko, True), "away_history": _history(rng, away, la, lh, ko, False),
            "prematch_odds": [{"market": "OVER_UNDER_25", "selection": "OVER", "odds": round(1 / po25 * 0.95, 2),
                               "bookmaker": "synthetic", "observed_at": (ko - timedelta(hours=3)).isoformat()}],
            "timeline": tl})
    return {"meta": {"source": "synthetic-generator", "synthetic": True, "exchange_prices": False, "seed": seed},
            "fixtures": fixtures}


def write(path: str | Path, **kw) -> Path:
    p = Path(path)
    p.write_text(json.dumps(generate(**kw)))
    return p
