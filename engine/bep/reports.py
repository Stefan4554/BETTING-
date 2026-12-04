"""Read models shared by the Telegram bot and the HTTP API."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings
from .db import Repository
from .pricing import Bet, Side, prime_outcomes, worst_case_loss
from .risk import RiskManager
from .states import RunState

ACTIVE = [s.value for s in RunState if not s.terminal and s is not RunState.DISCOVERED]


def _bets(repo: Repository, run_id: int) -> list[Bet]:
    return [Bet(b["market"], b["selection"], Side(b["side"]), b["stake"], b["odds"]) for b in repo.bets_for_run(run_id)]


def today(repo: Repository, s: Settings, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    tz = ZoneInfo(s.timezone)
    start = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    out = []
    for f in repo.fixtures_between(start, start + timedelta(days=1)):
        runs = [r for r in repo.runs() if r["fixture_key"] == f["key"]]
        out.append({"fixture": f, "qualified": [r["strategy_id"] for r in runs if r["state"] != "REJECTED"],
                    "rejected": {r["strategy_id"]: r["reasons"] for r in runs if r["state"] == "REJECTED"},
                    "runs": runs})
    return out


def live(repo: Repository, strategy_id: str | None = None) -> list[dict]:
    out = []
    for r in repo.runs(states=ACTIVE, strategy_id=strategy_id):
        f = repo.get_fixture(r["fixture_key"])
        out.append({"run": r, "fixture": f, "bets": repo.bets_for_run(r["id"])})
    return out


def positions(repo: Repository, s: Settings) -> list[dict]:
    out = []
    held = [st.value for st in RunState if st.has_position] + [RunState.SUSPENDED.value]
    for r in repo.runs(states=held):
        bets = _bets(repo, r["id"])
        if not bets:
            continue
        f = repo.get_fixture(r["fixture_key"])
        score = tuple(r["data"].get("score", (0, 0)))
        row: dict[str, Any] = {"run_id": r["id"], "strategy": r["strategy_id"], "state": r["state"],
                               "fixture": f"{f['home']} vs {f['away']}" if f else r["fixture_key"],
                               "score": score, "minute": r["data"].get("last_minute"),
                               "stake_total": round(sum(b.stake for b in bets), 2),
                               "worst_case": round(worst_case_loss(bets, s.commission_rate, floor=score), 2),  # type: ignore[arg-type]
                               "model": r["data"].get("model")}
        if r["strategy_id"].startswith("prime"):
            o = prime_outcomes(bets, (1, 1), s.commission_rate)
            row["scenarios"] = {"non_draw": round(o.non_draw, 2), "1-1": round(o.target_score, 2),
                                "other_draw": round(o.other_draw, 2)}
        out.append(row)
    return out


def performance(repo: Repository, since: datetime | None = None) -> dict[str, Any]:
    """ROI = net / total worst-case liability risked; yield = net / total stake (both PAPER)."""
    rows = [r for r in repo.settlements_since(since) if not r["void"]]
    by: dict[str, dict[str, float]] = defaultdict(lambda: {"trades": 0, "wins": 0, "net": 0.0, "stake": 0.0,
                                                          "risked": 0.0, "gross_win": 0.0, "gross_loss": 0.0})
    for r in rows:
        d = by[r["strategy_id"]]
        d["trades"] += 1
        d["wins"] += 1 if r["net"] > 0 else 0
        d["net"] += r["net"]
        d["stake"] += r["stake_total"]
        d["risked"] += r["max_liability"]
        if r["net"] > 0:
            d["gross_win"] += r["net"]
        else:
            d["gross_loss"] += -r["net"]
    out = {}
    for k, d in by.items():
        out[k] = {"trades": int(d["trades"]), "wins": int(d["wins"]),
                  "win_rate": round(d["wins"] / d["trades"], 3) if d["trades"] else None,
                  "net": round(d["net"], 2), "yield_on_stake": round(d["net"] / d["stake"], 4) if d["stake"] else None,
                  "roi_on_risk": round(d["net"] / d["risked"], 4) if d["risked"] else None,
                  "profit_factor": round(d["gross_win"] / d["gross_loss"], 3) if d["gross_loss"] else None}
    total_net = sum(r["net"] for r in rows)
    return {"by_strategy": out, "total_net": round(total_net, 2), "trades": len(rows), "label": "PAPER"}


def bankroll(repo: Repository, s: Settings, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    rm = RiskManager(repo, s)
    exp = rm.open_exposures()
    dd, ddf = rm.drawdown()
    realized = sum(r["net"] for r in repo.settlements_since(None))
    return {"label": "PAPER", "bankroll_football": s.bankroll_football, "bankroll_prime": s.bankroll_prime,
            "realized_total": round(realized, 2), "realized_today": round(rm.realized_today(now), 2),
            "realized_week": round(rm.realized_week(now), 2), "open_positions": len(exp),
            "open_worst_case": round(sum(exp.values()), 2), "drawdown": round(dd, 2), "drawdown_pct": round(ddf, 4),
            "limits": {"max_loss_per_match": s.max_loss_per_match, "daily": s.daily_loss_limit,
                       "weekly": s.weekly_loss_limit, "concurrent": s.max_concurrent_exposure,
                       "max_open_positions": s.max_open_positions, "max_drawdown_pct": s.max_drawdown_pct},
            "paused": rm.paused, "emergency_stop": rm.stopped}
