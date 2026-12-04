"""Paper execution against observed order books. No real orders are ever sent."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .domain import MarketBook, MarketStatus
from .pricing import Bet, FillResult, Side, partial_hedge, simulate_fill


@dataclass(frozen=True)
class PaperExecution:
    status: str  # MATCHED | PARTIAL | LAPSED | REJECTED
    fill: FillResult | None
    side: Side
    requested: float
    limit_odds: float | None
    reason: str | None = None


class PaperBroker:
    def __init__(self, liquidity_share: float = 0.5, slippage_ticks: int = 1, min_market_matched: float = 0.0):
        self.liquidity_share = liquidity_share
        self.slippage_ticks = slippage_ticks
        self.min_market_matched = min_market_matched

    def _precheck(self, book: MarketBook | None, selection: str) -> str | None:
        if book is None:
            return "market book unavailable"
        if book.status is not MarketStatus.OPEN:
            return f"market {book.status.value}"
        if book.runner(selection) is None:
            return f"selection {selection} not in market"
        if self.min_market_matched and (book.total_matched or 0) < self.min_market_matched:
            return f"market matched volume {book.total_matched} < {self.min_market_matched}"
        return None

    def place(self, book: MarketBook | None, selection: str, side: Side, stake: float,
              limit_odds: float | None) -> PaperExecution:
        why = self._precheck(book, selection)
        if why:
            return PaperExecution("REJECTED", None, side, stake, limit_odds, why)
        rb = book.runner(selection)  # type: ignore[union-attr]
        ladder = rb.back if side is Side.BACK else rb.lay
        fr = simulate_fill(side, stake, ladder, limit_odds, self.liquidity_share, self.slippage_ticks)
        if fr.matched <= 0:
            return PaperExecution("LAPSED", fr, side, stake, limit_odds, "no liquidity within limit")
        return PaperExecution("MATCHED" if fr.fully_matched else "PARTIAL", fr, side, stake, limit_odds)

    def close(self, book: MarketBook | None, bets: Sequence[Bet], market: str, selection: str,
              fraction: float = 1.0) -> PaperExecution:
        """Hedge (green-up) the selection at executable prices; may fill partially."""
        why = self._precheck(book, selection)
        if why:
            return PaperExecution("REJECTED", None, Side.BACK, 0.0, None, why)
        rb = book.runner(selection)  # type: ignore[union-attr]
        held = [b for b in bets if b.market == market and b.selection == selection]
        h = partial_hedge(held, market, selection, fraction, rb.best_back, rb.best_lay)
        if h is None:
            return PaperExecution("REJECTED", None, Side.BACK, 0.0, None, "nothing to hedge or no opposing price")
        ladder = rb.back if h.side is Side.BACK else rb.lay
        fr = simulate_fill(h.side, round(h.stake, 2), ladder, None, self.liquidity_share, self.slippage_ticks)
        if fr.matched <= 0:
            return PaperExecution("LAPSED", fr, h.side, h.stake, h.odds, "no liquidity to hedge")
        return PaperExecution("MATCHED" if fr.fully_matched else "PARTIAL", fr, h.side, h.stake, h.odds)
