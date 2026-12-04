import math
import random

import pytest

from bep.models import goals as gm


def test_poisson_sums_to_one():
    assert sum(gm.poisson_pmf(k, 2.3) for k in range(40)) == pytest.approx(1.0)


def test_dixon_coles_matrix_normalised_and_shifts_low_scores():
    m0 = gm.score_matrix(1.3, 1.1, rho=0.0)
    m1 = gm.score_matrix(1.3, 1.1, rho=-0.1)
    assert sum(m1.values()) == pytest.approx(1.0)
    assert m1[(0, 0)] > m0[(0, 0)] and m1[(1, 1)] > m0[(1, 1)]
    assert m1[(1, 0)] < m0[(1, 0)]


def test_hazard_uniform_endpoints():
    h = gm.GoalHazard()
    assert h.remaining_fraction(0, 1) == pytest.approx(1.0)
    assert h.remaining_fraction(95, 2) == pytest.approx(0.0)
    assert h.remaining_fraction(45, 1) > h.remaining_fraction(46, 2) > h.remaining_fraction(74, 2)
    # 45+2 in first half is NOT the same as minute 47 of the second half
    assert h.remaining_fraction(47, 1) > h.remaining_fraction(47, 2)
    assert h.first_half_remaining_fraction(50) == 0.0


def test_hazard_fit_recovers_back_loaded_profile():
    mins = [80] * 60 + [10] * 20
    h = gm.GoalHazard.fit(mins, n_matches=50)
    assert h.weights[85] > h.weights[5]
    assert sum(h.weights) / 90 == pytest.approx(1.0)


def test_final_distribution_respects_current_score():
    d = gm.final_score_distribution(1.4, 1.1, gm.LiveState(60, 1, 0, 2), gm.GoalHazard())
    assert all(h >= 1 and a >= 0 for h, a in d)
    assert sum(d.values()) == pytest.approx(1.0)
    assert gm.prob_over(d, 0.5) == pytest.approx(1.0)


def test_red_card_reduces_own_rate():
    st = gm.LiveState(30, 0, 0, 1, home_red=1)
    lh, la = gm.adjusted_rates(1.5, 1.0, st, gm.GoalHazard(), gm.InPlayParams())
    assert lh < 1.5 and la > 1.0


def test_dixon_coles_fit_recovers_parameters():
    rng = random.Random(3)
    teams = [f"T{i}" for i in range(8)]
    att = {t: 0.7 + 0.1 * i for i, t in enumerate(teams)}
    dfn = {t: 1.3 - 0.08 * i for i, t in enumerate(teams)}
    matches = []

    def pois(lam):
        L, k, p = math.exp(-lam), 0, 1.0
        while True:
            p *= rng.random()
            if p <= L:
                return k
            k += 1

    for _ in range(12):
        for h in teams:
            for a in teams:
                if h != a:
                    matches.append((h, a, pois(1.25 * att[h] * dfn[a]), pois(att[a] * dfn[h])))
    p = gm.fit_dixon_coles(matches)
    assert p["home_adv"] == pytest.approx(1.25, abs=0.12)
    assert p["attack"]["T7"] > p["attack"]["T0"]
    assert -0.2 <= p["rho"] <= 0.2


def test_uncertainty_interval_brackets_mean():
    s = gm.gamma_rate_samples(15, 10, n=500)
    iv = gm.interval(s)
    assert iv.lo < iv.mean < iv.hi
    assert iv.mean == pytest.approx((1 + 15) / (0.75 + 10), rel=0.08)


def test_calibration_metrics():
    assert gm.brier([1, 0], [1, 0]) == 0
    assert gm.log_loss([0.5], [1]) == pytest.approx(math.log(2))
    r = gm.reliability([0.1, 0.15, 0.9], [0, 0, 1], bins=10)
    assert r[0]["n"] == 2 and r[-1]["observed"] == 1
