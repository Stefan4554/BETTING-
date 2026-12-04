"""Adapter parsing tests on payloads shaped like the providers' documented responses.
These are MOCK tests: no live API was called (no credentials available)."""
import asyncio
from datetime import date, datetime, timezone

import httpx
import pytest
import respx

from bep.domain import MarketStatus, MatchStatus
from bep.providers import api_football as af
from bep.providers import betfair as bf
from bep.providers.base import HttpConfig, HttpProvider, NotConfigured, NotSupported, ProviderError
from bep.providers.oddalerts import OddAlerts
from bep.providers.reconcile import best_match, name_similarity
from bep.providers.registry import StatsRouter

NOW = datetime(2026, 12, 5, 16, 0, tzinfo=timezone.utc)

AF_LIVE = {
    "fixture": {"id": 99, "date": "2026-12-05T15:00:00+00:00", "status": {"short": "1H", "elapsed": 45, "extra": 2}},
    "league": {"id": 94, "name": "Primeira Liga", "country": "Portugal"},
    "teams": {"home": {"id": 1, "name": "Porto"}, "away": {"id": 2, "name": "Braga"}},
    "goals": {"home": 1, "away": 0}, "score": {"halftime": {"home": None, "away": None}},
    "statistics": [{"team": {"id": 1}, "statistics": [{"type": "Shots on Goal", "value": 4}, {"type": "Ball Possession", "value": "61%"}, {"type": "expected_goals", "value": "1.12"}]},
                   {"team": {"id": 2}, "statistics": [{"type": "Shots on Goal", "value": 1}, {"type": "Ball Possession", "value": "39%"}, {"type": "expected_goals", "value": "0.30"}]}],
    "events": [{"type": "Goal", "detail": "Normal Goal", "time": {"elapsed": 31, "extra": None}, "team": {"id": 1}},
               {"type": "Card", "detail": "Red Card", "time": {"elapsed": 40}, "team": {"id": 2}}],
}


def test_api_football_snapshot_parsing():
    s = af.parse_snapshot(AF_LIVE, NOW)
    assert s.status is MatchStatus.FIRST_HALF and s.minute == 47 and s.half == 1
    assert s.score == (1, 0)
    assert s.stat("xg", "home") == pytest.approx(1.12) and s.stat("possession", "away") == 39
    assert s.stat("red_cards", "away") == 1
    f = af.parse_fixture(AF_LIVE)
    assert f.key == "af:99" and f.country == "Portugal" and f.home_id == "1"
    assert af.goal_minutes(AF_LIVE) == [31]


def test_api_football_odds_parsing():
    rows = [{"bookmakers": [{"name": "Bet365", "bets": [{"name": "Goals Over/Under", "values": [
        {"value": "Over 2.5", "odd": "1.85"}, {"value": "Under 2.5", "odd": "2.00"}, {"value": "Over 1.5", "odd": "1.30"}]}]}]}]
    o = af.parse_odds("af:99", rows, NOW)
    assert {(x.market, x.selection, x.odds) for x in o} == {("OVER_UNDER_25", "OVER", 1.85), ("OVER_UNDER_25", "UNDER", 2.0), ("OVER_UNDER_15", "OVER", 1.3)}


def test_api_football_requires_key():
    with pytest.raises(NotConfigured):
        af.ApiFootball(None, "https://x")


@respx.mock
def test_api_football_http_and_errors():
    respx.get("https://af.test/fixtures").mock(return_value=httpx.Response(200, json={"errors": [], "response": [AF_LIVE]}))
    p = af.ApiFootball("k", "https://af.test", http=HttpProvider(HttpConfig("api_football", "https://af.test", rate_per_s=100, burst=100, backoff_s=0)))
    fx = asyncio.run(p.fixtures_on(date(2026, 12, 5)))
    assert fx[0].home == "Porto"
    assert respx.calls.last.request.headers["x-apisports-key"] == "k"


@respx.mock
def test_http_retries_then_fails_and_4xx_not_retried():
    route = respx.get("https://h.test/x").mock(return_value=httpx.Response(503))
    hp = HttpProvider(HttpConfig("t", "https://h.test", rate_per_s=100, burst=100, retries=2, backoff_s=0))
    with pytest.raises(ProviderError):
        asyncio.run(hp.request("GET", "x"))
    assert route.call_count == 3
    r2 = respx.get("https://h.test/y").mock(return_value=httpx.Response(403, text="forbidden"))
    with pytest.raises(ProviderError):
        asyncio.run(hp.request("GET", "y"))
    assert r2.call_count == 1


def test_daily_budget():
    hp = HttpProvider(HttpConfig("t", "https://h.test", daily_limit=1))
    hp._budget()
    with pytest.raises(ProviderError):
        hp._budget()


def test_betfair_book_parsing():
    cat = {"marketId": "1.1", "runners": [{"selectionId": 10, "runnerName": "Porto", "sortPriority": 1},
                                           {"selectionId": 11, "runnerName": "Braga", "sortPriority": 2},
                                           {"selectionId": 12, "runnerName": "The Draw", "sortPriority": 3}]}
    book = {"marketId": "1.1", "status": "OPEN", "inplay": True, "totalMatched": 12345.6, "runners": [
        {"selectionId": 12, "status": "ACTIVE", "ex": {"availableToBack": [{"price": 2.58, "size": 100}], "availableToLay": [{"price": 2.6, "size": 80}]}}]}
    mb = bf.parse_book("af:99", "MATCH_ODDS", cat, book, NOW, "Porto", "Braga")
    assert mb.status is MarketStatus.OPEN and mb.runner("DRAW").best_lay == 2.6
    assert bf.runner_code("CORRECT_SCORE", "1 - 1", "", "") == "1-1"
    assert bf.runner_code("OVER_UNDER_15", "Over 1.5 Goals", "", "") == "OVER"
    susp = dict(book, status="SUSPENDED")
    assert bf.parse_book("k", "MATCH_ODDS", cat, susp, NOW, "a", "b").status is MarketStatus.SUSPENDED


def test_betfair_requires_credentials_and_has_no_order_methods():
    with pytest.raises(NotConfigured):
        bf.Betfair(None, None, None, "e", "i")
    src = open(bf.__file__).read()
    assert "placeOrders" not in src.replace('"placeOrders etc."', "").replace("(placeOrders etc.)", "")


def test_oddalerts_refuses():
    with pytest.raises(NotConfigured):
        OddAlerts(None)
    with pytest.raises(NotSupported):
        OddAlerts("key")


def test_reconciliation():
    assert name_similarity("FC Porto", "Porto") == 1.0
    ko = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    cands = [("e1", "Porto", "Braga", ko), ("e2", "Benfica", "Sporting", ko)]
    assert best_match("FC Porto", "SC Braga", ko, cands)[0] == "e1"
    assert best_match("Porto", "Braga", ko.replace(hour=19), cands) is None  # kickoff too far apart
    amb = [("e1", "Porto", "Braga", ko), ("e3", "Porto", "Braga", ko)]
    assert best_match("Porto", "Braga", ko, amb) is None  # ambiguous -> fail closed


class _P:
    def __init__(self, name, fail):
        self.name, self.fail = name, fail

    async def fixtures_on(self, d):
        if self.fail:
            raise ProviderError("down")
        return [self.name]


def test_router_fallback():
    r = StatsRouter([_P("a", True), _P("b", False)])
    assert asyncio.run(r.fixtures_on(date.today())) == ["b"]
    assert r.last_source["fixtures_on"] == "b"
    with pytest.raises(ProviderError):
        asyncio.run(StatsRouter([_P("a", True)]).fixtures_on(date.today()))
