# MFS-3 and QMOM: pre-registration (22 Dec 2026, before any code or run)

Asked for by Shamseer on 22 Dec 2026. Research only, on branch
`research/mfs3-qmom-study` off `main` (25ef013): no merge, no deploy, no live or
paper change. This file is committed before the study code and before any run.

- Code (next commit): `apps/api/scripts/mfs3_qmom_study.py` and its tests. The
  stitched loader (`load_19y_market(stitch=True)`), the rename table and the
  SMV-1/TSR-1 script are copied unchanged from 386b57b
  (`research/smv1-tsr1-study`), without merging that branch.
- Where it runs: a throwaway container from the research-worker image on the
  research VM, lake read-only, no network. The running worker is not touched.

Points marked **(choice)** were not in the request. They are fixed here, before
any result.

## Data, costs, tax, periods (as SMV-1/TSR-1)

- `nse-bhavcopy-19y`, EQ, 2008-01-01 .. 2026-11-30, delisted shares kept. NIFTY 50
  (price index) from `load_nifty_19y`. GOLDBEES, LIQUIDBEES and NIFTYBEES must be in
  the lake from January 2008, or the run stops.
- **Costs:** `delivery_leg_charges` plus 10 bps slippage a side for shares; ETFs 5 bps
  a side. GOLDBEES and LIQUIDBEES pay no STT. The stress runs multiply every charge
  and slippage by 1.5 and 2.
- **NIFTYBEES STT (choice):** the real rate, 0.001% on the sale only. M3 is also run
  with the full 0.1% a side, for information.
- LIQUIDBEES accrues 6% a year on calendar days.
- **Tax:** `fy_tax`, paid each April (STCG 20%, LTCG 12.5% above ₹1.25 lakh a year).
  FIFO lots within a sleeve. LIQUIDBEES gains are short-term at 20%. At the period end
  everything is sold at the last close with costs and the tax due is paid.
- **Periods:** Selection 2009-01-01 .. 2019-12-31; Validation 2020-01-01 ..
  2025-06-30; Report 2025-07-01 .. 2026-11-30 (report only). Each starts in cash and
  buys at the first month-end with 252 sessions of history.
- **Runs:** every variant and period at ₹5L, ₹2L and ₹50,000 (1×), and ₹5L at 1.5×
  and 2×. Whole shares only.
- Validation and Report have been looked at by earlier studies this month. They are
  not untouched data.

## Universe

`compute_monthly_universe` at each month-end (top 200 by 126-session median traded
value, point in time), after instruments whose key starts with `INF` are dropped.

## B0

1. **Reproduction:** `P3_SHARPE_MOM_SECCAP20` in the repo simulator, stitched, exactly
   as before (no INF drop). It must give **17.97% / −31.85%** (2010-01 .. 2025-06) and
   17.97% / −26.07% (2009-01 .. 2019-12). If not, the study stops until it is explained.
2. **B0 on this study's basis:** the same rule in this study's engine, for every period
   and capital, so it can be compared with Q1 and M1-M3 on daily drawdown and
   after-tax CAGR.

## Stock sleeve mechanics (B0, Q1 and the sleeves of M1-M3)

As V3: signals on the month-end close, orders at the next session's open.

1. Sell holdings outside the keep list or outside the universe. A share with no bar
   that day is sold at its last close.
2. Buy picks not held, in rank order, until 20 are held. Slot = sleeve value ÷ 20.
3. Top up the smallest holdings to one slot with the cash left. **(choice)** Only when
   the top-up is at least 10% of a slot and at least ₹1,000; V3 uses ₹100.
4. Cash still left stays as cash, earning nothing **(choice)**. The average invested
   share is reported.

Picks: 20 names in score order, at most 4 per mapped sector and 1 per unmapped symbol,
as V3 (`app.services.sectors`, today's map: a known limitation).

## Q1 = QMOM

Score = the mean of three percentile ranks within the month's universe:

1. V3's `sharpe_mom`, higher is better.
2. ID = sign(12-1 return) × (share of down days − share of up days), over the daily
   returns from t−251 to t−21; lower is better. Flat days count in the denominator.
3. Close ÷ the highest close of the last 252 sessions, higher is better **(choice:
   the loader keeps closes, not daily highs)**.

Top 20 equal weight, 4 a sector, monthly, keep while in the top 40.

## M1 = MFS-3

**Momentum sleeve:** V3's 20 picks, monthly, keep in the top 40.

**Low-volatility sleeve:** universe names with a positive 252-session return, ordered by
252-session volatility, lowest first. Buy the first 20; keep while in the first 40 of
that list. Checked at March, June, September and December month-ends, and once at the
start of the period. No sector cap (none was asked for).

**Gold sleeve:** at each month-end, GOLDBEES if its close is above its 200-session SMA,
else LIQUIDBEES.

A share can be in both stock sleeves. Each sleeve trades it separately, with no netting
of costs.

**Weights, each month-end:**
- Weight ∝ 1 ÷ 126-session volatility of the sleeve, limits: momentum 25-50%,
  low-volatility 25-50%, gold 15-35%. The limits are applied by scaling one common
  factor until the three clipped weights add to 100%.
- **(choice)** A stock sleeve's volatility is that of its current list of names (after
  this month's orders), equal weight, rebalanced daily, over the last 126 sessions. The
  gold sleeve always uses GOLDBEES' volatility, because LIQUIDBEES' is about zero.
- If any sleeve is more than 5 points from its target, all three are moved to target at
  the next open. Otherwise no money moves between sleeves.
- An overweight stock sleeve sells pro-rata across its names after keeping cash for its
  new names. Partial sales are whole shares, at least ₹1,000 each **(choice)**.

No stops, no market switch.

**Order at each open:** share sales, gold switch, April tax, transfers, share buys. Tax
comes from cash, then the gold sleeve, then shares pro-rata.

## M2 and M3

- **M2:** M1 with Q1's picks and keep list as the momentum sleeve.
- **M3:** M2, and any LIQUIDBEES in the gold sleeve moves to NIFTYBEES at the open of
  the 4th-last session of each month, and back to LIQUIDBEES at the close of the 3rd
  session of the next month. If the month-end signal turns to GOLDBEES, the switch
  happens at the next open as usual. LIQUIDBEES that first appears inside a window
  waits for the next window.

## Measures

- **CAGR:** after costs and tax, after final liquidation. **Max DD:** daily NAV.
  **MAR** = CAGR ÷ |max DD|. **Trades** = share sales; ETF orders are counted apart.

## Gates (M1, M2 and M3 each; ₹5L, after tax; a variant passes only if all pass)

1. Selection CAGR ≥ NIFTY + 3 points.
2. Selection max DD ≤ 18%.
3. Selection MAR ≥ 0.8.
4. Validation CAGR > NIFTY.
5. Validation max DD ≤ 20%.
6. Selection at 1.5× costs: CAGR > NIFTY.
7. DSR ≥ 0.90.
8. PBO < 0.35.

Q1 and B0 are reported without gates. The user's target, 25-29% CAGR with DD under 15%,
is shown beside the results. It is not a gate.

## Trials: every variant tested in December 2026

**DSR:** `deflated_sharpe` on the variant's selection monthly returns, trials = **158**:

| Group | Variants |
| --- | --- |
| This study: Q1, M1, M2, M3 | 4 |
| Portfolio and swing on daily data: portfolio desk 4; C3, C4, C5 3; trend swing 6; alpha campaign 7; Phase 6 A, B, D 20; T5, T6 2; RSX-1 4; SMV-M 8; SMV-1/TSR-1 13 | 67 |
| Intraday, index and options: setup study 4; edge scan 5; results-day 4; turn of month 1; C2, C6 2; recovery 3; gap fade 4; gap-fade-vwap 1; top movers 5; alpha intraday 3; SIP ORB 12; gap-fade v2 1; Trade Talks gap-up 16; next2 16; MEGA-15 3; regime filter 7 | 87 |

The count comes from the pre-registrations and result files; information-only slices are
not counted. DSR is also shown at 71 trials (daily-data studies only) and at 4. The gate
uses 158.

**PBO:** needs monthly returns over the same 132 months, so it covers the variants that
have them (selection, ₹5L): these 4, SMV-1/TSR-1's 13, SMV-M's 8 (re-run unchanged from
cc014ee), and the alpha campaign's 7 portfolio rules (repo simulator, stitched). That is
**32 series**. Ten chronological groups, 5 test groups, embargo 1, as before. PBO is one
value for the family. PBO of this study's 4 alone is shown for information.

The other studies cannot join the PBO: they have other periods or are per-trade.

## After the run

Results are added below in a new commit. Any change after a run is a new variant, and its
result counts as in-sample. A pass is not a claim of profit: it would only earn a
forward paper test.

---

## Results (22 Dec 2026)

Run from 922805f. Two earlier attempts were killed at the container's 7 GB memory cap after the B0 check
and before any variant result; only memory handling changed between them. The full log is in
`research_notes/mfs3-qmom/` (main checkout, not committed).

**B0 reproduces exactly:** 17.97% / −31.85% (2010-01 .. 2025-06) and 17.97% / −26.07% (2009-01 .. 2019-12).

**Verdict: M1 FAIL (6/8), M2 FAIL (5/8), M3 FAIL (5/8).** Not to be traded, papered or tuned further on these periods.

Each cell: after-tax CAGR / max DD (daily NAV) / MAR / share sales. NIFTY: selection 13.72%, validation 14.43%, report 1.26%.

| Variant | Capital, costs | Selection | Validation | Report |
| --- | --- | --- | --- | --- |
| B0 | ₹5L | 18.26% / -35.06% / 0.52 / 388 | 23.74% / -36.53% / 0.65 / 230 | 26.84% / -13.97% / 1.92 / 64 |
| B0 | ₹2L | 18.42% / -34.59% / 0.53 / 389 | 23.47% / -36.39% / 0.65 / 229 | 24.70% / -14.17% / 1.74 / 64 |
| B0 | ₹50k | 15.46% / -36.75% / 0.42 / 390 | 21.29% / -31.93% / 0.67 / 219 | 11.84% / -11.66% / 1.02 / 52 |
| B0 | ₹5L, 1.5× | 18.08% / -34.36% / 0.53 / 387 | 23.76% / -36.38% / 0.65 / 229 | 26.36% / -13.93% / 1.89 / 64 |
| B0 | ₹5L, 2× | 17.00% / -35.60% / 0.48 / 387 | 22.76% / -36.42% / 0.62 / 230 | 25.60% / -13.98% / 1.83 / 64 |
| Q1 | ₹5L | 16.29% / -37.85% / 0.43 / 455 | 24.62% / -35.77% / 0.69 / 242 | 21.19% / -15.37% / 1.38 / 75 |
| Q1 | ₹2L | 16.06% / -38.10% / 0.42 / 453 | 23.47% / -35.77% / 0.66 / 239 | 19.75% / -15.53% / 1.27 / 73 |
| Q1 | ₹50k | 12.49% / -39.44% / 0.32 / 453 | 19.27% / -33.36% / 0.58 / 230 | 11.92% / -13.69% / 0.87 / 57 |
| Q1 | ₹5L, 1.5× | 15.92% / -38.30% / 0.42 / 456 | 23.69% / -35.58% / 0.67 / 244 | 20.42% / -15.37% / 1.33 / 75 |
| Q1 | ₹5L, 2× | 15.23% / -38.08% / 0.40 / 457 | 23.27% / -35.63% / 0.65 / 242 | 19.49% / -15.38% / 1.27 / 75 |
| M1 | ₹5L | 14.70% / -16.69% / 0.88 / 790 | 15.61% / -22.61% / 0.69 / 419 | 16.45% / -12.49% / 1.32 / 127 |
| M1 | ₹2L | 13.92% / -17.25% / 0.81 / 644 | 13.98% / -19.96% / 0.70 / 337 | 13.58% / -10.96% / 1.24 / 93 |
| M1 | ₹50k | 8.03% / -13.69% / 0.59 / 502 | 9.36% / -11.36% / 0.82 / 206 | 5.88% / -8.16% / 0.72 / 46 |
| M1 | ₹5L, 1.5× | 14.12% / -16.87% / 0.84 / 777 | 14.97% / -22.52% / 0.66 / 415 | 15.66% / -12.57% / 1.25 / 127 |
| M1 | ₹5L, 2× | 13.80% / -16.89% / 0.82 / 767 | 14.61% / -22.56% / 0.65 / 414 | 14.69% / -12.62% / 1.16 / 127 |
| M2 | ₹5L | 14.35% / -15.10% / 0.95 / 935 | 15.33% / -22.32% / 0.69 / 423 | 15.64% / -12.89% / 1.21 / 133 |
| M2 | ₹2L | 13.26% / -15.27% / 0.87 / 741 | 13.24% / -18.31% / 0.72 / 353 | 13.25% / -11.58% / 1.14 / 109 |
| M2 | ₹50k | 7.02% / -14.68% / 0.48 / 554 | 7.73% / -11.10% / 0.70 / 201 | 7.12% / -8.35% / 0.85 / 46 |
| M2 | ₹5L, 1.5× | 13.57% / -15.20% / 0.89 / 873 | 14.54% / -22.39% / 0.65 / 427 | 14.63% / -12.96% / 1.13 / 134 |
| M2 | ₹5L, 2× | 13.06% / -16.67% / 0.78 / 848 | 14.01% / -22.41% / 0.63 / 433 | 13.72% / -12.96% / 1.06 / 134 |
| M3 | ₹5L | 14.12% / -15.10% / 0.93 / 914 | 14.72% / -22.32% / 0.66 / 428 | 15.83% / -12.89% / 1.23 / 133 |
| M3 | ₹2L | 12.97% / -15.27% / 0.85 / 739 | 12.73% / -18.31% / 0.70 / 357 | 13.43% / -11.58% / 1.16 / 109 |
| M3 | ₹50k | 6.50% / -14.68% / 0.44 / 547 | 7.07% / -11.04% / 0.64 / 196 | 7.24% / -8.35% / 0.87 / 46 |
| M3 | ₹5L, 1.5× | 13.42% / -15.20% / 0.88 / 911 | 13.86% / -22.39% / 0.62 / 428 | 14.81% / -12.96% / 1.14 / 134 |
| M3 | ₹5L, 2× | 12.57% / -16.67% / 0.75 / 871 | 12.85% / -22.41% / 0.57 / 413 | 13.88% / -12.96% / 1.07 / 134 |
| M3, full STT on NIFTYBEES | ₹5L | 13.88% / -15.10% / 0.92 / 916 | 14.41% / -22.32% / 0.65 / 422 | 15.80% / -12.89% / 1.23 / 133 |

| Gate | M1 | M2 | M3 |
| --- | --- | --- | --- |
| 1 sel CAGR >= NIFTY+3 | **FAIL** 14.70% vs 16.72% | **FAIL** 14.35% vs 16.72% | **FAIL** 14.12% vs 16.72% |
| 2 sel DD <= 18% | PASS -16.69% | PASS -15.10% | PASS -15.10% |
| 3 sel MAR >= 0.8 | PASS 0.88 | PASS 0.95 | PASS 0.93 |
| 4 val CAGR > NIFTY | PASS 15.61% vs 14.43% | PASS 15.33% vs 14.43% | PASS 14.72% vs 14.43% |
| 5 val DD <= 20% | **FAIL** -22.61% | **FAIL** -22.32% | **FAIL** -22.32% |
| 6 1.5x costs > NIFTY | PASS 14.12% vs 13.72% | **FAIL** 13.57% vs 13.72% | **FAIL** 13.42% vs 13.72% |
| 7 DSR >= 0.90 | PASS 0.9538 | PASS 0.9595 | PASS 0.9455 |
| 8 PBO < 0.35 | PASS 0.1315 | PASS 0.1315 | PASS 0.1315 |

- PBO 0.1315 over 32 series; 0.4542 over this study's 4 alone.
- DSR tests the return against zero, not against NIFTY. It says nothing about beating the index.
- DSR at 158 trials: B0 0.657, Q1 0.624 (no gates).

**Reading.**
- The three sleeves cut the 2009-19 drawdown from −35% (B0) to −15..−17%, and cost 3.6-4.1 points of CAGR.
- M1 beats NIFTY by only 1.0 point in selection and 1.2 in validation, before counting NIFTY dividends (the index is price-only; share dividends are left out too).
- QMOM did not improve V3: 16.29% against 18.26% in selection, with a deeper drawdown.
- The turn-of-month switch lowered CAGR in selection (14.12% against 14.35%) and validation (14.72% against 15.33%).
- Small accounts do poorly: at ₹50,000 whole shares leave cash idle (M1 selection 85% invested) and M1-M3 trail NIFTY.
- Against the 25-29% CAGR and under 15% DD target: no variant reaches it in selection or validation. Only B0 does in the 17-month report period (₹5L: 26.84%, −13.97%), after drawdowns of −35% and −37% in the two longer periods.
