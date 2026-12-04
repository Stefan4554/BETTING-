"""Fixture identity reconciliation across providers (stats provider <-> exchange)."""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher

_STOP = {"fc", "cf", "sc", "ac", "cd", "sd", "ud", "club", "de", "afc", "fk", "sk", "if", "the", "cp", "sad", "ca"}


def norm_team(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    toks = [t for t in s.split() if t not in _STOP]
    return " ".join(toks)


def name_similarity(a: str, b: str) -> float:
    na, nb = norm_team(a), norm_team(b)
    if not na or not nb:
        return 0.0
    if na == nb or na in nb or nb in na:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def split_event_name(name: str) -> tuple[str, str] | None:
    for sep in (" v ", " vs ", " - ", " @ "):
        if sep in name:
            h, a = name.split(sep, 1)
            return h.strip(), a.strip()
    return None


def match_score(home: str, away: str, kickoff: datetime, c_home: str, c_away: str, c_kickoff: datetime,
                max_minutes: float = 30) -> float:
    """0..1 confidence that two fixture descriptions are the same match (0 if kick-offs too far apart)."""
    dt = abs((kickoff - c_kickoff).total_seconds()) / 60
    if dt > max_minutes:
        return 0.0
    return (name_similarity(home, c_home) + name_similarity(away, c_away)) / 2 * (1 - dt / (max_minutes * 4))


def best_match(home: str, away: str, kickoff: datetime, candidates: list[tuple[str, str, str, datetime]],
               threshold: float = 0.72) -> tuple[str, float] | None:
    """candidates: (id, home, away, kickoff). Returns (id, score) or None. Ambiguity
    (two candidates within 0.05) is treated as no match -> fail closed."""
    scored = sorted(((match_score(home, away, kickoff, h, a, k), cid) for cid, h, a, k in candidates), reverse=True)
    if not scored or scored[0][0] < threshold:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.05:
        return None
    return scored[0][1], scored[0][0]
