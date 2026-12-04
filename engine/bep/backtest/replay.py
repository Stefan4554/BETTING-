"""Event-driven historical replay through the SAME engine used live.

No look-ahead: at each decision time the engine only sees the latest observation with
timestamp <= that time; pre-match filters only see history before kick-off.
Execution realism: decision delay (book read at t + delay), slippage ticks, liquidity
share and partial fills via the paper broker; suspensions block execution.
If the dataset has no historical exchange prices the report is labelled INCOMPLETE.
"""
from __future__ import annotations

import asyncio
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any

from ..config import Settings, StrategyConfig
from ..db import Repository, create_all, make_engine
from ..engine import Engine
from ..providers.replay import ReplayData, ReplayProvider
from . import metrics


async def _replay(data: ReplayData, cfgs: dict[str, StrategyConfig], s: Settings, delay_s: float) -> Repository:
    tmp = Path(tempfile.mkdtemp()) / "bt.db"
    repo = Repository(make_engine(f"sqlite:///{tmp}"))
    create_all(repo.eng)
    eng = Engine(repo, s, cfgs)
    prov = ReplayProvider(data)
    for f in data.fixtures.values():
        prov.set_time(f.kickoff - timedelta(hours=1))
        eng.qualify(f, await prov.team_history(f, "home"), await prov.team_history(f, "away"), await prov.prematch_odds(f))
    from ..worker import Worker
    w = Worker(s, repo, eng, prov, prov)
    for key, tl in data.timeline.items():
        f = data.fixtures[key]
        for e in tl:
            prov.set_time(e.t)
            snap = await prov.snapshot(f)
            decide = e.t + timedelta(seconds=delay_s)
            prov.set_time(decide)
            books = await prov.books(f, w.markets_for(f, snap))
            eng.tick(f, snap, books, decide)
    return repo


def run_backtest(path: str | Path, cfgs: dict[str, StrategyConfig], s: Settings, delay_s: float = 3.0,
                 monte_carlo: int = 2000) -> dict[str, Any]:
    data = ReplayData.load(path)
    s = s.model_copy(update={"database_url": "sqlite://"})
    repo = asyncio.run(_replay(data, cfgs, s, delay_s))
    trades = []
    for st in repo.settlements_since(None):
        if st["void"]:
            continue
        run = repo.get_run_by_id(st["run_id"])
        f = data.fixtures[run["fixture_key"]]
        trades.append({"strategy": run["strategy_id"], "net": st["net"], "stake": st["stake_total"],
                       "risked": st["max_liability"], "league": f"{f.country} / {f.league}", "date": f.kickoff,
                       "entry_minute": run["data"].get("entry_minute"), "entry_odds": run["data"].get("entry_odds")})
    meta = data.meta
    status = "COMPLETE"
    warnings = []
    if not meta.get("exchange_prices", False):
        status = "INCOMPLETE"
        warnings.append("dataset has no historical exchange prices: entries/exits cannot be simulated faithfully")
    if meta.get("synthetic"):
        warnings.append("SYNTHETIC DATA — exercises code paths only; NOT evidence of profitability")
    if len(trades) < 200:
        warnings.append(f"only {len(trades)} trades: far too few for reliable conclusions")
    by_strat: dict[str, Any] = {}
    for sid in sorted({t["strategy"] for t in trades}):
        tt = [t for t in trades if t["strategy"] == sid]
        by_strat[sid] = {
            "summary": metrics.summary(tt), "by_league": metrics.breakdown(tt, lambda t: t["league"]),
            "by_entry_minute": metrics.breakdown(tt, metrics.minute_bucket),
            "by_odds": metrics.breakdown(tt, metrics.odds_bucket), "chronological_oos": metrics.out_of_sample(tt),
            "monte_carlo": metrics.monte_carlo([t["net"] for t in tt], monte_carlo)}
    rejections: dict[str, int] = {}
    for r in repo.runs(states=["REJECTED"]):
        rejections[r["strategy_id"]] = rejections.get(r["strategy_id"], 0) + 1
    return {"label": "HISTORICAL SIMULATION (paper) — not verified live results", "status": status,
            "warnings": warnings, "source": meta.get("source"), "fixtures": len(data.fixtures),
            "settings": {"commission": s.commission_rate, "slippage_ticks": s.slippage_ticks,
                         "liquidity_share": s.liquidity_share, "decision_delay_s": delay_s},
            "strategy_versions": {k: v.version for k, v in cfgs.items()},
            "overall": metrics.summary(trades), "by_strategy": by_strat, "rejected_runs": rejections}
