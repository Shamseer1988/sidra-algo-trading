# Holdout tests: pre-registration (1 Dec 2026, before any holdout data was loaded)

Shamseer approved spending the sealed holdout (2025-07-01 onwards) once, on two
rules, unchanged. This file fixes what is run and what counts as a pass, before
any holdout price or results date is loaded. After this run the holdout is spent:
neither rule may be re-tuned and re-tested on it.

## H1: E1 results-day ORB (from results-day-prereg-2026-12-01.md, unchanged)

- Rule, costs, stops (floor 0.8%, skip above 4%), exits, event definition
  (including the 75-day late-filing filter), name matching and baseline: exactly
  as in `results_day_study.py` at commit efc5844.
- Results calendar: NSE Financial Results, Equity, Quarterly, dissemination
  01-07-2025 .. 30-11-2026, downloaded 1 Dec 2026 through the NSE web page.
- Amendment, made before any holdout price was loaded: the Financial Results page
  holds only 95 rows for this range, because NSE moved quarterly results to
  "Integrated Filing - Financials" in 2025. The holdout calendar is therefore the
  Integrated Filing - Financials CSV (31,653 rows, downloaded 1 Dec 2026), joined
  with those 95 rows. Only "Original" submissions count (revisions are not news);
  the SYMBOL column is used directly; earliest "Exchange Dissemination Time" per
  (symbol, quarter end); the same 75-day late-filing filter. Side effect noted:
  the selection calendar also lacks the May 2025 results season for the same reason.
- Prices: NIFTY 200 5-minute candles, 2025-07-01 .. 2026-11-26 (the last day held).
  Warm-up sessions before 2025-07-01 are loaded only for previous-close lookups.
- Selection-period result: 897 trades, +0.061R, lead +0.121R.

Single test, so 95% intervals (session-block bootstrap).

- **PASS**: n >= 100, mean net R > 0 with 95% CI low > 0, lead over ordinary days
  with 95% CI low > 0, PF >= 1.1, mean > 0 at 1.5x costs.
- **CONSISTENT** (paper only, not live): mean net R > 0 and lead CI low > 0, but the
  net CI includes 0. Expected with about 400 trades even if the true edge equals
  the selection estimate (standard error about 0.05R).
- **FAIL**: anything else.

## H2: turn of month on NIFTY 50 / NIFTYBEES (from r1b_niftybees.py, unchanged)

- Rule: long from the close of the 4th-last trading day of a month to the close of
  the 3rd trading day of the next month.
- Prices: NIFTY 50 index daily closes taken from the 5-minute file (last bar of each
  session), 2025-06-01 .. 2026-11-26. Trades whose entry is on or after 2025-07-01
  and whose exit is in the data (about 16 trades). The index stands in for
  NIFTYBEES; tracking error over 7 days is a few bps.
- Costs: the r1b delivery cost function (Rs 50,000, DP charge, ETF STT 0.001%,
  1 tick slippage a side), at a NIFTYBEES price of index / 92.5.
- Selection-period result: 173 trades, +49 bp net, t 2.73.

About 16 trades cannot prove anything on their own; this checks the effect has
not vanished.

- **CONSISTENT**: mean net > 0 and at least half the trades positive.
- **FAIL**: mean net <= 0.
- Also reported: the pooled 2011-2026 t-statistic, for information.
