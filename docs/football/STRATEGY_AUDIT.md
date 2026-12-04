# Strategy audit — Football_Trading_Strategies.xlsx

**Status: every strategy config is `approved: false`.** The engine runs them in PAPER mode only. Each value
in `engine/config/strategies/original/*.yaml` cites its workbook cell, or is marked `PROVISIONAL` where it is
my interpretation of the workbook. Nothing below has been invented as a "rule". Where the workbook is silent
or ambiguous, the gap is listed here and needs your decision.

Sheets read: `Football Strategies`, `Prime System`, `Prime Leagues`, `Prime Trade Log`, `Bankroll & Staking`.

## 1. Arithmetic check of the workbook

All Prime tables were recomputed with the closed form in `engine/bep/pricing.py`, before commission:
non-draw = L − B; 1-1 = B(C−1) − L(A−1); any other draw = −L(A−1) − B.
These checks are unit-tested in `engine/tests/test_pricing.py`.

| Cell(s) | Workbook | Recomputed | Verdict |
| --- | --- | --- | --- |
| Prime System F44 / F45 (70×2.6, 30×7) | 40 / 68 | 40 / 68 | ✅ |
| Lay table E22:E26 | 40, 50, 60, 70, 88 | same | ✅ |
| CS table D32:D35 (30@7, +7@7.4, +8@8, +7@11) | 180, 224, 280, 350 | 180, 224.8, 280.8, 350.8 | ✅ (rounded) |
| CS table F32:F36 | 68, 89, 125, 178, 165 | same | ✅ |
| Method 2 F50 / F51 (24×7.2, 6×30) | 31 / 38 | 30.8 / 38 | ✅. **D51 = 180 is a return including stake**, whereas D50 is profit only (149). The column mixes two conventions. |
| **Recovery F84** (140×2.6, 60×7, non-draw) | **90** | **80** (140 − 60) | ❌ **Workbook error.** The engine uses 80. |
| Recovery F85 (1-1) | 136 | 136 (360 − 224) | ✅ |
| Recovery B80 (worst case) | 284 | 284 | ✅ |
| Recovery A94 (refund 130, loss 154) | 154 | 284 − 130 = 154 | ✅ |
| **Small B14 "Maximum loss ~184" (lay)** | 184 | 224 if all 140 were laid at 2.6 | ⚠️ 184 holds only when the scale-in adds are laid at lower prices (the draw shortens as time passes). The engine does **not** trust 184: before every order it computes the real worst case from actual fill prices and enforces `max_combined_loss: 236` (184 + 52). |
| **Small B62/C62 "refund ~65, loss ~75"** | 75 | 142 − 65 = 77 with **initial stakes only** (70/30); 236 − 65 = 171 with the full scale-in | ⚠️ **Contradiction.** The loss figure assumes no scale-in, but the checkpoint tables scale in to 140/52. See question Q1. |

## 2. Ambiguities and contradictions — need your decision

| # | Strategy | Issue | What the engine does now (PROVISIONAL) |
| --- | --- | --- | --- |
| Q1 | Prime Small | Does the system scale in at 35/45/55/65′ (checkpoint tables), or stay at 70/30 (refund/loss table B62:C62)? | `original` profile: scale-in, capped at 140/52 and worst case 236. `experimental` profile: fixed 70/30, no adds, max loss 142. |
| Q2 | Prime Small | The workbook says "Lay the match (~2.6)" and "Correct Score (~6.8–7)". It never says **draw** or **1-1**. | Lay **DRAW**, back **1-1** (from the design brief). "Lay the match" could also mean laying the favourite. |
| Q3 | Prime Small | Entry minute and score are not given. The first checkpoint row is 25′. | Enter at 25–28′ and only while 0-0. Lay ≤ 2.80, CS ≥ 6.4. Outside that tolerance the engine sends a notice and does not trade. |
| Q4 | Prime Small | **Draw at ~2.6 at 25′, 0-0.** In typical leagues the draw trades around 2.9–3.4 at that point. ~2.6 is realistic mainly in low-scoring leagues, which matches the Prime league list. The synthetic test data priced it at 3.38 and was rejected. | Tolerance up to 2.80. Should it be wider, or should a price above 2.80 simply mean no trade? |
| Q5 | Prime Small | B59 says to exit the lay at 75–80′ "at roughly half the running loss". Is that a 50% partial hedge, or a full green-up that happens to recover about half? | Full green-up (`lay_exit_fraction: 1.0`). It can be set to 0.5. |
| Q6 | Prime Small | B15 gives the lay stop at "around −85 or −112". There are two numbers and no rule for picking one. | Informational alerts only. No automatic exit at these levels. |
| Q7 | Prime Small | C16 "cash out once profit reaches +15". Is that measured on the CS leg alone or on the whole position? | CS-leg cash-out value ≥ +15. |
| Q8 | Prime Small | If the score is 1-1 at 80′, A65 says "do not trade to the very end", but that is also the target score. | Hold to settlement (`hard_exit_when_target_score: false`). |
| Q9 | Prime Leagues | A22 says the league list was truncated in the original notes. | Only the listed leagues; `allow_mediocre: true`. |
| Q10 | Prime Recovery | A70–A72 sequencing. Recovery doubles exposure after a loss, which conflicts with your instruction to never increase exposure to recover losses. | **Disabled.** Even if enabled it never opens positions; it only posts a "manual decision" alert. |
| Q11 | Over 1.5 | The sheet header says "Back-only (sportsbook style)", but D7 needs a trade-out (take profit / exit at 70′), which needs an exchange lay or a cash-out. | Closes by laying on the exchange at executable prices. |
| Q12 | Over 1.5 | B7 "Avg. goals scored per match: 3+": scored by the team, or total goals in its matches? | Mean **total** goals in each team's last 10. |
| Q13 | FHG | B6 "10 matches played (combined)": 5+5, or 10 each? "1+ goal avg. per 1st half": per team, or per match? "4+ FH goals": scored, or in the team's matches? "Avg. time of first goal 15 min+": literally ≥ 15? | Combined sample ≥ 10. Mean total FH goals ≥ 1.0. FH goals **scored** ≥ 4. Mean first-goal minute ≥ 15. |
| Q14 | FHG | No latest entry minute. | 15–20′. |
| Q15 | Late Goal | "Back a goal" at 74′: which market? | Over (current total + 0.5) at 74–76′. History window: last 10 per team. |
| Q16 | All | "Any odds" means there is no price filter. | No min/max odds. Fills still require book depth, and slippage is simulated. |

To approve: either confirm the PROVISIONAL readings, or give the correct reading. I will then update the YAML
(each change bumps the version digest) and set `approved: true`. Strategy changes are only ever made in config;
the rule logic itself is not altered at runtime.

## 3. Sequencing (Prime)

The engine posts the A69–A72 advice after each settled Prime trade, for example "repeat same stake". It
**never** increases stakes or opens a recovery trade automatically.
