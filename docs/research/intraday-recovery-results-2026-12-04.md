# Intraday Recovery study: selection results (4 December 2026)

Pre-registration: `intraday-recovery-prereg-2026-12-03.md`. Script:
`apps/api/scripts/recovery_study.py` (committed before the run, 4e7dd4b).
Run once on the research VM, selection period 2022-04-01 .. 2025-06-30 only.

## Verdict: all three check times FAIL. The idea is closed.

The validation period (2025-07 .. 2026-11) was not opened: the script refuses
to run it unless a variant passed.

| Check time | Trades | Mean net R | 98.33% CI | Gross R | Cost R | Sub-periods | 1.5x costs | Rs / trade |
|---|---|---|---|---|---|---|---|---|
| 10:30 | 885 | −0.115 | [−0.155, −0.076] | −0.057 | 0.059 | −0.13, −0.13, −0.08 | −0.145 | −56 |
| 11:00 | 708 | −0.109 | [−0.156, −0.060] | −0.051 | 0.058 | −0.14, −0.10, −0.08 | −0.138 | −52 |
| 11:30 | 606 | −0.080 | [−0.120, −0.039] | −0.022 | 0.058 | −0.08, −0.08, −0.08 | −0.109 | −38 |

Checks failed by every variant: 2 (mean net R below zero, whole interval
below zero), 4 (no sub-period positive), 5 (negative at 1.5x costs). Check 1
(≥ 300 trades) passed. Every calendar year 2022-2025 was negative for every
variant.

Even before costs the trades lose (gross −0.02R to −0.06R): buying a share
that has already bounced 3%+ off its low, above VWAP, does not continue
upward to 15:00 on average.

## The control, and why its "lead" is not evidence

| Check time | Control trades | Control net R | Control gross R | Lead net (CI) | Lead gross (CI) |
|---|---|---|---|---|---|
| 10:30 | 17,634 | −0.372 | −0.091 | +0.256 [+0.207, +0.302] | +0.034 [−0.015, +0.079] |
| 11:00 | 14,091 | −0.342 | −0.083 | +0.233 [+0.172, +0.297] | +0.032 [−0.027, +0.094] |
| 11:30 | 12,038 | −0.331 | −0.071 | +0.251 [+0.183, +0.328] | +0.049 [−0.016, +0.125] |

Check 3 passes on paper, but the margin comes from costs, not from the signal.
The control shares use the same stop (their own day's low − 0.1%), and for an
ordinary share that low is often close to the price, so the risk per share is
small and the cost in R is large (control cost ≈ 0.28R against the rule's
0.06R). Before costs the lead's interval includes zero at every check time.
This is a weakness of the pre-registered control, recorded here. It does not
change the verdict.

## Data

- 805 sessions. 381,590 universe share-days (top 500 by 60-session median
  traded value, close ≥ Rs 50, survivorship-free from the bhavcopies).
- 31,476 share-days (8.2%) had no 5-minute candles, mostly shares that were
  delisted or renamed before the download.
- 1,163 shares with candles (198 NIFTY 200 already held, 965 fetched).
- Skips: 1,357 / 1,576 / 1,697 of the top-3 picks had a stop more than 5%
  below entry (median stop on the trades taken is about 4.1%). Of the rule's
  trades, 73-75% were in universe ranks 201-500, which pay the higher
  slippage.

## What this adds

This is the fourteenth intraday momentum or continuation family tested here
that does not beat its costs. In this one even the gross edge is negative.
