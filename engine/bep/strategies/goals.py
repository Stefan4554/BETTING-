"""Back-only goal strategies: First Half Goal, Over 1.5 Split Stake, Late Goal."""
from __future__ import annotations

from ..domain import Fixture, MatchStatus, PrematchOdds, TeamHistory
from ..pricing import Side, ou_market
from ..states import RunState
from .base import (Action, CloseLeg, Notify, OpenLeg, Qualification, Strategy, TickContext, Transition, in_window,
                   score_is)
from .stats import mean, sample


def _check(q: Qualification, name: str, value, ok: bool, rule: str) -> None:
    q.metrics[name] = value
    if value is None:
        q.missing.append(name)
    elif not ok:
        q.reasons.append(f"FAIL {rule} (got {value if not isinstance(value, float) else round(value, 3)})")
    else:
        q.reasons.append(f"PASS {rule} ({value if not isinstance(value, float) else round(value, 3)})")


def _finish(q: Qualification) -> Qualification:
    if any(r.startswith("FAIL") for r in q.reasons):
        q.qualified = False
    elif q.missing:
        q.qualified = None
        q.reasons.append("INSUFFICIENT DATA: " + ", ".join(q.missing))
    else:
        q.qualified = True
    return q


def _best_prematch(odds: list[PrematchOdds], market: str, selection: str) -> float | None:
    vals = [o.odds for o in odds if o.market == market and o.selection == selection]
    return max(vals) if vals else None


# ---------------------------------------------------------------------------


class FirstHalfGoal(Strategy):
    id = "fhg"
    markets_needed = ("FH_OVER_UNDER_05",)

    def prematch(self, fixture: Fixture, home: TeamHistory | None, away: TeamHistory | None,
                 odds: list[PrematchOdds]) -> Qualification:
        p = self.cfg["prematch"]
        q = Qualification(None)
        hs = sample(home, p["history_window"], fixture.kickoff)
        as_ = sample(away, p["history_window"], fixture.kickoff)
        n = (hs.n + as_.n) if hs and as_ else None
        _check(q, "matches_combined", n, n is not None and n >= p["min_matches_combined"], f"matches combined >= {p['min_matches_combined']}")
        o25 = _best_prematch(odds, "OVER_UNDER_25", "OVER")
        _check(q, "over25_odds", o25, o25 is not None and o25 <= p["max_over25_odds"], f"Over 2.5 odds <= {p['max_over25_odds']}")
        fh = (hs.fh_totals() if hs else None), (as_.fh_totals() if as_ else None)
        avg_fh = mean(fh[0] + fh[1]) if fh[0] is not None and fh[1] is not None else None
        _check(q, "avg_fh_goals", avg_fh, avg_fh is not None and avg_fh >= p["min_avg_fh_goals"], f"avg FH goals >= {p['min_avg_fh_goals']}")
        hfh = hs.fh_goals_scored() if hs else None
        _check(q, "home_fh_goals", hfh, hfh is not None and hfh >= p["min_home_fh_goals"], f"home FH goals (last {p['history_window']}) >= {p['min_home_fh_goals']}")
        afh = as_.fh_goals_scored() if as_ else None
        _check(q, "away_fh_goals", afh, afh is not None and afh >= p["min_away_fh_goals"], f"away FH goals (last {p['history_window']}) >= {p['min_away_fh_goals']}")
        fgm = None
        if hs and as_:
            a, b = hs.first_goal_minutes(), as_.first_goal_minutes()
            fgm = mean(a + b) if a is not None and b is not None and (a + b) else None
        _check(q, "avg_first_goal_minute", fgm, fgm is not None and fgm >= p["min_avg_first_goal_minute"], f"avg first-goal minute >= {p['min_avg_first_goal_minute']}")
        return _finish(q)

    def on_tick(self, ctx: TickContext) -> list[Action]:
        lv = self.cfg["live"]
        if ctx.bets:
            return []  # set and forget; engine settles at half-time
        s = ctx.snap
        if s.status is not MatchStatus.FIRST_HALF:
            if s.status in (MatchStatus.HALF_TIME, MatchStatus.SECOND_HALF, MatchStatus.FINISHED):
                return [Transition(RunState.REJECTED, "first half ended without entry")]
            return []
        if not score_is(s, lv["require_score"]):
            return [Transition(RunState.REJECTED, f"score {s.home_goals}-{s.away_goals} before entry (needs 0-0)")]
        if ctx.minute > lv["entry_window_end"]:
            return [Transition(RunState.REJECTED, f"entry window {lv['entry_minute']}-{lv['entry_window_end']}' missed")]
        if in_window(ctx.minute, lv["entry_minute"], lv["entry_window_end"]):
            return [OpenLeg("entry", lv["market"], lv["selection"], Side.BACK, float(self.cfg["stake"]),
                            lv.get("min_odds"), f"0-0 at {ctx.minute:.0f}' — back FH Over 0.5")]
        return []

    def monitoring_checkpoints(self) -> list[int]:
        return [int(self.cfg["live"]["entry_minute"])]


# ---------------------------------------------------------------------------


class Over15Split(Strategy):
    id = "over15"
    markets_needed = ("OVER_UNDER_15",)

    def prematch(self, fixture: Fixture, home: TeamHistory | None, away: TeamHistory | None,
                 odds: list[PrematchOdds]) -> Qualification:
        p = self.cfg["prematch"]
        q = Qualification(None)
        w = p["history_window"]
        hs = sample(home, w, fixture.kickoff)
        as_ = sample(away, w, fixture.kickoff)
        _check(q, "home_matches", hs.n if hs else None, bool(hs) and hs.n >= p["min_matches_each"], f"home sample >= {p['min_matches_each']}")
        _check(q, "away_matches", as_.n if as_ else None, bool(as_) and as_.n >= p["min_matches_each"], f"away sample >= {p['min_matches_each']}")
        ho = hs.over15_count() if hs else None
        _check(q, "home_over15", ho, ho is not None and ho >= p["min_home_over15"], f"home Over 1.5 in >= {p['min_home_over15']}/{w}")
        ao = as_.over15_count() if as_ else None
        _check(q, "away_over15", ao, ao is not None and ao >= p["min_away_over15"], f"away Over 1.5 in >= {p['min_away_over15']}/{w}")
        avg = mean(hs.totals() + as_.totals()) if hs and as_ else None
        _check(q, "avg_goals_per_match", avg, avg is not None and avg >= p["min_avg_goals_per_match"], f"avg goals/match >= {p['min_avg_goals_per_match']}")
        return _finish(q)

    def on_tick(self, ctx: TickContext) -> list[Action]:
        lv, ex = self.cfg["live"], self.cfg["exit"]
        s = ctx.snap
        acts: list[Action] = []
        market, sel = lv["market"], lv["selection"]
        holding = bool(ctx.bets_in(market, sel)) and not ctx.is_flat(market, sel)
        closed = any(t in ctx.done_tags for t in ("take_profit", "stop_loss"))

        # exits first
        if holding and not closed and s.status in (MatchStatus.FIRST_HALF, MatchStatus.HALF_TIME, MatchStatus.SECOND_HALF):
            if ctx.total_goals == 1 and ctx.minute < ex["take_profit_on_goal_before"]:
                acts.append(CloseLeg("take_profit", market, sel, 1.0, f"goal before {ex['take_profit_on_goal_before']}' — take profit"))
                return acts
            if ctx.total_goals == 0 and ctx.minute >= ex["stop_loss_minute"] and s.status is MatchStatus.SECOND_HALF:
                acts.append(CloseLeg("stop_loss", market, sel, 1.0, f"no goal by {ex['stop_loss_minute']}' — stop loss"))
                return acts
        if closed:
            return acts

        tranches = lv["tranches"]
        for i, t in enumerate(tranches):
            tag = f"tranche{t['minute']}"
            if tag in ctx.done_tags or f"skip:{tag}" in ctx.done_tags:
                continue
            playing = s.status in (MatchStatus.FIRST_HALF, MatchStatus.SECOND_HALF)
            if playing and in_window(ctx.minute, t["minute"], t["window_end"]):
                if score_is(s, t["require_score"]):
                    acts.append(OpenLeg(tag, market, sel, Side.BACK, float(self.cfg["stake"]) * t["fraction"],
                                        lv.get("min_odds"), f"0-0 at {ctx.minute:.0f}' — tranche {i + 1}/{len(tranches)}"))
                else:
                    acts.append(Notify(f"skip:{tag}", "info", f"tranche {i + 1} skipped: score {s.home_goals}-{s.away_goals}"))
            elif (ctx.minute > t["window_end"] and playing) or s.status is MatchStatus.FINISHED:
                acts.append(Notify(f"skip:{tag}", "info", f"tranche {i + 1} not taken (window/score)"))
        if not ctx.bets and all((f"tranche{t['minute']}" not in ctx.done_tags) for t in tranches):
            last = tranches[-1]
            if (ctx.minute > last["window_end"] and s.status is MatchStatus.SECOND_HALF) or s.status is MatchStatus.FINISHED:
                acts.append(Transition(RunState.REJECTED, "no tranche conditions met"))
            elif ctx.total_goals > 0 and s.status in (MatchStatus.FIRST_HALF, MatchStatus.HALF_TIME, MatchStatus.SECOND_HALF):
                acts.append(Transition(RunState.REJECTED, f"goal before first entry ({s.home_goals}-{s.away_goals})"))
        return acts

    def monitoring_checkpoints(self) -> list[int]:
        return [t["minute"] for t in self.cfg["live"]["tranches"]] + [self.cfg["exit"]["stop_loss_minute"]]


# ---------------------------------------------------------------------------


class LateGoal(Strategy):
    id = "late_goal"

    def prematch(self, fixture: Fixture, home: TeamHistory | None, away: TeamHistory | None,
                 odds: list[PrematchOdds]) -> Qualification:
        p = self.cfg["prematch"]
        q = Qualification(None)
        hs = sample(home, p["history_window"], fixture.kickoff)
        as_ = sample(away, p["history_window"], fixture.kickoff)
        n = (hs.n + as_.n) if hs and as_ else None
        _check(q, "matches_combined", n, n is not None and n >= p["min_matches_combined"], f"matches combined >= {p['min_matches_combined']}")
        r00 = ((hs.ft_00_count() + as_.ft_00_count()) / n) if hs and as_ and n else None
        _check(q, "ft_00_rate", r00, r00 is not None and r00 < p["max_ft_00_rate"], f"0-0 FT rate < {p['max_ft_00_rate']:.0%}")
        sh = (hs.sh_totals() if hs else None), (as_.sh_totals() if as_ else None)
        avg2 = mean(sh[0] + sh[1]) if sh[0] is not None and sh[1] is not None else None
        _check(q, "avg_2h_goals", avg2, avg2 is not None and avg2 >= p["min_avg_2h_goals"], f"avg 2H goals >= {p['min_avg_2h_goals']}")
        return _finish(q)

    def target_market(self, ctx: TickContext) -> str:
        return ou_market(ctx.total_goals + 0.5)

    def required_markets(self, ctx: TickContext) -> list[str]:
        held = sorted({b.market for b in ctx.bets})
        return held or [self.target_market(ctx)]

    def on_tick(self, ctx: TickContext) -> list[Action]:
        lv = self.cfg["live"]
        if ctx.bets:
            return []
        s = ctx.snap
        if s.status is MatchStatus.FINISHED or (s.status is MatchStatus.SECOND_HALF and ctx.minute > lv["entry_window_end"]):
            return [Transition(RunState.REJECTED, f"entry window {lv['entry_minute']}-{lv['entry_window_end']}' missed")]
        if s.status is MatchStatus.SECOND_HALF and in_window(ctx.minute, lv["entry_minute"], lv["entry_window_end"]):
            m = self.target_market(ctx)
            return [OpenLeg("entry", m, "OVER", Side.BACK, float(self.cfg["stake"]), lv.get("min_odds"),
                            f"{ctx.minute:.0f}' at {s.home_goals}-{s.away_goals} — back Over {ctx.total_goals + 0.5}")]
        return []

    def monitoring_checkpoints(self) -> list[int]:
        return [int(self.cfg["live"]["entry_minute"])]
