# Edge scan: pre-registration (1 Dec 2026, written before any result was seen)

Written and committed before `apps/api/scripts/edge_scan.py` was first run on
real data. Every rule, parameter and pass criterion below is fixed. A rule that
fails stays failed; it is not re-tuned and re-run under the same name.

## Why this scan, and what the earlier studies already ruled out

- `setup_study.py` (1 Dec, watchlist 33, 1-minute): GAP_RVOL, ORB_RVOL,
  SECTOR_LEADER and RS_PULLBACK all failed out of sample. ORB_RVOL beat a
  random entry by +0.09R (CI low +0.03) but was flat net (-0.006R): gross
  +0.088R, cost 0.097R. Its walk-forward chose the hold-to-close exit 8 times in 9.
- `study200.py` (29 Nov, NIFTY 200, 5-minute): plain ORB, morning momentum,
  gap fade and reversal, all failed.
- Diagnosis common to all of them: a round trip costs about 14.6 bps, and the
  move these 1-minute morning entries capture is 0-12 bps gross. Every family
  below therefore holds to the end of the session (or uses a cheaper
  instrument), which is the only way the captured move can exceed the cost.

## Data and period

- NIFTY 200 5-minute candles, `/opt/sidra-lab/data/5m` on the research VM
  (current constituents, so survivorship bias toward stocks that did well).
- Selection period 2022-04-01 .. 2025-06-30 (warm-up from 2022-01-03).
- **Holdout 2025-07-01 onwards stays sealed**: dropped at load and asserted
  absent. Only the single best family that passes here may be run on it, once,
  unchanged.

## Common rules

- Bars are 5 minutes, index 0 = 09:15. Flat at the close of the 14:55 bar (15:00),
  matching the live rule. Exception: I1, see below.
- Daily features use prior sessions only: previous close/high/low, Wilder ATR14
  of daily true range, NR7, and average opening volumes.
- Costs: the live intraday charge schedule (`setup_study.round_trip_charges`) at
  Rs 250 risk, plus 2 bps slippage a side. R is net of costs unless labelled gross.
- Stop is checked before anything else; a bar that opens through the stop fills
  at its open. For stop-order entries, if the entry bar also touches the stop,
  the trade counts as stopped (pessimistic).
- Random baseline: same share, same entry bar, same side, same stop %, same exit,
  on 5 random other sessions within +-60 sessions, entered at that bar's open.

## The five families (one fixed rule each, no parameter grid)

**S1 ORB_RVOL hold-to-close (confirmatory).** The setup_study rule, exit CLOSE,
on the NIFTY 200 shares **not** in watchlist 33 (an independent sample).
Opening range = 09:15-09:30. RVOL15 = first-15-minute volume / mean of the prior
20 sessions (minimum 10) >= 2.0. First 5-minute close beyond the range between
09:30 and 11:30; entry at the next bar's open; stop at the other side of the
range, floored at 0.8%, skipped above 3%.

**S2 Stocks-in-Play ORB** (Zarattini, Barbon & Aziz 2024, SSRN 4729284).
RVOL5 = first 5-minute volume / mean of the prior 14 sessions' first 5-minute
volume (minimum 10). Price >= Rs 50 and RVOL5 >= 1.0. Each day, the 20 highest
RVOL5. Direction = colour of the first 5-minute candle (doji skipped). Stop-entry
at that candle's high (long) or low (short), any time up to the 14:55 bar.
Stop = 10% of ATR14 from the entry price, floored at 0.2% of price. Exit at 15:00.

**S3 Afternoon trend continuation** (stock-level form of Gao et al. 2018 intraday
momentum). At 13:00, score = (12:55 bar close / today's open - 1) / (ATR14 / prev
close). Long the 3 highest scores >= +1.0, short the 3 lowest <= -1.0. Entry at
the 13:00 bar's open; stop 0.5 x ATR14 (floor 0.8%, skip above 3%); exit at 15:00.

**S4 NR7 breakout.** Previous session's range is the smallest of its last 7.
First 5-minute close above the previous high (long) or below the previous low
(short) between 09:30 and 13:00; entry at the next bar's open; stop 0.5 x ATR14
(floor 0.8%, skip above 3%); exit at 15:00.

**I1 NIFTY market intraday momentum** (Gao, Han, Li & Zhou, JFE 2018). Signal =
NIFTY return from the previous close to the 09:40 bar's close (first half hour).
Trade in that direction from the 14:45 bar's open to the 15:10 bar's close. This
exit is after 15:00, so it would need a settings change; it is tested because the
published effect lives in the last half hour. Scored in bps against (a) NIFTYBEES
intraday cost (equity schedule, 1 bps slippage a side), which decides pass/fail,
and (b) NIFTY futures cost, for information only (a futures lot does not fit
Rs 50,000). Baseline: random direction on the same day.

## Pass rule (each family; five trials, so Bonferroni: 99% intervals)

1. At least 100 trades.
2. Mean net R > 0, with the 99% day-block bootstrap CI low > 0.
3. Lead over the random baseline > 0, with its 99% CI low > 0.
4. Profit factor >= 1.1.
5. Mean net R still > 0 at 1.5x costs.
6. Positive in at least 2 of the 3 periods FY23 (Apr 22-Mar 23), FY24, and Apr 24-Jun 25.

For I1, read "R" as net bps.

A pass earns the sealed holdout, once, and then paper trading. It is not a reason
to trade real money. If nothing passes, the conclusion is that on this cost base
no simple intraday rule tested so far has an edge, and the research should move
to cheaper instruments or longer holding periods.
