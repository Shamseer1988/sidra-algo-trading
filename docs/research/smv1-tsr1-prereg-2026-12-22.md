# SMV-1 / TSR-1 and the 19y loader fix: pre-registration (22 Dec 2026, before any run)

Asked for by Shamseer on 22 Dec 2026. Research only, on branch
`research/smv1-tsr1-study` off `main` (25ef013): no merge, no deploy, no live or
paper change. This file and the rename table it names are committed before any
code change and before any run.

- Code (next commits): the loader fix in `apps/api/scripts/alpha_discovery_19y.py`;
  the study in `apps/api/scripts/smv1_tsr1_study.py`; tests in
  `apps/api/tests/test_smv1_tsr1_study.py`.
- Where it runs: a throwaway container from the research-worker image, with the
  lake mounted read-only and no network. The running worker is not touched.
- `app/services/portfolio_backtest.py` loads `alpha_discovery_19y.py` by path, so
  this fix would change the research UI's backtests too, but only if the branch
  were ever merged and deployed. That is not part of this work.

## Part 1: the instrument-identity fix and B0

**Bug.**
- `load_19y_market` keys every history by `isin or symbol`.
- Lake rows before 22 Jun 2011 have no ISIN, so every share's history breaks
  that day. The pre-2011 part is keyed by symbol and the rest by ISIN.
- It breaks again when an ISIN changes (face-value splits and similar).
- Each fragment needs 252 own sessions before it can enter a universe, so most
  shares drop out of every universe for about a year after each break.

**Fix: join runs into instruments.** A run is a (symbol, ISIN) pair, with its
first and last session. Two runs are the same instrument when any of these holds:

1. they share a non-empty ISIN;
2. the same symbol continues 1 to 15 calendar days after the earlier run ends,
   without overlapping it;
3. the NSE rename table lists OLD → NEW effective on day E, the OLD run ends
   within E ± 15 days, the NEW run starts within E ± 15 days, and the NEW run
   starts after the OLD run ends.

About the joins:
- Joins are transitive.
- The instrument key is its latest non-empty ISIN, else `SYM:<latest symbol>`.
- If two runs of one instrument trade on the same day, the row with the larger
  traded value is kept.
- Back-adjustment for corporate actions then runs unchanged over the joined
  history. Its previous-close check spans the joins, because NSE's previous close
  on a renamed or re-ISINed share's first day is the old line's close.

**The rename table.**
- Source: NSE's public `symbolchange.csv`, from
  nsearchives.nseindia.com/content/equities/, fetched 22 Dec 2026.
- 1,093 renames, 15 Sep 1999 .. 17 Dec 2026.
- Committed as `apps/api/scripts/data/nse_symbolchange_2026-12-22.csv`
  (sha256 `54899bada2220c133d3850eae082f071a101ce170d62586a1aaf025fc238d5d5`).

**How the fix is wired.**
- `load_19y_market` gains `stitch: bool = True`. `stitch=False` keeps the old
  keying, so the old result can be reproduced.
- Nothing else in the file changes.

**B0 = `V3_SHARPE_MOM20`** (`P3_SHARPE_MOM_SECCAP20`), run exactly as in the repo
(`simulate_portfolio_variant`; universes from `compute_monthly_universe`), ₹5L,
1× costs, over 2010-01-01 .. 2025-06-30:
- B0-old: `stitch=False`. This should reproduce the recorded 18.57% CAGR and
  −31.20% max DD (8 Dec 2026). If it does not, both numbers are reported and the
  gap is explained before anything else.
- B0-fixed: `stitch=True`.
- Reported for each: CAGR, max DD (the repo's measure, on month-end NAV), Sharpe,
  final NAV, fees, tax.
- B0-fixed is also run over the Selection window (2009-01-01 .. 2019-12-31). That
  run is the comparison for gates 5 and 6 below.

## Part 2: the study

### Data, costs, tax (as SMV-M unless stated)

**Data.**
- `nse-bhavcopy-19y` lake through `load_19y_market(stitch=True)`, EQ series,
  2008-01-01 .. 2026-11-30, delisted shares kept.
- NIFTY 50 daily from `load_nifty_19y`.
- GOLDBEES and LIQUIDBEES from the same lake. If either is missing in 2008, the
  run stops and reports it.

**Signals and fills.**
- Every signal uses data on or before its signal day only.
- Each period starts with cash. The first month-end with 252 sessions of history
  builds the first book; earlier data is warm-up only.

**Costs.**
- Shares: `delivery_leg_charges` (₹20 brokerage, STT 0.1%, exchange, SEBI, GST,
  stamp 0.015% on buys, DP ₹21.83 a sell), plus 10 bps slippage a side.
- GOLDBEES and LIQUIDBEES: the same charges **without STT**, plus 5 bps a side.
  The request says no STT on gold. LIQUIDBEES is a debt ETF, so it pays no STT
  either.
- LIQUIDBEES is held as a value accruing 6% a year, daily on calendar days. Its
  listed price is flat.
- Stress runs at 1.5× and 2× multiply every charge and slippage.

**Tax.** `fy_tax`, paid each April.
- Shares and GOLDBEES: FIFO lots, STCG 20% (held ≤ 365 days), LTCG 12.5% above
  ₹1.25 lakh a financial year.
- LIQUIDBEES gains: average cost, always short-term at 20%. A simplification: a
  debt ETF is really taxed at the slab rate.
- At each period end the book is liquidated at the last close with costs, and the
  tax due is paid. **After-tax CAGR** is from that final value.
- April tax is paid from cash, then LIQUIDBEES, then GOLDBEES, then shares
  pro-rata.

### Calendar

- Month-end = the last session of a calendar month; week-end = the last session of
  an ISO week.
- Signals on the close; orders fill at the next session's open.
- When a month-end is not a week-end, the weekly steps also run at the month-end.

### A1 = SMV-1

**Universe.**
- `compute_monthly_universe` at each month-end: top 200 by 126-session median
  traded value, raw close ≥ ₹20, ≥ 230 own sessions in the last 252. It is
  delisted-inclusive.
- Instruments whose key starts with `INF` (ETFs, fund units) are removed before
  the call, so they take no universe places.

**Score.** V3's `sharpe_mom` = (close[t−21] / close[t−252] − 1) ÷ annualised
volatility of the last 252 daily returns (adjusted closes). Rank = its order within
the universe.

**Sectors.**
- `app.services.sectors.SECTORS`, today's 200-symbol map.
- At most 4 per mapped sector. Each unmapped symbol is its own group, with cap 1,
  as in V3.
- Kept holdings count against the cap.
- Known limitation: there is no point-in-time sector table.

**Hold, sell, buy (month-end).**
1. Sell holdings whose rank is > 40, or that left the universe.
2. Apply the weekly trim (below) to what is kept.
3. Buy in rank order until N\* names are held. Candidates must have rank ≤ 40, not
   be held already, and pass the sector cap. (A name ranked worse than 40 would be
   sold at the next month-end, so it is not bought.)

**Sizing.**
- Each buy is sized to 1/20 of account NAV at the signal close.
- Holdings are not rebalanced back to weight.
- Cash that is not invested sits in LIQUIDBEES:
  - after each execution day's orders, the leftover cash is swept into LIQUIDBEES
    if it is ≥ 1% of NAV;
  - buys use cash first, then redeem LIQUIDBEES for the shortfall plus 1%.

**Volatility control (each week-end).**
- σ = max(21-session, 63-session) annualised volatility of the shadow basket's
  daily returns. The shadow basket is the held names, equal weight, rebalanced
  daily, over the last 63 sessions.
- With fewer than 6 names held, the shadow basket is instead the top 20
  sector-capped picks of the latest month-end.
- `N* = round(20 × 15% ÷ σ)`, clamped to 6 .. 20.
- **Crash guard:** if NIFTY's close < its 200-session SMA **and** < 35% of the
  latest month-end universe close above their own SMA200, then N\* = min(N\*, 10).
- **Trim:** if held ≥ N\* + 2, sell the lowest-scored names (score at that close)
  down to N\*.
- Names are added only at month-end. There are no stops.

### A2

A1 without the crash guard.

### B1 = TSR-1

Two sleeves in one account. Sleeve A is SMV-1 at 70% (slot 3.5% of account NAV,
i.e. 0.70 ÷ 20); sleeve B is 30%. Sleeve A's value is its shares plus its own
spare LIQUIDBEES.

**Sleeve B (each month-end).**
- Hold GOLDBEES if GOLDBEES' close > its SMA200 **and** its 126-session return
  beats LIQUIDBEES' accrual over the same calendar days
  (1.06^(days/365) − 1).
- Otherwise hold LIQUIDBEES.

**Rebalance.**
- At month-end, if sleeve A is > 77% or < 63% of NAV, move money between the
  sleeves back to 70/30 at the next open.
- Money taken from sleeve A comes from its spare LIQUIDBEES first, then from
  pro-rata share sales.
- When both sides of a transfer are LIQUIDBEES, the units are relabelled at no
  cost (it is one holding).

**Execution order at each open:**
1. share sells;
2. sleeve B's switch;
3. the rebalance transfer;
4. share buys;
5. the cash sweep.

### B2

B1 with sleeve B always LIQUIDBEES.

### Runs

- **Variants** A1, A2, B1, B2, each over 3 periods:
  - ₹5L, ₹2L and ₹50,000 at 1× costs;
  - ₹5L at 1.5× and 2× costs.

  Whole shares only.
- **Periods:**
  - Selection 2009-01-01 .. 2019-12-31;
  - Validation 2020-01-01 .. 2025-06-30;
  - Report 2025-07-01 .. 2026-11-30 (reported only, no gates).
- **The 13 trials** (for DSR and PBO; selection, ₹5L):
  - A1, A2, B1, B2;
  - A1 neighbours: pick 15 / 25 (slot 1/15, 1/25; the N\* base scales the same,
    clamped to 6 .. top), hold rank 30 / 60, vol target 12% / 18%;
  - B1 neighbours: split 60/40 (band 53-67) and 80/20 (band 73-87), and gold
    whenever GOLDBEES > SMA200 (no 126-session test).
- **PBO:** monthly returns of the 13, 10 chronological groups, CPCV with 5 test
  groups and an embargo of 1 (`research_statistics.combinatorial_purged_cv`).
- **DSR:** `research_statistics.deflated_sharpe` on the variant's selection
  monthly returns, trials = 13.
- **MC:** 2,000 paths of 21-session block bootstrap of selection daily returns,
  seed 20261222; the 5th-percentile max DD.

### Measures

- **Daily NAV:** cash + shares at adjusted close + GOLDBEES at adjusted close +
  LIQUIDBEES value. Max DD is on daily NAV, tax payments included.
- **MAR** = after-tax CAGR ÷ |max DD|.
- **NIFTY** = the price index.
- **Trades** = share sales (exits, trims, rebalance sales, tax sales, final
  liquidation). Win = proceeds after costs > basis. ETF trades are counted
  separately.
- **Sub-periods:** CAGR on the daily NAV path between the sub-period's first and
  last sessions, against NIFTY over the same sessions:
  - 2009-14 and 2015-19 come from the selection run;
  - 2020-25 comes from the validation run (2020-01 .. 2025-06).
- **Feb-Jun 2020 DD:** max DD of the validation run's daily NAV from the first
  session of Feb 2020 to the last of Jun 2020.

### Gates (A1 and B1 each, ₹5L, after tax; each passes only if all pass)

**Selection:**
1. CAGR ≥ NIFTY + 4 points.
2. CAGR ≥ 14%.
3. Max DD ≤ 20%.
4. MAR ≥ 0.8.

**Against B0.** B0-fixed over the selection window, compared like-for-like on B0's
own measure: CAGR and max DD of month-end NAV before final-liquidation tax. These
"B0-basis" figures are also reported for A1 and B1.

5. Max DD at least 8 points lower than B0's.
6. CAGR no more than 3 points below B0's.

**Stress:**

7. Feb-Jun 2020 max DD ≤ 20%.

**Validation:**

8. CAGR > NIFTY.
9. CAGR ≥ 60% of the selection CAGR.
10. Max DD ≤ 1.3 × the selection max DD.
11. Max DD ≤ 22%.

**Robustness:**

12. Selection at 1.5× costs: CAGR ≥ NIFTY + 3.
13. Beats NIFTY in 2009-14.
14. Beats NIFTY in 2015-19.
15. Beats NIFTY in 2020-25.
16. MC p95 max DD ≤ 25%.
17. DSR ≥ 0.90.
18. PBO < 0.35 (one value, for the 13-trial family).
19. Selection at ₹2L: CAGR ≥ NIFTY + 3.

A2 and B2 are reported without gates. The report period is reported only.

## What is reported

- Part 1: B0-old against B0-fixed (CAGR, max DD), and how many runs were joined.
- Part 2:
  - for every variant, period and capital: CAGR, max DD, trades, win %, MAR, fees,
    tax;
  - pass or fail for each gate, for A1 and B1.

A pass is not a claim of profit: it would earn forward paper evidence first.

---

## Results (run 22 Dec 2026, after this prereg and the code were committed)

The run took 196 s in a throwaway container, with no network and the lake
read-only. The full log is in `research_notes/smv1-tsr1/smv1.txt` (main
checkout, not committed).

### Part 1: loader fix and B0 (₹5L, repo simulator, month-end NAV)

| B0 run | Window | CAGR | Max DD | Sharpe | NIFTY |
| --- | --- | --- | --- | --- | --- |
| old keying | 2010-01 .. 2025-06 | 18.57% | −31.20% | 0.884 | 10.81% |
| stitched | 2010-01 .. 2025-06 | 17.97% | −31.85% | 0.870 | 10.81% |
| stitched | 2009-01 .. 2019-12 | 17.97% | −26.07% | 0.946 | 13.72% |

- The old keying reproduces the 8 Dec record exactly.
- Stitching joined 2,438 runs to Jun 2025 and 2,604 to Nov 2026, leaving
  3,119 and 3,748 instruments. The old keying had 5,097.
- The fix moves B0 by −0.6 points of CAGR and −0.65 points of DD. B0 survives
  the bug.

### Part 2 (₹5L, after costs and tax; daily-NAV DD)

| Variant | Selection CAGR / DD / MAR / trades | Validation CAGR / DD | Report CAGR / DD |
| --- | --- | --- | --- |
| A1 | 11.13% / −26.26% / 0.42 / 381 | 16.56% / −20.43% | 16.19% / −9.26% |
| A2 | 12.43% / −27.05% / 0.46 / 365 | 16.69% / −20.43% | 16.52% / −9.26% |
| B1 | 11.18% / −17.62% / 0.63 / 360 | 16.96% / −16.12% | 20.81% / −11.02% |
| B2 | 9.73% / −18.40% / 0.53 / 360 | 13.55% / −14.27% | 12.62% / −6.72% |
| NIFTY | 13.72% | 14.43% | 1.26% |

₹2L, ₹50k and 1.5×/2× costs are in the log (for example, A1 selection: ₹50k
6.88%, 2× costs 9.89%).

**Gates:**
- **A1 FAIL, 5/19.** Passed 8, 9, 10, 11, 15.
- **B1 FAIL, 9/19.** Passed 3, 5, 7, 8, 9, 10, 11, 15, 17.

**Statistics:**
- PBO 0.394 over 13 trials (251 splits).
- DSR: A1 0.829, B1 0.969.
- MC p95 DD: A1 −44.3%, B1 −28.3%.

**Selection sub-periods against NIFTY:**
- A1: 2009-14 16.19% vs 18.73%; 2015-19 5.48% vs 8.00%.
- B1: 2009-14 15.31% vs 18.73%; 2015-19 6.96% vs 8.00%.

**Reading.**
- Both variants trail NIFTY over 2009-19 by about 2.5 points. They trail B0 on the
  same window by about 6.5 points (A1's B0-basis CAGR is 11.25% against 17.97%).
- The volatility control lowers drawdown (B1 −17.6%) but costs more return than it
  saves. The vol-target neighbours point the same way: 12% → 10.46%, 15% → 11.13%,
  18% → 12.09%.
- 2020-Nov 2026 look good (B1 17.0% and 20.8%), but the gates are set on
  2009-19, and the strategy lost there.

**Verdict:** **FAIL.** Not to be traded, papered or tuned further on these periods.
