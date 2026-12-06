# Top movers study: pre-registration (7 Dec 2026)

Written before any one-minute bar of the liquid-NSE dataset was read. It changes only by a dated
amendment at the end of this file, and an amendment never touches the holdout.

## Question

Shamseer watches the day's "Leaders / Laggards" lists: shares up or down 4-7% by the close. Those
lists are known only after the close. The question for a strategy is narrower:

> At 9:30 AM, using only what is known then, can the day's big movers be picked out, and does
> trading them (with them or against them) earn more than its costs?

## Data

- Dataset `liquid-nse-1m-2023`: Upstox one-minute bars, 1 Dec 2022 to 30 Nov 2026, for the 1,182
  shares in `app/data/liquid_nse_2023_2026.csv`, plus NIFTY 50.
- Universe on each day d, point in time: NSE EQ shares (no ETFs) whose median daily traded value over
  the 20 sessions before d is at least Rs 20 crore and ranks in the top 500 (NSE bhavcopy, copied to
  `research_data/reference/bhavcopy`). A share's bars are used only on days it is eligible.
- Bars are Upstox's, split/bonus adjusted. A day with |gap| of 15% or more is dropped (a corporate
  action or a circuit, either way not tradeable).

## Features at 9:30 (from bars 9:15-9:29 only)

- `r15` = close of the 9:29 bar / previous session's close - 1 (gap included).
- `relvol` = volume 9:15-9:29 / median of the same window over the share's previous 20 sessions
  (at least 10 of them).
- `score` = |r15| x min(relvol, 10).
- Candidate: eligible, previous close >= Rs 50, relvol >= 2, |r15| >= 1.5%, |gap| < 15%, at least 10 of
  the 15 opening bars present. Per day the 5 highest scores are taken. Direction d = sign(r15).

## Variants (five, fixed)

All exit at the 15:15 bar's open at the latest. R = |entry - stop|. A trade is skipped when R is
under 0.3% or over 5% of the entry. If a bar touches both the stop and the target, the stop counts.
A stop gapped through fills at the bar's open.

| Id | Entry | Direction | Stop | Target |
|---|---|---|---|---|
| CONT_MKT | 9:30 bar's open | d | other end of the 9:15-9:29 range | 2R |
| CONT_HOLD | 9:30 bar's open | d | other end of the 9:15-9:29 range | none (15:15) |
| CONT_ORB | break of the 9:15-9:29 range in direction d, 9:30-10:59, at the range edge or the bar's open if gapped | d | other end of the range | 2R |
| FADE_MKT | 9:30 bar's open | -d | the 9:15-9:29 extreme in direction d | 2R |
| FADE_BREAK | break of the range against d, 9:30-10:59 | -d | the 9:15-9:29 extreme in direction d | 2R |

A day locked at a circuit (|gap| >= 9.5% and the entry bar's high equals its low) gives no entry.

## Costs

Round trip 0.14% of the entry price (the live measurement of 29 Nov 2026: brokerage, STT, charges
and slippage), charged in R: cost_R = 0.0014 x entry / R. Also reported at 1.5x and 2x.

## Periods

- Warm-up: December 2022 (relative volume and eligibility history only).
- **Selection**: 2 Jan 2023 to 31 Dec 2025.
- **Holdout**: 1 Jan 2026 to 30 Nov 2026. Sealed: the selection job never reads a holdout bar's outcome.

## Decision rules

1. Selection picks the variant with the highest mean net R. It qualifies only if all of these hold:
   - at least 300 trades;
   - t = mean / SE of at least 2.58 (five variants: 0.05 / 5, two-sided);
   - mean net R still above zero at 1.5x costs;
   - mean net R above zero in at least 2 of the 3 calendar years.
2. If no variant qualifies, the study FAILS at selection. The holdout stays sealed and unspent.
3. If one qualifies, the holdout is scored once, for that variant only. PASS needs:
   - at least 100 trades;
   - mean net R above zero with t of at least 1.96;
   - mean net R above zero at 1.5x costs.
4. PASS is evidence for a forward paper desk (Research Lab › Forward tests), not for live money.
   Live needs 100 forward trades that pass the same test, and Shamseer's decision.

## Also reported (descriptive, no decision)

- How many of each day's actual top 10 movers (|close / previous close - 1|, eligible shares) were
  in the 9:30 top 5, against the rate random picks would get. Direction hit rate: sign(r15) against the
  sign of the day's move.
- Per variant: long against short, by year, by score tercile, win rate, average holding.
