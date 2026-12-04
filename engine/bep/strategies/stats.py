"""Historical team statistics used by pre-match filters.

Each metric returns ``None`` when the underlying data is not available (e.g. a provider
that does not supply half-time scores or goal minutes). Filters then fail closed and
report the missing field instead of guessing.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Sequence

from ..domain import PastMatch, TeamHistory


@dataclass(frozen=True)
class TeamSample:
    team: str
    matches: list[PastMatch]

    @property
    def n(self) -> int:
        return len(self.matches)

    def _all(self, f: Callable[[PastMatch], float | int | None]) -> list[float] | None:
        vals = [f(m) for m in self.matches]
        if any(v is None for v in vals):
            return None
        return [float(v) for v in vals]  # type: ignore[arg-type]

    def fh_goals_scored(self) -> int | None:
        v = self._all(lambda m: m.team_fh_goals)
        return None if v is None else int(sum(v))

    def fh_totals(self) -> list[float] | None:
        return self._all(lambda m: m.fh_total)

    def sh_totals(self) -> list[float] | None:
        return self._all(lambda m: m.sh_total)

    def totals(self) -> list[float]:
        return [float(m.total) for m in self.matches]

    def over15_count(self) -> int:
        return sum(1 for m in self.matches if m.total >= 2)

    def ft_00_count(self) -> int:
        return sum(1 for m in self.matches if m.total == 0)

    def first_goal_minutes(self) -> list[float] | None:
        """Minutes of the first goal in matches that had a goal; None if any scoring match
        lacks goal-minute data."""
        out = []
        for m in self.matches:
            if m.total == 0:
                continue
            if not m.goal_minutes:
                return None
            out.append(float(min(m.goal_minutes)))
        return out

    def goals_for(self) -> list[int]:
        return [m.ft_home if m.team_is_home else m.ft_away for m in self.matches]

    def goals_against(self) -> list[int]:
        return [m.ft_away if m.team_is_home else m.ft_home for m in self.matches]


def sample(h: TeamHistory | None, window: int, before: datetime | None = None) -> TeamSample | None:
    """Most recent ``window`` matches strictly before ``before`` (no look-ahead)."""
    if h is None:
        return None
    ms = [m for m in h.matches if before is None or m.date < before]
    ms = sorted(ms, key=lambda m: m.date, reverse=True)[:window]
    return TeamSample(h.team, ms)


def mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None
