from types import SimpleNamespace

from bep.agents.runner import AGENTS, run_agent, system_prompt
from bep.agents.schemas import LiveAssessment


def test_prompts_exist_and_contain_guardrails():
    for a in AGENTS:
        p = system_prompt(a)
        assert "never place" in p.lower() and "never invent" in p.lower().replace("never invent odds", "never invent")


def test_runner_without_key_fails_safely():
    r = run_agent("live_analyst", {"x": 1}, api_key=None)
    assert not r.ok and "not configured" in r.error


class FakeMessages:
    def __init__(self, out, stop="end_turn"):
        self.out, self.stop, self.kw = out, stop, None

    def parse(self, **kw):
        self.kw = kw
        return SimpleNamespace(stop_reason=self.stop, parsed_output=self.out, model=kw["model"])


def test_runner_validates_output_and_handles_refusal():
    out = LiveAssessment(fixture_key="f", status="MONITOR", data_age_seconds=5, reasons=["r"], uncertainties=[],
                         next_checkpoint_minute=30)
    fm = FakeMessages(out)
    r = run_agent("live_analyst", {"snap": 1}, None, client=SimpleNamespace(beta=SimpleNamespace(messages=fm)))
    assert r.ok and r.output.status == "MONITOR"
    assert fm.kw["output_format"] is LiveAssessment and fm.kw["model"] == "claude-opus-5-5"
    fm2 = FakeMessages(None, stop="refusal")
    r2 = run_agent("live_analyst", {}, None, client=SimpleNamespace(beta=SimpleNamespace(messages=fm2)))
    assert not r2.ok
