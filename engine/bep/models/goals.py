"""Goal probability models: Poisson, Dixon-Coles, time-dependent hazard, xG blend.

MODEL_VERSION is stamped on every probability the engine stores. Bump it whenever
any formula or default parameter here changes.

Assumptions are explicit parameters with documented defaults; nothing is fitted to
data we do not have. The default hazard profile is UNIFORM per minute (a documented
simplification) until ``GoalHazard.fit`` is run on verified historical goal minutes.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Iterable, Sequence

MODEL_VERSION = "goals-1.0.0"


def poisson_pmf(k: int, lam: float) -> float:
    if lam < 0:
        raise ValueError("lambda must be >= 0")
    if lam == 0:
        return 1.0 if k == 0 else 0.0
    return math.exp(k * math.log(lam) - lam - math.lgamma(k + 1))


def dixon_coles_tau(h: int, a: int, lh: float, la: float, rho: float) -> float:
    """Dixon & Coles (1997) low-score dependence correction."""
    if h == 0 and a == 0:
        return 1.0 - lh * la * rho
    if h == 0 and a == 1:
        return 1.0 + lh * rho
    if h == 1 and a == 0:
        return 1.0 + la * rho
    if h == 1 and a == 1:
        return 1.0 - rho
    return 1.0


def score_matrix(lh: float, la: float, max_goals: int = 10, rho: float = 0.0) -> dict[tuple[int, int], float]:
    """Joint distribution of goals (home, away). Normalised; DC-corrected if rho != 0."""
    m: dict[tuple[int, int], float] = {}
    ph = [poisson_pmf(i, lh) for i in range(max_goals + 1)]
    pa = [poisson_pmf(j, la) for j in range(max_goals + 1)]
    for i in range(max_goals + 1):
        for j in range(max_goals + 1):
            tau = dixon_coles_tau(i, j, lh, la, rho) if rho else 1.0
            m[(i, j)] = max(0.0, ph[i] * pa[j] * tau)
    z = sum(m.values())
    return {k: v / z for k, v in m.items()}


# ---------------------------------------------------------------------------
# Time-dependent goal hazard
# ---------------------------------------------------------------------------


@dataclass
class GoalHazard:
    """Relative goal intensity per regulation minute (1..90), plus stoppage minutes.

    ``weights[m-1]`` is the relative intensity of minute m. Stoppage time at the end of
    each half is given the intensity of the last minute of that half.
    """

    weights: list[float] = field(default_factory=lambda: [1.0] * 90)
    expected_added_first: float = 2.0
    expected_added_second: float = 5.0
    source: str = "uniform-default (not fitted)"

    def _segments(self, added_first: float, added_second: float) -> list[tuple[float, float]]:
        """Timeline as (length, intensity) segments: 45 regular minutes, first-half
        stoppage, 45 regular minutes, second-half stoppage."""
        segs = [(1.0, w) for w in self.weights[:45]]
        segs.append((added_first, self.weights[44]))
        segs.extend((1.0, w) for w in self.weights[45:90])
        segs.append((added_second, self.weights[89]))
        return segs

    @staticmethod
    def _cum(segs: list[tuple[float, float]], pos: float) -> float:
        acc, t = 0.0, 0.0
        for length, w in segs:
            if pos <= t:
                break
            take = min(length, pos - t)
            acc += take * w
            t += length
        return acc

    def _position(self, minute: float, half: int, add1: float, add2: float) -> float:
        first = half == 1 or (half == 0 and minute <= 45)
        if first:
            return min(minute, 45.0) + min(max(minute - 45.0, 0.0), add1)
        return 45.0 + add1 + (min(max(minute, 45.0), 90.0) - 45.0) + min(max(minute - 90.0, 0.0), add2)

    def remaining_fraction(self, minute: float, half: int = 0, added_known: float | None = None) -> float:
        """Fraction of a full match's expected goal intensity remaining after ``minute``.

        ``half`` = 1 or 2 if known (disambiguates 45+2 from 47); ``added_known`` is the
        announced stoppage for the half in play (replaces the expected value).
        """
        first = half == 1 or (half == 0 and minute <= 45)
        add1 = added_known if (first and added_known is not None) else self.expected_added_first
        add2 = added_known if (not first and added_known is not None) else self.expected_added_second
        add1 = max(add1, minute - 45.0) if first and minute > 45 else add1
        add2 = max(add2, minute - 90.0) if not first and minute > 90 else add2
        segs = self._segments(add1, add2)
        total = self._cum(segs, 1e9)
        pos = self._position(max(minute, 0.0), half, add1, add2)
        return max(0.0, (total - self._cum(segs, pos)) / total)

    def first_half_remaining_fraction(self, minute: float, added_known: float | None = None) -> float:
        """Remaining FIRST-HALF intensity, as a fraction of the full-match total (so it can
        multiply full-match rates). Zero once the first half is over."""
        add1 = self.expected_added_first if added_known is None else added_known
        add1 = max(add1, minute - 45.0) if minute > 45 else add1
        segs = self._segments(add1, self.expected_added_second)
        total = self._cum(segs, 1e9)
        end_fh = 45.0 + add1
        pos = self._position(max(minute, 0.0), 1, add1, self.expected_added_second)
        return max(0.0, (self._cum(segs, end_fh) - self._cum(segs, pos)) / total)

    @classmethod
    def fit(cls, goal_minutes: Iterable[int], n_matches: int, bucket: int = 15, smoothing: float = 1.0) -> "GoalHazard":
        """Piecewise-constant hazard from verified historical goal minutes (stoppage goals
        recorded as 45 or 90). Laplace-smoothed per bucket."""
        counts = [smoothing] * (90 // bucket)
        for gm in goal_minutes:
            idx = min(max(int(gm) - 1, 0), 89) // bucket
            counts[idx] += 1
        weights: list[float] = []
        for c in counts:
            weights.extend([c / bucket] * bucket)
        mean = sum(weights) / 90
        return cls(weights=[w / mean for w in weights], source=f"fitted on {n_matches} matches, bucket={bucket}m")


# ---------------------------------------------------------------------------
# Pre-match rates from team history
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TeamRates:
    lam_home: float
    lam_away: float
    n_home: int
    n_away: int
    goals_home: float
    goals_away: float
    method: str


def simple_rates(home_for: Sequence[int], home_against: Sequence[int], away_for: Sequence[int],
                 away_against: Sequence[int]) -> TeamRates:
    """Expected goals per side from recent matches: average of team's attack and the
    opponent's concession. Requires at least one match each side (fail closed)."""
    if not home_for or not away_for or not home_against or not away_against:
        raise ValueError("insufficient history")
    lh = (sum(home_for) / len(home_for) + sum(away_against) / len(away_against)) / 2
    la = (sum(away_for) / len(away_for) + sum(home_against) / len(home_against)) / 2
    return TeamRates(lh, la, len(home_for), len(away_for), float(sum(home_for)), float(sum(away_for)),
                     "mean-attack-defence")


def fit_dixon_coles(matches: Sequence[tuple[str, str, int, int]], weights: Sequence[float] | None = None,
                    iterations: int = 60, rho_grid: Sequence[float] | None = None) -> dict:
    """Fit attack/defence/home-advantage by iterative proportional fitting (Poisson MLE),
    then rho by grid-search maximum likelihood. ``matches`` = (home, away, hg, ag).

    Deterministic, dependency-free. Suitable for league-level datasets of a few hundred
    matches; returns parameters plus the log-likelihood for diagnostics.
    """
    if not matches:
        raise ValueError("no matches")
    w = list(weights) if weights else [1.0] * len(matches)
    teams = sorted({m[0] for m in matches} | {m[1] for m in matches})
    att = {t: 1.0 for t in teams}
    dfn = {t: 1.0 for t in teams}
    home_adv = 1.0
    for _ in range(iterations):
        for t in teams:
            num = sum(wi * (m[2] if m[0] == t else m[3]) for m, wi in zip(matches, w) if t in m[:2])
            den = sum(wi * ((home_adv * dfn[m[1]]) if m[0] == t else dfn[m[0]]) for m, wi in zip(matches, w) if t in m[:2])
            att[t] = num / den if den > 0 else att[t]
        for t in teams:
            num = sum(wi * (m[3] if m[0] == t else m[2]) for m, wi in zip(matches, w) if t in m[:2])
            den = sum(wi * (att[m[1]] if m[0] == t else home_adv * att[m[0]]) for m, wi in zip(matches, w) if t in m[:2])
            dfn[t] = num / den if den > 0 else dfn[t]
        num = sum(wi * m[2] for m, wi in zip(matches, w))
        den = sum(wi * att[m[0]] * dfn[m[1]] for m, wi in zip(matches, w))
        home_adv = num / den if den > 0 else home_adv
        # identifiability: mean attack = 1
        mean_att = sum(att.values()) / len(att)
        att = {t: v / mean_att for t, v in att.items()}
        dfn = {t: v * mean_att for t, v in dfn.items()}

    def loglik(rho: float) -> float:
        ll = 0.0
        for (h, a, hg, ag), wi in zip(matches, w):
            lh = home_adv * att[h] * dfn[a]
            la = att[a] * dfn[h]
            tau = dixon_coles_tau(hg, ag, lh, la, rho)
            if tau <= 0:
                return -math.inf
            ll += wi * (math.log(tau) + math.log(max(poisson_pmf(hg, lh), 1e-300))
                        + math.log(max(poisson_pmf(ag, la), 1e-300)))
        return ll

    grid = rho_grid or [x / 100 for x in range(-20, 21)]
    best_rho = max(grid, key=loglik)
    return {"attack": att, "defence": dfn, "home_adv": home_adv, "rho": best_rho,
            "loglik": loglik(best_rho), "n_matches": len(matches), "model_version": MODEL_VERSION}


def dc_rates(params: dict, home: str, away: str) -> tuple[float, float]:
    return (params["home_adv"] * params["attack"][home] * params["defence"][away],
            params["attack"][away] * params["defence"][home])


def time_decay_weights(days_ago: Sequence[float], xi: float = 0.0019) -> list[float]:
    """Dixon-Coles exponential down-weighting of older matches (xi per day)."""
    return [math.exp(-xi * d) for d in days_ago]


# ---------------------------------------------------------------------------
# In-play: remaining-goal distribution from current state
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LiveState:
    minute: float
    home_goals: int
    away_goals: int
    half: int = 0  # 1, 2, or 0 if unknown
    added_time_announced: float | None = None
    home_red: int = 0
    away_red: int = 0
    home_xg: float | None = None
    away_xg: float | None = None


@dataclass(frozen=True)
class InPlayParams:
    rho: float = 0.0
    red_card_own_factor: float = 0.70  # assumption; configurable, documented
    red_card_opp_factor: float = 1.20
    xg_weight_full_match: float = 0.5  # weight on observed xG rate once a full match is observed
    max_goals: int = 8


def adjusted_rates(lh: float, la: float, st: LiveState, hazard: GoalHazard, p: InPlayParams) -> tuple[float, float]:
    """Pre-match full-match rates adjusted for observed xG and red cards."""
    elapsed = 1.0 - hazard.remaining_fraction(st.minute, st.half, None)
    if st.home_xg is not None and st.away_xg is not None and elapsed > 0.05:
        w = min(1.0, elapsed) * p.xg_weight_full_match
        lh = (1 - w) * lh + w * (st.home_xg / elapsed)
        la = (1 - w) * la + w * (st.away_xg / elapsed)
    lh *= (p.red_card_own_factor ** st.home_red) * (p.red_card_opp_factor ** st.away_red)
    la *= (p.red_card_own_factor ** st.away_red) * (p.red_card_opp_factor ** st.home_red)
    return lh, la


def final_score_distribution(lh: float, la: float, st: LiveState, hazard: GoalHazard,
                             p: InPlayParams = InPlayParams()) -> dict[tuple[int, int], float]:
    """Distribution of FINAL scores given the current state (joint, not independent per market)."""
    lh2, la2 = adjusted_rates(lh, la, st, hazard, p)
    frac = hazard.remaining_fraction(st.minute, st.half, st.added_time_announced)
    rem = score_matrix(lh2 * frac, la2 * frac, p.max_goals, p.rho if (st.home_goals, st.away_goals) == (0, 0) else 0.0)
    return {(st.home_goals + i, st.away_goals + j): v for (i, j), v in rem.items()}


def first_half_goal_probability(lh: float, la: float, st: LiveState, hazard: GoalHazard,
                                p: InPlayParams = InPlayParams()) -> float:
    """P(at least one more goal before half-time)."""
    lh2, la2 = adjusted_rates(lh, la, st, hazard, p)
    frac = hazard.first_half_remaining_fraction(st.minute, st.added_time_announced if st.half == 1 else None)
    return 1.0 - math.exp(-(lh2 + la2) * frac)


def prob_over(dist: dict[tuple[int, int], float], line: float) -> float:
    return sum(v for (h, a), v in dist.items() if h + a > line)


def prob_draw(dist: dict[tuple[int, int], float]) -> float:
    return sum(v for (h, a), v in dist.items() if h == a)


def prob_score(dist: dict[tuple[int, int], float], h: int, a: int) -> float:
    return dist.get((h, a), 0.0)


# ---------------------------------------------------------------------------
# Uncertainty: Gamma-Poisson posterior on team rates
# ---------------------------------------------------------------------------


def gamma_rate_samples(goals: float, n_matches: int, n: int = 400, prior_shape: float = 1.0,
                       prior_rate: float = 0.75, seed: int = 7) -> list[float]:
    """Posterior samples of a Poisson rate given ``goals`` in ``n_matches`` (Gamma prior,
    default mean 1.33 goals/side with weight of 0.75 matches)."""
    rng = random.Random(seed)
    shape = prior_shape + goals
    rate = prior_rate + n_matches
    return [rng.gammavariate(shape, 1.0 / rate) for _ in range(n)]


@dataclass(frozen=True)
class Interval:
    mean: float
    lo: float
    hi: float
    n_samples: int


def interval(values: Sequence[float], level: float = 0.9) -> Interval:
    s = sorted(values)
    k = len(s)
    lo = s[int((1 - level) / 2 * (k - 1))]
    hi = s[int((1 + level) / 2 * (k - 1))]
    return Interval(sum(s) / k, lo, hi, k)


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------


def brier(probs: Sequence[float], outcomes: Sequence[int]) -> float:
    return sum((p - o) ** 2 for p, o in zip(probs, outcomes)) / len(probs)


def log_loss(probs: Sequence[float], outcomes: Sequence[int], eps: float = 1e-12) -> float:
    return -sum(o * math.log(max(p, eps)) + (1 - o) * math.log(max(1 - p, eps))
                for p, o in zip(probs, outcomes)) / len(probs)


def reliability(probs: Sequence[float], outcomes: Sequence[int], bins: int = 10) -> list[dict]:
    out = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, p in enumerate(probs) if lo <= p < hi or (b == bins - 1 and p == 1.0)]
        if idx:
            out.append({"bin": (lo, hi), "n": len(idx), "mean_pred": sum(probs[i] for i in idx) / len(idx),
                        "observed": sum(outcomes[i] for i in idx) / len(idx)})
    return out
