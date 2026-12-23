# SIDRA Gap-Up Reversal v1: pre-registration (23 Dec 2026)

Research only. No merge, deploy, order or settings change. Committed before any result of this study.

## What is already known
The core rule (gap-up 1%+, red first 5-minute candle, 5x same-time volume, 1-minute close below its low, stop at
its high) already runs on PAPER as `gap-fade-5m-v1`. It was backtested on this same data: +0.069R net a trade at
2 bps slippage, about +0.017R at 8 bps. So this is **seen data**: a pass here is not out-of-sample evidence. The
study asks whether the *new* parts help. June-November 2026 files stay sealed and are not read.

## Data and common rules
- `liquid-nse-1m-2023`, January 2023 to May 2026. Universe: top 500 by 20-day mean traded value, point in time,
  among the shares in that set. The set was chosen from recently liquid shares, so survivorship bias remains.
- Previous close >= Rs 50; open >= +1% over the last 1-minute close of the previous session; first candle red;
  its volume >= 5x the mean of the same five minutes over 20 sessions.
- Signal: first completed 1-minute close below the first candle's low, closing by 12:15. Fill: next minute's open.
  Skip if that is at or above the stop. Stop: first candle's high; both touched in a minute counts as the stop.
- Risk Rs 750, at most Rs 1 lakh a position and 2% of the first candle's volume. 3 trades a day, one per share.
- Costs: Upstox intraday charges, 2 bps slippage a side, 5 bps more on stops.
- Band rule: the app's (first candle within 1% of a 5/10/20% level). Real daily limits are not in the data.

## R0: the rule running on paper today
Target 1.5R, out 15:00, first come. Must reproduce the earlier replay: 904 trades, +0.069R. Otherwise stop.

## V1: the proposal
R0 plus all of:
1. **Ranking.** Score at 09:20, using only what is known then. Only the day's five best scores may trade; first come
   among them, at most three. Weights as given, spread left out (no history) and the rest rescaled from 90 to 100:
   relative volume 25 (log scale, 5x = 0, 20x = 1); candle strength 20 (body / range); gap 15 (1% = 0, 5% = 1);
   liquidity 15 (rank in the 500); market 10 (NIFTY's own first 5 minutes red = 1); risk/reward 5 (candle range
   0.8-2.5% of price = 1, falling to 0 at 0.4% and 5%).
2. **No chasing.** Skip if the fill is more than 0.5% below the first candle's low.
3. **Pause.** No new entry that day once the last two closed trades both lost.
4. **Out at 15:10.**

V1-2R is the same with a 2R target. The daily loss lock (Rs 2,250) equals three full losses, so at three trades a
day it cannot act before the third trade; it is not simulated.

## Gates (V1 and V1-2R)
1. At least 300 trades. 2. Net mean R > 0 with the month-block bootstrap 97.5% interval (two variants) above 0.
3. Net >= 0 in each of 2023, 2024, 2025, 2026. 4. Net > 0 at 1.5x costs (charges and slippage).
5. Net >= 0 at 8 bps slippage.
6. Better than R0: mean monthly rupee difference > 0 with its 95% interval above 0.
All needed for PASS. Gates 1-5 alone would mean "as good as what already runs", not a reason for a new module.

## Information only, no gate, not for picking
- Each change alone on R0: ranking (top 5, top 3), slippage cap 0.25 / 0.5 / 1.0%, pause, one per industry (today's
  Nifty 500 industries), out 15:10, target 2R, band rule off, band taken from the share's own 250-day moves
  (2/5/10/20%, or none).
- Does the score work? On every R0 signal without the daily cap: thirds by score, rank correlation of the score and
  of each part with net R, and weights fitted on 2023-24 then tried on 2025-26.

---

## Results (23 Dec 2026)

Run once from 76b579a. R0 reproduced (904 trades, +0.069R). 9 rule tests passed.

**V1 FAILS 5/6: it works about as well as the rule already on paper, not better. V1-2R FAILS 3/6.** The sealed
June-November 2026 files were not read.

| Rule | Trades | Win | Net R | CI | 1.5x costs | 8 bps | Rs a year | Max DD Rs | Rs a month against R0 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| R0 app rule today | 904 | 54.2% | +0.069 | +0.019 to +0.115 | +0.035 | +0.017 | +13,106 | 11,310 | - |
| R0 + rank top 5 | 904 | 54.1% | +0.066 | +0.016 to +0.112 | +0.032 | +0.015 | +12,577 | 11,310 | -44 (-170 to +92) |
| R0 + rank top 3 | 862 | 53.8% | +0.059 | +0.012 to +0.104 | +0.026 | +0.009 | +10,721 | 11,491 | -199 (-496 to +76) |
| R0 + no chase 0.25% | 657 | 54.9% | +0.089 | +0.028 to +0.146 | +0.052 | +0.033 | +12,281 | 8,204 | -69 (-440 to +278) |
| R0 + no chase 0.5% | 839 | 54.9% | +0.078 | +0.028 to +0.126 | +0.043 | +0.025 | +13,866 | 9,103 | +63 (-140 to +287) |
| R0 + no chase 1.0% | 892 | 54.4% | +0.072 | +0.023 to +0.118 | +0.038 | +0.020 | +13,614 | 11,310 | +42 (-93 to +176) |
| R0 + pause after 2 losses | 903 | 54.2% | +0.068 | +0.019 to +0.115 | +0.035 | +0.017 | +13,046 | 11,516 | -5 (-15 to +0) |
| R0 + one per industry | 883 | 54.2% | +0.070 | +0.021 to +0.117 | +0.037 | +0.019 | +13,156 | 11,620 | +4 (-142 to +141) |
| R0 + out 15:10 | 904 | 52.5% | +0.061 | +0.008 to +0.111 | +0.028 | +0.010 | +11,639 | 14,126 | -122 (-253 to +11) |
| R0 + target 2R | 904 | 53.7% | +0.062 | +0.017 to +0.105 | +0.029 | +0.011 | +11,775 | 12,079 | -111 (-323 to +91) |
| R0 + band rule off | 1252 | 54.2% | +0.036 | -0.011 to +0.082 | +0.005 | -0.011 | +9,629 | 13,001 | -290 (-911 to +360) |
| R0 + band from own moves | 1240 | 54.1% | +0.039 | -0.008 to +0.085 | +0.008 | -0.008 | +10,193 | 12,838 | -243 (-850 to +379) |
| V1 proposal | 834 | 52.6% | +0.060 | +0.001 to +0.117 | +0.026 | +0.008 | +10,676 | 11,893 | -203 (-456 to +51) |
| V1-2R | 834 | 52.0% | +0.049 | -0.007 to +0.100 | +0.015 | -0.004 | +8,594 | 12,558 | -376 (-750 to -9) |

CI is 95%, but 97.5% for V1 and V1-2R.

**Reading.**
- There is little to rank: 1,360 setups at 09:20 in 41 months, 16 days with more than five, and the cap of three drops only 92 of 996 signals.
- The score does not predict the result: rank correlation -0.014 (about 0.062 is needed at 5%). Thirds from low to high score: +0.044, +0.132, +0.021R. Relative volume, the heaviest weight, correlates slightly negatively (-0.061).
- Liquidity (+0.091) and a normal candle range (+0.066) pass that line, but these are two of seven looks on seen data. A hypothesis, no more.
- The pause after two losses changed one trade in 904. The daily loss lock cannot act before the third trade.
- Out at 15:10 and the 2R target were each slightly worse than 15:00 and 1.5R; neither difference is significant.
- The 0.5% no-chase cap was the only new control with a hint of help (+Rs 63 a month, DD 9,103 against 11,310), inside noise.
- Removing or narrowing the band rule did not help. The earlier `band_study.py` own-band figure (+0.022R, 986 trades) was affected by a bug: with under 250 days of history it compared each close with itself and assumed a 2% band. Here it is +0.039R on 1,240 trades, still below the app's rule.
- At 2x costs every version is near zero. Spread was not tested: there is no historical spread data.
