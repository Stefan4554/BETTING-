"""Build configured providers and route calls with ordered fallback."""
from __future__ import annotations

import logging
from datetime import date
from typing import Any, Awaitable, Callable

from ..config import Settings
from ..db import Repository
from ..domain import Fixture, LiveSnapshot, PrematchOdds, TeamHistory
from .base import NotConfigured, NotSupported, ProviderError

log = logging.getLogger("bep.providers")


class StatsRouter:
    """Tries stats providers in priority order. Records which provider served each call."""

    name = "router"

    def __init__(self, providers: list[Any]):
        if not providers:
            raise NotConfigured("no stats provider configured (set API_FOOTBALL_KEY or SPORTMONKS_TOKEN)")
        self.providers = providers
        self.last_source: dict[str, str] = {}

    async def _first(self, op: str, fn: Callable[[Any], Awaitable[Any]]) -> Any:
        errors = []
        for p in self.providers:
            try:
                res = await fn(p)
                self.last_source[op] = p.name
                return res
            except NotSupported as e:
                errors.append(f"{p.name}: not supported ({e})")
            except ProviderError as e:
                errors.append(f"{p.name}: {e}")
                log.warning("provider %s failed on %s: %s", p.name, op, e)
        raise ProviderError(f"{op}: all providers failed: {errors}")

    async def fixtures_on(self, day: date) -> list[Fixture]:
        return await self._first("fixtures_on", lambda p: p.fixtures_on(day))

    async def live(self) -> list[tuple[Fixture, LiveSnapshot]]:
        return await self._first("live", lambda p: p.live())

    async def snapshot(self, fixture: Fixture) -> LiveSnapshot:
        # snapshots must come from the provider that owns the fixture id (no cross-provider mixing)
        for p in self.providers:
            if p.name in fixture.provider_ids:
                return await p.snapshot(fixture)
        raise ProviderError(f"no provider owns fixture {fixture.key}")

    async def team_history(self, fixture: Fixture, side: str, n: int = 10) -> TeamHistory:
        for p in self.providers:
            if p.name in fixture.provider_ids:
                return await p.team_history(fixture, side, n)
        raise ProviderError(f"no provider owns fixture {fixture.key}")

    async def prematch_odds(self, fixture: Fixture) -> list[PrematchOdds]:
        for p in self.providers:
            if p.name in fixture.provider_ids:
                try:
                    return await p.prematch_odds(fixture)
                except NotSupported:
                    return []
        return []


def build_providers(s: Settings, repo: Repository | None) -> tuple[Any, Any | None, list[str]]:
    """Returns (stats, exchange, notes). Missing credentials are reported, never faked."""
    notes: list[str] = []
    if s.replay_file:
        from .replay import ReplayData, ReplayProvider
        rp = ReplayProvider(ReplayData.load(s.replay_file))
        notes.append(f"REPLAY MODE from {s.replay_file} — not live data")
        return rp, rp, notes
    stats = []
    for name in [x.strip() for x in s.stats_providers.split(",") if x.strip()]:
        try:
            if name == "api_football":
                from .api_football import ApiFootball
                stats.append(ApiFootball(s.api_football_key, s.api_football_base, repo, s.api_football_daily_limit))
            elif name == "sportmonks":
                from .sportmonks import Sportmonks
                stats.append(Sportmonks(s.sportmonks_token, s.sportmonks_base, repo))
        except NotConfigured as e:
            notes.append(f"{name}: NOT CONFIGURED ({e})")
    exchange = None
    if s.exchange_provider == "betfair":
        try:
            from .betfair import Betfair
            cert = (s.betfair_cert_file, s.betfair_key_file) if s.betfair_cert_file and s.betfair_key_file else None
            exchange = Betfair(s.betfair_app_key, s.betfair_username, s.betfair_password, s.betfair_locale_endpoint,
                               s.betfair_identity_endpoint, repo, cert)
        except NotConfigured as e:
            notes.append(f"betfair: NOT CONFIGURED ({e}) — no exchange prices, no paper entries possible")
    return (StatsRouter(stats) if stats else None), exchange, notes
