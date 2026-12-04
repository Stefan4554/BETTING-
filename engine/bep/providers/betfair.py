"""Betfair Exchange API-NG adapter — READ ONLY.

This module deliberately contains no order-placement calls (placeOrders etc.).
Paper execution is simulated from the order books fetched here.

Auth: interactive login (POST identitysso /api/login with X-Application) or certificate
login (identitysso-cert /api/certlogin) when BETFAIR_CERT_FILE/KEY_FILE are set.
Calls: SportsAPING/v1.0/listMarketCatalogue, listMarketBook (EX_BEST_OFFERS, depth 3).

IMPORTANT: a *delayed* application key returns prices delayed by up to ~180 s; in-play
paper results with a delayed key are not representative. A live key is a paid,
one-off Betfair activation. Betfair availability and terms for residents of Slovenia
must be verified by the user before use.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from ..db import Repository
from ..domain import Fixture, MarketBook, MarketStatus, RunnerBook, utcnow
from ..pricing import PriceSize
from .base import HttpConfig, HttpProvider, NotConfigured, ProviderError
from .reconcile import best_match, split_event_name

# our market code -> Betfair marketType
MARKET_TYPES = {
    "MATCH_ODDS": "MATCH_ODDS", "CORRECT_SCORE": "CORRECT_SCORE", "FH_OVER_UNDER_05": "FIRST_HALF_GOALS_05",
    **{f"OVER_UNDER_{n:02d}": f"OVER_UNDER_{n:02d}" for n in (5, 15, 25, 35, 45, 55, 65, 75, 85)},
}
REVERSE_TYPES = {v: k for k, v in MARKET_TYPES.items()}
SOCCER = "1"


def runner_code(market: str, runner_name: str, home: str, away: str) -> str:
    n = runner_name.strip()
    if market == "MATCH_ODDS":
        if n.lower() in ("the draw", "draw"):
            return "DRAW"
        return "HOME" if n == home else "AWAY" if n == away else n.upper()
    if market == "CORRECT_SCORE":
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", n)
        if m:
            return f"{int(m.group(1))}-{int(m.group(2))}"
        return {"any other home win": "ANY_OTHER_HOME_WIN", "any other away win": "ANY_OTHER_AWAY_WIN",
                "any other draw": "ANY_OTHER_DRAW"}.get(n.lower(), n.upper())
    if n.lower().startswith("over"):
        return "OVER"
    if n.lower().startswith("under"):
        return "UNDER"
    return n.upper()


def parse_book(fixture_key: str, market: str, cat: dict, book: dict, fetched_at: datetime, home: str,
               away: str) -> MarketBook:
    names = {r["selectionId"]: r["runnerName"] for r in cat.get("runners", [])}
    prio = {r["selectionId"]: r.get("sortPriority") for r in cat.get("runners", [])}
    runners: dict[str, RunnerBook] = {}
    for r in book.get("runners", []):
        if r.get("status") not in (None, "ACTIVE"):
            continue
        code = runner_code(market, names.get(r["selectionId"], str(r["selectionId"])), home, away)
        if market == "MATCH_ODDS" and prio.get(r["selectionId"]) in (1, 2, 3):
            code = {1: "HOME", 2: "AWAY", 3: "DRAW"}[prio[r["selectionId"]]]  # Betfair convention
        ex = r.get("ex", {})
        runners[code] = RunnerBook(
            code,
            [PriceSize(p["price"], p["size"]) for p in ex.get("availableToBack", [])],
            [PriceSize(p["price"], p["size"]) for p in ex.get("availableToLay", [])],
            r.get("lastPriceTraded"), r.get("totalMatched"))
    st = book.get("status", "INACTIVE")
    status = MarketStatus(st) if st in MarketStatus.__members__ else MarketStatus.INACTIVE
    return MarketBook(fixture_key, market, book["marketId"], status, bool(book.get("inplay")), runners,
                      book.get("totalMatched"), fetched_at, "betfair")


class Betfair:
    name = "betfair"

    def __init__(self, app_key: str | None, username: str | None, password: str | None, endpoint: str,
                 identity: str, repo: Repository | None = None, cert: tuple[str, str] | None = None,
                 http: HttpProvider | None = None):
        if not (app_key and username and password):
            raise NotConfigured("BETFAIR_APP_KEY / BETFAIR_USERNAME / BETFAIR_PASSWORD not set")
        self.app_key, self.username, self.password = app_key, username, password
        self.endpoint, self.identity, self.cert = endpoint, identity, cert
        client = httpx.AsyncClient(timeout=10.0, cert=cert) if cert else None
        self.http = http or HttpProvider(HttpConfig("betfair", endpoint, rate_per_s=5, burst=10), repo, client)
        self.token: str | None = None
        self.token_at: datetime | None = None
        self.catalogue: dict[str, dict[str, dict]] = {}  # fixture_key -> market code -> catalogue entry

    async def login(self) -> None:
        if self.cert:
            url = self.identity.replace("identitysso.", "identitysso-cert.") + "/certlogin"
        else:
            url = self.identity + "/login"
        r = await self.http.client.post(url, data={"username": self.username, "password": self.password},
                                        headers={"X-Application": self.app_key, "Accept": "application/json",
                                                 "Content-Type": "application/x-www-form-urlencoded"})
        body = r.json()
        token = body.get("token") or body.get("sessionToken")
        if (body.get("status") or body.get("loginStatus")) not in ("SUCCESS",) or not token:
            raise ProviderError(f"betfair login failed: {body.get('error') or body.get('loginStatus')}")
        self.token, self.token_at = token, utcnow()

    async def _rpc(self, method: str, params: dict) -> Any:
        if not self.token or (self.token_at and utcnow() - self.token_at > timedelta(hours=3)):
            await self.login()
        body = {"jsonrpc": "2.0", "method": f"SportsAPING/v1.0/{method}", "params": params, "id": 1}
        res = await self.http.request("POST", "", json=body, headers={
            "X-Application": self.app_key, "X-Authentication": self.token or "", "Content-Type": "application/json"},
            url=self.endpoint)
        if isinstance(res, dict) and "error" in res:
            raise ProviderError(f"betfair {method}: {res['error']}")
        return res["result"]

    async def map_fixture(self, fixture: Fixture) -> str | None:
        """Find the Betfair event for a fixture by teams + kick-off. Ambiguous -> None (fail closed)."""
        if "betfair" in fixture.provider_ids:
            return fixture.provider_ids["betfair"]
        start = fixture.kickoff - timedelta(hours=1)
        end = fixture.kickoff + timedelta(hours=1)
        events = await self._rpc("listEvents", {"filter": {
            "eventTypeIds": [SOCCER],
            "marketStartTime": {"from": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "to": end.strftime("%Y-%m-%dT%H:%M:%SZ")}}})
        cands = []
        for e in events:
            ev = e["event"]
            teams = split_event_name(ev.get("name", ""))
            if not teams:
                continue
            od = datetime.fromisoformat(ev["openDate"].replace("Z", "+00:00")).astimezone(timezone.utc)
            cands.append((ev["id"], teams[0], teams[1], od))
        m = best_match(fixture.home, fixture.away, fixture.kickoff, cands)
        if m is None:
            return None
        fixture.provider_ids["betfair"] = m[0]
        return m[0]

    async def _catalogue(self, fixture: Fixture, markets: list[str]) -> dict[str, dict]:
        cached = self.catalogue.setdefault(fixture.key, {})
        missing = [m for m in markets if m not in cached and m in MARKET_TYPES]
        if missing:
            ev = await self.map_fixture(fixture)
            if ev is None:
                raise ProviderError(f"no Betfair event matched for {fixture.label}")
            cats = await self._rpc("listMarketCatalogue", {
                "filter": {"eventIds": [ev], "marketTypeCodes": [MARKET_TYPES[m] for m in missing]},
                "marketProjection": ["RUNNER_DESCRIPTION", "MARKET_START_TIME", "EVENT"], "maxResults": 50})
            for c in cats:
                mt = c.get("description", {}).get("marketType") or c.get("marketType")
                code = REVERSE_TYPES.get(mt) if mt else None
                if code is None:
                    # marketType not projected: infer from market name
                    nm = c.get("marketName", "")
                    code = {"Match Odds": "MATCH_ODDS", "Correct Score": "CORRECT_SCORE"}.get(nm)
                    mo = re.match(r"Over/Under (\d)\.5 Goals", nm)
                    code = code or (f"OVER_UNDER_{int(mo.group(1)) * 10 + 5:02d}" if mo else None)
                    code = code or ("FH_OVER_UNDER_05" if nm.startswith("First Half Goals 0.5") else None)
                if code:
                    cached[code] = c
        return cached

    async def books(self, fixture: Fixture, markets: list[str]) -> dict[str, MarketBook]:
        cat = await self._catalogue(fixture, markets)
        ids = {cat[m]["marketId"]: m for m in markets if m in cat}
        if not ids:
            return {}
        res = await self._rpc("listMarketBook", {
            "marketIds": list(ids), "priceProjection": {"priceData": ["EX_BEST_OFFERS"],
                                                        "exBestOffersOverrides": {"bestPricesDepth": 3}}})
        now = utcnow()
        return {ids[b["marketId"]]: parse_book(fixture.key, ids[b["marketId"]], cat[ids[b["marketId"]]], b, now,
                                               fixture.home, fixture.away) for b in res}
