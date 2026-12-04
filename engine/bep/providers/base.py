"""Provider plumbing: HTTP with rate limiting, retries, timing and health logging."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Protocol

import httpx

from ..db import Repository
from ..domain import Fixture, LiveSnapshot, MarketBook, PrematchOdds, TeamHistory


class ProviderError(Exception):
    pass


class NotConfigured(ProviderError):
    """Credential missing: the adapter refuses to run instead of returning fake data."""


class NotSupported(ProviderError):
    """The provider (or the user's plan) does not offer this data."""


class RateLimited(ProviderError):
    pass


class TokenBucket:
    def __init__(self, rate_per_s: float, burst: int):
        self.rate = rate_per_s
        self.cap = burst
        self.tokens = float(burst)
        self.t = time.monotonic()

    async def take(self) -> None:
        while True:
            now = time.monotonic()
            self.tokens = min(self.cap, self.tokens + (now - self.t) * self.rate)
            self.t = now
            if self.tokens >= 1:
                self.tokens -= 1
                return
            await asyncio.sleep((1 - self.tokens) / self.rate)


@dataclass
class HttpConfig:
    name: str
    base_url: str
    rate_per_s: float = 1.0
    burst: int = 3
    timeout_s: float = 10.0
    retries: int = 3
    backoff_s: float = 1.0
    daily_limit: int | None = None


class HttpProvider:
    def __init__(self, cfg: HttpConfig, repo: Repository | None = None, client: httpx.AsyncClient | None = None):
        self.cfg = cfg
        self.repo = repo
        self.client = client or httpx.AsyncClient(timeout=cfg.timeout_s)
        self.bucket = TokenBucket(cfg.rate_per_s, cfg.burst)
        self._day = ""
        self._calls = 0

    def _budget(self) -> None:
        d = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if d != self._day:
            self._day, self._calls = d, 0
        if self.cfg.daily_limit is not None and self._calls >= self.cfg.daily_limit:
            raise RateLimited(f"{self.cfg.name}: daily request budget {self.cfg.daily_limit} exhausted")
        self._calls += 1

    async def request(self, method: str, path: str, *, params: dict | None = None, json: Any = None,
                      headers: dict | None = None, url: str | None = None) -> Any:
        target = url or (self.cfg.base_url.rstrip("/") + "/" + path.lstrip("/"))
        last: Exception | None = None
        for attempt in range(self.cfg.retries + 1):
            await self.bucket.take()
            self._budget()
            t0 = time.monotonic()
            try:
                r = await self.client.request(method, target, params=params, json=json, headers=headers)
                if r.status_code == 429:
                    raise RateLimited(f"{self.cfg.name} 429")
                if r.status_code >= 500:
                    raise ProviderError(f"{self.cfg.name} HTTP {r.status_code}")
                if r.status_code >= 400:
                    # client errors are not retried (bad key, plan restriction...)
                    err = ProviderError(f"{self.cfg.name} HTTP {r.status_code}: {r.text[:300]}")
                    self._fail(path, err)
                    raise err
                data = r.json()
                if self.repo:
                    self.repo.provider_ok(self.cfg.name, (time.monotonic() - t0) * 1000)
                return data
            except (httpx.HTTPError, RateLimited, ProviderError) as e:
                if isinstance(e, ProviderError) and "HTTP 4" in str(e):
                    raise
                last = e
                if attempt < self.cfg.retries:
                    await asyncio.sleep(self.cfg.backoff_s * (2 ** attempt))
        assert last is not None
        self._fail(path, last)
        raise ProviderError(f"{self.cfg.name}: {last}") from last

    def _fail(self, path: str, e: Exception) -> None:
        if self.repo:
            self.repo.provider_fail(self.cfg.name, path, f"{type(e).__name__}: {e}")

    async def aclose(self) -> None:
        await self.client.aclose()


class StatsProvider(Protocol):
    name: str

    async def fixtures_on(self, day: date) -> list[Fixture]: ...
    async def live(self) -> list[tuple[Fixture, LiveSnapshot]]: ...
    async def snapshot(self, fixture: Fixture) -> LiveSnapshot: ...
    async def team_history(self, fixture: Fixture, side: str, n: int = 10) -> TeamHistory: ...
    async def prematch_odds(self, fixture: Fixture) -> list[PrematchOdds]: ...


class ExchangeProvider(Protocol):
    name: str

    async def map_fixture(self, fixture: Fixture) -> str | None: ...
    async def books(self, fixture: Fixture, markets: list[str]) -> dict[str, MarketBook]: ...
