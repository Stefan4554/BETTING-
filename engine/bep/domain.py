"""Provider-neutral domain types. Every observation carries its source and timestamp."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from .pricing import PriceSize


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MatchStatus(str, Enum):
    NOT_STARTED = "NS"
    FIRST_HALF = "1H"
    HALF_TIME = "HT"
    SECOND_HALF = "2H"
    EXTRA_TIME = "ET"
    PENALTIES = "P"
    FINISHED = "FT"
    SUSPENDED = "SUSP"
    INTERRUPTED = "INT"
    POSTPONED = "PST"
    CANCELLED = "CANC"
    ABANDONED = "ABD"
    UNKNOWN = "UNK"

    @property
    def is_live(self) -> bool:
        return self in (MatchStatus.FIRST_HALF, MatchStatus.HALF_TIME, MatchStatus.SECOND_HALF)

    @property
    def is_terminal(self) -> bool:
        return self in (MatchStatus.FINISHED, MatchStatus.CANCELLED, MatchStatus.ABANDONED, MatchStatus.POSTPONED)


@dataclass
class Fixture:
    key: str  # internal canonical id, e.g. "af:123456"
    league: str
    country: str
    home: str
    away: str
    kickoff: datetime
    provider: str
    provider_ids: dict[str, str] = field(default_factory=dict)  # provider -> id (incl. betfair event id)
    home_id: str | None = None
    away_id: str | None = None
    league_id: str | None = None
    status: MatchStatus = MatchStatus.NOT_STARTED

    @property
    def label(self) -> str:
        return f"{self.home} vs {self.away}"


@dataclass(frozen=True)
class PastMatch:
    """One historical match from a team's perspective sample (verified provider data)."""

    date: datetime
    home: str
    away: str
    ft_home: int
    ft_away: int
    ht_home: int | None
    ht_away: int | None
    goal_minutes: tuple[int, ...] | None = None  # all goals' minutes, if provider supplies events
    team_is_home: bool = True

    @property
    def total(self) -> int:
        return self.ft_home + self.ft_away

    @property
    def fh_total(self) -> int | None:
        return None if self.ht_home is None or self.ht_away is None else self.ht_home + self.ht_away

    @property
    def sh_total(self) -> int | None:
        fh = self.fh_total
        return None if fh is None else self.total - fh

    @property
    def team_fh_goals(self) -> int | None:
        if self.ht_home is None or self.ht_away is None:
            return None
        return self.ht_home if self.team_is_home else self.ht_away

    @property
    def first_goal_minute(self) -> int | None:
        if self.total == 0:
            return None
        if not self.goal_minutes:
            return None
        return min(self.goal_minutes)


@dataclass
class TeamHistory:
    team: str
    matches: list[PastMatch]
    source: str
    fetched_at: datetime


@dataclass
class LiveSnapshot:
    fixture_key: str
    status: MatchStatus
    minute: float | None
    half: int  # 1, 2 or 0 (unknown / not playing)
    home_goals: int
    away_goals: int
    observed_at: datetime  # when the provider says the data was produced (or fetched, if not provided)
    source: str
    added_time: float | None = None
    ht_home: int | None = None
    ht_away: int | None = None
    stats: dict[str, Any] = field(default_factory=dict)  # shots, shots_on_target, xg, possession, corners, cards...

    @property
    def score(self) -> tuple[int, int]:
        return (self.home_goals, self.away_goals)

    def stat(self, name: str, side: str) -> float | None:
        v = self.stats.get(name, {})
        return v.get(side) if isinstance(v, dict) else None


class MarketStatus(str, Enum):
    OPEN = "OPEN"
    SUSPENDED = "SUSPENDED"
    CLOSED = "CLOSED"
    INACTIVE = "INACTIVE"


@dataclass
class RunnerBook:
    selection: str  # normalised selection code ("DRAW", "1-1", "OVER")
    back: list[PriceSize]  # available to back (prices we can back at)
    lay: list[PriceSize]  # available to lay (prices we can lay at)
    last_traded: float | None = None
    total_matched: float | None = None

    @property
    def best_back(self) -> float | None:
        return max((p.price for p in self.back), default=None)

    @property
    def best_lay(self) -> float | None:
        return min((p.price for p in self.lay), default=None)


@dataclass
class MarketBook:
    fixture_key: str
    market: str  # normalised market code
    market_id: str  # provider id (e.g. Betfair 1.234567)
    status: MarketStatus
    in_play: bool
    runners: dict[str, RunnerBook]
    total_matched: float | None
    observed_at: datetime
    source: str

    def runner(self, selection: str) -> RunnerBook | None:
        return self.runners.get(selection)


@dataclass(frozen=True)
class PrematchOdds:
    fixture_key: str
    market: str
    selection: str
    odds: float
    bookmaker: str
    observed_at: datetime
    source: str


@dataclass
class DataQuality:
    ok: bool
    issues: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    def fail(self, msg: str) -> None:
        self.ok = False
        self.issues.append(msg)
