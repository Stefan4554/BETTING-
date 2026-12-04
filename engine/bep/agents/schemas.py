"""Output schemas for the AI research agents. Outputs are validated before storage;
nothing an agent returns is ever used as a trading signal."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class FixtureAnalysis(BaseModel):
    fixture_key: str
    league: str
    home: str
    away: str
    kickoff: str
    qualified_strategies: list[str]
    goal_stats_summary: str
    first_half_vs_second_half: str
    draw_and_1_1_frequency: str
    prematch_odds_available: list[str]
    data_quality: Literal["good", "partial", "poor"]
    missing_information: list[str]
    reasons: list[str]
    monitoring_checkpoints: list[int]


class DailyWatchlist(BaseModel):
    prompt_version: Literal["agent_a_v1"] = "agent_a_v1"
    date: str
    confirmed: list[FixtureAnalysis]
    incomplete_data_candidates: list[FixtureAnalysis]
    notes: list[str]


class LiveAssessment(BaseModel):
    prompt_version: Literal["agent_b_v1"] = "agent_b_v1"
    fixture_key: str
    status: Literal["MONITOR", "CONDITIONS_MET", "CONDITIONS_NOT_MET", "EXIT_CONDITIONS_MET", "SUSPENDED",
                    "INSUFFICIENT_DATA"]
    data_age_seconds: float
    reasons: list[str]
    uncertainties: list[str]
    next_checkpoint_minute: int | None


class ScenarioComment(BaseModel):
    scenario: str
    net_pl: float
    comment: str


class PrimeAnalysis(BaseModel):
    prompt_version: Literal["agent_c_v1"] = "agent_c_v1"
    run_id: int | None
    scenarios: list[ScenarioComment]
    expected_value_comment: str
    alternatives_comparison: list[str]
    inconsistencies: list[str]
    negative_ev_scenarios: list[str]
    exposure_warnings: list[str]
    stress_tests: list[str]
    uncertainty: str


class ConfigProposal(BaseModel):
    strategy: str
    change: str
    evidence: str
    sample_size: int
    validation_required: str


class WeeklyReport(BaseModel):
    prompt_version: Literal["agent_d_v1"] = "agent_d_v1"
    period: str
    findings: list[str]
    negative_ev_configurations: list[str]
    calibration_issues: list[str]
    data_and_execution_issues: list[str]
    proposals: list[ConfigProposal] = Field(description="suggestions for a human; never auto-applied")
    overfitting_warnings: list[str]
    needs_more_data: list[str]
