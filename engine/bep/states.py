"""Persistent strategy-run lifecycle."""
from __future__ import annotations

from enum import Enum


class RunState(str, Enum):
    DISCOVERED = "DISCOVERED"
    PREMATCH_QUALIFIED = "PREMATCH_QUALIFIED"
    MONITORING = "MONITORING"
    ENTRY_CONDITIONS_MET = "ENTRY_CONDITIONS_MET"
    POSITION_OPEN = "POSITION_OPEN"  # "Paper position open"
    CHECKPOINT_PENDING = "CHECKPOINT_PENDING"
    EXIT_CONDITIONS_MET = "EXIT_CONDITIONS_MET"
    CLOSED = "CLOSED"  # position flat (traded out) but match not yet settled
    SETTLED = "SETTLED"
    REJECTED = "REJECTED"
    SUSPENDED = "SUSPENDED"  # data/market problem while active; resumes when healthy

    @property
    def terminal(self) -> bool:
        return self in (RunState.SETTLED, RunState.REJECTED)

    @property
    def has_position(self) -> bool:
        return self in (RunState.POSITION_OPEN, RunState.CHECKPOINT_PENDING, RunState.EXIT_CONDITIONS_MET,
                        RunState.CLOSED)


S = RunState
ALLOWED: dict[RunState, set[RunState]] = {
    S.DISCOVERED: {S.PREMATCH_QUALIFIED, S.REJECTED, S.SUSPENDED},
    S.PREMATCH_QUALIFIED: {S.MONITORING, S.REJECTED, S.SUSPENDED},
    S.MONITORING: {S.ENTRY_CONDITIONS_MET, S.REJECTED, S.SUSPENDED},
    S.ENTRY_CONDITIONS_MET: {S.POSITION_OPEN, S.MONITORING, S.REJECTED, S.SUSPENDED},
    S.POSITION_OPEN: {S.CHECKPOINT_PENDING, S.EXIT_CONDITIONS_MET, S.CLOSED, S.SETTLED, S.SUSPENDED},
    S.CHECKPOINT_PENDING: {S.POSITION_OPEN, S.EXIT_CONDITIONS_MET, S.CLOSED, S.SETTLED, S.SUSPENDED},
    S.EXIT_CONDITIONS_MET: {S.CLOSED, S.POSITION_OPEN, S.SETTLED, S.SUSPENDED},
    S.CLOSED: {S.SETTLED, S.SUSPENDED},
    S.SUSPENDED: {S.MONITORING, S.POSITION_OPEN, S.CLOSED, S.SETTLED, S.REJECTED, S.PREMATCH_QUALIFIED,
                  S.EXIT_CONDITIONS_MET, S.CHECKPOINT_PENDING},
    S.SETTLED: set(),
    S.REJECTED: set(),
}


class InvalidTransition(ValueError):
    pass


def check_transition(src: RunState, dst: RunState) -> None:
    if src == dst:
        return
    if dst not in ALLOWED[src]:
        raise InvalidTransition(f"{src.value} -> {dst.value} not allowed")
