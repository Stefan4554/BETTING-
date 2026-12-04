"""Engine lifecycle tests on SYNTHETIC scripted matches (mock data, no live APIs)."""
from datetime import timedelta

import pytest
from factories import GOALY, T0, book, fixture, history, odds, snap

from bep.db import alerts, orders
from bep.domain import MarketStatus, MatchStatus
from bep.engine import Engine
from bep.config import load_strategies
from bep.states import RunState


def at(minute: float):
    return T0 + timedelta(minutes=minute + (15 if minute > 45 else 0))


def qualify_goaly(engine, f):
    h = history("Home FC", GOALY, True)
    a = history("Away FC", GOALY, False)
    return engine.qualify(f, h, a, [odds(f.key, "OVER_UNDER_25", "OVER", 1.80)])


def goal_books(fk, minute, h, a, fh_over=(2.0, 2.04), o15=(2.2, 2.24), nxt=(2.5, 2.54), status=MarketStatus.OPEN):
    t = at(minute)
    tot = h + a
    bks = {
        "FH_OVER_UNDER_05": book(fk, "FH_OVER_UNDER_05", {"OVER": fh_over, "UNDER": (1.9, 1.94)}, t, status),
        "OVER_UNDER_15": book(fk, "OVER_UNDER_15", {"OVER": o15, "UNDER": (1.8, 1.84)}, t, status),
    }
    m = f"OVER_UNDER_{int((tot + 0.5) * 10):02d}"
    bks.setdefault(m, book(fk, m, {"OVER": nxt, "UNDER": (1.6, 1.64)}, t, status))
    return bks


def run(engine, f, sid):
    return engine.repo.get_run(f.key, sid)


def test_prematch_qualification_and_insufficient_data(engine):
    f = fixture()
    res = qualify_goaly(engine, f)
    assert res["fhg"] == "qualified" and res["over15"] == "qualified" and res["late_goal"] == "qualified"
    assert res["prime_small"] == "qualified"  # Liga Portugal is on the Prime list
    f2 = fixture("t:2", league="Premier League", country="England")
    res2 = engine.qualify(f2, None, None, [])
    assert res2["fhg"] == "insufficient_data"
    assert res2["prime_small"] == "rejected"
    r = run(engine, f2, "fhg")
    assert r["state"] == "REJECTED" and any("INSUFFICIENT DATA" in x for x in r["reasons"])
    # idempotent
    assert qualify_goaly(engine, f)["fhg"] == "exists"


def test_fhg_entry_and_settlement(engine):
    f = fixture()
    qualify_goaly(engine, f)
    for m in (1, 10, 15):
        engine.tick(f, snap(f.key, m, 0, 0, at(m)), goal_books(f.key, m, 0, 0), at(m))
    r = run(engine, f, "fhg")
    assert r["state"] == "POSITION_OPEN"
    bets = engine.repo.bets_for_run(r["id"])
    assert sum(b["stake"] for b in bets) == pytest.approx(10.0)
    engine.tick(f, snap(f.key, 30, 1, 0, at(30)), goal_books(f.key, 30, 1, 0), at(30))
    engine.tick(f, snap(f.key, 45, 1, 0, at(45), status=MatchStatus.HALF_TIME, half=0), goal_books(f.key, 45, 1, 0), at(45))
    r = run(engine, f, "fhg")
    assert r["state"] == "SETTLED"
    st = [s for s in engine.repo.settlements_since(None) if s["run_id"] == r["id"]][0]
    assert st["net"] == pytest.approx(10 * (2.0 - 1) * 0.95)
    hist = [t["to_state"] for t in engine.repo.transitions(r["id"])]
    assert hist == ["DISCOVERED", "PREMATCH_QUALIFIED", "MONITORING", "ENTRY_CONDITIONS_MET", "POSITION_OPEN", "SETTLED"]


def test_fhg_rejected_when_goal_before_15(engine):
    f = fixture()
    qualify_goaly(engine, f)
    engine.tick(f, snap(f.key, 9, 1, 0, at(9)), goal_books(f.key, 9, 1, 0), at(9))
    assert run(engine, f, "fhg")["state"] == "REJECTED"


def test_over15_split_take_profit(engine):
    f = fixture()
    qualify_goaly(engine, f)
    for m, s in [(5, (0, 0)), (30, (0, 0)), (40, (0, 0))]:
        engine.tick(f, snap(f.key, m, *s, at(m)), goal_books(f.key, m, *s), at(m))
    engine.tick(f, snap(f.key, 50, 0, 0, at(50)), goal_books(f.key, 50, 0, 0, o15=(2.8, 2.84)), at(50))
    r = run(engine, f, "over15")
    bets = engine.repo.bets_for_run(r["id"])
    assert [round(b["stake"], 2) for b in bets] == [5.0, 5.0]
    engine.tick(f, snap(f.key, 60, 1, 0, at(60)), goal_books(f.key, 60, 1, 0, o15=(1.3, 1.32)), at(60))
    r = run(engine, f, "over15")
    assert r["state"] == "CLOSED"
    engine.tick(f, snap(f.key, 90, 1, 0, at(90), status=MatchStatus.FINISHED, half=0), goal_books(f.key, 90, 1, 0), at(90))
    s = [x for x in engine.repo.settlements_since(None) if x["run_id"] == r["id"]][0]
    # equal-outcome green-up -> settles to the same net regardless of result (positive)
    assert s["net"] > 0


def test_over15_stop_loss(engine):
    f = fixture()
    qualify_goaly(engine, f)
    for m in (30, 50, 60, 70):
        engine.tick(f, snap(f.key, m, 0, 0, at(m)), goal_books(f.key, m, 0, 0, o15=(3.5 if m >= 60 else 2.2, 3.6 if m >= 60 else 2.24)), at(m))
    r = run(engine, f, "over15")
    assert r["state"] == "CLOSED"
    tags = [o["tag"] for o in engine.repo.orders_for_run(r["id"])]
    assert tags == ["tranche30", "tranche50", "stop_loss"]


def test_late_goal_entry_any_score(engine):
    f = fixture()
    qualify_goaly(engine, f)
    engine.tick(f, snap(f.key, 74, 1, 1, at(74)), goal_books(f.key, 74, 1, 1, nxt=(2.6, 2.64)), at(74))
    r = run(engine, f, "late_goal")
    assert r["state"] == "POSITION_OPEN"
    assert engine.repo.bets_for_run(r["id"])[0]["market"] == "OVER_UNDER_25"
    engine.tick(f, snap(f.key, 90, 2, 1, at(90), status=MatchStatus.FINISHED, half=0), goal_books(f.key, 90, 2, 1), at(90))
    s = [x for x in engine.repo.settlements_since(None) if x["run_id"] == r["id"]][0]
    assert s["net"] == pytest.approx(10 * 1.6 * 0.95)


# ------------------------------------------------------------------ Prime


def prime_books(fk, minute, draw=(2.58, 2.6), cs11=(7.0, 7.2), status=MarketStatus.OPEN):
    t = at(minute)
    return {
        "MATCH_ODDS": book(fk, "MATCH_ODDS", {"HOME": (2.5, 2.52), "AWAY": (3.4, 3.45), "DRAW": draw}, t, status),
        "CORRECT_SCORE": book(fk, "CORRECT_SCORE", {"1-1": cs11, "0-0": (5.0, 5.2)}, t, status),
    }


def prime_engine(repo, settings, **overrides):
    cfgs = load_strategies("original")
    for k in ("fhg", "over15", "late_goal"):
        cfgs[k]["enabled"] = False
    for k, v in overrides.items():
        cfgs["prime_small"][k] = v
    return Engine(repo, settings, cfgs)


def test_prime_full_scale_in_and_target_score(repo, settings):
    eng = prime_engine(repo, settings)
    f = fixture()
    eng.qualify(f, None, None, [])
    path = [(25, 0, 0, (2.58, 2.6), (7.0, 7.2)), (35, 0, 0, (2.33, 2.35), (7.4, 7.6)), (45, 0, 0, (2.1, 2.12), (8.0, 8.2)),
            (55, 0, 0, (1.98, 2.0), (11.0, 11.5)), (65, 0, 0, (1.59, 1.6), (13.0, 13.5)), (68, 1, 0, (5.0, 5.2), (3.6, 3.7)),
            (72, 1, 1, (1.5, 1.52), (2.2, 2.24))]
    for m, h, a, d, c in path:
        eng.tick(f, snap(f.key, m, h, a, at(m)), prime_books(f.key, m, d, c), at(m))
    r = run(eng, f, "prime_small")
    tags = [o["tag"] for o in eng.repo.orders_for_run(r["id"])]
    assert tags[:2] == ["entry_lay", "entry_cs"]
    assert {"cp35_lay", "cp35_cs", "cp45_lay", "cp45_cs", "cp55_lay", "cp55_cs", "cp65_lay"} <= set(tags)
    bets = eng.repo.bets_for_run(r["id"])
    lay = sum(b["stake"] for b in bets if b["side"] == "LAY" and b["market"] == "MATCH_ODDS")
    cs = sum(b["stake"] for b in bets if b["side"] == "BACK" and b["market"] == "CORRECT_SCORE")
    assert lay == pytest.approx(140) and cs == pytest.approx(52)
    assert r["data"]["max_worst_case"] <= 236 + 1e-6
    # 1-1 is on: CS cash-out value is far above +15 -> CS take profit fires
    assert "cs_tp" in tags


def test_prime_cap_blocks_add_when_real_liability_exceeds_workbook(repo, settings):
    """At 65' lay 1.67 the actual worst case is 236.17 > 236 -> the add is refused."""
    eng = prime_engine(repo, settings)
    f = fixture()
    eng.qualify(f, None, None, [])
    path = [(25, (2.58, 2.6), (7.0, 7.2)), (35, (2.33, 2.35), (7.4, 7.6)), (45, (2.1, 2.12), (8.0, 8.2)),
            (55, (1.98, 2.0), (11.0, 11.5)), (65, (1.66, 1.67), (13.0, 13.5))]
    for m, d, c in path:
        eng.tick(f, snap(f.key, m, 0, 0, at(m)), prime_books(f.key, m, d, c), at(m))
    r = run(eng, f, "prime_small")
    o = {x["tag"]: x for x in eng.repo.orders_for_run(r["id"])}
    assert o["cp65_lay"]["status"] == "REJECTED" and "max loss per match" in o["cp65_lay"]["reject_reason"]
    assert r["data"]["max_worst_case"] <= 236


def test_prime_non_occurrence_exits(repo, settings):
    eng = prime_engine(repo, settings)
    f = fixture()
    eng.qualify(f, None, None, [])
    path = [(25, (2.58, 2.6), (7.0, 7.2)), (35, (2.33, 2.35), (7.4, 7.6)), (45, (2.1, 2.12), (8.0, 8.2)),
            (55, (1.98, 2.0), (11.0, 11.5)), (65, (1.66, 1.67), (19.0, 20.0)), (68, (1.6, 1.61), (21.0, 22.0)),
            (76, (1.35, 1.36), (40.0, 42.0)), (90, (1.01, 1.02), (900.0, 1000.0))]
    for m, d, c in path:
        eng.tick(f, snap(f.key, m, 0, 0, at(m)), prime_books(f.key, m, d, c), at(m))
    r = run(eng, f, "prime_small")
    tags = [o["tag"] for o in eng.repo.orders_for_run(r["id"])]
    assert "cs_exit" in tags and "lay_exit" in tags
    assert r["state"] == "CLOSED"
    eng.tick(f, snap(f.key, 93, 0, 0, at(93), status=MatchStatus.FINISHED, half=0), prime_books(f.key, 93), at(93))
    s = [x for x in eng.repo.settlements_since(None) if x["run_id"] == r["id"]][0]
    assert -236 < s["net"] < 0  # exits reduced the 0-0 loss below the unhedged -236
    texts = [a["text"] for a in eng.repo.recent_alerts(200)]
    assert any("sequencing" in t for t in texts)
    assert any("DISABLED" in t for t in texts)  # recovery never runs by default


def test_prime_entry_rejected_outside_price_tolerance(repo, settings):
    eng = prime_engine(repo, settings)
    f = fixture()
    eng.qualify(f, None, None, [])
    eng.tick(f, snap(f.key, 25, 0, 0, at(25)), prime_books(f.key, 25, draw=(3.2, 3.25)), at(25))
    r = run(eng, f, "prime_small")
    assert r["state"] == "MONITORING" and not eng.repo.orders_for_run(r["id"])
    eng.tick(f, snap(f.key, 29, 0, 0, at(29)), prime_books(f.key, 29, draw=(3.2, 3.25)), at(29))
    assert run(eng, f, "prime_small")["state"] == "REJECTED"


# ------------------------------------------------------------------ fail-closed / restart / risk


def test_stale_data_suspends_and_resumes(engine):
    f = fixture()
    qualify_goaly(engine, f)
    engine.tick(f, snap(f.key, 15, 0, 0, at(15)), goal_books(f.key, 15, 0, 0), at(15))
    assert run(engine, f, "fhg")["state"] == "POSITION_OPEN"
    stale_now = at(20) + timedelta(seconds=engine.s.max_state_age_s + 5)
    engine.tick(f, snap(f.key, 20, 0, 0, at(20)), goal_books(f.key, 20, 0, 0), stale_now)
    assert run(engine, f, "fhg")["state"] == "SUSPENDED"
    engine.tick(f, snap(f.key, 21, 0, 0, at(21)), goal_books(f.key, 21, 0, 0), at(21))
    assert run(engine, f, "fhg")["state"] == "POSITION_OPEN"
    kinds = [a["kind"] for a in engine.repo.recent_alerts(100)]
    assert "suspended" in kinds


def test_market_suspended_blocks_entry(engine):
    f = fixture()
    qualify_goaly(engine, f)
    engine.tick(f, snap(f.key, 15, 0, 0, at(15)), goal_books(f.key, 15, 0, 0, status=MarketStatus.SUSPENDED), at(15))
    r = run(engine, f, "fhg")
    assert r["state"] == "SUSPENDED" and not engine.repo.orders_for_run(r["id"])


def test_restart_is_idempotent(repo, settings, engine):
    f = fixture()
    qualify_goaly(engine, f)
    s15, b15 = snap(f.key, 15, 0, 0, at(15)), goal_books(f.key, 15, 0, 0)
    engine.tick(f, s15, b15, at(15))
    n_orders, n_alerts = repo.count(orders), repo.count(alerts)
    # "restart": brand-new engine on the same database replays the same observation
    eng2 = Engine(repo, settings, load_strategies("original"))
    eng2.tick(f, s15, b15, at(15))
    eng2.tick(f, s15, b15, at(15))
    assert repo.count(orders) == n_orders
    assert repo.count(alerts) == n_alerts


def test_emergency_stop_blocks_new_exposure(engine):
    f = fixture()
    qualify_goaly(engine, f)
    engine.risk.emergency_stop("test")
    engine.tick(f, snap(f.key, 15, 0, 0, at(15)), goal_books(f.key, 15, 0, 0), at(15))
    r = run(engine, f, "fhg")
    o = engine.repo.orders_for_run(r["id"])
    assert o[0]["status"] == "REJECTED" and "emergency stop" in o[0]["reject_reason"]
    assert not engine.repo.bets_for_run(r["id"])
    with pytest.raises(RuntimeError):
        engine.risk.resume("test")


def test_max_loss_per_match_blocks_prime_scale_in(repo, settings):
    settings.max_loss_per_match = 150.0
    eng = prime_engine(repo, settings)
    f = fixture()
    eng.qualify(f, None, None, [])
    eng.tick(f, snap(f.key, 25, 0, 0, at(25)), prime_books(f.key, 25), at(25))
    eng.tick(f, snap(f.key, 35, 0, 0, at(35)), prime_books(f.key, 35, (2.33, 2.35), (7.4, 7.6)), at(35))
    r = run(eng, f, "prime_small")
    rej = [o for o in eng.repo.orders_for_run(r["id"]) if o["status"] == "REJECTED"]
    assert rej and all("max loss per match" in o["reject_reason"] for o in rej)


def test_daily_loss_limit(repo, settings):
    settings.daily_loss_limit = 5.0
    eng = Engine(repo, settings, load_strategies("original"))
    f = fixture()
    qualify_goaly(eng, f)
    eng.tick(f, snap(f.key, 15, 0, 0, at(15)), goal_books(f.key, 15, 0, 0), at(15))
    o = eng.repo.orders_for_run(run(eng, f, "fhg")["id"])
    assert o[0]["status"] == "REJECTED" and "daily loss limit" in o[0]["reject_reason"]


def test_real_money_refused(settings):
    settings.real_money_enabled = True
    with pytest.raises(RuntimeError):
        settings.assert_safe()


def test_abandoned_match_voids(engine):
    f = fixture()
    qualify_goaly(engine, f)
    engine.tick(f, snap(f.key, 15, 0, 0, at(15)), goal_books(f.key, 15, 0, 0), at(15))
    engine.tick(f, snap(f.key, 30, 0, 0, at(30), status=MatchStatus.ABANDONED, half=0), {}, at(30))
    r = run(engine, f, "fhg")
    assert r["state"] == "SETTLED"
    s = [x for x in engine.repo.settlements_since(None) if x["run_id"] == r["id"]][0]
    assert s["void"] == 1 and s["net"] == 0
