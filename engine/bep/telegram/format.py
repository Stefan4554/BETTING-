"""Message formatting. Every trading message carries: PAPER label, timestamp, data
freshness, strategy version, reasons, and (where available) model uncertainty."""
from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from ..domain import Fixture, LiveSnapshot
    from ..paper import PaperExecution
    from ..strategies.base import OpenLeg, Strategy

PAPER = "📄 PAPER"


def _ts(now: datetime) -> str:
    return now.strftime("%Y-%m-%d %H:%M:%SZ")


def _fresh(snap: "LiveSnapshot", now: datetime) -> str:
    age = (now - snap.observed_at).total_seconds()
    return f"data {age:.0f}s old via {snap.source}"


def _head(f: "Fixture", st: "Strategy") -> str:
    prov = "" if st.approved else " ⚠️PROVISIONAL RULES"
    return f"{f.home} vs {f.away} · {f.league}\n[{st.cfg['name']}] v{st.version}{prov}"


def _state(snap: "LiveSnapshot") -> str:
    m = f"{snap.minute:.0f}'" if snap.minute is not None else "?'"
    return f"{m} {snap.home_goals}-{snap.away_goals} ({snap.status.value})"


def _model(model: dict[str, Any] | None) -> str:
    if not model:
        return "model: n/a (insufficient history)"
    parts = [f"{k}={v}" for k, v in model.items() if k.startswith("p_")]
    s = "model " + model.get("model_version", "?") + ": " + ", ".join(parts)
    if "position_ev" in model:
        lo, hi = model.get("position_ev_90ci", [None, None])
        s += f"\nposition EV {model['position_ev']} (90% CI {lo}…{hi}; sample H{model['sample']['home']}/A{model['sample']['away']})"
    return s


def order(f: "Fixture", st: "Strategy", tag: str, market: str, selection: str, ex: "PaperExecution", reason: str,
          snap: "LiveSnapshot", now: datetime, worst_case: float, model: dict | None = None) -> str:
    fill = ex.fill
    matched = f"{fill.matched:.2f} @ {fill.avg_odds}" if fill and fill.matched else "0"
    lines = [
        f"{PAPER} {'✅' if ex.status == 'MATCHED' else '🟡' if ex.status == 'PARTIAL' else '❌'} {tag.upper()} — {ex.status}",
        _head(f, st),
        f"{_state(snap)} · {_fresh(snap, now)}",
        f"{ex.side.value} {selection} [{market}] requested {ex.requested:.2f}"
        + (f" limit {ex.limit_odds}" if ex.limit_odds else "") + f" → matched {matched}",
        f"reason: {reason}" + (f" · note: {ex.reason}" if ex.reason else ""),
        f"worst case now: -{worst_case:.2f}",
        _model(model),
        _ts(now),
    ]
    return "\n".join(lines)


def risk_reject(f: "Fixture", st: "Strategy", a: "OpenLeg", reason: str, now: datetime) -> str:
    return f"{PAPER} 🛑 RISK BLOCKED {a.tag}\n{_head(f, st)}\n{a.side.value} {a.selection} {a.stake:.2f}\nreason: {reason}\n{_ts(now)}"


def notify(f: "Fixture", st: "Strategy", text: str, snap: "LiveSnapshot", now: datetime) -> str:
    return f"{PAPER} ℹ️ {_head(f, st)}\n{_state(snap)} · {_fresh(snap, now)}\n{text}\n{_ts(now)}"


def suspended(f: "Fixture", st: "Strategy", issues: list[str], snap: "LiveSnapshot", now: datetime) -> str:
    return (f"{PAPER} ⏸ SUSPENDED (fail-closed)\n{_head(f, st)}\n{_state(snap)}\n"
            + "\n".join(f"• {i}" for i in issues) + f"\nNo entries or exits will be simulated until data is healthy.\n{_ts(now)}")


def settled(f: "Fixture", st: "Strategy", snap: "LiveSnapshot", net: float, gross: float, stake: float, void: bool) -> str:
    if void:
        return f"{PAPER} ⚪ VOID\n{_head(f, st)}\nmatch {snap.status.value}; all bets void"
    icon = "🟢" if net > 0 else "🔴" if net < 0 else "⚪"
    return (f"{PAPER} {icon} SETTLED {snap.home_goals}-{snap.away_goals}\n{_head(f, st)}\n"
            f"net {net:+.2f} (gross {gross:+.2f}, commission {gross - net:.2f}) on stakes {stake:.2f}")
