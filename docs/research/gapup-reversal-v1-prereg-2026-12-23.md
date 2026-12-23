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
