"""Deterministic risk controls. Exits (exposure-reducing hedges) are always permitted;
new exposure must pass every check. Nothing here ever increases a stake."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence
from zoneinfo import ZoneInfo

from .config import Settings
from .db import Repository
from .pricing import Bet, worst_case_loss
from .states import RunState

PRIME_IDS = {"prime_small", "prime_recovery"}


@dataclass(frozen=True)
class RiskDecision:
    ok: bool
    reason: str
    worst_case_after: float = 0.0


class RiskManager:
    def __init__(self, repo: Repository, settings: Settings):
        self.repo = repo
        self.s = settings

    # ---- switches ----
    @property
    def paused(self) -> bool:
        return bool(self.repo.get_state("paused", False))

    @property
    def stopped(self) -> bool:
        return bool(self.repo.get_state("emergency_stop", False))

    def pause(self, by: str) -> None:
        self.repo.set_state("paused", True)
        self.repo.risk_event("pause", {"by": by})

    def resume(self, by: str) -> None:
        if self.stopped:
            raise RuntimeError("emergency stop active; clear it explicitly via /stop off or the API")
        self.repo.set_state("paused", False)
        self.repo.risk_event("resume", {"by": by})

    def emergency_stop(self, by: str, on: bool = True) -> None:
        self.repo.set_state("emergency_stop", on)
        if on:
            self.repo.set_state("paused", True)
        self.repo.risk_event("emergency_stop" if on else "emergency_stop_cleared", {"by": by})

    # ---- aggregates ----
    def _local_midnight(self, now: datetime) -> datetime:
        tz = ZoneInfo(self.s.timezone)
        loc = now.astimezone(tz)
        return loc.replace(hour=0, minute=0, second=0, microsecond=0)

    def realized_since(self, since: datetime) -> float:
        return sum(r["net"] for r in self.repo.settlements_since(since))

    def realized_today(self, now: datetime) -> float:
        return self.realized_since(self._local_midnight(now))

    def realized_week(self, now: datetime) -> float:
        mid = self._local_midnight(now)
        return self.realized_since(mid - timedelta(days=mid.weekday()))

    def open_exposures(self, exclude_run: int | None = None) -> dict[int, float]:
        """Worst-case loss of every run currently holding a position (actual matched bets)."""
        out: dict[int, float] = {}
        active = [s.value for s in RunState if s.has_position] + [RunState.SUSPENDED.value]
        for run in self.repo.runs(states=active):
            if run["id"] == exclude_run:
                continue
            bets = [Bet(b["market"], b["selection"], _side(b["side"]), b["stake"], b["odds"])
                    for b in self.repo.bets_for_run(run["id"])]
            if not bets:
                continue
            floor = tuple(run["data"].get("score", (0, 0)))
            out[run["id"]] = worst_case_loss(bets, self.s.commission_rate, floor=floor)  # type: ignore[arg-type]
        return out

    def drawdown(self) -> tuple[float, float]:
        """(current drawdown, as fraction of peak equity) over all settled paper trades."""
        equity = self.s.bankroll_football + self.s.bankroll_prime
        peak = equity
        dd = 0.0
        for r in self.repo.settlements_since(None):
            equity += r["net"]
            peak = max(peak, equity)
            dd = peak - equity
        return dd, (dd / peak if peak > 0 else 1.0)

    # ---- checks ----
    def check_open(self, run_id: int, strategy_id: str, existing: Sequence[Bet], new: Bet, now: datetime,
                   score: tuple[int, int] = (0, 0), strategy_max_loss: float | None = None,
                   is_new_position: bool = False) -> RiskDecision:
        if self.stopped:
            return RiskDecision(False, "emergency stop active")
        if self.paused:
            return RiskDecision(False, "trading paused")
        if not self.s.paper_trading or self.s.real_money_enabled:
            return RiskDecision(False, "real-money execution is disabled in this release")
        after = list(existing) + [new]
        wc = worst_case_loss(after, self.s.commission_rate, floor=score)
        cap = self.s.max_loss_per_match if strategy_max_loss is None else min(self.s.max_loss_per_match, strategy_max_loss)
        if wc > cap + 1e-6:
            return RiskDecision(False, f"max loss per match: worst case {wc:.2f} > {cap:.2f}", wc)
        bankroll = self.s.bankroll_prime if strategy_id in PRIME_IDS else self.s.bankroll_football
        if wc > bankroll:
            return RiskDecision(False, f"worst case {wc:.2f} exceeds strategy bankroll {bankroll:.2f}", wc)
        others = self.open_exposures(exclude_run=run_id)
        if is_new_position and len(others) >= self.s.max_open_positions:
            return RiskDecision(False, f"max open positions ({self.s.max_open_positions}) reached", wc)
        concurrent = sum(others.values()) + wc
        if concurrent > self.s.max_concurrent_exposure + 1e-6:
            return RiskDecision(False, f"concurrent exposure {concurrent:.2f} > {self.s.max_concurrent_exposure:.2f}", wc)
        day = -self.realized_today(now)
        if day + concurrent > self.s.daily_loss_limit + 1e-6:
            return RiskDecision(False, f"daily loss limit: realized loss {max(day, 0):.2f} + open worst case {concurrent:.2f} > {self.s.daily_loss_limit:.2f}", wc)
        week = -self.realized_week(now)
        if week + concurrent > self.s.weekly_loss_limit + 1e-6:
            return RiskDecision(False, f"weekly loss limit: realized loss {max(week, 0):.2f} + open worst case {concurrent:.2f} > {self.s.weekly_loss_limit:.2f}", wc)
        _, ddf = self.drawdown()
        if ddf > self.s.max_drawdown_pct:
            self.pause("drawdown-guard")
            return RiskDecision(False, f"drawdown {ddf:.1%} > {self.s.max_drawdown_pct:.0%}: trading auto-paused", wc)
        return RiskDecision(True, "ok", wc)


def _side(s: str):
    from .pricing import Side
    return Side(s)
