"""TradeEZ Prime System (Small) and Recovery.

Two correlated markets: LAY the draw (Match Odds) + BACK a correct score (1-1).
All P/L is computed from the actual matched bets; exits use executable prices only.
Recovery never opens positions automatically.
"""
from __future__ import annotations

import re

from ..config import StrategyConfig
from ..domain import Fixture, MatchStatus, PrematchOdds, TeamHistory
from ..pricing import Side, prime_outcomes
from ..states import RunState
from .base import (Action, CloseLeg, Notify, OpenLeg, Qualification, Strategy, TickContext, Transition, in_window,
                   score_is)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower().replace("-", " ")).strip()


def league_matches(patterns: list[str], country: str, league: str) -> bool:
    """Pattern format: 'Country|alias1|alias2'. Country must match exactly (normalised),
    league name must contain one alias (normalised)."""
    c, lg = _norm(country), _norm(league)
    for p in patterns:
        parts = [x.strip() for x in p.split("|")]
        if _norm(parts[0]) != c:
            continue
        if any(_norm(a) and _norm(a) in lg for a in parts[1:]):
            return True
    return False


class PrimeSmall(Strategy):
    id = "prime_small"

    def __init__(self, cfg: StrategyConfig):
        super().__init__(cfg)
        self.target = tuple(cfg["target_score"])
        self.cs_sel = f"{self.target[0]}-{self.target[1]}"
        self.lay_market = cfg["lay_market"]
        self.lay_sel = cfg["lay_selection"]
        self.markets_needed = (self.lay_market, "CORRECT_SCORE")

    # ---------------- pre-match ----------------
    def prematch(self, fixture: Fixture, home: TeamHistory | None, away: TeamHistory | None,
                 odds: list[PrematchOdds]) -> Qualification:
        q = Qualification(None)
        lg = self.cfg["leagues"]
        good = league_matches(lg.get("good", []), fixture.country, fixture.league)
        mediocre = league_matches(lg.get("mediocre", []), fixture.country, fixture.league)
        q.metrics.update({"league": f"{fixture.country} / {fixture.league}", "league_tier": "good" if good else "mediocre" if mediocre else None})
        if not self.cfg["entry"].get("leagues_only", True):
            q.reasons.append("league filter disabled")
            q.qualified = True
        elif good or (mediocre and lg.get("allow_mediocre", False)):
            q.reasons.append(f"PASS league in Prime list ({'good' if good else 'mediocre'})")
            q.qualified = True
        else:
            q.reasons.append(f"FAIL league not in Prime list ({fixture.country} / {fixture.league})")
            q.qualified = False
        return q

    # ---------------- live ----------------
    def _cum_stakes(self, ctx: TickContext) -> tuple[float, float]:
        lay = sum(b.stake for b in ctx.bets_in(self.lay_market, self.lay_sel) if b.side is Side.LAY)
        cs = sum(b.stake for b in ctx.bets_in("CORRECT_SCORE", self.cs_sel) if b.side is Side.BACK)
        return lay, cs

    def outcomes(self, ctx: TickContext):
        return prime_outcomes(ctx.bets, self.target, ctx.commission_rate)

    def on_tick(self, ctx: TickContext) -> list[Action]:
        s = ctx.snap
        e, ex = self.cfg["entry"], self.cfg["exits"]
        cps = self.cfg["checkpoints"]
        acts: list[Action] = []
        playing = s.status in (MatchStatus.FIRST_HALF, MatchStatus.SECOND_HALF, MatchStatus.HALF_TIME)
        m = ctx.minute

        if not ctx.bets:
            if "entry_lay" in ctx.done_tags or "entry_cs" in ctx.done_tags:
                return []  # entry attempted but nothing matched; engine reports lapsed order
            if s.status is MatchStatus.FINISHED or (playing and m > e["window_end"]):
                return [Transition(RunState.REJECTED, f"entry window {e['minute']}-{e['window_end']}' missed")]
            if playing and not score_is(s, e["require_score"]) and m >= e["minute"]:
                return [Transition(RunState.REJECTED, f"score {s.home_goals}-{s.away_goals} at entry (needs 0-0)")]
            if not (playing and in_window(m, e["minute"], e["window_end"])):
                return []
            if not score_is(s, e["require_score"]):
                return []
            lay_book = ctx.books.get(self.lay_market)
            cs_book = ctx.books.get("CORRECT_SCORE")
            lay_px = lay_book.runner(self.lay_sel).best_lay if lay_book and lay_book.runner(self.lay_sel) else None
            cs_px = cs_book.runner(self.cs_sel).best_back if cs_book and cs_book.runner(self.cs_sel) else None
            if lay_px is None or cs_px is None:
                return [Notify("no_prices", "warning", "Prime entry: executable prices unavailable")]
            if lay_px > e["max_lay_odds"] or cs_px < e["min_cs_odds"]:
                return [Notify(f"px_out_{int(m)}", "info",
                               f"Prime entry prices outside tolerance: lay {self.lay_sel} {lay_px} (max {e['max_lay_odds']}), "
                               f"back {self.cs_sel} {cs_px} (min {e['min_cs_odds']})")]
            cp0 = cps[0]
            return [
                OpenLeg("entry_lay", self.lay_market, self.lay_sel, Side.LAY, float(cp0["lay_stake"]), e["max_lay_odds"],
                        f"Prime entry {m:.0f}': lay {self.lay_sel} @<= {e['max_lay_odds']}"),
                OpenLeg("entry_cs", "CORRECT_SCORE", self.cs_sel, Side.BACK, float(cp0["cs_stake"]), e["min_cs_odds"],
                        f"Prime entry {m:.0f}': back {self.cs_sel} @>= {e['min_cs_odds']}"),
            ]

        # ---------------- position open ----------------
        lay_closed = "lay_exit" in ctx.done_tags or "hard_exit_lay" in ctx.done_tags
        cs_closed = any(t in ctx.done_tags for t in ("cs_tp", "cs_exit", "hard_exit_cs"))
        on_target = score_is(s, self.target)

        if not playing:
            return []

        # CS take profit (any time): equal-outcome value of the CS leg >= threshold
        if not cs_closed:
            cv = ctx.cashout_value("CORRECT_SCORE", self.cs_sel)
            if cv is not None and cv >= ex["cs_take_profit"]:
                return [CloseLeg("cs_tp", "CORRECT_SCORE", self.cs_sel, 1.0, f"CS cash-out value {cv:.2f} >= +{ex['cs_take_profit']}")]

        # hard exit (do not trade to the end)
        if m >= ex["hard_exit_minute"] and s.status is MatchStatus.SECOND_HALF and (not on_target or ex.get("hard_exit_when_target_score")):
            if not lay_closed:
                acts.append(CloseLeg("hard_exit_lay", self.lay_market, self.lay_sel, 1.0, f"hard exit {ex['hard_exit_minute']}'"))
            if not cs_closed:
                acts.append(CloseLeg("hard_exit_cs", "CORRECT_SCORE", self.cs_sel, 1.0, f"hard exit {ex['hard_exit_minute']}'"))
            if acts:
                return acts

        # CS exit window: odds drifted to >= threshold and trade has not come in
        w0, w1 = ex["cs_exit_window"]
        if not cs_closed and not on_target and s.status is MatchStatus.SECOND_HALF and in_window(m, w0, w1):
            rb = ctx.books.get("CORRECT_SCORE").runner(self.cs_sel) if ctx.books.get("CORRECT_SCORE") else None
            lay_now = rb.best_lay if rb else None
            if lay_now is not None and lay_now >= ex["cs_exit_min_odds"]:
                acts.append(CloseLeg("cs_exit", "CORRECT_SCORE", self.cs_sel, 1.0, f"CS {self.cs_sel} at {lay_now} >= {ex['cs_exit_min_odds']} in {w0}-{w1}'"))
            elif m >= w1:
                acts.append(CloseLeg("cs_exit", "CORRECT_SCORE", self.cs_sel, 1.0, f"CS exit window closing at {w1}'"))

        # Lay exit window: score is a draw (lay losing) and not the target
        l0, l1 = ex["lay_exit_window"]
        if not lay_closed and not on_target and s.home_goals == s.away_goals and s.status is MatchStatus.SECOND_HALF and in_window(m, l0, l1):
            acts.append(CloseLeg("lay_exit", self.lay_market, self.lay_sel, float(ex["lay_exit_fraction"]),
                                 f"lay exit window {l0}-{l1}' with draw {s.home_goals}-{s.away_goals}"))

        # informational stop-loss levels on the lay leg
        if not lay_closed:
            lv = ctx.cashout_value(self.lay_market, self.lay_sel)
            for level in sorted(ex.get("lay_stop_loss", []), reverse=True):
                if lv is not None and lv <= level:
                    acts.append(Notify(f"lay_sl_{abs(int(level))}", "warning",
                                       f"Lay leg cash-out value {lv:.2f} reached workbook level {level} (informational)"))

        # checkpoint additions (scale-in per workbook tables)
        if acts:
            return acts
        lay_cum, cs_cum = self._cum_stakes(ctx)
        for cp in cps[1:]:
            tag = f"cp{cp['minute']}"
            if f"{tag}_lay" in ctx.done_tags or f"{tag}_cs" in ctx.done_tags or f"skip:{tag}" in ctx.done_tags:
                continue
            if in_window(m, cp["minute"], cp["minute"] + self.cfg["checkpoint_window"]):
                if not score_is(s, self.cfg.get("checkpoint_require_score")) or lay_closed or cs_closed:
                    acts.append(Notify(f"skip:{tag}", "checkpoint", f"Prime checkpoint {cp['minute']}': no add (score {s.home_goals}-{s.away_goals})"))
                    continue
                if cp["lay_stake"] > 0 and lay_cum + cp["lay_stake"] <= self.cfg["max_lay_stake"] + 1e-6:
                    acts.append(OpenLeg(f"{tag}_lay", self.lay_market, self.lay_sel, Side.LAY, float(cp["lay_stake"]), None,
                                        f"checkpoint {cp['minute']}': add lay {cp['lay_stake']}"))
                if cp["cs_stake"] > 0 and cs_cum + cp["cs_stake"] <= self.cfg["max_cs_stake"] + 1e-6:
                    acts.append(OpenLeg(f"{tag}_cs", "CORRECT_SCORE", self.cs_sel, Side.BACK, float(cp["cs_stake"]), None,
                                        f"checkpoint {cp['minute']}': add CS {cp['cs_stake']}"))
                acts.append(Notify(f"cpnote:{tag}", "checkpoint", f"Prime checkpoint {cp['minute']}' reached"))
            elif m > cp["minute"] + self.cfg["checkpoint_window"] and s.status is not MatchStatus.HALF_TIME:
                acts.append(Notify(f"skip:{tag}", "checkpoint", f"Prime checkpoint {cp['minute']}' window passed"))
        return acts

    def monitoring_checkpoints(self) -> list[int]:
        return [c["minute"] for c in self.cfg["checkpoints"]] + list(self.cfg["exits"]["cs_exit_window"]) + \
            list(self.cfg["exits"]["lay_exit_window"])


class PrimeRecovery(Strategy):
    """Never trades. Exposes the recovery plan so the engine can raise a manual-decision alert."""

    id = "prime_recovery"

    def prematch(self, fixture, home, away, odds) -> Qualification:
        return Qualification(False, ["Recovery never auto-qualifies; manual decision only"])

    def on_tick(self, ctx: TickContext) -> list[Action]:
        return []

    def plan_text(self) -> str:
        c = self.cfg
        lay_liab = c["lay_stake"] * (c["reference_lay_odds"] - 1)
        return (f"Recovery plan (manual only): lay {c['lay_stake']} @~{c['reference_lay_odds']} "
                f"(liability {lay_liab:.0f}) + back CS {c['cs_stake']} @~{c['reference_cs_odds']}. "
                f"Worst case -{lay_liab + c['cs_stake']:.0f} before commission. The engine will not open this.")


def sequencing_advice(results: list[bool]) -> str:
    """Workbook A69:A72 sequencing, as ADVICE only. ``results`` newest last, True = passed."""
    if not results:
        return "no history"
    if results[-1]:
        return "passed: repeat same stake"
    passes_before = 0
    for r in reversed(results[:-1]):
        if not r:
            break
        passes_before += 1
    if passes_before >= 3:
        return "3+ passes then a fail: do NOT run recovery; repeat initial stake"
    if passes_before == 2:
        return "2 passes then a fail: recovery optional depending on accumulated profit (manual decision)"
    return "fail: workbook suggests Prime Return (recovery) — DISABLED by default; manual decision required"
