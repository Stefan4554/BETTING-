"""API-Football (api-sports.io v3) adapter.

Endpoints used (all GET, header ``x-apisports-key``):
  /fixtures?date=YYYY-MM-DD&timezone=UTC     daily fixtures
  /fixtures?live=all                         live fixtures (score, elapsed, extra)
  /fixtures?ids=a-b-c                        up to 20 fixtures incl. events + statistics
  /fixtures?team=ID&last=N&status=FT-AET-PEN team history
  /odds?fixture=ID                           pre-match bookmaker odds

Limitations (documented, not hidden): no server-side timestamp per update (we stamp
fetch time), clock granularity is 1 minute, stoppage-time announcements are not
provided, xG availability depends on league coverage. Untested against the live API
until a key is supplied.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from ..db import Repository
from ..domain import Fixture, LiveSnapshot, MatchStatus, PastMatch, PrematchOdds, TeamHistory, utcnow
from .base import HttpConfig, HttpProvider, NotConfigured, ProviderError

STATUS = {
    "TBD": MatchStatus.NOT_STARTED, "NS": MatchStatus.NOT_STARTED, "1H": MatchStatus.FIRST_HALF,
    "HT": MatchStatus.HALF_TIME, "2H": MatchStatus.SECOND_HALF, "ET": MatchStatus.EXTRA_TIME,
    "BT": MatchStatus.EXTRA_TIME, "P": MatchStatus.PENALTIES, "SUSP": MatchStatus.SUSPENDED,
    "INT": MatchStatus.INTERRUPTED, "FT": MatchStatus.FINISHED, "AET": MatchStatus.FINISHED,
    "PEN": MatchStatus.FINISHED, "PST": MatchStatus.POSTPONED, "CANC": MatchStatus.CANCELLED,
    "ABD": MatchStatus.ABANDONED, "AWD": MatchStatus.FINISHED, "WO": MatchStatus.FINISHED,
    "LIVE": MatchStatus.UNKNOWN,
}

STAT_MAP = {
    "Shots on Goal": "shots_on_target", "Total Shots": "shots", "Ball Possession": "possession",
    "Corner Kicks": "corners", "expected_goals": "xg", "Red Cards": "red_cards", "Yellow Cards": "yellow_cards",
    "Dangerous Attacks": "dangerous_attacks", "Attacks": "attacks",
}


def _num(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip().rstrip("%")
        try:
            return float(v)
        except ValueError:
            return None
    return float(v)


def parse_fixture(r: dict) -> Fixture:
    fx, lg, tm = r["fixture"], r["league"], r["teams"]
    return Fixture(
        key=f"af:{fx['id']}", league=lg.get("name", ""), country=lg.get("country", ""),
        home=tm["home"]["name"], away=tm["away"]["name"],
        kickoff=datetime.fromisoformat(fx["date"].replace("Z", "+00:00")).astimezone(timezone.utc),
        provider="api_football", provider_ids={"api_football": str(fx["id"])},
        home_id=str(tm["home"]["id"]), away_id=str(tm["away"]["id"]), league_id=str(lg.get("id")),
        status=STATUS.get(fx["status"]["short"], MatchStatus.UNKNOWN))


def parse_snapshot(r: dict, fetched_at: datetime) -> LiveSnapshot:
    fx = r["fixture"]
    st = STATUS.get(fx["status"]["short"], MatchStatus.UNKNOWN)
    elapsed = fx["status"].get("elapsed")
    extra = fx["status"].get("extra") or 0
    minute = None if elapsed is None else float(elapsed) + float(extra)
    half = 1 if st is MatchStatus.FIRST_HALF else 2 if st is MatchStatus.SECOND_HALF else 0
    ht = (r.get("score") or {}).get("halftime") or {}
    stats: dict[str, dict[str, float | None]] = {}
    for i, side in enumerate(r.get("statistics") or []):
        key = "home" if i == 0 else "away"
        for s in side.get("statistics", []):
            name = STAT_MAP.get(s.get("type"))
            if name:
                stats.setdefault(name, {})[key] = _num(s.get("value"))
    for ev in r.get("events") or []:
        if ev.get("type") == "Card" and ev.get("detail") in ("Red Card", "Second Yellow card"):
            side = "home" if ev["team"]["id"] == r["teams"]["home"]["id"] else "away"
            d = stats.setdefault("red_cards_events", {"home": 0, "away": 0})
            d[side] = (d.get(side) or 0) + 1
    if "red_cards" not in stats and "red_cards_events" in stats:
        stats["red_cards"] = stats.pop("red_cards_events")
    goals = r.get("goals") or {}
    return LiveSnapshot(
        fixture_key=f"af:{fx['id']}", status=st, minute=minute, half=half,
        home_goals=int(goals.get("home") or 0), away_goals=int(goals.get("away") or 0),
        observed_at=fetched_at, source="api_football",
        ht_home=ht.get("home"), ht_away=ht.get("away"), stats=stats)


def parse_history(team_id: str, team_name: str, rows: list[dict], events_by_fixture: dict[str, list[int]]) -> TeamHistory:
    ms = []
    for r in rows:
        fx = r["fixture"]
        if STATUS.get(fx["status"]["short"]) is not MatchStatus.FINISHED:
            continue
        ft = r["score"].get("fulltime") or r["goals"]
        ht = r["score"].get("halftime") or {}
        is_home = str(r["teams"]["home"]["id"]) == str(team_id)
        gm = events_by_fixture.get(str(fx["id"]))
        ms.append(PastMatch(
            date=datetime.fromisoformat(fx["date"].replace("Z", "+00:00")),
            home=r["teams"]["home"]["name"], away=r["teams"]["away"]["name"],
            ft_home=int(ft["home"]), ft_away=int(ft["away"]), ht_home=ht.get("home"), ht_away=ht.get("away"),
            goal_minutes=tuple(gm) if gm is not None else None, team_is_home=is_home))
    return TeamHistory(team_name, ms, "api_football", utcnow())


def goal_minutes(r: dict) -> list[int]:
    out = []
    for ev in r.get("events") or []:
        if ev.get("type") == "Goal" and ev.get("detail") != "Missed Penalty":
            t = ev.get("time") or {}
            out.append(int(t.get("elapsed") or 0))  # stoppage-time goals are recorded at 45 / 90
    return out


def parse_odds(fixture_key: str, rows: list[dict], fetched_at: datetime) -> list[PrematchOdds]:
    out = []
    for r in rows:
        for bm in r.get("bookmakers", []):
            for bet in bm.get("bets", []):
                if bet.get("name") != "Goals Over/Under":
                    continue
                for v in bet.get("values", []):
                    label = str(v.get("value", ""))
                    parts = label.split()
                    if len(parts) != 2 or parts[0] not in ("Over", "Under"):
                        continue
                    try:
                        line = float(parts[1])
                        price = float(v["odd"])
                    except (ValueError, KeyError):
                        continue
                    market = f"OVER_UNDER_{int(round(line * 10)):02d}"
                    out.append(PrematchOdds(fixture_key, market, parts[0].upper(), price, bm.get("name", "?"),
                                            fetched_at, "api_football"))
    return out


class ApiFootball:
    name = "api_football"

    def __init__(self, key: str | None, base: str, repo: Repository | None = None, daily_limit: int | None = 100,
                 http: HttpProvider | None = None):
        if not key:
            raise NotConfigured("API_FOOTBALL_KEY not set")
        self.key = key
        self.http = http or HttpProvider(HttpConfig("api_football", base, rate_per_s=0.5, burst=3,
                                                    daily_limit=daily_limit), repo)

    async def _get(self, path: str, **params: Any) -> list[dict]:
        data = await self.http.request("GET", path, params=params, headers={"x-apisports-key": self.key})
        errs = data.get("errors")
        if errs:
            raise ProviderError(f"api_football errors: {errs}")
        return data.get("response", [])

    async def fixtures_on(self, day: date) -> list[Fixture]:
        return [parse_fixture(r) for r in await self._get("fixtures", date=day.isoformat(), timezone="UTC")]

    async def live(self) -> list[tuple[Fixture, LiveSnapshot]]:
        now = utcnow()
        return [(parse_fixture(r), parse_snapshot(r, now)) for r in await self._get("fixtures", live="all")]

    async def snapshots(self, fixtures: list[Fixture]) -> dict[str, LiveSnapshot]:
        """Detailed snapshots (incl. statistics/events) for up to 20 fixtures per call."""
        out: dict[str, LiveSnapshot] = {}
        ids = [f.provider_ids["api_football"] for f in fixtures if "api_football" in f.provider_ids]
        for i in range(0, len(ids), 20):
            now = utcnow()
            for r in await self._get("fixtures", ids="-".join(ids[i:i + 20])):
                s = parse_snapshot(r, now)
                out[s.fixture_key] = s
        return out

    async def snapshot(self, fixture: Fixture) -> LiveSnapshot:
        snaps = await self.snapshots([fixture])
        if fixture.key not in snaps:
            raise ProviderError(f"no snapshot for {fixture.key}")
        return snaps[fixture.key]

    async def team_history(self, fixture: Fixture, side: str, n: int = 10) -> TeamHistory:
        team_id = fixture.home_id if side == "home" else fixture.away_id
        name = fixture.home if side == "home" else fixture.away
        if not team_id:
            raise ProviderError("team id unknown")
        rows = await self._get("fixtures", team=team_id, last=n, status="FT-AET-PEN")
        ids = [str(r["fixture"]["id"]) for r in rows]
        events: dict[str, list[int]] = {}
        for i in range(0, len(ids), 20):
            for r in await self._get("fixtures", ids="-".join(ids[i:i + 20])):
                events[str(r["fixture"]["id"])] = goal_minutes(r)
        return parse_history(team_id, name, rows, events)

    async def prematch_odds(self, fixture: Fixture) -> list[PrematchOdds]:
        fid = fixture.provider_ids.get("api_football")
        if not fid:
            return []
        return parse_odds(fixture.key, await self._get("odds", fixture=fid), utcnow())
