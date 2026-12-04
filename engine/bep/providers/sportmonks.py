"""Sportmonks Football API v3 adapter (fallback stats provider).

Endpoints: /fixtures/date/{date}, /livescores/inplay, /fixtures/{id}, /fixtures/multi/{ids}
with include=participants;league.country;scores;state;periods;statistics;events.
Field names follow the v3 docs; UNTESTED against the live API until a token is supplied,
and coverage (xG, statistics) depends on the subscription plan.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from ..db import Repository
from ..domain import Fixture, LiveSnapshot, MatchStatus, PrematchOdds, TeamHistory, utcnow
from .base import HttpConfig, HttpProvider, NotConfigured, NotSupported

STATE = {"NS": MatchStatus.NOT_STARTED, "INPLAY_1ST_HALF": MatchStatus.FIRST_HALF, "HT": MatchStatus.HALF_TIME,
         "INPLAY_2ND_HALF": MatchStatus.SECOND_HALF, "FT": MatchStatus.FINISHED, "AET": MatchStatus.FINISHED,
         "FT_PEN": MatchStatus.FINISHED, "POSTPONED": MatchStatus.POSTPONED, "CANCELLED": MatchStatus.CANCELLED,
         "ABANDONED": MatchStatus.ABANDONED, "SUSPENDED": MatchStatus.SUSPENDED, "INTERRUPTED": MatchStatus.INTERRUPTED,
         "INPLAY_ET": MatchStatus.EXTRA_TIME, "INPLAY_PENALTIES": MatchStatus.PENALTIES}
INCLUDE = "participants;league.country;scores;state;periods"


def _side(r: dict, loc: str) -> dict:
    for p in r.get("participants", []):
        if (p.get("meta") or {}).get("location") == loc:
            return p
    return {}


def parse_fixture(r: dict) -> Fixture:
    h, a = _side(r, "home"), _side(r, "away")
    lg = r.get("league") or {}
    return Fixture(key=f"sm:{r['id']}", league=lg.get("name", ""), country=(lg.get("country") or {}).get("name", ""),
                   home=h.get("name", "?"), away=a.get("name", "?"),
                   kickoff=datetime.fromtimestamp(r["starting_at_timestamp"], tz=timezone.utc),
                   provider="sportmonks", provider_ids={"sportmonks": str(r["id"])},
                   home_id=str(h.get("id")), away_id=str(a.get("id")), league_id=str(r.get("league_id")),
                   status=STATE.get((r.get("state") or {}).get("developer_name", ""), MatchStatus.UNKNOWN))


def _score(r: dict, desc: str) -> tuple[int | None, int | None]:
    h = a = None
    for s in r.get("scores", []):
        if s.get("description") == desc:
            g = (s.get("score") or {}).get("goals")
            if (s.get("score") or {}).get("participant") == "home":
                h = g
            else:
                a = g
    return h, a


def parse_snapshot(r: dict, fetched: datetime) -> LiveSnapshot:
    st = STATE.get((r.get("state") or {}).get("developer_name", ""), MatchStatus.UNKNOWN)
    minute = None
    for p in r.get("periods", []) or []:
        if p.get("ticking"):
            minute = float(p.get("minutes") or 0) + float(p.get("seconds") or 0) / 60
    h, a = _score(r, "CURRENT")
    hh, ha = _score(r, "1ST_HALF")
    return LiveSnapshot(f"sm:{r['id']}", st, minute, 1 if st is MatchStatus.FIRST_HALF else 2 if st is MatchStatus.SECOND_HALF else 0,
                        int(h or 0), int(a or 0), fetched, "sportmonks", ht_home=hh, ht_away=ha)


class Sportmonks:
    name = "sportmonks"

    def __init__(self, token: str | None, base: str, repo: Repository | None = None, http: HttpProvider | None = None):
        if not token:
            raise NotConfigured("SPORTMONKS_TOKEN not set")
        self.token = token
        self.http = http or HttpProvider(HttpConfig("sportmonks", base, rate_per_s=1.0, burst=3), repo)

    async def _get(self, path: str, **params: Any) -> Any:
        params = {"api_token": self.token, **params}
        return (await self.http.request("GET", path, params=params)).get("data", [])

    async def fixtures_on(self, day: date) -> list[Fixture]:
        return [parse_fixture(r) for r in await self._get(f"fixtures/date/{day.isoformat()}", include=INCLUDE)]

    async def live(self) -> list[tuple[Fixture, LiveSnapshot]]:
        now = utcnow()
        return [(parse_fixture(r), parse_snapshot(r, now)) for r in await self._get("livescores/inplay", include=INCLUDE)]

    async def snapshot(self, fixture: Fixture) -> LiveSnapshot:
        return parse_snapshot(await self._get(f"fixtures/{fixture.provider_ids['sportmonks']}", include=INCLUDE), utcnow())

    async def team_history(self, fixture: Fixture, side: str, n: int = 10) -> TeamHistory:
        raise NotSupported("sportmonks team history not implemented yet (use api_football)")

    async def prematch_odds(self, fixture: Fixture) -> list[PrematchOdds]:
        raise NotSupported("sportmonks odds require the odds add-on; not implemented")
