"""Continuous monitoring worker: discovery -> qualification -> live ticks -> alerts.

Runs independently of any AI conversation. Restart-safe: all state lives in the DB.
"""
from __future__ import annotations

import asyncio
import logging
import signal
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import Settings, StrategyConfig
from .db import Repository
from .domain import Fixture, LiveSnapshot, MatchStatus
from .engine import Engine
from .pricing import Bet, Side
from .providers.base import ProviderError
from .states import RunState
from .strategies.base import TickContext
from .telegram.bot import Bot

log = logging.getLogger("bep.worker")
ACTIVE_STATES = [s.value for s in RunState if not s.terminal and s is not RunState.DISCOVERED]


def fixture_from_row(r: dict) -> Fixture:
    ko = r["kickoff"] if r["kickoff"].tzinfo else r["kickoff"].replace(tzinfo=timezone.utc)
    return Fixture(r["key"], r["league"], r["country"], r["home"], r["away"], ko, r["provider"],
                   dict(r["provider_ids"] or {}), r.get("home_id"), r.get("away_id"), r.get("league_id"),
                   MatchStatus(r["status"]) if r["status"] in MatchStatus._value2member_map_ else MatchStatus.UNKNOWN)


class Worker:
    def __init__(self, settings: Settings, repo: Repository, engine: Engine, stats: Any, exchange: Any,
                 bot: Bot | None = None, notes: list[str] | None = None):
        self.s = settings
        self.repo = repo
        self.engine = engine
        self.stats = stats
        self.exchange = exchange
        self.bot = bot
        self.notes = notes or []
        self.last_refresh: datetime | None = None

    def markets_for(self, fixture: Fixture, snap: LiveSnapshot) -> list[str]:
        needed: set[str] = set()
        for sid, st in self.engine.enabled.items():
            run = self.repo.get_run(fixture.key, sid)
            if run is None or RunState(run["state"]).terminal:
                continue
            bets = [Bet(b["market"], b["selection"], Side(b["side"]), b["stake"], b["odds"])
                    for b in self.repo.bets_for_run(run["id"])]
            ctx = TickContext(fixture, snap, {}, bets, set(), RunState(run["state"]), snap.observed_at,
                              self.s.commission_rate, run["data"])
            needed.update(st.required_markets(ctx))
        return sorted(needed)

    async def refresh_fixtures(self, now: datetime, max_new: int = 60) -> int:
        if self.stats is None:
            return 0
        n = 0
        for day in (now.date(), (now + timedelta(days=1)).date()):
            try:
                fixtures = await self.stats.fixtures_on(day)
            except ProviderError as e:
                self.engine.system_alert(f"provfail:fixtures:{now:%Y%m%d%H}", "provider",
                                         f"⚠️ Provider failure (fixtures): {e}")
                continue
            for f in fixtures:
                if f.kickoff < now - timedelta(hours=3) or n >= max_new:
                    continue
                if all(self.repo.get_run(f.key, sid) for sid in self.engine.enabled):
                    self.engine.register_fixture(f)
                    continue
                home = away = None
                odds: list = []
                try:
                    home = await self.stats.team_history(f, "home")
                    away = await self.stats.team_history(f, "away")
                except ProviderError as e:
                    log.info("history unavailable for %s: %s", f.label, e)
                try:
                    odds = await self.stats.prematch_odds(f)
                except ProviderError as e:
                    log.info("odds unavailable for %s: %s", f.label, e)
                self.engine.qualify(f, home, away, odds)
                n += 1
        self.last_refresh = now
        return n

    async def poll_live(self, now: datetime) -> list[str]:
        events: list[str] = []
        keys = sorted({r["fixture_key"] for r in self.repo.runs(states=ACTIVE_STATES)})
        for key in keys:
            row = self.repo.get_fixture(key)
            if row is None:
                continue
            f = fixture_from_row(row)
            if f.kickoff > now + timedelta(minutes=5):
                continue
            try:
                snap = await self.stats.snapshot(f)
            except ProviderError as e:
                if now < f.kickoff:  # nothing to observe before kick-off; not a failure
                    continue
                self.engine.system_alert(f"provfail:snap:{key}:{now:%Y%m%d%H%M}"[:-1], "provider",
                                         f"⚠️ Live data unavailable for {f.label}: {e} (fail-closed)")
                continue
            books = {}
            if self.exchange is not None and snap.status.is_live:
                try:
                    books = await self.exchange.books(f, self.markets_for(f, snap))
                except ProviderError as e:
                    self.engine.system_alert(f"provfail:book:{key}:{now:%Y%m%d%H%M}"[:-1], "provider",
                                             f"⚠️ Exchange data unavailable for {f.label}: {e} (fail-closed)")
            self.repo.store_snapshot(key, "live", snap.observed_at, snap.source,
                                     {"status": snap.status.value, "minute": snap.minute, "score": snap.score})
            events += self.engine.tick(f, snap, books, now)
        return events

    async def cycle(self, now: datetime | None = None) -> list[str]:
        now = now or datetime.now(timezone.utc)
        for p in {id(self.stats): self.stats, id(self.exchange): self.exchange}.values():
            if hasattr(p, "set_time"):
                p.set_time(now)  # replay mode: never serve observations newer than "now"
        if self.last_refresh is None or (now - self.last_refresh).total_seconds() >= self.s.fixture_refresh_s:
            await self.refresh_fixtures(now)
        ev = await self.poll_live(now)
        if self.bot:
            self.bot.schedule_summaries(now)
            await self.bot.flush_alerts()
        self.repo.set_state("heartbeat", now.isoformat())
        return ev

    async def run_forever(self) -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:  # pragma: no cover
                pass
        for n in self.notes:
            log.warning(n)
            self.engine.system_alert(f"startup-note:{datetime.now(timezone.utc):%Y%m%d}:{n[:80]}", "provider", f"ℹ️ {n}")
        tg = asyncio.create_task(self.bot.poll_forever(stop)) if self.bot and self.bot.api else None
        while not stop.is_set():
            try:
                ev = await self.cycle()
                for e in ev:
                    log.info(e)
            except Exception:  # keep running; errors are logged and alerted
                log.exception("cycle failed")
                self.engine.system_alert(f"cyclefail:{datetime.now(timezone.utc):%Y%m%d%H%M}", "error",
                                         "⚠️ Worker cycle error (see logs). Monitoring continues.")
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.s.poll_interval_s)
            except asyncio.TimeoutError:
                pass
        if tg:
            tg.cancel()


def build_worker(settings: Settings, strategies: dict[str, StrategyConfig]) -> Worker:
    from .db import make_engine
    from .providers.registry import build_providers
    from .telegram.bot import TelegramAPI

    repo = Repository(make_engine(settings.database_url))
    engine = Engine(repo, settings, strategies)
    stats, exchange, notes = build_providers(settings, repo)
    if stats is None:
        notes.append("NO STATS PROVIDER: fixtures and live scores cannot be fetched")
    api = TelegramAPI(settings.telegram_bot_token) if settings.telegram_bot_token else None
    if api is None:
        notes.append("TELEGRAM NOT CONFIGURED: alerts are stored in the DB only")
    if api and not settings.allowed_user_ids:
        notes.append("TELEGRAM_ALLOWED_USER_IDS empty: the bot will ignore every command")
    bot = Bot(repo, settings, strategies, api)
    return Worker(settings, repo, engine, stats, exchange, bot, notes)
