# Results-day study: pre-registration (1 Dec 2026, written before any price was looked at)

Written and committed before `apps/api/scripts/results_day_study.py` was first run.
Every rule below is fixed; a failed rule is not re-tuned under the same name.

## Question

Does the quarterly-results catalyst give NIFTY 200 stocks an intraday (or short
swing) move large enough to beat costs, and does it beat the same rule on
ordinary days of the same stock?

## Data

- Results calendar: NSE "Corporate Filings > Financial Results", Equity, Quarterly,
  01-01-2022 .. 30-06-2025, downloaded 1 Dec 2026 from the NSE website
  (`CF-FR-equities-01-01-2022-to-30-06-2025.csv`, 43,233 rows). The column used is
  "Exchange Dissemination Time", the moment the market could see the result.
- Company names are matched to NIFTY 200 symbols (`apps/api/app/data/nifty200.csv`)
  after normalising case, punctuation and "Limited/Ltd". Unmatched names are
  dropped and counted in the report.
- Prices: NIFTY 200 5-minute candles on the research VM, selection period
  2022-04-01 .. 2025-06-30. **Holdout from 2025-07-01 stays sealed.**

## Event definition

- One event per (company, period ended): the earliest dissemination time across
  its standalone/consolidated filings.
- Added before the first run (data hygiene, no prices seen): a filing more than
  75 days after its period end is dropped. The calendar contains late re-filings
  of old quarters, which are not news. (Results are due within 45 days, 60 for Q4.)
- Released before 09:15 on a trading day -> reaction session is that day.
  Released after 15:30 -> reaction session is the next trading session.
  Released during 09:15-15:30 -> excluded from E1-E3 (no clean open), kept for E4.
- An event whose reaction session is missing from the price data is dropped.

## The four rules (one fixed rule each)

Costs, exits and stop handling are those of `edge_scan.py` (live intraday charge
schedule at Rs 250 risk plus 2 bps slippage a side; flat at 15:00; stop checked
first; gap-through fills at the open). Stops are floored at 0.8% and skipped above
4% (results days are wider than ordinary days).

**E1 Results-day ORB.** Opening range 09:15-09:30. First 5-minute close beyond it
between 09:30 and 11:30; enter at the next bar's open in that direction; stop at
the other side of the range; exit at 15:00.

**E2 Results-day gap-and-go.** |gap| = |09:15 open / previous close - 1| >= 2%, and
the 09:15-09:30 range closes in the gap's direction (09:25 bar close beyond the
09:15 open). Enter at the 09:30 open with the gap; stop at the opposite end of the
09:15-09:30 range; exit at 15:00.

**E3 Results-day gap fade.** |gap| >= 2% and the 09:25 bar closes back against the
gap (beyond the 09:15 open). Enter at the 09:30 open against the gap; stop at the
09:15-09:30 extreme on the gap side; exit at 15:00.

**E4 Post-results drift (swing, delivery).** On the reaction session, if
|close / previous close - 1| >= 3%, buy (or, for information only, sell) at that
session's close and exit at the close 5 trading sessions later. Scored in bps net
of equity delivery costs at Rs 50,000 notional (brokerage Rs 20 an order, STT 0.1%
each side, stamp 0.015% on the buy, exchange and SEBI fees, GST, DP charge about
Rs 21.83 on the sell, 2 bps slippage a side). Shorts cannot be held overnight in
cash equity, so the pass is judged on the long side only.

## Baseline

The same rule mechanics on the same stock, on 5 random sessions within +-60
sessions that are not reaction sessions (entry at the same bar, same side, same
stop %, same exit). For E4: the same stock, same side, a random non-event close.

## Pass rule (four trials, Bonferroni: 98.75% intervals)

The same six checks as the edge scan: n >= 100; mean net > 0 with CI low > 0;
lead over the baseline with CI low > 0; PF >= 1.1; mean > 0 at 1.5x costs;
positive in >= 2 of FY23, FY24, Apr 24-Jun 25.

A pass earns one untuned run on the holdout (results calendar Jul 2025 onward,
downloaded then), then paper trading.
