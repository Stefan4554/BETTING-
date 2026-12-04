import pytest

from bep.pricing import (Bet, FinalState, PriceSize, Side, back_cashout_value, back_ev, green_up, lay_cashout_value,
                         move_ticks, position_ev, prime_outcomes, prime_outcomes_simple, settle, simulate_fill,
                         tick_size, worst_case_loss)


def test_prime_formula_matches_spec_small():
    # L=70 @ A=2.6, B=30 @ C=7 : non-draw L-B ; 1-1 B(C-1)-L(A-1) ; other draw -L(A-1)-B
    o = prime_outcomes_simple(70, 2.6, 30, 7.0)
    assert o.non_draw == pytest.approx(40.0)
    assert o.target_score == pytest.approx(68.0)
    assert o.other_draw == pytest.approx(-142.0)


@pytest.mark.parametrize("L,A,B,C", [(70, 2.6, 30, 7.0), (140, 2.6, 60, 7.0), (50, 3.1, 12, 8.4), (10, 1.9, 3, 6.0)])
def test_prime_formula_general(L, A, B, C):
    o = prime_outcomes_simple(L, A, B, C)
    assert o.non_draw == pytest.approx(L - B)
    assert o.target_score == pytest.approx(B * (C - 1) - L * (A - 1))
    assert o.other_draw == pytest.approx(-L * (A - 1) - B)


def test_recovery_workbook_F84_error():
    o = prime_outcomes_simple(140, 2.6, 60, 7.0)
    assert o.non_draw == pytest.approx(80.0)  # workbook F84 says 90 -> incorrect
    assert o.target_score == pytest.approx(136.0)  # F85 correct
    assert o.other_draw == pytest.approx(-284.0)  # B80 total stake incl liability 284


def test_commission_per_market_on_net_winnings():
    o = prime_outcomes_simple(70, 2.6, 30, 7.0, commission_rate=0.05)
    assert o.non_draw == pytest.approx(70 * 0.95 - 30)
    assert o.target_score == pytest.approx(180 * 0.95 - 112)
    assert o.other_draw == pytest.approx(-142)  # no winnings -> no commission


def test_commission_nets_within_market():
    bets = [Bet("MATCH_ODDS", "DRAW", Side.LAY, 100, 3.0), Bet("MATCH_ODDS", "DRAW", Side.BACK, 100, 2.5)]
    # draw wins: -200 + 150 = -50 ; non-draw: +100 - 100 = 0
    assert settle(bets, FinalState(1, 1), 0.05).net == pytest.approx(-50)
    assert settle(bets, FinalState(1, 0), 0.05).net == pytest.approx(0)


def test_workbook_scaled_checkpoint_table_reproduced():
    """Prime System A21:F36. Lay adds have no odds in the workbook; we infer them from
    the stated running liabilities (112,135,155,172,184) and check every row."""
    lay = [(70, 2.6), (17, 1 + 23 / 17), (18, 1 + 20 / 18), (17, 1 + 17 / 17), (18, 1 + 12 / 18)]
    cs = [(30, 7.0), (7, 7.4), (8, 8.0), (7, 11.0)]
    exp_lay_liab = [112, 135, 155, 172, 184]
    exp_gain = [70, 87, 105, 122, 140]
    exp_cs_gain = [180, 224.8, 280.8, 350.8]
    bets = []
    for i in range(5):
        bets.append(Bet("MATCH_ODDS", "DRAW", Side.LAY, *lay[i]))
        if i < 4:
            bets.append(Bet("CORRECT_SCORE", "1-1", Side.BACK, *cs[i]))
        lay_bets = [b for b in bets if b.market == "MATCH_ODDS"]
        cs_bets = [b for b in bets if b.market == "CORRECT_SCORE"]
        assert sum(b.liability for b in lay_bets) == pytest.approx(exp_lay_liab[i])
        assert sum(b.stake for b in lay_bets) == pytest.approx(exp_gain[i])
        if i < 4:
            assert sum(b.stake * (b.odds - 1) for b in cs_bets) == pytest.approx(exp_cs_gain[i])
    o = prime_outcomes(bets)
    assert o.non_draw == pytest.approx(140 - 52)  # E26 = 88
    assert o.target_score == pytest.approx(350.8 - 184)  # F36 says 165 (rounded 166.8)
    assert o.other_draw == pytest.approx(-236)  # NOT stated in workbook: 184 + 52
    assert worst_case_loss(bets) == pytest.approx(236)


def test_cs_cashout_at_21_refund_is_19_not_10():
    # 52 staked for a total return of 402.8 (all CS fills); trading out at 21:
    ret = 30 * 7 + 7 * 7.4 + 8 * 8 + 7 * 11
    v = back_cashout_value(52, ret / 52, 21.0)
    assert v == pytest.approx(ret / 21 - 52)
    assert ret / 21 == pytest.approx(19.18, abs=0.01)  # workbook C58 says refund ~10


def test_green_up_equalises_back_and_lay():
    b = [Bet("OVER_UNDER_15", "OVER", Side.BACK, 10, 3.0)]
    h = green_up(b, "OVER_UNDER_15", "OVER", best_back=1.55, best_lay=1.6)
    assert h.side is Side.LAY
    assert h.pnl_if_selection_wins == pytest.approx(h.pnl_if_selection_loses)
    assert h.pnl_if_selection_wins == pytest.approx(back_cashout_value(10, 3.0, 1.6))
    l = [Bet("MATCH_ODDS", "DRAW", Side.LAY, 70, 2.6)]
    h2 = green_up(l, "MATCH_ODDS", "DRAW", best_back=1.8, best_lay=1.82)
    assert h2.side is Side.BACK
    assert h2.pnl_if_selection_wins == pytest.approx(lay_cashout_value(70, 2.6, 1.8))


def test_ticks():
    assert tick_size(1.5) == 0.01 and tick_size(2.5) == 0.02 and tick_size(7.0) == 0.2
    assert move_ticks(2.0, 1) == 2.02
    assert move_ticks(2.02, -1) == 2.0
    assert move_ticks(1.99, 1) == 2.0
    assert move_ticks(6.0, 1) == 6.2


def test_partial_fill_and_limits():
    ladder = [PriceSize(2.6, 40), PriceSize(2.62, 40), PriceSize(2.7, 100)]
    fr = simulate_fill(Side.LAY, 100, ladder, limit_odds=2.65, liquidity_share=1.0)
    assert fr.matched == pytest.approx(80) and not fr.fully_matched
    assert fr.avg_odds == pytest.approx(2.61)
    fr2 = simulate_fill(Side.LAY, 100, ladder, limit_odds=2.65, liquidity_share=0.5)
    assert fr2.matched == pytest.approx(40)
    back_ladder = [PriceSize(7.0, 10), PriceSize(6.8, 100)]
    fr3 = simulate_fill(Side.BACK, 30, back_ladder, limit_odds=6.9, liquidity_share=1.0)
    assert fr3.matched == pytest.approx(10)
    fr4 = simulate_fill(Side.BACK, 30, back_ladder, liquidity_share=1.0, slippage_ticks=1)
    assert fr4.fills[0].price == 6.8  # slipped one tick from 7.0


def test_position_ev_uses_joint_distribution():
    bets = [Bet("MATCH_ODDS", "DRAW", Side.LAY, 70, 2.6), Bet("CORRECT_SCORE", "1-1", Side.BACK, 30, 7.0)]
    dist = {(1, 0): 0.5, (1, 1): 0.2, (0, 0): 0.3}
    assert position_ev(bets, dist) == pytest.approx(0.5 * 40 + 0.2 * 68 + 0.3 * -142)


def test_back_ev():
    assert back_ev(0.5, 2.0) == pytest.approx(0)
    assert back_ev(0.5, 2.0, commission_rate=0.05) == pytest.approx(-0.025)


def test_first_half_market_settlement():
    b = [Bet("FH_OVER_UNDER_05", "OVER", Side.BACK, 10, 2.0)]
    assert settle(b, FinalState(2, 0, 0, 0)).net == -10
    assert settle(b, FinalState(2, 0, 1, 0), 0.05).net == pytest.approx(9.5)
    with pytest.raises(ValueError):
        settle(b, FinalState(2, 0))


def test_invalid_inputs():
    with pytest.raises(ValueError):
        Bet("MATCH_ODDS", "DRAW", Side.LAY, 10, 1.0)
    with pytest.raises(ValueError):
        Bet("MATCH_ODDS", "DRAW", Side.LAY, -1, 2.0)
