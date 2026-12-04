"""HTTP API for the dashboard. Read endpoints are open to the configured CORS origins;
state-changing endpoints require ``Authorization: Bearer $API_ADMIN_TOKEN``.
"""
from __future__ import annotations

import hmac
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .. import reports
from ..config import Settings, get_settings, load_strategies
from ..db import Repository, make_engine
from ..models import goals as gm
from ..pricing import Bet, Side, position_ev, prime_outcomes, scenario_table, worst_case_loss
from ..risk import RiskManager


class PrimeLeg(BaseModel):
    market: str = "MATCH_ODDS"
    selection: str = "DRAW"
    side: Side = Side.LAY
    stake: float = Field(gt=0)
    odds: float = Field(gt=1)

class PrimeCalc(BaseModel):
    legs: list[PrimeLeg]
    commission_rate: float = Field(default=0.05, ge=0, lt=1)
    lam_home: float | None = Field(default=None, gt=0)
    lam_away: float | None = Field(default=None, gt=0)
    minute: float = 0
    home_goals: int = 0
    away_goals: int = 0


def create_app(settings: Settings | None = None, repo: Repository | None = None) -> FastAPI:
    s = settings or get_settings()
    s.assert_safe()
    r = repo or Repository(make_engine(s.database_url))
    strategies = load_strategies(s.strategy_profile)
    app = FastAPI(title="Betting Edge Pro — Football Engine", version="0.1.0",
                  description="PAPER TRADING ONLY. No real-money execution. No profitability guarantee.")
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in s.cors_origins.split(",") if o.strip()],
                       allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])

    def admin(authorization: str | None = Header(default=None)) -> str:
        if not s.api_admin_token:
            raise HTTPException(503, "API_ADMIN_TOKEN not configured; admin endpoints disabled")
        if not authorization or not hmac.compare_digest(authorization, f"Bearer {s.api_admin_token}"):
            raise HTTPException(401, "unauthorized")
        return "admin"

    @app.get("/health")
    def health() -> dict[str, Any]:
        hb = r.get_state("heartbeat")
        age = None
        if hb:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(hb)).total_seconds()
        return {"ok": True, "paper_trading": s.paper_trading, "worker_heartbeat": hb, "heartbeat_age_s": age,
                "providers": r.provider_status(), "paused": RiskManager(r, s).paused,
                "emergency_stop": RiskManager(r, s).stopped}

    @app.get("/strategies")
    def strategies_ep() -> dict[str, Any]:
        return {k: {"name": v["name"], "version": v.version, "enabled": v.enabled, "approved": v.get("approved", False),
                    "profile": v["_profile"], "config": {kk: vv for kk, vv in v.items() if not kk.startswith("_")}}
                for k, v in strategies.items()}

    @app.get("/fixtures/today")
    def fixtures_today() -> list[dict]:
        return reports.today(r, s)

    @app.get("/runs/live")
    def runs_live(strategy: str | None = None) -> list[dict]:
        return reports.live(r, strategy)

    @app.get("/runs/{run_id}")
    def run_detail(run_id: int) -> dict:
        run = r.get_run_by_id(run_id)
        if not run:
            raise HTTPException(404)
        return {"run": run, "transitions": r.transitions(run_id), "orders": r.orders_for_run(run_id),
                "bets": r.bets_for_run(run_id)}

    @app.get("/positions")
    def positions() -> list[dict]:
        return reports.positions(r, s)

    @app.get("/bankroll")
    def bankroll() -> dict:
        return reports.bankroll(r, s)

    @app.get("/performance")
    def performance() -> dict:
        return reports.performance(r)

    @app.get("/alerts")
    def alerts_ep(limit: int = 50) -> list[dict]:
        return r.recent_alerts(min(limit, 500))

    @app.post("/calc/prime")
    def calc_prime(body: PrimeCalc) -> dict:
        bets = [Bet(l.market, l.selection, l.side, l.stake, l.odds) for l in body.legs]
        o = prime_outcomes(bets, (1, 1), body.commission_rate)
        out: dict[str, Any] = {
            "scenarios": {"non_draw": o.non_draw, "1-1": o.target_score, "other_draw": o.other_draw},
            "worst_case": worst_case_loss(bets, body.commission_rate, floor=(body.home_goals, body.away_goals)),
            "table": {f"{h}-{a}": v for (h, a), v in scenario_table(bets, body.commission_rate, 4).items()},
            "note": "settlement values (no intermediate hedging); commission per market on net winnings"}
        if body.lam_home and body.lam_away:
            st = gm.LiveState(body.minute, body.home_goals, body.away_goals, 1 if body.minute <= 45 else 2)
            dist = gm.final_score_distribution(body.lam_home, body.lam_away, st, gm.GoalHazard())
            out["model"] = {"version": gm.MODEL_VERSION, "ev": position_ev(bets, dist, body.commission_rate),
                            "p_draw": gm.prob_draw(dist), "p_1_1": gm.prob_score(dist, 1, 1),
                            "assumption": "user-supplied rates; uniform hazard; joint score distribution"}
        return out

    @app.post("/control/pause")
    def pause(_: str = Depends(admin)) -> dict:
        RiskManager(r, s).pause("api")
        return {"paused": True}

    @app.post("/control/resume")
    def resume(_: str = Depends(admin)) -> dict:
        try:
            RiskManager(r, s).resume("api")
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        return {"paused": False}

    @app.post("/control/stop")
    def stop(on: bool = True, _: str = Depends(admin)) -> dict:
        RiskManager(r, s).emergency_stop("api", on)
        return {"emergency_stop": on}

    return app
