"""Runs an analysis agent: versioned prompt + structured, timestamped backend data ->
schema-validated JSON. Advisory only: results are stored/displayed, never executed."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .schemas import DailyWatchlist, LiveAssessment, PrimeAnalysis, WeeklyReport

PROMPTS = Path(__file__).parent / "prompts"
AGENTS: dict[str, tuple[str, type[BaseModel]]] = {
    "daily_scanner": ("agent_a_daily_scanner_v1.md", DailyWatchlist),
    "live_analyst": ("agent_b_live_analyst_v1.md", LiveAssessment),
    "prime_quant": ("agent_c_prime_quant_v1.md", PrimeAnalysis),
    "weekly_optimizer": ("agent_d_weekly_optimizer_v1.md", WeeklyReport),
}


@dataclass
class AgentResult:
    agent: str
    prompt_file: str
    model: str
    ok: bool
    output: BaseModel | None
    error: str | None
    generated_at: str


def system_prompt(agent: str) -> str:
    fname, _ = AGENTS[agent]
    return (PROMPTS / "common_v1.md").read_text() + "\n\n" + (PROMPTS / fname).read_text()


def build_user_message(payload: dict[str, Any]) -> str:
    return ("Data supplied by the Betting Edge Pro backend (JSON, all timestamps UTC). "
            f"Generated at {datetime.now(timezone.utc).isoformat()}.\n\n"
            + json.dumps(payload, default=str, sort_keys=True))


def run_agent(agent: str, payload: dict[str, Any], api_key: str | None, model: str = "claude-opus-5-5",
              client: Any = None) -> AgentResult:
    fname, schema = AGENTS[agent]
    now = datetime.now(timezone.utc).isoformat()
    if client is None:
        if not api_key:
            return AgentResult(agent, fname, model, False, None, "ANTHROPIC_API_KEY not configured", now)
        import anthropic
        client = anthropic.Anthropic(api_key=api_key)
    try:
        resp = client.beta.messages.parse(
            model=model, max_tokens=16000, system=system_prompt(agent),
            messages=[{"role": "user", "content": build_user_message(payload)}],
            output_format=schema, output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
    except Exception as e:  # analysis is optional; failures never affect the engine
        return AgentResult(agent, fname, model, False, None, f"{type(e).__name__}: {e}", now)
    if resp.stop_reason == "refusal":
        return AgentResult(agent, fname, model, False, None, "model declined the request", now)
    out = resp.parsed_output
    if out is None:
        return AgentResult(agent, fname, model, False, None, f"no parsed output (stop_reason={resp.stop_reason})", now)
    return AgentResult(agent, fname, getattr(resp, "model", model), True, schema.model_validate(out), None, now)
