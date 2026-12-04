"""Strategy registry."""
from __future__ import annotations

from ..config import StrategyConfig
from .base import Strategy
from .goals import FirstHalfGoal, LateGoal, Over15Split
from .prime import PrimeRecovery, PrimeSmall

REGISTRY: dict[str, type[Strategy]] = {
    "fhg": FirstHalfGoal,
    "over15": Over15Split,
    "late_goal": LateGoal,
    "prime_small": PrimeSmall,
    "prime_recovery": PrimeRecovery,
}


def build(cfgs: dict[str, StrategyConfig]) -> dict[str, Strategy]:
    out: dict[str, Strategy] = {}
    for sid, cfg in cfgs.items():
        if sid not in REGISTRY:
            raise ValueError(f"no implementation for strategy {sid!r}")
        out[sid] = REGISTRY[sid](cfg)
    return out
