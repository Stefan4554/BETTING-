"""Runtime settings (environment) and strategy configuration (YAML).

Secrets come ONLY from environment variables. Strategy rules live in
``config/strategies/original`` (workbook transcription, never edited by the system)
and ``config/strategies/experimental`` (user-authored variants). The active set is
chosen per strategy by ``STRATEGY_PROFILE`` (default ``original``).
"""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
STRATEGY_DIR = ROOT / "config" / "strategies"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="", extra="ignore")

    # --- core ---
    database_url: str = "sqlite:///./bep.db"
    db_schema: str = "football"
    strategy_profile: str = "original"
    timezone: str = "Europe/Ljubljana"

    # --- safety: paper only in this release ---
    paper_trading: bool = True
    real_money_enabled: bool = False  # hard-wired to be refused at startup if true

    # --- risk (account currency) ---
    bankroll_football: float = 200.0
    bankroll_prime: float = 2000.0
    max_loss_per_match: float = 240.0
    daily_loss_limit: float = 300.0
    weekly_loss_limit: float = 600.0
    max_concurrent_exposure: float = 600.0
    max_open_positions: int = 6
    max_drawdown_pct: float = 0.25
    commission_rate: float = 0.05  # verify your Betfair market base rate / discount
    slippage_ticks: int = 1
    liquidity_share: float = 0.5
    min_market_matched: float = 0.0  # minimum total matched volume to accept a fill

    # --- data freshness ---
    max_state_age_s: int = 60
    max_book_age_s: int = 20
    poll_interval_s: int = 10
    fixture_refresh_s: int = 3600

    # --- providers (secrets: env only) ---
    api_football_key: str | None = None
    api_football_base: str = "https://v3.football.api-sports.io"
    api_football_daily_limit: int = 100
    sportmonks_token: str | None = None
    sportmonks_base: str = "https://api.sportmonks.com/v3/football"
    betfair_app_key: str | None = None
    betfair_username: str | None = None
    betfair_password: str | None = None
    betfair_cert_file: str | None = None
    betfair_key_file: str | None = None
    betfair_locale_endpoint: str = "https://api.betfair.com/exchange/betting/json-rpc/v1"
    betfair_identity_endpoint: str = "https://identitysso.betfair.com/api"
    oddalerts_api_key: str | None = None
    stats_providers: str = "api_football,sportmonks"  # priority order
    exchange_provider: str = "betfair"
    replay_file: str | None = None  # when set, providers are replaced by the replay provider

    # --- telegram ---
    telegram_bot_token: str | None = None
    telegram_allowed_user_ids: str = ""  # comma-separated numeric IDs
    telegram_chat_id: str | None = None  # where broadcasts go (defaults to each allowed user)

    # --- api ---
    api_admin_token: str | None = None
    cors_origins: str = "http://localhost:3000"

    # --- AI (analysis only) ---
    anthropic_api_key: str | None = None
    ai_model: str = "claude-opus-5-5"

    @property
    def allowed_user_ids(self) -> set[int]:
        return {int(x) for x in self.telegram_allowed_user_ids.replace(" ", "").split(",") if x}

    def assert_safe(self) -> None:
        if self.real_money_enabled or not self.paper_trading:
            raise RuntimeError("Real-money execution is not available in this release. "
                               "Set PAPER_TRADING=true and REAL_MONEY_ENABLED=false.")


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.assert_safe()
    return s


# ---------------------------------------------------------------------------
# Strategy configuration
# ---------------------------------------------------------------------------


class StrategyConfig(dict):
    """A loaded strategy YAML. Keys: id, name, version, enabled, approved, params..."""

    @property
    def id(self) -> str:
        return self["id"]

    @property
    def version(self) -> str:
        return f'{self["id"]}@{self["version"]}+{self.digest[:8]}'

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self, sort_keys=True, default=str).encode()).hexdigest()

    @property
    def enabled(self) -> bool:
        return bool(self.get("enabled", False))


def load_strategy_file(path: Path) -> StrategyConfig:
    data: dict[str, Any] = yaml.safe_load(path.read_text())
    for k in ("id", "name", "version", "enabled"):
        if k not in data:
            raise ValueError(f"{path}: missing key {k!r}")
    data["_profile"] = path.parent.name
    data["_file"] = str(path.relative_to(ROOT))
    return StrategyConfig(data)


def load_strategies(profile: str = "original", directory: Path = STRATEGY_DIR) -> dict[str, StrategyConfig]:
    """Load the original set, then overlay any same-id files from ``profile`` if not original."""
    out = {c.id: c for c in (load_strategy_file(p) for p in sorted((directory / "original").glob("*.yaml")))}
    if profile != "original":
        pdir = directory / profile
        if not pdir.is_dir():
            raise ValueError(f"unknown strategy profile {profile!r}")
        for p in sorted(pdir.glob("*.yaml")):
            c = load_strategy_file(p)
            lg = c.get("leagues")
            if isinstance(lg, dict) and lg.get("inherit_from_original") and c.id in out:
                base = out[c.id].get("leagues", {})
                c["leagues"] = {**base, **{k: v for k, v in lg.items() if v}, "inherit_from_original": True}
            out[c.id] = c
    return out

