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

### in_sample (run 22 Dec 2026 9:54 AM IST, research VM host, python3 3.12)

```
sessions 3219 2008-01-01..2020-12-31, shares 2611
==============================================================================================================
RSX-1 SWING STUDY  in_sample  Rs 1,000,000  2010-01-01..2020-12-31  no leverage  research only
==============================================================================================================
V0_T2B   in_sample   2010-01-04..2020-12-31
  after-tax CAGR 8.26% (pre-tax 8.72%; 1.5x costs 7.27%; 2x 6.86%)  vs NIFTY 8.66%
  max DD -35.7% on 2020-08-31 (NIFTY -38.4%);  MAR 0.23;  longest underwater 877 sessions
  Rs 1,000,000 -> 2,391,740 after tax; costs Rs 280,970, tax Rs 379,641
  trades 568  win 31.3%  PF 1.33  avg win +23.1% / loss -7.7%  hold 30 sessions
  exits {'RS rank': 10, 'below SMA50': 412, 'delisted': 5, 'stop': 141}
  Sharpe 0.60 Sortino 0.82 vol 16.5%  exposure avg 0.53 max 1.00  profitable months 36%
  monthly excess -0.043% [-1.283%, +1.214%]  sub-periods 2010-14 +0.510%  2015-19 -0.656%  2020 +0.255%
  years 2010:+26% 2011:-11% 2012:+6% 2013:-4% 2014:+85% 2015:-23% 2016:+7% 2017:+47% 2018:-8% 2019:-13% 2020:+23%
  [x] 1 trades >= 150  [ ] 2 after-tax CAGR >= NIFTY + 8 pts  [ ] 3 max DD no worse than -18%  [ ] 4 MAR (after-tax CAGR / max DD) >= 1.0  [ ] 5 1.5x costs: after-tax CAGR >= NIFTY + 5 pts  [ ] 6 monthly excess CI low > 0  [x] 7 excess > 0 in >= 2 of 3 sub-periods
  => FAIL
V1_RSX   in_sample   2010-01-04..2020-12-31
  after-tax CAGR 3.79% (pre-tax 3.82%; 1.5x costs 3.19%; 2x 2.28%)  vs NIFTY 8.66%
  max DD -8.7% on 2012-10-05 (NIFTY -38.4%);  MAR 0.44;  longest underwater 687 sessions
  Rs 1,000,000 -> 1,504,896 after tax; costs Rs 144,322, tax Rs 148,981
  trades 362  win 26.8%  PF 0.88  avg win +12.3% / loss -6.0%  hold 17 sessions
  exits {'RS rank': 8, 'below SMA50': 47, 'delisted': 2, 'regime OFF': 36, 'stop': 150, 'trail': 119}
  Sharpe 0.69 Sortino 0.91 vol 5.8%  exposure avg 0.14 max 0.81  profitable months 66%
  monthly excess -0.559% [-1.646%, +0.568%]  sub-periods 2010-14 -0.346%  2015-19 -0.594%  2020 -1.448%
  lead over random entry -0.57% [-2.06%, +1.05%] (n 362); control CAGR median 3.89%
  regime days {'ON': 1411, 'CAUTION': 475, 'OFF': 844}
  brake days {0: 1257, 1: 992, 2: 481}
  years 2010:+6% 2011:+3% 2012:-6% 2013:+11% 2014:+22% 2015:-0% 2016:+5% 2017:-2% 2018:+2% 2019:+2% 2020:+2%
  [x] 1 trades >= 150  [ ] 2 after-tax CAGR >= NIFTY + 8 pts  [x] 3 max DD no worse than -18%  [ ] 4 MAR (after-tax CAGR / max DD) >= 1.0  [ ] 5 1.5x costs: after-tax CAGR >= NIFTY + 5 pts  [ ] 6 monthly excess CI low > 0  [ ] 7 excess > 0 in >= 2 of 3 sub-periods  [ ] 8 lead over random entry CI low > 0
  => FAIL
  info: without cash yield CAGR -0.14%;  Rs 2L capital CAGR 2.67% DD -9.0%
V2_RSX_NO_BRAKE   in_sample   2010-01-04..2020-12-31
  after-tax CAGR 3.30% (pre-tax 3.50%; 1.5x costs 2.12%; 2x 1.55%)  vs NIFTY 8.66%
  max DD -18.0% on 2020-11-02 (NIFTY -38.4%);  MAR 0.18;  longest underwater 662 sessions
  Rs 1,000,000 -> 1,429,050 after tax; costs Rs 231,573, tax Rs 149,741
  trades 557  win 28.2%  PF 0.88  avg win +10.0% / loss -5.9%  hold 17 sessions
  exits {'RS rank': 14, 'below SMA50': 93, 'delisted': 2, 'regime OFF': 84, 'stop': 184, 'trail': 180}
  Sharpe 0.51 Sortino 0.69 vol 7.4%  exposure avg 0.25 max 1.00  profitable months 63%
  monthly excess -0.570% [-1.633%, +0.530%]  sub-periods 2010-14 -0.495%  2015-19 -0.588%  2020 -0.858%
  regime days {'ON': 1411, 'CAUTION': 475, 'OFF': 844}
  brake days {}
  years 2010:+14% 2011:-0% 2012:-10% 2013:+2% 2014:+21% 2015:-5% 2016:+6% 2017:+17% 2018:-6% 2019:-4% 2020:+9%
  [x] 1 trades >= 150  [ ] 2 after-tax CAGR >= NIFTY + 8 pts  [ ] 3 max DD no worse than -18%  [ ] 4 MAR (after-tax CAGR / max DD) >= 1.0  [ ] 5 1.5x costs: after-tax CAGR >= NIFTY + 5 pts  [ ] 6 monthly excess CI low > 0  [ ] 7 excess > 0 in >= 2 of 3 sub-periods
  => FAIL
V3_RSX_NO_OFF   in_sample   2010-01-04..2020-12-31
  after-tax CAGR 3.02% (pre-tax 3.05%; 1.5x costs 2.71%; 2x 3.10%)  vs NIFTY 8.66%
  max DD -8.6% on 2017-07-26 (NIFTY -38.4%);  MAR 0.35;  longest underwater 1041 sessions
  Rs 1,000,000 -> 1,386,784 after tax; costs Rs 142,339, tax Rs 118,440
  trades 393  win 26.7%  PF 0.81  avg win +13.2% / loss -6.0%  hold 18 sessions
  exits {'RS rank': 8, 'below SMA50': 54, 'delisted': 3, 'stop': 179, 'trail': 149}
  Sharpe 0.59 Sortino 0.78 vol 5.5%  exposure avg 0.15 max 0.75  profitable months 66%
  monthly excess -0.623% [-1.698%, +0.462%]  sub-periods 2010-14 -0.454%  2015-19 -0.608%  2020 -1.549%
  regime days {'ON': 1411, 'CAUTION': 475, 'OFF': 844}
  brake days {0: 1169, 1: 1362, 2: 199}
  years 2010:+6% 2011:+3% 2012:-4% 2013:+3% 2014:+21% 2015:-2% 2016:+7% 2017:-1% 2018:+2% 2019:-0% 2020:+1%
  [x] 1 trades >= 150  [ ] 2 after-tax CAGR >= NIFTY + 8 pts  [x] 3 max DD no worse than -18%  [ ] 4 MAR (after-tax CAGR / max DD) >= 1.0  [ ] 5 1.5x costs: after-tax CAGR >= NIFTY + 5 pts  [ ] 6 monthly excess CI low > 0  [ ] 7 excess > 0 in >= 2 of 3 sub-periods
  => FAIL
NIFTY 50 buy-and-hold: after-tax CAGR 8.66%  max DD -38.4% on 2020-03-23
==============================================================================================================
```

### out_of_sample (run 22 Dec 2026 ~10:30 AM IST, same machine)

```
sessions 4333 2008-01-01..2025-06-30, shares 3586
==============================================================================================================
RSX-1 SWING STUDY  out_of_sample  Rs 1,000,000  2021-01-01..2025-06-30  no leverage  research only
==============================================================================================================
V0_T2B   out_of_sample   2021-01-01..2025-06-30
  after-tax CAGR 26.41% (pre-tax 28.62%; 1.5x costs 26.82%; 2x 26.26%)  vs NIFTY 13.05%
  max DD -27.6% on 2023-04-12 (NIFTY -17.2%);  MAR 0.96;  longest underwater 300 sessions
  Rs 1,000,000 -> 2,865,641 after tax; costs Rs 170,202, tax Rs 214,441
  trades 284  win 39.4%  PF 2.03  avg win +28.5% / loss -7.9%  hold 35 sessions
  exits {'RS rank': 8, 'below SMA50': 202, 'delisted': 4, 'stop': 70}
  Sharpe 1.28 Sortino 1.72 vol 21.9%  exposure avg 0.75 max 1.04  profitable months 61%
  monthly excess +1.140% [-0.918%, +3.279%]  sub-periods 
  years 2021:+67% 2022:-1% 2023:+58% 2024:+23% 2025:-4%
  [x] after-tax CAGR above NIFTY  [ ] max DD no worse than -20%
  => FAIL
V1_RSX   out_of_sample   2021-01-01..2025-06-30
  after-tax CAGR 12.02% (pre-tax 12.71%; 1.5x costs 11.49%; 2x 10.19%)  vs NIFTY 13.05%
  max DD -8.3% on 2022-07-01 (NIFTY -17.2%);  MAR 1.44;  longest underwater 423 sessions
  Rs 1,000,000 -> 1,665,183 after tax; costs Rs 81,994, tax Rs 122,549
  trades 165  win 35.2%  PF 2.01  avg win +20.0% / loss -5.8%  hold 20 sessions
  exits {'RS rank': 1, 'below SMA50': 31, 'delisted': 2, 'regime OFF': 14, 'stop': 60, 'trail': 57}
  Sharpe 1.56 Sortino 2.17 vol 8.0%  exposure avg 0.22 max 0.80  profitable months 76%
  monthly excess -0.153% [-1.389%, +1.066%]  sub-periods 
  lead over random entry +3.06% [-0.14%, +7.63%] (n 165); control CAGR median 5.56%
  regime days {'ON': 816, 'CAUTION': 109, 'OFF': 189}
  brake days {0: 758, 1: 268, 2: 88}
  years 2021:+35% 2022:-5% 2023:+21% 2024:+9% 2025:+1%
  [ ] after-tax CAGR above NIFTY  [x] max DD no worse than -20%
  => FAIL
  info: without cash yield CAGR 4.43%;  Rs 2L capital CAGR 11.35% DD -9.6%
V2_RSX_NO_BRAKE   out_of_sample   2021-01-01..2025-06-30
  after-tax CAGR 10.71% (pre-tax 11.42%; 1.5x costs 9.92%; 2x 9.09%)  vs NIFTY 13.05%
  max DD -15.0% on 2023-03-13 (NIFTY -17.2%);  MAR 0.72;  longest underwater 447 sessions
  Rs 1,000,000 -> 1,579,201 after tax; costs Rs 112,413, tax Rs 108,947
  trades 218  win 33.9%  PF 1.61  avg win +16.5% / loss -5.4%  hold 19 sessions
  exits {'RS rank': 2, 'below SMA50': 43, 'delisted': 2, 'regime OFF': 22, 'stop': 75, 'trail': 74}
  Sharpe 1.24 Sortino 1.70 vol 9.3%  exposure avg 0.29 max 0.91  profitable months 69%
  monthly excess -0.235% [-1.540%, +1.010%]  sub-periods 
  regime days {'ON': 816, 'CAUTION': 109, 'OFF': 189}
  brake days {}
  years 2021:+35% 2022:-6% 2023:+14% 2024:+10% 2025:+1%
  [ ] after-tax CAGR above NIFTY  [x] max DD no worse than -20%
  => FAIL
V3_RSX_NO_OFF   out_of_sample   2021-01-01..2025-06-30
  after-tax CAGR 12.48% (pre-tax 13.30%; 1.5x costs 10.91%; 2x 11.14%)  vs NIFTY 13.05%
  max DD -8.4% on 2022-07-01 (NIFTY -17.2%);  MAR 1.49;  longest underwater 424 sessions
  Rs 1,000,000 -> 1,696,512 after tax; costs Rs 78,751, tax Rs 120,601
  trades 160  win 33.8%  PF 2.06  avg win +21.6% / loss -5.3%  hold 21 sessions
  exits {'RS rank': 1, 'below SMA50': 33, 'delisted': 2, 'stop': 57, 'trail': 67}
  Sharpe 1.60 Sortino 2.23 vol 8.2%  exposure avg 0.22 max 0.85  profitable months 76%
  monthly excess -0.108% [-1.353%, +1.098%]  sub-periods 
  regime days {'ON': 816, 'CAUTION': 109, 'OFF': 189}
  brake days {0: 752, 1: 274, 2: 88}
  years 2021:+35% 2022:-5% 2023:+20% 2024:+10% 2025:+3%
  [ ] after-tax CAGR above NIFTY  [x] max DD no worse than -20%
  => FAIL
NIFTY 50 buy-and-hold: after-tax CAGR 13.05%  max DD -17.2% on 2022-06-17
==============================================================================================================
```

In-sample: all four variants FAIL the pre-registered gates. Out-of-sample was run on Shamseer's explicit request after that; all four FAIL its gates too (V1-V3 below NIFTY; V0 drawdown -27.6%). seen_market not run.
