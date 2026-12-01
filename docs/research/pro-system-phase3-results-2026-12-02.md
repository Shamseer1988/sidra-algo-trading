# Fresh system, Phase 3 results (1-2 Dec 2026)

**Result: none of the five backtested candidates passed.** C1 (results-day ORB)
was not re-tested; it stays CONSISTENT (paper only) from its holdout run.

Setup:
- Pre-registration: `pro-system-prereg-2026-12-01.md`, amendments A1-A3. Each
  amendment was committed before the run it covers.
- Selection data only. The validation data in `cm_data/val` was never read.
- Intervals: Bonferroni 99%, five trials.

| Candidate | n | Mean net | 99% CI | Lead over control | Verdict |
|---|---|---|---|---|---|
| C3 momentum breakout (swing, NSE top 500, 2010-25) | 495 | +0.32% a trade | [-2.03, +3.22] | -0.38% [-2.55, +2.26] | FAIL |
| C4 post-results drift (swing, 2015-25) | 265 | +0.28% | [-1.41, +1.98] | -0.06% [-1.53, +1.58] | FAIL |
| C5 RSI(2) pullback (swing, top 200, 2010-25) | 2,102 | -0.39% | [-0.71, -0.11] | **+0.44% [+0.19, +0.70]** | FAIL |
| C2 block-deal day ORB (intraday, NIFTY 200, 2022-25) | 662 | -0.126R | [-0.217, -0.015] | -0.028R [-0.14, +0.10] | FAIL |
| C6 NIFTY weekly put credit spread (2019-25) | 324 | -₹186 a lot | [-460, +43] | years 1 of 6 positive | FAIL |

What the numbers say:

- **C3.** Breakouts did worse than random uptrend shares with the same exits
  (control +0.70%, breakouts +0.32%).
  - 2010-14 was positive (+2.25%); 2015-19 was negative (-1.08%).
  - Max drawdown at ₹12,500 slots was ₹76k.
- **C4.** Results-day winners did no better than random days of the same shares
  (control (a) +0.34%).
  - For information only: big up-days *without* results averaged -0.92%
    (n 22,592). The results catalyst may matter relative to other big up-days,
    but the pre-registered control is (a), and this data cannot be re-used to
    test (b).
- **C5.** This is the one real signal. It beats random liquid uptrend shares by
  +0.44% a trade, with a CI above 0.
  - Gross is +0.38%, against 0.77% in delivery costs at a ₹12,500 slot
    (STT 0.2%, plus ₹40 brokerage and ₹21.83 DP).
  - The signal is real but smaller than retail delivery costs at this size.
- **C2.** Block-deal days showed no edge over ordinary days. Gross was -1.7 bps.
- **C6.** It won 90% of weeks, but the average credit was 7.6 points against a
  maximum loss of about ₹6,900.
  - Only 2021 was positive. Max drawdown was ₹71k per lot.
  - The call side was also negative.

Outputs on the research VM, in `~/sidra-study/out/`: `pro_swing.json`,
`pro_swing_trades.csv`, `pro_c2.txt`/`.json`, `pro_c6.txt`/`.json`.

Code (with tests):
- `apps/api/scripts/pro_swing_study.py`
- `apps/api/scripts/pro_block_deals_study.py`
- `apps/api/scripts/pro_put_spread_study.py`

There are 19 tests, run on the research VM.
