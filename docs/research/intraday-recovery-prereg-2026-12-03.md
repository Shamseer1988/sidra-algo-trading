# Intraday Recovery study: pre-registration

Written 3 December 2026, before any data for it was fetched or looked at.

## Question

Shamseer saw Upstox's "Bullish > Intraday Recovery" list (shares that have
moved up strongly from their intraday low; screenshot 3 Dec, 11:08 AM: KITEX
+19.6%, MARSONS +14.2%, HAPPSTMNDS +9.4% ...). Does buying such shares at a
fixed time of day, with a stop at the day's low, make money after costs, and
more than buying ordinary shares at the same moment?

Prior: low. Thirteen related intraday momentum families failed here (Stocks in
Play, ORB + RVOL, gap-and-go, afternoon trend, NR7): signals beat random by
0.01-0.09R while costs were 0.09-0.11R. Small caps add wider spreads and
price-band (circuit) risk.

## Data

- **Universe, each day:** NSE EQ shares in the top 500 by 60-session median
  traded value (from the bhavcopies, survivorship-free), closing price the day
  before ≥ ₹50, at least 60 sessions of history.
- **Intraday prices:** Upstox public 5-minute candles, 2022-01 .. 2026-11, for
  every share that enters that top 500 at any month-end. Shares delisted
  before the download cannot be fetched; the bias this leaves is reported
  (how many universe share-days lack intraday data).
- **Selection period:** 2022-04-01 .. 2025-06-30, split into 2022-04..2023-06,
  2023-07..2024-06, 2024-07..2025-06.
- **Validation:** 2025-07-01 .. 2026-11-26, run once, only if selection
  passes. For shares outside NIFTY 200 these prices have never been seen; for
  NIFTY 200 shares they have (earlier holdout runs), so it is a partly-seen
  check.

## The rule

Evaluated on the close of the 5-minute bar ending at the check time T.

- `low_T` = lowest low from 09:15 to T; `recovery = close_T / low_T - 1`;
  `change = close_T / prev_close - 1`; `vwap_T` from 09:15.
- **Signal** when all hold:
  1. recovery ≥ 3%;
  2. change ≥ +1% (it has recovered past yesterday's close);
  3. close_T > vwap_T;
  4. the day's low was set at least 30 minutes before T;
  5. not near a price band: the day's high so far is not within 1% of
     prev_close × (1 ± b) for b in 5%, 10%, 20% (a share that can lock at its
     circuit cannot be traded safely).
- **Rank** by recovery, highest first; take at most the **top 3** a day.
- **Entry** at the open of the next 5-minute bar.
- **Stop** at `low_T` minus 0.1%. Skip the trade if that is more than 5% below
  entry. A bar opening through the stop fills at its open.
- **Exit** at 15:00 (the open of the 15:00 bar), or the stop. No target.
- **Risk** 1R = entry - stop; results are reported in R and in rupees at
  ₹500 risk a trade (₹1 lakh capital, 0.5%).

**Variants (the only ones):** check time T = 10:30, 11:00, 11:30. Three
candidates, so Bonferroni intervals are 98.33%.

## Costs

Intraday charges as in the earlier studies (measured live: about 14 bps a
round trip, `live-cost-measurement`). Slippage on top: 2 bps each side for
universe ranks 1-200, 8 bps each side for ranks 201-500. Also run at 1.5x
costs.

## Control

For every signal day and time, 20 random draws from the universe shares with
change > 0 at T that do not signal, the same number as the rule took, with the
same stop, exit and costs. The lead is the rule's mean R minus the control's.

## Pass (all must hold, per variant)

1. at least 300 trades in selection;
2. mean net R > 0, month-block bootstrap 98.33% CI low > 0;
3. lead over the control: CI low > 0;
4. mean net R > 0 in at least 2 of the 3 sub-periods;
5. at 1.5x costs, mean net R > 0.

PROMISING if only check 2 or 3 fails by its interval. Anything else FAIL.

If a variant passes: validation once; then forward paper with the app's paper
engine (whose fills match live within 0.02R on 77 paired trades, 3 Dec), and
live only after 100 paper trades with mean - 2 SE > 0.

## What will not be done

No other thresholds, times, stops or exits will be tried on the selection
period. If all three fail, the idea is closed.
