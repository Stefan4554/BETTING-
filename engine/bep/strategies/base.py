"""Strategy interface. Strategies are pure: they read context and return actions.

The engine owns persistence, risk checks, paper execution and notifications.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Sequence

from ..config import StrategyConfig
from ..domain import Fixture, LiveSnapshot, MarketBook, MatchStatus, PrematchOdds, TeamHistory
from ..pricing import Bet, Side, green_up
from ..states import RunState


@dataclass
class Qualification:
    qualified: bool | None  # None = cannot decide (insufficient data) -> fail closed (not monitored)
    reasons: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class OpenLeg:
    tag: str  # unique per run; the idempotency key for the paper order
    market: str
    selection: str
    side: Side
    stake: float
    limit_odds: float | None  # BACK: minimum acceptable; LAY: maximum acceptable; None = any
    reason: str


@dataclass(frozen=True)
class CloseLeg:
    tag: str
    market: str
    selection: str
    fraction: float
    reason: str


@dataclass(frozen=True)
class Transition:
    state: RunState
    reason: str


@dataclass(frozen=True)
class Notify:
    tag: str  # dedup within the run
    kind: str
    text: str


Action = OpenLeg | CloseLeg | Transition | Notify


@dataclass
class TickContext:
    fixture: Fixture
    snap: LiveSnapshot
    books: dict[str, MarketBook]
    bets: list[Bet]
    done_tags: set[str]
    state: RunState
    now: datetime
    commission_rate: float
    run_data: dict[str, Any]

    @property
    def minute(self) -> float:
        return self.snap.minute or 0.0

    @property
    def total_goals(self) -> int:
        return self.snap.home_goals + self.snap.away_goals

    def bets_in(self, market: str, selection: str | None = None) -> list[Bet]:
        return [b for b in self.bets if b.market == market and (selection is None or b.selection == selection)]

    def is_flat(self, market: str, selection: str) -> bool:
        """True if the position in this selection has (near) equal P/L win or lose."""
        mb = self.bets_in(market, selection)
        if not mb:
            return True
        win = sum(b.pnl(True) for b in mb)
        lose = sum(b.pnl(False) for b in mb)
        return abs(win - lose) < 0.05

    def cashout_value(self, market: str, selection: str) -> float | None:
        """Equal-outcome (green-up) value of our position in one selection, gross."""
        book = self.books.get(market)
        if book is None:
            return None
        rb = book.runner(selection)
        if rb is None:
            return None
        mb = self.bets_in(market, selection)
        if not mb:
            return 0.0
        h = green_up(mb, market, selection, rb.best_back, rb.best_lay)
        if h is None:
            win = sum(b.pnl(True) for b in mb)
            return win
        return h.pnl_if_selection_wins


class Strategy:
    id: str = "base"
    markets_needed: Sequence[str] = ()

    def __init__(self, cfg: StrategyConfig):
        self.cfg = cfg

    @property
    def version(self) -> str:
        return self.cfg.version

    @property
    def approved(self) -> bool:
        return bool(self.cfg.get("approved", False))

    def prematch(self, fixture: Fixture, home: TeamHistory | None, away: TeamHistory | None,
                 odds: list[PrematchOdds]) -> Qualification:
        raise NotImplementedError

    def required_markets(self, ctx: TickContext) -> list[str]:
        return list(self.markets_needed)

    def on_tick(self, ctx: TickContext) -> list[Action]:
        raise NotImplementedError

    def settle_ready(self, snap: LiveSnapshot, markets: set[str]) -> bool:
        """Can every market we hold be resolved from this snapshot?"""
        if snap.status is MatchStatus.FINISHED:
            return True
        if markets and all(m.startswith("FH_") for m in markets):
            return snap.status in (MatchStatus.HALF_TIME, MatchStatus.SECOND_HALF)
        return False

    def monitoring_checkpoints(self) -> list[int]:
        return []


def in_window(minute: float, start: float, end: float) -> bool:
    return start <= minute <= end


def score_is(snap: LiveSnapshot, target: Sequence[int] | None) -> bool:
    return target is None or (snap.home_goals, snap.away_goals) == tuple(target)
