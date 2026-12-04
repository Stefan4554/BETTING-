"""Exchange pricing and settlement mathematics.

Everything here is deterministic and pure. All money values are in the account
currency, odds are decimal (Betfair style). Liability of a lay = stake * (odds - 1).

Settlement vs. intermediate hedging
-----------------------------------
* ``settle_*`` functions answer: "if the match ended with this final score, what
  is the P/L of the matched bets?" Commission is charged per market on positive
  *net* market winnings (Betfair's model), never on a single bet in isolation.
* ``hedge_*`` / ``green_up_*`` functions answer: "what additional bet at an
  executable price right now would equalise (or reduce) the P/L across outcomes?"
  They operate on prices actually available in the order book, not on reference
  prices, and the result is a *new matched bet* that is then settled like any other.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Iterable, Sequence

EPS = 1e-9


class Side(str, Enum):
    BACK = "BACK"
    LAY = "LAY"


@dataclass(frozen=True)
class Bet:
    """A matched (or simulated matched) exchange bet."""

    market: str  # e.g. "MATCH_ODDS", "CORRECT_SCORE", "OVER_UNDER_15", "FH_OVER_UNDER_05"
    selection: str  # e.g. "DRAW", "1-1", "OVER"
    side: Side
    stake: float  # backer's stake (for a lay: the backer's stake you accepted)
    odds: float

    def __post_init__(self) -> None:
        if self.stake < 0:
            raise ValueError("stake must be >= 0")
        if self.odds <= 1.0:
            raise ValueError("decimal odds must be > 1.0")

    @property
    def liability(self) -> float:
        """Maximum amount that can be lost on this bet alone."""
        return self.stake if self.side is Side.BACK else self.stake * (self.odds - 1.0)

    def pnl(self, selection_won: bool) -> float:
        """Gross P/L of this bet given whether its selection won (no commission)."""
        if self.side is Side.BACK:
            return self.stake * (self.odds - 1.0) if selection_won else -self.stake
        return -self.stake * (self.odds - 1.0) if selection_won else self.stake


def liability(side: Side, stake: float, odds: float) -> float:
    return Bet("_", "_", side, stake, odds).liability


# ---------------------------------------------------------------------------
# Market resolution: final score -> winning selection per market
# ---------------------------------------------------------------------------

CS_MAX_LISTED = 3  # Betfair CORRECT_SCORE lists 0-0 .. 3-3, plus "Any Other ..." buckets


def correct_score_selection(home: int, away: int) -> str:
    if home <= CS_MAX_LISTED and away <= CS_MAX_LISTED:
        return f"{home}-{away}"
    if home > away:
        return "ANY_OTHER_HOME_WIN"
    if away > home:
        return "ANY_OTHER_AWAY_WIN"
    return "ANY_OTHER_DRAW"


def match_odds_selection(home: int, away: int) -> str:
    return "HOME" if home > away else "AWAY" if away > home else "DRAW"


def over_under_selection(total_goals: int, line: float) -> str:
    return "OVER" if total_goals > line else "UNDER"


@dataclass(frozen=True)
class FinalState:
    """Information required to resolve every market we trade."""

    home: int
    away: int
    ht_home: int | None = None
    ht_away: int | None = None

    def winner(self, market: str) -> str:
        if market == "MATCH_ODDS":
            return match_odds_selection(self.home, self.away)
        if market == "CORRECT_SCORE":
            return correct_score_selection(self.home, self.away)
        if market.startswith("OVER_UNDER_"):
            line = int(market.rsplit("_", 1)[1]) / 10.0
            return over_under_selection(self.home + self.away, line)
        if market.startswith("FH_OVER_UNDER_"):
            if self.ht_home is None or self.ht_away is None:
                raise ValueError("half-time score required to settle a first-half market")
            line = int(market.rsplit("_", 1)[1]) / 10.0
            return over_under_selection(self.ht_home + self.ht_away, line)
        raise ValueError(f"unknown market {market!r}")


def ou_market(line: float, first_half: bool = False) -> str:
    """Market code for an over/under line, e.g. 1.5 -> OVER_UNDER_15."""
    code = f"OVER_UNDER_{int(round(line * 10)):02d}"
    return "FH_" + code if first_half else code


# ---------------------------------------------------------------------------
# Settlement
# ---------------------------------------------------------------------------


def market_gross_pnl(bets: Iterable[Bet], winning_selection: str) -> float:
    return sum(b.pnl(b.selection == winning_selection) for b in bets)


def apply_commission(net_market_pnl: float, commission_rate: float) -> float:
    """Betfair-style: commission only on positive net market winnings."""
    if not 0.0 <= commission_rate < 1.0:
        raise ValueError("commission_rate must be in [0, 1)")
    return net_market_pnl * (1.0 - commission_rate) if net_market_pnl > 0 else net_market_pnl


def group_by_market(bets: Iterable[Bet]) -> dict[str, list[Bet]]:
    out: dict[str, list[Bet]] = {}
    for b in bets:
        out.setdefault(b.market, []).append(b)
    return out


@dataclass(frozen=True)
class Settlement:
    gross: float
    commission: float
    net: float
    by_market: dict[str, float]


def settle(bets: Sequence[Bet], final: FinalState, commission_rate: float = 0.0) -> Settlement:
    by_market: dict[str, float] = {}
    gross_total = 0.0
    net_total = 0.0
    for market, mbets in group_by_market(bets).items():
        g = market_gross_pnl(mbets, final.winner(market))
        n = apply_commission(g, commission_rate)
        by_market[market] = n
        gross_total += g
        net_total += n
    return Settlement(gross=gross_total, commission=gross_total - net_total, net=net_total, by_market=by_market)


# ---------------------------------------------------------------------------
# Prime (Lay Draw + Back Correct Score) closed-form helpers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PrimeOutcomes:
    non_draw: float
    target_score: float  # the backed correct score lands (e.g. 1-1)
    other_draw: float  # a draw that is not the backed score (0-0, 2-2, 3-3, any other draw)

    @property
    def worst(self) -> float:
        return min(self.non_draw, self.target_score, self.other_draw)

    @property
    def best(self) -> float:
        return max(self.non_draw, self.target_score, self.other_draw)


def prime_outcomes_simple(lay_stake: float, lay_odds: float, back_stake: float, back_odds: float,
                          commission_rate: float = 0.0) -> PrimeOutcomes:
    """Closed form for a single lay-draw bet L@A plus a single back-1-1 bet B@C.

    Before commission:
      non-draw     =  L - B
      1-1          =  B*(C-1) - L*(A-1)
      other draw   = -L*(A-1) - B
    Commission is applied per market on positive net winnings: in the non-draw case
    only the Match Odds market wins; in the 1-1 case only the Correct Score market wins.
    """
    lay = Bet("MATCH_ODDS", "DRAW", Side.LAY, lay_stake, lay_odds)
    back = Bet("CORRECT_SCORE", "1-1", Side.BACK, back_stake, back_odds)
    return prime_outcomes([lay, back], target_score=(1, 1), commission_rate=commission_rate)


def prime_outcomes(bets: Sequence[Bet], target_score: tuple[int, int] = (1, 1),
                   commission_rate: float = 0.0) -> PrimeOutcomes:
    """Scenario P/L for a combined lay-draw / back-correct-score position (any number of fills)."""
    other_draw = (0, 0) if target_score != (0, 0) else (2, 2)
    return PrimeOutcomes(
        non_draw=settle(bets, FinalState(1, 0), commission_rate).net,
        target_score=settle(bets, FinalState(*target_score), commission_rate).net,
        other_draw=settle(bets, FinalState(*other_draw), commission_rate).net,
    )


def scenario_table(bets: Sequence[Bet], commission_rate: float = 0.0, max_goals: int = 6,
                   ht: tuple[int, int] | None = None) -> dict[tuple[int, int], float]:
    """Net P/L for every final score up to ``max_goals`` per side."""
    out: dict[tuple[int, int], float] = {}
    for h in range(max_goals + 1):
        for a in range(max_goals + 1):
            fs = FinalState(h, a, *(ht if ht else (None, None)))
            out[(h, a)] = settle(bets, fs, commission_rate).net
    return out


def worst_case_loss(bets: Sequence[Bet], commission_rate: float = 0.0, max_goals: int = 8,
                    floor: tuple[int, int] = (0, 0), ht_known: tuple[int, int] | None = None) -> float:
    """Most negative settlement over every final score reachable from ``floor``.

    Returned as a positive number (0 if no outcome loses). If first-half markets are in
    the position and the half-time score is not yet known, both FH outcomes are tried.
    """
    has_fh = any(b.market.startswith("FH_") for b in bets)
    if has_fh and ht_known is None:
        hts: list[tuple[int, int] | None] = [floor, (floor[0] + 1, floor[1])]
    else:
        hts = [ht_known]
    worst = 0.0
    for h_t in hts:
        lo_h = max(floor[0], h_t[0]) if h_t else floor[0]
        lo_a = max(floor[1], h_t[1]) if h_t else floor[1]
        for h in range(lo_h, lo_h + max_goals + 1):
            for a in range(lo_a, lo_a + max_goals + 1):
                fs = FinalState(h, a, *(h_t if h_t else (None, None)))
                worst = min(worst, settle(bets, fs, commission_rate).net)
    return -worst


# ---------------------------------------------------------------------------
# Hedging / green-up at executable prices
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HedgeInstruction:
    side: Side
    stake: float
    odds: float
    pnl_if_selection_wins: float
    pnl_if_selection_loses: float


def selection_exposure(bets: Iterable[Bet], market: str, selection: str) -> tuple[float, float]:
    """Gross P/L in this market if ``selection`` wins vs. if it loses.

    Only valid for positions where every other selection in the market has identical
    P/L (true for all strategies in this system: one selection traded per market).
    """
    mbets = [b for b in bets if b.market == market]
    if any(b.selection != selection for b in mbets):
        raise ValueError("selection_exposure requires a single-selection position in the market")
    return (market_gross_pnl(mbets, selection), market_gross_pnl(mbets, "__other__"))


def green_up(bets: Sequence[Bet], market: str, selection: str, best_back: float | None,
             best_lay: float | None) -> HedgeInstruction | None:
    """Bet that equalises P/L across win/lose for ``selection`` at an executable price.

    best_back: best price at which WE can back right now (top of available-to-back).
    best_lay:  best price at which WE can lay right now (top of available-to-lay).
    """
    win, lose = selection_exposure(bets, market, selection)
    if abs(win - lose) < 0.005:
        return None
    if win > lose:
        if best_lay is None:
            return None
        stake = (win - lose) / best_lay
        return HedgeInstruction(Side.LAY, stake, best_lay, win - stake * (best_lay - 1), lose + stake)
    if best_back is None:
        return None
    stake = (lose - win) / best_back
    return HedgeInstruction(Side.BACK, stake, best_back, win + stake * (best_back - 1), lose - stake)


def partial_hedge(bets: Sequence[Bet], market: str, selection: str, fraction: float,
                  best_back: float | None, best_lay: float | None) -> HedgeInstruction | None:
    """Hedge only ``fraction`` (0..1] of the full green-up stake."""
    full = green_up(bets, market, selection, best_back, best_lay)
    if full is None:
        return None
    if not 0 < fraction <= 1:
        raise ValueError("fraction must be in (0, 1]")
    s = full.stake * fraction
    win, lose = selection_exposure(bets, market, selection)
    if full.side is Side.LAY:
        return HedgeInstruction(Side.LAY, s, full.odds, win - s * (full.odds - 1), lose + s)
    return HedgeInstruction(Side.BACK, s, full.odds, win + s * (full.odds - 1), lose - s)


def back_cashout_value(stake: float, matched_odds: float, lay_now: float) -> float:
    """Equal-profit cash-out of a single back bet by laying at ``lay_now`` (gross)."""
    return stake * matched_odds / lay_now - stake


def lay_cashout_value(stake: float, matched_odds: float, back_now: float) -> float:
    """Equal-profit cash-out of a single lay bet by backing at ``back_now`` (gross)."""
    return stake - stake * matched_odds / back_now


# ---------------------------------------------------------------------------
# Order book, ticks, slippage, partial fills
# ---------------------------------------------------------------------------

# Betfair price ladder increments: (upper bound inclusive, increment)
_LADDER: list[tuple[float, float]] = [
    (2.0, 0.01), (3.0, 0.02), (4.0, 0.05), (6.0, 0.1), (10.0, 0.2),
    (20.0, 0.5), (30.0, 1.0), (50.0, 2.0), (100.0, 5.0), (1000.0, 10.0),
]


def tick_size(price: float) -> float:
    for upper, inc in _LADDER:
        if price < upper - EPS:
            return inc
    return 10.0


def move_ticks(price: float, ticks: int) -> float:
    """Move ``ticks`` along the Betfair ladder (positive = longer odds)."""
    p = price
    step = 1 if ticks > 0 else -1
    for _ in range(abs(ticks)):
        if step > 0:
            p = round(p + tick_size(p), 2)
        else:
            lower_inc = tick_size(p - EPS * 10) if p > 1.01 else 0.01
            p = max(1.01, round(p - lower_inc, 2))
    return min(p, 1000.0)


@dataclass(frozen=True)
class PriceSize:
    price: float
    size: float


@dataclass
class FillResult:
    requested: float
    matched: float
    avg_odds: float | None
    fills: list[PriceSize] = field(default_factory=list)

    @property
    def unmatched(self) -> float:
        return max(0.0, self.requested - self.matched)

    @property
    def fully_matched(self) -> bool:
        return self.unmatched < 0.01


def simulate_fill(side: Side, stake: float, ladder: Sequence[PriceSize], limit_odds: float | None = None,
                  liquidity_share: float = 0.5, slippage_ticks: int = 0) -> FillResult:
    """Simulate matching against a displayed order book.

    For BACK we consume the available-to-back ladder (best = highest price first); for
    LAY we consume available-to-lay (best = lowest price first). Only ``liquidity_share``
    of displayed size is assumed obtainable (queue position / competing traders), and the
    achieved price is degraded by ``slippage_ticks``. Orders beyond ``limit_odds`` are not
    matched (they would rest unmatched on a real exchange; in paper mode they lapse).
    """
    if stake <= 0:
        return FillResult(stake, 0.0, None)
    if side is Side.BACK:
        levels = sorted(ladder, key=lambda ps: -ps.price)
        acceptable = (lambda p: limit_odds is None or p >= limit_odds - EPS)
        worsen = -slippage_ticks
    else:
        levels = sorted(ladder, key=lambda ps: ps.price)
        acceptable = (lambda p: limit_odds is None or p <= limit_odds + EPS)
        worsen = slippage_ticks
    remaining = stake
    fills: list[PriceSize] = []
    for lvl in levels:
        if remaining <= 0.005:
            break
        price = move_ticks(lvl.price, worsen) if worsen else lvl.price
        if not acceptable(price):
            break
        take = min(remaining, lvl.size * liquidity_share)
        if take <= 0:
            continue
        fills.append(PriceSize(price, round(take, 2)))
        remaining -= take
    matched = round(sum(f.size for f in fills), 2)
    avg = sum(f.price * f.size for f in fills) / matched if matched > 0 else None
    return FillResult(stake, matched, round(avg, 4) if avg else None, fills)


# ---------------------------------------------------------------------------
# Probability helpers
# ---------------------------------------------------------------------------


def implied_probability(odds: float) -> float:
    return 1.0 / odds


def back_ev(prob: float, odds: float, stake: float = 1.0, commission_rate: float = 0.0) -> float:
    """Expected value of a single back bet, commission on the win only."""
    win = stake * (odds - 1.0) * (1.0 - commission_rate)
    return prob * win - (1.0 - prob) * stake


def lay_ev(prob_selection: float, odds: float, stake: float = 1.0, commission_rate: float = 0.0) -> float:
    win = stake * (1.0 - commission_rate)
    return (1.0 - prob_selection) * win - prob_selection * stake * (odds - 1.0)


def position_ev(bets: Sequence[Bet], score_probs: dict[tuple[int, int], float],
                commission_rate: float = 0.0, ht: tuple[int, int] | None = None) -> float:
    """Expected net P/L of a multi-market position under a JOINT final-score distribution.

    Using the joint distribution means correlated markets (draw vs 1-1) are handled
    correctly; no independence assumption is made between legs.
    """
    total_p = sum(score_probs.values())
    if total_p <= 0:
        raise ValueError("empty probability distribution")
    ev = 0.0
    for (h, a), p in score_probs.items():
        fs = FinalState(h, a, *(ht if ht else (None, None)))
        ev += p * settle(bets, fs, commission_rate).net
    return ev / total_p


def best_price(levels: Sequence[PriceSize], side: Side) -> float | None:
    if not levels:
        return None
    return max(l.price for l in levels) if side is Side.BACK else min(l.price for l in levels)


Scorer = Callable[[int, int], float]
