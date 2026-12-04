"""Deterministic strategy engine: qualification, live ticks, paper execution, settlement.

Every decision is persisted (runs, transitions, orders, bets, settlements, alerts) so
the worker can be restarted at any moment: order tags are idempotency keys, alert
dedup keys prevent repeat notifications, and the run state is reloaded from the DB.
"""
from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import datetime
from typing import Any

from .config import Settings, StrategyConfig
from .db import Repository
from .domain import Fixture, LiveSnapshot, MarketBook, MarketStatus, MatchStatus, PrematchOdds, TeamHistory
from .models import goals as gm
from .paper import PaperBroker, PaperExecution
from .pricing import Bet, FinalState, Side, position_ev, settle, worst_case_loss
from .risk import RiskManager
from .states import InvalidTransition, RunState, check_transition
from .strategies import build
from .strategies.base import CloseLeg, Notify, OpenLeg, Strategy, TickContext, Transition
from .strategies.prime import PrimeSmall, sequencing_advice
from .strategies.stats import sample
from .telegram import format as fmt

log = logging.getLogger("bep.engine")

PAPER = "📄 PAPER"


class Engine:
    def __init__(self, repo: Repository, settings: Settings, strategy_cfgs: dict[str, StrategyConfig],
                 hazard: gm.GoalHazard | None = None):
        settings.assert_safe()
        self.repo = repo
        self.s = settings
        self.strategies: dict[str, Strategy] = build(strategy_cfgs)
        self.risk = RiskManager(repo, settings)
        self.broker = PaperBroker(settings.liquidity_share, settings.slippage_ticks, settings.min_market_matched)
        self.hazard = hazard or gm.GoalHazard()

    @property
    def enabled(self) -> dict[str, Strategy]:
        return {k: v for k, v in self.strategies.items() if v.cfg.enabled and k != "prime_recovery"}

    # ------------------------------------------------------------------ discovery
    def register_fixture(self, f: Fixture) -> None:
        self.repo.upsert_fixture({
            "key": f.key, "league": f.league, "country": f.country, "home": f.home, "away": f.away,
            "kickoff": f.kickoff, "status": f.status.value, "provider": f.provider, "provider_ids": f.provider_ids,
            "home_id": f.home_id, "away_id": f.away_id, "league_id": f.league_id})

    def qualify(self, f: Fixture, home: TeamHistory | None, away: TeamHistory | None,
                odds: list[PrematchOdds]) -> dict[str, Any]:
        """Create one run per enabled strategy (idempotent). Insufficient data => REJECTED (fail closed)."""
        self.register_fixture(f)
        rates = self._rates(f, home, away)
        out = {}
        for sid, st in self.enabled.items():
            if self.repo.get_run(f.key, sid):
                out[sid] = "exists"
                continue
            q = st.prematch(f, home, away, odds)
            reasons = list(q.reasons)
            if not st.approved:
                reasons.append("rules PROVISIONAL (not yet approved)")
            data = {"tags": [], "rates": rates, "score": (0, 0)}
            run_id = self.repo.create_run(f.key, sid, st.version, RunState.DISCOVERED.value, ["discovered"],
                                          q.metrics, data)
            if q.qualified:
                self.repo.update_run(run_id, state=RunState.PREMATCH_QUALIFIED.value, reason="; ".join(reasons),
                                     reasons=reasons)
            else:
                why = "insufficient data" if q.qualified is None else "filters failed"
                self.repo.update_run(run_id, state=RunState.REJECTED.value, reason=why, reasons=reasons)
            out[sid] = "qualified" if q.qualified else ("insufficient_data" if q.qualified is None else "rejected")
        return out

    def _rates(self, f: Fixture, home: TeamHistory | None, away: TeamHistory | None) -> dict | None:
        hs, as_ = sample(home, 10, f.kickoff), sample(away, 10, f.kickoff)
        if not hs or not as_ or hs.n < 5 or as_.n < 5:
            return None
        r = gm.simple_rates(hs.goals_for(), hs.goals_against(), as_.goals_for(), as_.goals_against())
        return {"lam_home": r.lam_home, "lam_away": r.lam_away, "n_home": r.n_home, "n_away": r.n_away,
                "goals_home": sum(hs.goals_for()), "goals_away": sum(as_.goals_for()), "method": r.method,
                "model_version": gm.MODEL_VERSION}

    # ------------------------------------------------------------------ live tick
    def tick(self, fixture: Fixture, snap: LiveSnapshot, books: dict[str, MarketBook], now: datetime) -> list[str]:
        """Process one observation for one fixture. Returns a list of event descriptions."""
        events: list[str] = []
        self.repo.set_fixture_snapshot(fixture.key, snap.status.value, _snap_dict(snap), snap.observed_at)
        for sid, st in self.enabled.items():
            run = self.repo.get_run(fixture.key, sid)
            if run is None or RunState(run["state"]).terminal:
                continue
            try:
                events.extend(self._tick_run(st, run, fixture, snap, books, now))
            except InvalidTransition as e:  # pragma: no cover - indicates a bug; logged and alerted
                log.exception("invalid transition")
                self._alert(f"bug:{run['id']}:{e}", "error", f"Engine error on {fixture.label} [{sid}]: {e}", fixture, run["id"])
        return events

    def _set_state(self, run: dict, new: RunState, reason: str) -> None:
        cur = RunState(run["state"])
        if cur == new:
            return
        check_transition(cur, new)
        self.repo.update_run(run["id"], state=new.value, reason=reason)
        run["state"] = new.value

    def _bets(self, run_id: int) -> list[Bet]:
        return [Bet(b["market"], b["selection"], Side(b["side"]), b["stake"], b["odds"]) for b in self.repo.bets_for_run(run_id)]

    def _tick_run(self, st: Strategy, run: dict, fixture: Fixture, snap: LiveSnapshot,
                  books: dict[str, MarketBook], now: datetime) -> list[str]:
        ev: list[str] = []
        state = RunState(run["state"])
        data = dict(run["data"] or {})
        tags = set(data.get("tags", []))
        tags |= {o["tag"] for o in self.repo.orders_for_run(run["id"])}
        bets = self._bets(run["id"])
        data["score"] = [snap.home_goals, snap.away_goals]
        if snap.status is MatchStatus.HALF_TIME or (snap.half == 2 and snap.ht_home is not None):
            data["ht"] = [snap.ht_home if snap.ht_home is not None else snap.home_goals,
                          snap.ht_away if snap.ht_away is not None else snap.away_goals]

        # ---- void / abandoned ----
        if snap.status in (MatchStatus.CANCELLED, MatchStatus.ABANDONED, MatchStatus.POSTPONED):
            if bets:
                self._settle(st, run, fixture, snap, bets, data, void=True)
                ev.append(f"{st.id}: VOID ({snap.status.value})")
            else:
                self._set_state(run, RunState.REJECTED, f"match {snap.status.value}")
            return ev

        # ---- kick-off ----
        if state is RunState.PREMATCH_QUALIFIED and snap.status.is_live:
            self._set_state(run, RunState.MONITORING, "kick-off")
            state = RunState.MONITORING

        # ---- data freshness: fail closed ----
        dq_issues = self._data_issues(st, snap, books, now, bets, data)
        if dq_issues:
            if state.has_position or state in (RunState.MONITORING, RunState.ENTRY_CONDITIONS_MET):
                if state is not RunState.SUSPENDED:
                    data["resume_state"] = state.value
                    self.repo.update_run(run["id"], data=data)
                    self._set_state(run, RunState.SUSPENDED, "; ".join(dq_issues))
                    self._alert(f"susp:{run['id']}:{int(snap.minute or 0)}", "suspended",
                                fmt.suspended(fixture, st, dq_issues, snap, now), fixture, run["id"])
                    ev.append(f"{st.id}: SUSPENDED {dq_issues}")
            return ev
        if state is RunState.SUSPENDED:
            back = RunState(data.pop("resume_state", RunState.MONITORING.value))
            self.repo.update_run(run["id"], data=data)
            self._set_state(run, back, "data healthy again")
            self._alert(f"resume:{run['id']}:{now.isoformat()[:16]}", "info",
                        f"{PAPER} ▶️ {fixture.label} [{st.id}] data healthy — resumed ({back.value})", fixture, run["id"])
            state = back

        if state is RunState.PREMATCH_QUALIFIED:
            return ev

        # ---- settlement ----
        held_markets = {b.market for b in bets}
        if bets and st.settle_ready(snap, held_markets):
            self._settle(st, run, fixture, snap, bets, data)
            ev.append(f"{st.id}: SETTLED")
            return ev
        if not bets and snap.status is MatchStatus.FINISHED:
            self._set_state(run, RunState.REJECTED, "full time — no entry")
            return ev

        # ---- model (analysis only; never gates a trade) ----
        model = self._model(st, snap, bets, data)
        if model:
            data["model"] = model

        ctx = TickContext(fixture, snap, books, bets, tags, state, now, self.s.commission_rate, data)
        actions = st.on_tick(ctx)
        for a in actions:
            if isinstance(a, Transition):
                if a.state is RunState.REJECTED and bets:
                    continue  # never reject a run that holds a position
                self._set_state(run, a.state, a.reason)
                if a.state is RunState.REJECTED:
                    ev.append(f"{st.id}: REJECTED {a.reason}")
                    break
            elif isinstance(a, Notify):
                tags.add(a.tag)
                self._alert(f"n:{run['id']}:{a.tag}", a.kind, fmt.notify(fixture, st, a.text, snap, now), fixture, run["id"])
            elif isinstance(a, OpenLeg):
                if a.tag in tags:
                    continue
                ev.append(self._open(st, run, fixture, snap, books, now, a, bets, data))
                tags.add(a.tag)
                bets = self._bets(run["id"])
            elif isinstance(a, CloseLeg):
                if a.tag in tags:
                    continue
                ev.append(self._close(st, run, fixture, snap, books, now, a, bets, data))
                tags.add(a.tag)
                bets = self._bets(run["id"])
        data["tags"] = sorted(tags)
        data["last_minute"] = snap.minute
        if bets:
            data["worst_case"] = worst_case_loss(bets, self.s.commission_rate, floor=snap.score)
            data["max_worst_case"] = max(data.get("max_worst_case", 0.0), data["worst_case"])
        self.repo.update_run(run["id"], data=data)
        return [e for e in ev if e]

    def _data_issues(self, st: Strategy, snap: LiveSnapshot, books: dict[str, MarketBook], now: datetime,
                     bets: list[Bet], data: dict) -> list[str]:
        issues = []
        age = (now - snap.observed_at).total_seconds()
        if age > self.s.max_state_age_s:
            issues.append(f"match state stale ({age:.0f}s > {self.s.max_state_age_s}s)")
        if snap.status.is_live and snap.minute is None:
            issues.append("match clock missing")
        if snap.status in (MatchStatus.SUSPENDED, MatchStatus.INTERRUPTED, MatchStatus.UNKNOWN):
            issues.append(f"match status {snap.status.value}")
        if not snap.status.is_live:
            return issues
        ctx = TickContext(Fixture("", "", "", "", "", now, ""), snap, books, bets, set(), RunState.MONITORING, now,
                          self.s.commission_rate, data)
        for m in st.required_markets(ctx):
            b = books.get(m)
            if b is None:
                issues.append(f"{m} book missing")
                continue
            bage = (now - b.observed_at).total_seconds()
            if bage > self.s.max_book_age_s:
                issues.append(f"{m} book stale ({bage:.0f}s)")
            if b.status is MarketStatus.SUSPENDED:
                issues.append(f"{m} market suspended")
            elif b.status in (MarketStatus.CLOSED, MarketStatus.INACTIVE):
                issues.append(f"{m} market {b.status.value}")
        return issues

    # ------------------------------------------------------------------ execution
    def _open(self, st: Strategy, run: dict, fixture: Fixture, snap: LiveSnapshot, books: dict[str, MarketBook],
              now: datetime, a: OpenLeg, bets: list[Bet], data: dict) -> str:
        state = RunState(run["state"])
        if state is RunState.MONITORING:
            self._set_state(run, RunState.ENTRY_CONDITIONS_MET, a.reason)
        elif state is RunState.POSITION_OPEN:
            self._set_state(run, RunState.CHECKPOINT_PENDING, a.reason)
        book = books.get(a.market)
        rb = book.runner(a.selection) if book else None
        ref_px = (rb.best_back if a.side is Side.BACK else rb.best_lay) if rb else None
        ref_px = ref_px or a.limit_odds or 2.0
        probe = Bet(a.market, a.selection, a.side, a.stake, ref_px)
        cap = st.cfg.get("max_combined_loss")
        rd = self.risk.check_open(run["id"], st.id, bets, probe, now, snap.score, cap, is_new_position=not bets)
        if not rd.ok:
            self.repo.record_order(run["id"], a.tag, a.market, a.selection, a.side.value, a.stake, a.limit_odds, 0.0,
                                   None, [], "REJECTED", f"risk: {rd.reason}", _book_dict(book, a.selection))
            self.repo.risk_event("order_rejected", {"tag": a.tag, "reason": rd.reason, "strategy": st.id}, run["id"])
            self._alert(f"risk:{run['id']}:{a.tag}", "risk", fmt.risk_reject(fixture, st, a, rd.reason, now), fixture, run["id"])
            self._after_exec(run, bets_after=bets, reason="risk rejected")
            return f"{st.id}: {a.tag} REJECTED by risk ({rd.reason})"
        ex = self.broker.place(book, a.selection, a.side, a.stake, a.limit_odds)
        self._record(run, a.tag, a.market, a.selection, ex, book)
        if ex.fill and ex.fill.matched > 0 and "entry_minute" not in data:
            data["entry_minute"] = snap.minute
            data["entry_odds"] = ex.fill.avg_odds
            data["entry_score"] = [snap.home_goals, snap.away_goals]
        new_bets = self._bets(run["id"])
        self._after_exec(run, new_bets, a.reason)
        txt = fmt.order(fixture, st, a.tag, a.market, a.selection, ex, a.reason, snap, now,
                        worst_case=worst_case_loss(new_bets, self.s.commission_rate, floor=snap.score) if new_bets else 0.0,
                        model=data.get("model"))
        self._alert(f"o:{run['id']}:{a.tag}", "entry" if a.tag.startswith(("entry", "tranche")) else "checkpoint", txt, fixture, run["id"])
        return f"{st.id}: {a.tag} {ex.status} {ex.fill.matched if ex.fill else 0}@{ex.fill.avg_odds if ex.fill else '-'}"

    def _close(self, st: Strategy, run: dict, fixture: Fixture, snap: LiveSnapshot, books: dict[str, MarketBook],
               now: datetime, a: CloseLeg, bets: list[Bet], data: dict) -> str:
        if RunState(run["state"]) in (RunState.POSITION_OPEN, RunState.CHECKPOINT_PENDING):
            self._set_state(run, RunState.EXIT_CONDITIONS_MET, a.reason)
        book = books.get(a.market)
        ex = self.broker.close(book, bets, a.market, a.selection, a.fraction)
        self._record(run, a.tag, a.market, a.selection, ex, book)
        new_bets = self._bets(run["id"])
        flat = all(_flat(new_bets, m, s) for m, s in {(b.market, b.selection) for b in new_bets})
        if flat:
            self._set_state(run, RunState.CLOSED, f"{a.tag}: position flat")
        else:
            self._set_state(run, RunState.POSITION_OPEN, f"{a.tag}: residual exposure remains")
        self._alert(f"o:{run['id']}:{a.tag}", "exit", fmt.order(fixture, st, a.tag, a.market, a.selection, ex, a.reason,
                                                                snap, now, worst_case=worst_case_loss(new_bets, self.s.commission_rate, floor=snap.score) if new_bets else 0.0),
                    fixture, run["id"])
        return f"{st.id}: {a.tag} {ex.status}"

    def _record(self, run: dict, tag: str, market: str, selection: str, ex: PaperExecution, book: MarketBook | None) -> None:
        fills = [{"price": f.price, "size": f.size} for f in (ex.fill.fills if ex.fill else [])]
        self.repo.record_order(run["id"], tag, market, selection, ex.side.value, round(ex.requested, 2), ex.limit_odds,
                               ex.fill.matched if ex.fill else 0.0, ex.fill.avg_odds if ex.fill else None, fills,
                               ex.status, ex.reason, _book_dict(book, selection))

    def _after_exec(self, run: dict, bets_after: list[Bet], reason: str) -> None:
        state = RunState(run["state"])
        if bets_after and state in (RunState.ENTRY_CONDITIONS_MET, RunState.CHECKPOINT_PENDING):
            self._set_state(run, RunState.POSITION_OPEN, reason)
        elif not bets_after and state is RunState.ENTRY_CONDITIONS_MET:
            self._set_state(run, RunState.MONITORING, f"no fill: {reason}")

    # ------------------------------------------------------------------ settlement
    def _settle(self, st: Strategy, run: dict, fixture: Fixture, snap: LiveSnapshot, bets: list[Bet], data: dict,
                void: bool = False) -> None:
        ht = data.get("ht")
        if ht is None and snap.ht_home is not None:
            ht = [snap.ht_home, snap.ht_away]
        stake_total = sum(b.stake for b in bets)
        if void:
            res_net = res_gross = 0.0
            by_market: dict[str, float] = {}
        else:
            final = FinalState(snap.home_goals, snap.away_goals, *(ht if ht else (None, None)))
            if all(b.market.startswith("FH_") for b in bets) and ht is None:
                final = FinalState(snap.home_goals, snap.away_goals, snap.home_goals, snap.away_goals)
            res = settle(bets, final, self.s.commission_rate)
            res_net, res_gross, by_market = res.net, res.gross, res.by_market
        ok = self.repo.record_settlement(
            run["id"], final_home=snap.home_goals, final_away=snap.away_goals,
            ht_home=ht[0] if ht else None, ht_away=ht[1] if ht else None, gross=round(res_gross, 2),
            commission=round(res_gross - res_net, 2), net=round(res_net, 2), stake_total=round(stake_total, 2),
            max_liability=round(data.get("max_worst_case", worst_case_loss(bets, self.s.commission_rate)), 2),
            by_market=by_market, void=1 if void else 0)
        state = RunState(run["state"])
        if state is RunState.SUSPENDED:
            self._set_state(run, RunState.SETTLED, "settled from suspended (final result available)")
        else:
            if state in (RunState.EXIT_CONDITIONS_MET, RunState.CHECKPOINT_PENDING):
                self._set_state(run, RunState.POSITION_OPEN, "pre-settlement")
            self._set_state(run, RunState.SETTLED, "void" if void else f"settled {snap.home_goals}-{snap.away_goals}")
        if ok:
            self._alert(f"settle:{run['id']}", "settled",
                        fmt.settled(fixture, st, snap, res_net, res_gross, stake_total, void), fixture, run["id"])
            if isinstance(st, PrimeSmall) and not void:
                self._prime_sequencing(fixture, run, snap)

    def _prime_sequencing(self, fixture: Fixture, run: dict, snap: LiveSnapshot) -> None:
        results = [r["net"] > 0 for r in self.repo.settlements_since(None) if r["strategy_id"] == "prime_small" and not r["void"]]
        advice = sequencing_advice(results)
        rec = self.strategies.get("prime_recovery")
        extra = ""
        if results and not results[-1] and rec is not None:
            extra = "\n" + (rec.plan_text() if rec.cfg.enabled else "Recovery module is DISABLED (default). No action taken.")  # type: ignore[attr-defined]
        self._alert(f"seq:{run['id']}", "prime", f"{PAPER} Prime sequencing: {advice}{extra}", fixture, run["id"])

    # ------------------------------------------------------------------ model
    def _model(self, st: Strategy, snap: LiveSnapshot, bets: list[Bet], data: dict) -> dict | None:
        rates = data.get("rates")
        if not rates or snap.minute is None or not snap.status.is_live:
            return None
        ls = gm.LiveState(snap.minute, snap.home_goals, snap.away_goals, snap.half, snap.added_time,
                          home_xg=snap.stat("xg", "home"), away_xg=snap.stat("xg", "away"),
                          home_red=int(snap.stat("red_cards", "home") or 0), away_red=int(snap.stat("red_cards", "away") or 0))
        dist = gm.final_score_distribution(rates["lam_home"], rates["lam_away"], ls, self.hazard)
        out: dict[str, Any] = {
            "model_version": gm.MODEL_VERSION, "hazard": self.hazard.source,
            "p_draw": round(gm.prob_draw(dist), 4), "p_1_1": round(gm.prob_score(dist, 1, 1), 4),
            "p_over_15": round(gm.prob_over(dist, 1.5), 4),
            "p_next_goal": round(gm.prob_over(dist, snap.home_goals + snap.away_goals + 0.5), 4),
            "sample": {"home": rates["n_home"], "away": rates["n_away"]},
        }
        if snap.half != 2 and snap.status is MatchStatus.FIRST_HALF:
            out["p_fh_goal"] = round(gm.first_half_goal_probability(rates["lam_home"], rates["lam_away"], ls, self.hazard), 4)
        if bets and not any(b.market.startswith("FH_") for b in bets):
            ev = position_ev(bets, dist, self.s.commission_rate)
            hs = gm.gamma_rate_samples(rates["goals_home"], rates["n_home"], n=60, seed=1)
            as_ = gm.gamma_rate_samples(rates["goals_away"], rates["n_away"], n=60, seed=2)
            evs = []
            for lh, la in zip(hs, as_):
                d = gm.final_score_distribution(lh, la, ls, self.hazard, gm.InPlayParams(max_goals=6))
                evs.append(position_ev(bets, d, self.s.commission_rate))
            iv = gm.interval(evs)
            out["position_ev"] = round(ev, 2)
            out["position_ev_90ci"] = [round(iv.lo, 2), round(iv.hi, 2)]
        return out

    # ------------------------------------------------------------------ alerts
    def _alert(self, key: str, kind: str, text: str, fixture: Fixture | None = None, run_id: int | None = None) -> None:
        self.repo.create_alert(key, kind, text, fixture.key if fixture else None, run_id)

    def system_alert(self, key: str, kind: str, text: str) -> None:
        if PAPER not in text:
            text = f"{PAPER} {text}"
        self.repo.create_alert(key, kind, text)


def _flat(bets: list[Bet], market: str, selection: str) -> bool:
    mb = [b for b in bets if b.market == market and b.selection == selection]
    win = sum(b.pnl(True) for b in mb)
    lose = sum(b.pnl(False) for b in mb)
    return abs(win - lose) <= max(0.5, 0.02 * sum(b.stake for b in mb))


def _snap_dict(s: LiveSnapshot) -> dict:
    d = asdict(s)
    d["status"] = s.status.value
    d["observed_at"] = s.observed_at.isoformat()
    return d


def _book_dict(b: MarketBook | None, selection: str) -> dict | None:
    if b is None:
        return None
    rb = b.runner(selection)
    return {"market_id": b.market_id, "status": b.status.value, "observed_at": b.observed_at.isoformat(),
            "total_matched": b.total_matched, "source": b.source,
            "back": [[p.price, p.size] for p in (rb.back if rb else [])][:3],
            "lay": [[p.price, p.size] for p in (rb.lay if rb else [])][:3]}
