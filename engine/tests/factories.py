"""Test factories. All data here is SYNTHETIC and exists only to exercise code paths."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bep.domain import (Fixture, LiveSnapshot, MarketBook, MarketStatus, MatchStatus, PastMatch, PrematchOdds,
                        RunnerBook, TeamHistory)
from bep.pricing import PriceSize

T0 = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)


def fixture(key="t:1", league="Liga Portugal", country="Portugal", kickoff=T0) -> Fixture:
    return Fixture(key=key, league=league, country=country, home="Home FC", away="Away FC", kickoff=kickoff,
                   provider="test", provider_ids={"test": key})


def history(team: str, rows: list[tuple[int, int, int, int]], is_home=True, goal_min: int | None = 20,
            end=T0 - timedelta(days=1)) -> TeamHistory:
    """rows: (ft_h, ft_a, ht_h, ht_a) newest first."""
    ms = []
    for i, (fh, fa, hh, ha) in enumerate(rows):
        gms = None
        if fh + fa > 0 and goal_min is not None:
            gms = tuple(goal_min + k * 10 for k in range(fh + fa))
        ms.append(PastMatch(end - timedelta(days=7 * i), team if is_home else "X", "X" if is_home else team,
                            fh, fa, hh, ha, gms, team_is_home=is_home))
    return TeamHistory(team, ms, "test", T0)


def ladder(price: float, size: float = 500.0, depth: int = 3, step: float = 0.02, side="back") -> list[PriceSize]:
    if side == "back":
        return [PriceSize(round(price - i * step, 2), size) for i in range(depth)]
    return [PriceSize(round(price + i * step, 2), size) for i in range(depth)]


def runner(sel: str, back: float, lay: float, size=500.0) -> RunnerBook:
    step_b = 0.02 if back < 3 else 0.2
    step_l = 0.02 if lay < 3 else 0.2
    return RunnerBook(sel, ladder(back, size, step=step_b, side="back"), ladder(lay, size, step=step_l, side="lay"))


def book(fkey: str, market: str, runners: dict[str, tuple[float, float]], at: datetime,
         status=MarketStatus.OPEN, size=500.0) -> MarketBook:
    return MarketBook(fkey, market, f"1.{abs(hash(market)) % 10**6}", status, True,
                      {s: runner(s, b, l, size) for s, (b, l) in runners.items()}, 100000.0, at, "test")


def snap(fkey: str, minute: float, h: int, a: int, at: datetime, status=None, half=None, ht=None) -> LiveSnapshot:
    if status is None:
        status = MatchStatus.FIRST_HALF if minute <= 45 else MatchStatus.SECOND_HALF
    if half is None:
        half = 1 if status is MatchStatus.FIRST_HALF else 2 if status is MatchStatus.SECOND_HALF else 0
    return LiveSnapshot(fkey, status, minute, half, h, a, at, "test",
                        ht_home=ht[0] if ht else None, ht_away=ht[1] if ht else None)


def odds(fkey: str, market: str, sel: str, price: float) -> PrematchOdds:
    return PrematchOdds(fkey, market, sel, price, "test", T0 - timedelta(hours=2), "test")


# Histories that satisfy every pre-match filter for the goal strategies
GOALY = [(2, 1, 1, 1), (3, 1, 1, 0), (2, 2, 1, 1), (1, 1, 0, 1), (3, 2, 2, 0),
         (2, 1, 1, 0), (2, 0, 1, 0), (4, 1, 2, 1), (1, 2, 1, 0), (3, 0, 1, 0)]
