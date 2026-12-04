# Gap Fade study (Trade Talks baskets): selection results (4 December 2026)

Pre-registration: `gap-fade-prereg-2026-12-04.md` (amendments A1-A3, all before
the run). Script: `apps/api/scripts/gap_fade_study.py` (626cc17). Run once on
the research VM, selection period 2022-04-01 .. 2025-06-30. Full output:
`gap-fade-selection-2026-12-04.txt`.

## Verdict: all four variants FAIL. The validation period stays unopened.

| Variant | Trades | Mean net R | 98.75% CI | Gross R | Cost R | Lead net (CI) | 1.5x costs | Win | ₹1 lakh CAGR / max DD |
|---|---|---|---|---|---|---|---|---|---|
| A Gap-up fade 2R (their basket) | 781 | +0.064 | [−0.010, +0.134] | +0.170 | 0.106 | +0.087 [−0.003, +0.171] | +0.011 | 54.4% | +10.2% / −9.6% |
| B Gap-up fade 1.5R | 781 | +0.052 | [−0.021, +0.117] | +0.159 | 0.106 | +0.083 [−0.010, +0.169] | −0.001 | 54.8% | +8.5% / −8.6% |
| C Gap-down continuation | 243 | −0.008 | [−0.170, +0.162] | +0.076 | 0.084 | +0.058 [−0.173, +0.278] | −0.050 | 46.9% | −0.4% / −14.1% |
| D Combo | 1,016 | +0.048 | [−0.020, +0.114] | +0.149 | 0.101 | +0.083 [−0.006, +0.167] | −0.002 | 52.8% | +10.1% / −15.3% |

A, the basket Shamseer showed, is the best intraday result tested here so far,
but it fails two checks (the mean's interval and the lead's interval both
touch zero), so it is FAIL, not PROMISING. By year: 2022 +0.128R, 2023
+0.004R, 2024 +0.152R, 2025 (to June) −0.063R.

## What the control says

The control (gap-up shares with the same entry, stop, target and exit, but
without the red-candle and 5x-volume filter) has gross +0.148R against the
rule's +0.170R. The lead before costs is +0.022R with an interval from
−0.067 to +0.105. So the effect is **shorting gap-ups on the break of the
first candle in general**, not the red candle on heavy volume. The net lead
(+0.087R) is mostly cost: the filtered shares have wider first candles, so
cost per R is lower.

## Against their claims

- Their page: +22.2% CAGR since Jan 2023, −13.3% max DD, 57% win, 4,144
  trades, profit factor 1.45. Here, with costs and ₹750 risk: +10.2% a year
  (2022-04..2025-06, not compounded), −9.6% max DD, 54% win, 781 trades
  (241 a year).
- Their trade count is about four times ours. Likely reasons: a different
  "usual first-candle volume", no missing candles (9% of universe share-days
  here have none), or fills inside the first candle. Not resolvable without
  their code.
- Costs are not stated on their page. Here costs take 0.106R of a +0.170R
  gross.

## Data notes

- 805 sessions, 374,572 universe share-days; 9.0% without 5-minute candles.
- 38,829 share-days (about 11%) had candle prices on a different
  split/bonus basis from the bhavcopy; the previous close came from the
  candles (A1). The Intraday Recovery study did not do this; its verdict
  stands with that caveat.
