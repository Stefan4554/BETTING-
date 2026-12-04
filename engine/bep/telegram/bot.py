"""Telegram bot (Bot API over HTTPS long polling). Only authorized user IDs are served.

Commands: /today /live /prime /fhg /over15 /late /positions /bankroll /performance
          /pause /resume /stop [off] /settings /help
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx

from .. import reports
from ..config import Settings, StrategyConfig
from ..db import Repository
from ..risk import RiskManager

log = logging.getLogger("bep.telegram")
MAX_LEN = 4000
FOOTER = "\n— paper trading only · no real-money execution · no profit guarantee"


class TelegramAPI:
    def __init__(self, token: str, client: httpx.AsyncClient | None = None):
        self.base = f"https://api.telegram.org/bot{token}"
        self.client = client or httpx.AsyncClient(timeout=40)

    async def send(self, chat_id: int | str, text: str) -> None:
        for chunk in _chunks(text):
            r = await self.client.post(f"{self.base}/sendMessage", json={"chat_id": chat_id, "text": chunk,
                                                                          "disable_web_page_preview": True})
            if r.status_code == 429:
                retry = r.json().get("parameters", {}).get("retry_after", 2)
                await asyncio.sleep(retry)
                r = await self.client.post(f"{self.base}/sendMessage", json={"chat_id": chat_id, "text": chunk})
            if r.status_code >= 400:
                raise RuntimeError(f"telegram sendMessage {r.status_code}: {r.text[:200]}")

    async def updates(self, offset: int | None, timeout: int = 25) -> list[dict]:
        r = await self.client.get(f"{self.base}/getUpdates", params={"timeout": timeout, "offset": offset,
                                                                     "allowed_updates": '["message"]'},
                                  timeout=timeout + 10)
        r.raise_for_status()
        return r.json().get("result", [])


def _chunks(text: str) -> list[str]:
    if len(text) <= MAX_LEN:
        return [text]
    out, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > MAX_LEN:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur:
        out.append(cur)
    return out


def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


class Bot:
    def __init__(self, repo: Repository, settings: Settings, strategies: dict[str, StrategyConfig],
                 api: TelegramAPI | None = None):
        self.repo = repo
        self.s = settings
        self.strategies = strategies
        self.api = api
        self.risk = RiskManager(repo, settings)
        self.commands: dict[str, Callable[[list[str], int], str]] = {
            "/start": self.cmd_help, "/help": self.cmd_help, "/today": self.cmd_today, "/live": self.cmd_live,
            "/prime": lambda a, u: self._strategy_runs("prime_small"), "/fhg": lambda a, u: self._strategy_runs("fhg"),
            "/over15": lambda a, u: self._strategy_runs("over15"), "/late": lambda a, u: self._strategy_runs("late_goal"),
            "/positions": self.cmd_positions, "/bankroll": self.cmd_bankroll, "/performance": self.cmd_performance,
            "/pause": self.cmd_pause, "/resume": self.cmd_resume, "/stop": self.cmd_stop, "/settings": self.cmd_settings,
        }

    # ------------------------------------------------------------------ dispatch
    def authorized(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self.s.allowed_user_ids

    def handle(self, update: dict) -> tuple[int, str] | None:
        msg = update.get("message") or {}
        user = (msg.get("from") or {}).get("id")
        chat = (msg.get("chat") or {}).get("id")
        text = (msg.get("text") or "").strip()
        if not text.startswith("/") or chat is None:
            return None
        if not self.authorized(user):
            log.warning("unauthorized telegram user %s", user)
            self.repo.risk_event("telegram_unauthorized", {"user_id": user, "text": text[:50]})
            return None  # silent: do not reveal the bot's function
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        fn = self.commands.get(cmd)
        if fn is None:
            return chat, "Unknown command. /help"
        try:
            return chat, fn(parts[1:], int(user)) + FOOTER
        except Exception as e:  # never crash the bot on a bad command
            log.exception("command failed")
            return chat, f"Error: {e}"

    # ------------------------------------------------------------------ commands
    def cmd_help(self, a: list[str], u: int) -> str:
        return ("Betting Edge Pro — PAPER TRADING\n"
                "/today shortlist · /live active runs · /prime /fhg /over15 /late per strategy\n"
                "/positions open paper positions · /bankroll exposure & limits · /performance P/L\n"
                "/pause · /resume · /stop (emergency stop) · /stop off · /settings")

    def cmd_today(self, a: list[str], u: int) -> str:
        rows = reports.today(self.repo, self.s)
        if not rows:
            return f"No fixtures loaded for today ({_ts()})."
        lines = [f"📋 Today — {_ts()}"]
        for r in rows:
            f = r["fixture"]
            q = ", ".join(r["qualified"]) or "—"
            lines.append(f"{f['kickoff']:%H:%M} {f['home']} v {f['away']} ({f['league']}) → {q}")
        n_q = sum(1 for r in rows if r["qualified"])
        lines.append(f"{n_q} of {len(rows)} fixtures with ≥1 qualified strategy. Rejections incl. insufficient data are not shown.")
        return "\n".join(lines)

    def _fmt_run(self, x: dict) -> str:
        r, f = x["run"], x["fixture"] or {}
        d = r["data"] or {}
        sc = d.get("score", [0, 0])
        m = d.get("last_minute")
        age = ""
        if f.get("last_snapshot_at"):
            ts = f["last_snapshot_at"] if f["last_snapshot_at"].tzinfo else f["last_snapshot_at"].replace(tzinfo=timezone.utc)
            age = f" · data {int((datetime.now(timezone.utc) - ts).total_seconds())}s old"
        stake = sum(b["stake"] for b in x["bets"])
        return (f"• {f.get('home', '?')} v {f.get('away', '?')} [{r['strategy_id']}] {r['state']} "
                f"{'' if m is None else f'{m:.0f}′ '}{sc[0]}-{sc[1]}{' · stakes ' + format(stake, '.2f') if stake else ''}{age}")

    def cmd_live(self, a: list[str], u: int) -> str:
        rows = reports.live(self.repo)
        return f"🔴 Active runs — {_ts()}\n" + ("\n".join(self._fmt_run(x) for x in rows) or "none")

    def _strategy_runs(self, sid: str) -> str:
        cfg = self.strategies.get(sid)
        head = f"{cfg['name'] if cfg else sid} v{cfg.version if cfg else '?'}"
        if cfg and not cfg.get("approved"):
            head += " ⚠️ PROVISIONAL RULES"
        rows = reports.live(self.repo, sid)
        body = "\n".join(self._fmt_run(x) for x in rows) or "no active runs"
        if sid == "prime_small":
            pos = [p for p in reports.positions(self.repo, self.s) if p["strategy"] == "prime_small"]
            for p in pos:
                body += f"\n  scenarios {p['scenarios']} · worst case -{p['worst_case']}"
        return f"{head} — {_ts()}\n{body}"

    def cmd_positions(self, a: list[str], u: int) -> str:
        pos = reports.positions(self.repo, self.s)
        if not pos:
            return "No open paper positions."
        lines = [f"📄 Open paper positions — {_ts()}"]
        for p in pos:
            lines.append(f"• #{p['run_id']} {p['fixture']} [{p['strategy']}] {p['state']} {p['score'][0]}-{p['score'][1]} "
                         f"stakes {p['stake_total']} · worst case -{p['worst_case']}")
            if p.get("model") and "position_ev" in p["model"]:
                ci = p["model"]["position_ev_90ci"]
                lines.append(f"   model EV {p['model']['position_ev']} (90% CI {ci[0]}…{ci[1]})")
        return "\n".join(lines)

    def cmd_bankroll(self, a: list[str], u: int) -> str:
        b = reports.bankroll(self.repo, self.s)
        return (f"💰 PAPER bankroll — {_ts()}\nfootball {b['bankroll_football']} · prime {b['bankroll_prime']}\n"
                f"realized: total {b['realized_total']:+} · today {b['realized_today']:+} · week {b['realized_week']:+}\n"
                f"open: {b['open_positions']} positions, worst case -{b['open_worst_case']}\n"
                f"drawdown {b['drawdown']} ({b['drawdown_pct']:.1%})\nlimits {b['limits']}\n"
                f"paused={b['paused']} emergency_stop={b['emergency_stop']}")

    def cmd_performance(self, a: list[str], u: int) -> str:
        p = reports.performance(self.repo)
        lines = [f"📈 PAPER performance — {_ts()} · {p['trades']} settled · net {p['total_net']:+}"]
        for k, v in p["by_strategy"].items():
            lines.append(f"• {k}: {v['trades']} trades, win {v['win_rate']}, net {v['net']:+}, "
                         f"yield(stake) {v['yield_on_stake']}, ROI(risk) {v['roi_on_risk']}, PF {v['profit_factor']}")
        if p["trades"] < 100:
            lines.append("⚠️ Small sample — results are not statistically meaningful yet.")
        return "\n".join(lines)

    def cmd_pause(self, a: list[str], u: int) -> str:
        self.risk.pause(f"telegram:{u}")
        return "⏸ Paused: no new paper entries. Exits/settlement continue."

    def cmd_resume(self, a: list[str], u: int) -> str:
        try:
            self.risk.resume(f"telegram:{u}")
        except RuntimeError as e:
            return f"Cannot resume: {e}"
        return "▶️ Resumed."

    def cmd_stop(self, a: list[str], u: int) -> str:
        if a and a[0].lower() == "off":
            self.risk.emergency_stop(f"telegram:{u}", on=False)
            return "Emergency stop cleared (still paused — use /resume)."
        self.risk.emergency_stop(f"telegram:{u}")
        return "🛑 EMERGENCY STOP: all new exposure blocked. '/stop off' then '/resume' to restart."

    def cmd_settings(self, a: list[str], u: int) -> str:
        s = self.s
        lines = [f"⚙️ Settings — profile {s.strategy_profile} · paper={s.paper_trading} · commission {s.commission_rate:.1%}",
                 f"slippage {s.slippage_ticks} tick(s) · liquidity share {s.liquidity_share:.0%} · stale>{s.max_state_age_s}s/{s.max_book_age_s}s"]
        for sid, c in self.strategies.items():
            lines.append(f"• {sid} v{c.version} enabled={c.enabled} approved={c.get('approved', False)}")
        lines.append("Change settings via environment / config files (read-only here by design).")
        return "\n".join(lines)

    # ------------------------------------------------------------------ loops
    def recipients(self) -> list[str]:
        if self.s.telegram_chat_id:
            return [self.s.telegram_chat_id]
        return [str(u) for u in sorted(self.s.allowed_user_ids)]

    async def flush_alerts(self) -> int:
        if self.api is None:
            return 0
        sent = 0
        for al in self.repo.unsent_alerts():
            try:
                for chat in self.recipients():
                    await self.api.send(chat, al["text"])
                self.repo.mark_alert(al["id"])
                sent += 1
            except Exception as e:
                self.repo.mark_alert(al["id"], error=str(e))
                log.warning("alert %s send failed: %s", al["id"], e)
                break
        return sent

    def schedule_summaries(self, now: datetime) -> None:
        """Create daily shortlist/summary and weekly summary alerts (dedup by date)."""
        from zoneinfo import ZoneInfo
        loc = now.astimezone(ZoneInfo(self.s.timezone))
        day = loc.strftime("%Y-%m-%d")
        if loc.hour >= 9:
            self.repo.create_alert(f"shortlist:{day}", "summary", self.cmd_today([], 0) + FOOTER)
        if loc.hour >= 23:
            start = loc.replace(hour=0, minute=0, second=0, microsecond=0)
            p = reports.performance(self.repo, since=start.astimezone(timezone.utc))
            self.repo.create_alert(f"daily:{day}", "summary",
                                   f"🗓 Daily PAPER summary {day}: {p['trades']} settled, net {p['total_net']:+}\n"
                                   + "\n".join(f"• {k}: {v['trades']} / net {v['net']:+}" for k, v in p["by_strategy"].items())
                                   + FOOTER)
            if loc.weekday() == 6:
                wk = (start - timedelta(days=6)).astimezone(timezone.utc)
                p = reports.performance(self.repo, since=wk)
                self.repo.create_alert(f"weekly:{day}", "summary",
                                       f"📅 Weekly PAPER summary to {day}: {p['trades']} settled, net {p['total_net']:+}"
                                       + FOOTER)

    async def poll_forever(self, stop: asyncio.Event) -> None:
        if self.api is None:
            return
        offset: int | None = self.repo.get_state("telegram_offset")
        while not stop.is_set():
            try:
                ups = await self.api.updates(offset)
                for up in ups:
                    offset = up["update_id"] + 1
                    self.repo.set_state("telegram_offset", offset)
                    res = self.handle(up)
                    if res:
                        await self.api.send(*res)
            except Exception as e:
                log.warning("telegram poll error: %s", e)
                await asyncio.sleep(5)


def updates_to_text(updates: list[dict[str, Any]]) -> list[str]:  # small helper for tests/debug
    return [(u.get("message") or {}).get("text", "") for u in updates]
