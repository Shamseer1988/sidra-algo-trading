# RSX-1 swing study: pre-registration (21 Dec 2026, before any run on real data)

Asked for by Shamseer on 21 Dec 2026 (voice): a swing strategy for NSE aiming at
about 32% CAGR with a 14-15% maximum drawdown, backtested on the data held from
2009. He approved these rules the same day and asked for the script on a new
branch. Running it is a separate step, on his word.

Script: `apps/api/scripts/rsx_swing_study.py` (tests:
`apps/api/tests/test_rsx_swing_study_script.py`). How to run it:
`docs/research/RSX_SWING_STUDY_README.md`.

## Question

Can T2's relative-strength stock pick (which beat random entry by +5.7% a trade
in `trend-swing-prereg-2026-12-03.md`) be held as a portfolio whose drawdown
stays near 15%, by (a) selling everything when the market turns risk-off and
(b) cutting exposure as the account falls, and what CAGR is left after costs
and tax?

## Honest prior

- T2 RS leaders, 2010 - Jun 2025: 22.10% after tax, -56.0% drawdown.
- T2B (T2 + breadth filter on entries only): 14.23%, -35.7%.
- V2 MOMLV20 (monthly): 16.8%, -23.7%.
- No result in this repo has had CAGR / drawdown above about 0.7. The target
  (32 / 15 = 2.1) is three times that. A result near the target on the first
  run should be treated as a warning of a bug or overfitting.
- These rules were written after T2/T2B were seen, so the in-sample result is
  in-sample in the strong sense. The out-of-sample years (2021 - Jun 2025) were
  also inside the earlier studies' selection period, and the 2025-26 window has
  been opened by other studies. Only forward paper trading is a clean test.

## Data

- NSE cash bhavcopy, EQ series, every share incl. delisted
  (`/opt/sidra-lab/cm_data/day`, 2008-01 .. 2025-06; `cm_data/val`,
  2025-07 .. 2026-11).
- Prices back-adjusted as in `trend_swing_study.py` (previous-close mismatch
  > 0.5%, or opening gap outside 0.72 .. 1.6).
- NIFTY 50 daily file (`NIFTY_day.json`).
- Dividends ignored for the strategy and NIFTY alike.
- The loader asserts that no session after the period end is read.

## Periods (each run once, ₹10 lakh fresh at the start)

| Period | Dates |
| --- | --- |
| Warm-up | 2008-01-01 .. 2009-12-31 (indicators only) |
| In-sample | 2010-01-01 .. 2020-12-31 |
| Out-of-sample | 2021-01-01 .. 2025-06-30 |
| Seen-market check | 2025-07-01 .. 2026-11-30 |

## Rules (RSX-1)

**Universe (point in time):** EQ, raw close ≥ ₹50, 252 own sessions, top 200
by 60-session median traded value (`trend_swing_study.build_universe`).

**Regime, on each close:** NIFTY above its SMA200; NIFTY SMA50 above SMA200;
more than 50% of the top 500 above their own SMA200. Three pass: ON. Two:
CAUTION. One or none: OFF.

**Entry (last session of each week, filled at the next open):** 126-session
return minus NIFTY's in the top 10% of the top 200; close > SMA50 > SMA200;
close ≥ 90% of the 252-session high; ATR(20) ≤ 4% of the close; not held, not
sold in the last 5 sessions. No entries on OFF. Rank: excess return ÷ ATR%.

**Initial stop:** fill − 2 × ATR(20), never more than 8% below the fill; a gap
through it fills at the open.

**Exits (decided on the close, sold at the next open):** regime OFF (all
positions); close below the chandelier trail (highest close since entry − 3 ×
ATR(20); 2 × in CAUTION or brake level 2+; never moves down); close below SMA50;
on a weekly close, RS percentile below 70%. No time limit.

**Sizing:** risk 0.6% of equity a trade (half in CAUTION, half again at brake
level 1); ≤ 10% of equity a position; ≤ 12 positions (6 in CAUTION); ≤ 3 new a
week (1 at brake level 1); open risk ≤ 6% of equity. No leverage. No sector cap
(no point-in-time sector table; the 2026 table would leak survivorship).

**Drawdown brake** (after-cost equity below its peak, at each close): 5% → level
1; 8% → level 2 (no new entries, tight trails); 11% → level 3 (sell the weakest
by RS until invested value ≤ 30% of equity). Steps up at once. Steps down to 0
within 4% of the peak, or to 1 after 20 ON sessions in a row while less than 8%
down.

**Costs and tax:** `trend_swing_study.leg_charges` (₹20 brokerage, STT 0.1% each
side, stamp, exchange, SEBI, GST, DP ₹21.83 a sell); slippage 10 bps a side;
STCG 20%, LTCG 12.5% above ₹1.25 lakh, paid each July. Idle cash earns 6% a year
(LIQUIDBEES), taxed as short-term; the V1 result is also shown without it.

## Variants (four; Bonferroni 98.75% intervals)

| ID | What |
| --- | --- |
| V0_T2B | T2B run by `trend_swing_study.simulate`, unchanged (engine check) |
| V1_RSX | RSX-1 as above |
| V2_RSX_NO_BRAKE | V1 without the brake |
| V3_RSX_NO_OFF | V1 without the OFF sell-all |

V1 also gets 20 seeded random-entry control portfolios (same entry days and
counts, random top-200 shares above their SMA200, V1's stops, exits, sizing and
costs).

## Pass gates (in-sample; all must hold)

1. Trades ≥ 150.
2. After-tax CAGR ≥ NIFTY + 8 points.
3. Max drawdown no worse than -18%.
4. MAR (after-tax CAGR ÷ max drawdown) ≥ 1.0.
5. At 1.5× costs, after-tax CAGR ≥ NIFTY + 5 points.
6. Monthly excess over NIFTY, month-block bootstrap 98.75% CI low > 0.
7. Excess > 0 in at least 2 of 2010-14, 2015-19, 2020.
8. (V1) Lead over random entry, 98.75% CI low > 0.

Stretch targets, reported, not gates: 32% CAGR, -15% drawdown, MAR 2.1.

**Out-of-sample and seen-market:** after-tax CAGR above NIFTY and max drawdown
no worse than -20%. Also compared by hand: CAGR at least half the in-sample one,
drawdown at most 1.3 × the in-sample one.

## Not in this script (next steps, each on Shamseer's word)

- CPCV probability of backtest overfitting, deflated Sharpe (10 trials: T1-T4,
  T2B, T4B and these four) and Monte Carlo drawdown, with
  `app.services.research_statistics` on the saved curves and trades.
- A ±20% neighbourhood check on the ATR multiples, RS lookback, risk and brake
  levels. Reported, never used to choose.
- Any change after a run is a new variant, and its result counts as in-sample.

## Results

(Appended here unchanged after each run.)
