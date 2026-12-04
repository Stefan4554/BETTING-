"""Replay provider: serves timestamped historical (or recorded) data with a movable clock.

Used for backtests, demos and tests. It returns only observations whose timestamp is
<= the current replay clock, so strategies cannot see the future (no look-ahead).

File format (JSON)::

  {"meta": {"source": "...", "synthetic": true|false, "exchange_prices": true|false},
   "fixtures": [{
      "key": "...", "league": "...", "country": "...", "home": "...", "away": "...",
      "kickoff": "ISO-8601",
      "home_history": [{"date","home","away","ft":[h,a],"ht":[h,a]|null,"goal_minutes":[...]|null,"team_is_home":bool}],
      "away_history": [...],
      "prematch_odds": [{"market","selection","odds","bookmaker","observed_at"}],
      "timeline": [{"t": "ISO", "snapshot": {"status","minute","half","home","away","ht":[h,a]|null,"stats":{}},
                    "books": {"MARKET": {"status","market_id","total_matched",
                                         "runners": {"SEL": {"back": [[p,s],...], "lay": [[p,s],...]}}}}}]
   }]}
"""
from __future__ import annotations

import bisect
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..domain import (Fixture, LiveSnapshot, MarketBook, MarketStatus, MatchStatus, PastMatch, PrematchOdds,
                      RunnerBook, TeamHistory)
from ..pricing import PriceSize
from .base import ProviderError


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


@dataclass
class _Entry:
    t: datetime
    snapshot: dict
    books: dict


class ReplayData:
    def __init__(self, raw: dict):
        self.meta = raw.get("meta", {})
        self.fixtures: dict[str, Fixture] = {}
        self.hist: dict[str, tuple[TeamHistory, TeamHistory]] = {}
        self.odds: dict[str, list[PrematchOdds]] = {}
        self.timeline: dict[str, list[_Entry]] = {}
        src = self.meta.get("source", "replay")
        for f in raw["fixtures"]:
            fx = Fixture(f["key"], f["league"], f["country"], f["home"], f["away"], _dt(f["kickoff"]), "replay",
                         {"replay": f["key"]})
            self.fixtures[fx.key] = fx
            self.hist[fx.key] = (self._hist(f["home"], f.get("home_history", []), src),
                                 self._hist(f["away"], f.get("away_history", []), src))
            self.odds[fx.key] = [PrematchOdds(fx.key, o["market"], o["selection"], float(o["odds"]),
                                              o.get("bookmaker", "?"), _dt(o["observed_at"]), src)
                                 for o in f.get("prematch_odds", [])]
            tl = sorted((_Entry(_dt(e["t"]), e["snapshot"], e.get("books", {})) for e in f.get("timeline", [])),
                        key=lambda e: e.t)
            self.timeline[fx.key] = tl

    @staticmethod
    def _hist(team: str, rows: list[dict], src: str) -> TeamHistory:
        ms = [PastMatch(_dt(r["date"]), r["home"], r["away"], r["ft"][0], r["ft"][1],
                        (r.get("ht") or [None, None])[0], (r.get("ht") or [None, None])[1],
                        tuple(r["goal_minutes"]) if r.get("goal_minutes") is not None else None,
                        r.get("team_is_home", True)) for r in rows]
        return TeamHistory(team, ms, src, datetime.min)

    @classmethod
    def load(cls, path: str | Path) -> "ReplayData":
        return cls(json.loads(Path(path).read_text()))


class ReplayProvider:
    """Implements both the stats and exchange provider interfaces over ReplayData."""

    name = "replay"

    def __init__(self, data: ReplayData):
        self.data = data
        self.now: datetime | None = None

    def set_time(self, now: datetime) -> None:
        self.now = now

    def _entry(self, key: str) -> _Entry | None:
        if self.now is None:
            raise ProviderError("replay clock not set")
        tl = self.data.timeline.get(key, [])
        i = bisect.bisect_right([e.t for e in tl], self.now) - 1
        return tl[i] if i >= 0 else None

    async def fixtures_on(self, day: date) -> list[Fixture]:
        return [f for f in self.data.fixtures.values() if f.kickoff.date() == day]

    async def live(self) -> list[tuple[Fixture, LiveSnapshot]]:
        out = []
        for k, f in self.data.fixtures.items():
            s = await self._snap(k)
            if s and s.status.is_live:
                out.append((f, s))
        return out

    async def _snap(self, key: str) -> LiveSnapshot | None:
        e = self._entry(key)
        if e is None:
            return None
        s = e.snapshot
        ht = s.get("ht") or [None, None]
        return LiveSnapshot(key, MatchStatus(s["status"]), s.get("minute"), s.get("half", 0), s["home"], s["away"],
                            e.t, self.data.meta.get("source", "replay"), s.get("added_time"), ht[0], ht[1],
                            s.get("stats", {}))

    async def snapshot(self, fixture: Fixture) -> LiveSnapshot:
        s = await self._snap(fixture.key)
        if s is None:
            raise ProviderError("no observation yet")
        return s

    async def team_history(self, fixture: Fixture, side: str, n: int = 10) -> TeamHistory:
        h, a = self.data.hist[fixture.key]
        th = h if side == "home" else a
        # no look-ahead: only matches before kick-off
        return TeamHistory(th.team, [m for m in th.matches if m.date < fixture.kickoff], th.source, th.fetched_at)

    async def prematch_odds(self, fixture: Fixture) -> list[PrematchOdds]:
        return [o for o in self.data.odds[fixture.key] if o.observed_at <= fixture.kickoff]

    async def map_fixture(self, fixture: Fixture) -> str | None:
        return fixture.key

    async def books(self, fixture: Fixture, markets: list[str]) -> dict[str, MarketBook]:
        e = self._entry(fixture.key)
        if e is None:
            return {}
        out = {}
        for m in markets:
            b: dict[str, Any] | None = e.books.get(m)
            if b is None:
                continue
            runners = {sel: RunnerBook(sel, [PriceSize(p, s) for p, s in r.get("back", [])],
                                       [PriceSize(p, s) for p, s in r.get("lay", [])])
                       for sel, r in b.get("runners", {}).items()}
            out[m] = MarketBook(fixture.key, m, b.get("market_id", m), MarketStatus(b.get("status", "OPEN")), True,
                                runners, b.get("total_matched"), e.t, self.data.meta.get("source", "replay"))
        return out

    def times(self) -> list[datetime]:
        return sorted({e.t for tl in self.data.timeline.values() for e in tl})
