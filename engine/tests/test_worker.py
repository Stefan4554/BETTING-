"""End-to-end: worker discovery -> qualification -> live ticks -> Telegram delivery,
driven by SYNTHETIC replay data (mock; no live APIs)."""
import asyncio
from datetime import timedelta

from bep.backtest import synthetic
from bep.config import load_strategies
from bep.engine import Engine
from bep.providers.replay import ReplayData, ReplayProvider
from bep.telegram.bot import Bot
from bep.worker import Worker


class FakeAPI:
    def __init__(self):
        self.sent = []

    async def send(self, chat, text):
        self.sent.append(text)


def test_worker_end_to_end(repo, settings):
    settings.telegram_allowed_user_ids = "42"
    data = ReplayData(synthetic.generate(n=8, seed=3))
    prov = ReplayProvider(data)
    eng = Engine(repo, settings, load_strategies("original"))
    api = FakeAPI()
    w = Worker(settings, repo, eng, prov, prov, Bot(repo, settings, load_strategies("original"), api))
    t0 = min(f.kickoff for f in data.fixtures.values()) - timedelta(hours=1)
    asyncio.run(w.cycle(t0))
    assert len(repo.runs()) == 8 * 4  # 4 enabled strategies (recovery disabled)
    t = t0 + timedelta(hours=1)
    for _ in range(300):  # first four fixtures (kick-offs 2h apart), 2-minute cycles
        asyncio.run(w.cycle(t + timedelta(seconds=5)))
        t += timedelta(minutes=2)
    states = {r["state"] for r in repo.runs()}
    assert states <= {"SETTLED", "REJECTED", "CLOSED", "MONITORING", "PREMATCH_QUALIFIED", "POSITION_OPEN", "SUSPENDED"}
    assert any(r["state"] == "SETTLED" for r in repo.runs())
    bad = [m for m in api.sent if "PAPER" not in m and "paper" not in m]
    assert api.sent and not bad, bad[:3]
    assert repo.get_state("heartbeat")
