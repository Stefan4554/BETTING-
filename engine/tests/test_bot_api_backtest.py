import asyncio
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from factories import T0, fixture

from bep.api.app import create_app
from bep.backtest import metrics, synthetic
from bep.backtest.replay import run_backtest
from bep.config import load_strategies
from bep.telegram.bot import Bot


def upd(uid, text, chat=5):
    return {"update_id": 1, "message": {"from": {"id": uid}, "chat": {"id": chat}, "text": text}}


def test_bot_authorization_and_commands(repo, settings):
    settings.telegram_allowed_user_ids = "111, 222"
    bot = Bot(repo, settings, load_strategies("original"))
    assert bot.handle(upd(999, "/bankroll")) is None  # unauthorized: silent
    chat, txt = bot.handle(upd(111, "/bankroll"))
    assert chat == 5 and "PAPER" in txt and "paper trading only" in txt
    for c in ["/help", "/today", "/live", "/prime", "/fhg", "/over15", "/late", "/positions", "/performance", "/settings"]:
        assert bot.handle(upd(222, c)) is not None
    assert "PROVISIONAL" in bot.handle(upd(111, "/prime"))[1]
    assert "Paused" in bot.handle(upd(111, "/pause"))[1]
    assert bot.risk.paused
    assert "EMERGENCY STOP" in bot.handle(upd(111, "/stop"))[1]
    assert "Cannot resume" in bot.handle(upd(111, "/resume"))[1]
    bot.handle(upd(111, "/stop off"))
    assert "Resumed" in bot.handle(upd(111, "/resume"))[1]
    assert bot.handle(upd(111, "hello")) is None


class FakeAPI:
    def __init__(self):
        self.sent = []

    async def send(self, chat, text):
        self.sent.append((chat, text))


def test_alert_flush_dedup(repo, settings):
    settings.telegram_allowed_user_ids = "111"
    api = FakeAPI()
    bot = Bot(repo, settings, load_strategies("original"), api)
    assert repo.create_alert("k1", "info", "hello") is not None
    assert repo.create_alert("k1", "info", "hello again") is None  # duplicate suppressed
    assert asyncio.run(bot.flush_alerts()) == 1
    assert asyncio.run(bot.flush_alerts()) == 0
    assert api.sent == [("111", "hello")]


def test_summaries_scheduled_once(repo, settings):
    bot = Bot(repo, settings, load_strategies("original"))
    late = T0.replace(hour=22, minute=30)  # 23:30 Ljubljana
    bot.schedule_summaries(late)
    bot.schedule_summaries(late + timedelta(minutes=5))
    keys = [a["dedup_key"] for a in repo.recent_alerts()]
    assert len([k for k in keys if k.startswith("daily:")]) == 1


def test_api_endpoints(repo, settings):
    settings.api_admin_token = "secret"
    c = TestClient(create_app(settings, repo))
    assert c.get("/health").json()["paper_trading"] is True
    st = c.get("/strategies").json()
    assert st["prime_recovery"]["enabled"] is False and st["fhg"]["approved"] is False
    r = c.post("/calc/prime", json={"legs": [{"stake": 70, "odds": 2.6},
                                             {"market": "CORRECT_SCORE", "selection": "1-1", "side": "BACK", "stake": 30, "odds": 7}],
                                    "commission_rate": 0, "lam_home": 1.2, "lam_away": 1.0, "minute": 25})
    body = r.json()
    assert body["scenarios"] == {"non_draw": 40.0, "1-1": 68.0, "other_draw": -142.0}
    assert body["worst_case"] == 142.0 and "model" in body
    assert c.post("/control/pause").status_code == 401
    assert c.post("/control/pause", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.post("/control/pause", headers={"Authorization": "Bearer secret"}).json() == {"paused": True}
    assert c.get("/bankroll").json()["paused"] is True


def test_metrics():
    nets = [10, -5, -5, -5, 20, -1]
    assert metrics.max_drawdown(nets) == 15
    assert metrics.losing_streaks(nets) == {1: 1, 3: 1}
    s = metrics.summary([{"net": n, "stake": 10, "risked": 10} for n in nets])
    assert s["trades"] == 6 and s["profit_factor"] == pytest.approx(30 / 16)
    mc = metrics.monte_carlo(nets, 200)
    assert mc["final_net_p05"] <= mc["final_net_p50"] <= mc["final_net_p95"]


def test_backtest_on_synthetic_is_labelled(tmp_path, settings):
    p = synthetic.write(tmp_path / "syn.json", n=12, seed=4)
    rep = run_backtest(p, load_strategies("original"), settings, monte_carlo=50)
    assert rep["status"] == "INCOMPLETE"
    assert any("SYNTHETIC" in w for w in rep["warnings"])
    assert rep["label"].startswith("HISTORICAL SIMULATION")
    json.dumps(rep, default=str)


def test_replay_has_no_lookahead(tmp_path):
    from bep.providers.replay import ReplayData, ReplayProvider
    d = ReplayData(synthetic.generate(n=1, seed=2))
    rp = ReplayProvider(d)
    f = next(iter(d.fixtures.values()))
    rp.set_time(f.kickoff + timedelta(minutes=10, seconds=30))
    s = asyncio.run(rp.snapshot(f))
    assert s.minute == 10 and s.observed_at <= rp.now
    hist = asyncio.run(rp.team_history(f, "home"))
    assert all(m.date < f.kickoff for m in hist.matches)


def test_experimental_profile_overlays_original():
    o = load_strategies("original")
    e = load_strategies("experimental")
    assert o["prime_small"]["max_combined_loss"] == 236 and e["prime_small"]["max_combined_loss"] == 142
    assert e["prime_small"]["leagues"]["good"] == o["prime_small"]["leagues"]["good"]
    assert o["fhg"].version != o["prime_small"].version and e["fhg"].version == o["fhg"].version
