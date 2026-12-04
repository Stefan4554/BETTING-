"""Backtest / paper performance metrics.

Definitions (denominators stated explicitly):
  yield_on_stake = net P/L / total matched stake (backer's stake, all legs)
  roi_on_risk    = net P/L / total max worst-case loss committed per trade
  win_rate       = trades with net > 0 / trades
  profit_factor  = sum(winning nets) / |sum(losing nets)|
  max_drawdown   = largest peak-to-trough fall of cumulative net P/L
"""
from __future__ import annotations

import random
from collections import defaultdict
from typing import Any, Callable, Sequence


def max_drawdown(nets: Sequence[float]) -> float:
    peak = cum = dd = 0.0
    for n in nets:
        cum += n
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return dd


def losing_streaks(nets: Sequence[float]) -> dict[int, int]:
    dist: dict[int, int] = defaultdict(int)
    cur = 0
    for n in nets:
        if n < 0:
            cur += 1
        else:
            if cur:
                dist[cur] += 1
            cur = 0
    if cur:
        dist[cur] += 1
    return dict(sorted(dist.items()))


def summary(trades: Sequence[dict]) -> dict[str, Any]:
    nets = [t["net"] for t in trades]
    n = len(nets)
    if n == 0:
        return {"trades": 0}
    stake = sum(t["stake"] for t in trades)
    risked = sum(t["risked"] for t in trades)
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x < 0]
    mean = sum(nets) / n
    sd = (sum((x - mean) ** 2 for x in nets) / (n - 1)) ** 0.5 if n > 1 else 0.0
    return {
        "trades": n, "net": round(sum(nets), 2), "avg_per_trade": round(mean, 3),
        "ev_per_trade_95ci": [round(mean - 1.96 * sd / n ** 0.5, 3), round(mean + 1.96 * sd / n ** 0.5, 3)] if n > 1 else None,
        "win_rate": round(len(wins) / n, 4), "yield_on_stake": round(sum(nets) / stake, 4) if stake else None,
        "roi_on_risk": round(sum(nets) / risked, 4) if risked else None,
        "profit_factor": round(sum(wins) / -sum(losses), 3) if losses else None,
        "max_drawdown": round(max_drawdown(nets), 2), "losing_streaks": losing_streaks(nets),
    }


def breakdown(trades: Sequence[dict], key: Callable[[dict], Any]) -> dict[str, Any]:
    groups: dict[Any, list[dict]] = defaultdict(list)
    for t in trades:
        groups[key(t)].append(t)
    return {str(k): summary(v) for k, v in sorted(groups.items(), key=lambda kv: str(kv[0]))}


def minute_bucket(t: dict) -> str:
    m = t.get("entry_minute")
    if m is None:
        return "n/a"
    b = int(m // 15) * 15
    return f"{b:02d}-{b + 14:02d}"


def odds_bucket(t: dict) -> str:
    o = t.get("entry_odds")
    if o is None:
        return "n/a"
    for lo, hi in ((1.0, 1.5), (1.5, 2.0), (2.0, 3.0), (3.0, 5.0), (5.0, 10.0), (10.0, 1000.0)):
        if lo <= o < hi:
            return f"{lo:.1f}-{hi:.1f}"
    return "n/a"


def out_of_sample(trades: Sequence[dict], train_frac: float = 0.7) -> dict[str, Any]:
    """Chronological split. Nothing is fitted here; the split shows whether performance
    observed early persists later (a minimal overfitting check)."""
    ts = sorted(trades, key=lambda t: t["date"])
    k = int(len(ts) * train_frac)
    return {"in_sample": summary(ts[:k]), "out_of_sample": summary(ts[k:]), "split": train_frac}


def monte_carlo(nets: Sequence[float], runs: int = 2000, seed: int = 11) -> dict[str, Any]:
    """Bootstrap resampling (with replacement) of the trade sequence."""
    if not nets:
        return {}
    rng = random.Random(seed)
    finals, dds = [], []
    n = len(nets)
    for _ in range(runs):
        seq = [nets[rng.randrange(n)] for _ in range(n)]
        finals.append(sum(seq))
        dds.append(max_drawdown(seq))
    finals.sort()
    dds.sort()

    def q(xs: list[float], p: float) -> float:
        return round(xs[min(len(xs) - 1, int(p * len(xs)))], 2)

    return {"runs": runs, "final_net_p05": q(finals, 0.05), "final_net_p50": q(finals, 0.5),
            "final_net_p95": q(finals, 0.95), "prob_loss": round(sum(1 for f in finals if f < 0) / runs, 4),
            "max_dd_p50": q(dds, 0.5), "max_dd_p95": q(dds, 0.95)}
