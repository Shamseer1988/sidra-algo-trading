# Candidate C (SMV-M): pre-registration (22 Dec 2026, before any run)

Asked for by Shamseer on 22 Dec 2026. Research only, on branch
`research/smv-m-study` off `main`: no merge, no deploy, no live or paper change.
This file is committed before the script exists and before any run.

Script (next commit): `apps/api/scripts/smv_m_study.py`, tests
`apps/api/tests/test_smv_m_study.py`. It runs in a throwaway container from the
research-worker image with the lake mounted read-only; the running worker is
not touched.

## Question

Does a monthly, volatility-scaled, sector-capped momentum portfolio of NSE
leaders, with a weekly market switch into gold or liquid ETFs, beat NIFTY by
4+ points a year after costs and tax with drawdowns near 20%?

## Data

- `nse-bhavcopy-19y` Parquet lake (DuckDB, read-only), EQ series, 2008-01-01 ..
  2026-11-30, every share incl. delisted. The lake is stored raw with NSE's
  previous close (`price_adjustment: RAW_WITH_NSE_PREVCLOSE`); prices are
  back-adjusted for corporate actions by `alpha_discovery_19y.load_19y_market`
  (previous-close mismatch > 0.5%, or an opening gap outside 0.72 .. 1.60), reused
  unchanged. Raw closes are used for the ₹50 floor and for share counts.
- NIFTY 50 daily: `NIFTY_day.json` (to 2025-06-30), extended to 2026-11-30 from
  the lake's `nifty200-1m-2022` index minutes by `alpha_discovery_19y.load_nifty_19y`.
- GOLDBEES and LIQUIDBEES from the same lake: both present from 2008-01-01 to
  2026-11-30 (checked 22 Dec 2026), so the study runs.
- Costs and tax reuse `alpha_discovery_19y.delivery_leg_charges`, `fy_of`, `fy_tax`.
- Every signal uses only data on or before its signal day. Each period starts
  fresh; data before the period start is warm-up only.

## Periods

| Period | Dates | Use |
| --- | --- | --- |
| Selection | 2009-01-01 .. 2019-12-31 | gates |
| Validation | 2020-01-01 .. 2025-06-30 | gates |
| Report | 2025-07-01 .. 2026-11-30 | reported only |

## Rules (C1, as written)

**Calendar.** Month-end = the last session of a calendar month; week-end = the
last session of an ISO week. Signals on the close; every order fills at the next
session's open.

**Universe (each month-end, point in time).** EQ shares (ISIN not starting `INF`,
so no ETFs or fund units). Each one needs:
- a raw close ≥ ₹50;
- at least 230 own sessions in the last 252 market sessions, and at least 253
  own sessions of history;
- 126-session median traded value ≥ ₹5 crore.

Keep the top 500 by that median. Delisted shares stay in the history until they
stop trading.

**Entry filters (adjusted closes).**
- close > SMA200;
- close ≥ 75% of the 252-session high;
- 252-session return (close / close 252 sessions ago − 1) ≥ 10%.

**Score.**
- `r_n = close[t−21] / close[t−n] − 1` for n = 63, 126 and 252 (skipping the
  last 21 sessions).
- `score = mean(r63, r126, r252) ÷ annualised volatility` of the last 252 daily returns.

**Rank and hold.**
- Rank = the score's rank among all universe shares; the entry filters are not
  applied for this rank.
- Buy candidates are universe shares that pass the filters, taken in rank order,
  at most 3 per sector, until N* are held.
- A holding is kept while its rank is ≤ 45 and its close > SMA200, both checked at
  month-end. Otherwise it is sold, as is a share that left the universe.
- Equal weight: each buy is sized to NAV ÷ 15. Existing holdings are not
  rebalanced back to weight.

**Sectors.**
- `app.services.sectors.SECTORS`, today's 200-symbol map.
- A symbol not in the map counts as its own sector, so it is uncapped. Most of
  2009-19 is therefore effectively uncapped. This is a known limitation: there is
  no point-in-time sector table.

**Volatility control.**
- Index: NIFTY 50 realised volatility, annualised, over 21 and 63 sessions.
- `N* = round(15 × 18% ÷ max(vol21, vol63))`, clamped to 5 .. 15.
- Weekly, at each week-end: if holdings ≥ N* + 2, sell the lowest-scored down to N*.
- Additions only at month-end, up to N*.
- Cash not invested in shares stays as cash and earns nothing.

**Market switch (weekly; C1 only).**
- 40-week SMA = the mean of the last 40 week-end NIFTY closes.
- Breadth = the share of the latest month-end universe whose close is > SMA200,
  measured at the week-end.
- **OFF:** NIFTY week-end close < 40-week SMA **and** breadth < 40%. Then sell all
  shares at the next open and hold:
  - GOLDBEES, if GOLDBEES' close > its SMA200;
  - otherwise LIQUIDBEES, valued at 6% a year accrued daily (its listed price is
    flat).
- While OFF, the GOLDBEES/LIQUIDBEES choice is re-checked every week-end.
- **Back ON:** after 2 consecutive week-end NIFTY closes > its 40-week SMA. At the
  next open, the ETF is sold and the portfolio is rebuilt from scores computed on
  that week-end, using the latest month-end universe.

**Costs.**
- Delivery charges as `delivery_leg_charges`: ₹20 brokerage, STT 0.1%, exchange,
  SEBI, GST, stamp 0.015% buy, DP ₹21.83 a sell. ETFs pay the same here; a
  conservative simplification.
- Slippage a side: 10 bps for shares ranked ≤ 200 by liquidity in the latest
  universe, 20 bps for other shares, 5 bps for GOLDBEES and LIQUIDBEES. This is how
  "10/20 bps" is read.
- Stress runs multiply all charges and slippage by 1.5 and 2.

**Tax.**
- FIFO lots. STCG 20% if held ≤ 365 days; LTCG 12.5% above ₹1.25 lakh a financial
  year. A net short-term loss offsets long-term gains (as `fy_tax`).
- Paid each April out of the book, selling holdings pro-rata if cash is short.
- ETF gains (GOLDBEES, LIQUIDBEES' accrual) are taxed by the same equity rules; a
  simplification.
- At each period's end the book is liquidated at the last close with costs, and the
  tax due is paid. **After-tax CAGR** is from that final value.

**Measures.**
- Daily NAV: cash + shares at adjusted close + ETF value. Max DD is taken on it
  (tax payments included as they happen).
- **MAR** = after-tax CAGR ÷ |max DD|.
- **NIFTY** = the price index (no dividends, no tax, no cost).
- **Trades** = every share sale (exits, trims, switch sells, tax sales, final
  liquidation). Win = sale proceeds after costs > cost basis. ETF switches are
  counted separately.

## Runs

- Variants:
  - **C1** as written;
  - **C2**: C1 with no switch (never OFF; vol control stays).
- Capital ₹5L (gates), ₹2L and ₹50,000 (reported), each period. Whole shares only.
- ₹5L at 1.5× and 2× costs, each period.
- **PBO family (selection, ₹5L):** C1, C2, and six one-at-a-time neighbours of C1:
  - top N 12 / 18 (vol control scaled to the same base);
  - hold rank buffer 30 / 60;
  - vol target 15% / 21%.

  Monthly returns, 10 chronological groups, CPCV with 5 test groups and an embargo
  of 1 (`research_statistics.combinatorial_purged_cv`).

## Gates (C1, ₹5L, after tax)

**Selection (2009-19):**
1. CAGR ≥ NIFTY + 4 points.
2. CAGR ≥ 14%.
3. Max DD no worse than −20%.
4. MAR ≥ 0.8.
5. 2020 max DD no worse than −20%. 2020 lies in the validation run, so it is
   measured on the validation run's daily NAV within calendar 2020.
6. CAGR > NIFTY in each sub-period: 2009-12, 2013-16, 2017-19.
7. Monte Carlo p95 max DD ≤ 25%: 2,000 paths of daily selection returns, block
   bootstrap with 21-session blocks, same length, seed 20261222.
8. DSR ≥ 0.90: `research_statistics.deflated_sharpe` on monthly returns,
   trials = 10 (this family plus the earlier portfolio campaign).
9. PBO < 0.35.

**Validation (2020 - Jun 2025):**
10. CAGR > NIFTY.
11. CAGR ≥ 60% of the selection CAGR.
12. Max DD no worse than −22%.

PASS needs all twelve. C2 and the other capitals are reported with the same
figures, not gated. Jul 2025 - Nov 2026 is reported only. A rule changed after a
run is a new variant, and its result counts as in-sample.

## Amendment 1 (22 Dec 2026, before any result was seen)

The first launch stopped at the pre-registered data check: GOLDBEES (keyed by
ISIN) began on 2011-06-22. The lake does hold it from 2008-01-01, under three keys:
- an empty ISIN until 2011-06-21 (the older bhavcopies carry none);
- `INF732E01102` from 2011-06-22;
- `INF204KB17I5` from 2019-12-20 (AMC change).

The closes and previous closes join without a gap. The same keying
(`isin if isin else symbol` in `load_19y_market`) breaks **every** share's
history at 2011-06-22 and at every ISIN change (face-value splits). A share then
has fewer than 252 sessions and drops out of a 252-session universe for a year.

Change: before `load_19y_market` sees the rows, each (symbol, ISIN) run is joined
into one instrument when either:
- it shares a non-empty ISIN with another run; or
- the same symbol continues within 15 calendar days of the previous run's last
  session, without overlapping it.

The instrument's key is its latest non-empty ISIN, or `SYM:<symbol>` if it never
had one. If two rows of one instrument fall on the same day, the one with the
larger traded value is kept. `load_19y_market` itself (adjustment and price
logic) is unchanged. No rule, period, cost or gate changes. The run reports how
many instruments were joined.

The earlier alpha campaign (`alpha_discovery_19y.py`) used the unstitched keys;
its results may carry this break. That is noted here, not re-run.

## Results

(Appended here unchanged after the run.)

### Run 22 Dec 2026 (commit b04df57, throwaway container from sidra-research-worker:25ef013, lake read-only, no network)

```
instrument stitching: 2508 (symbol, ISIN) runs joined into longer histories
loaded 3838 instruments, 4682 sessions 2008-01-01..2026-11-30; GOLDBEES INF204KB17I5; month-end universes 216 (median size 266)
================================================================================================================
CANDIDATE C (SMV-M)  research only  after costs and tax  NIFTY = price index
================================================================================================================
variant  period        capital  cost     CAGR    NIFTY    maxDD    MAR  trades   win%       fees        tax ETF sw
C1       selection     500,000   1.0  14.05%  13.72% -36.37%   0.39     465   48.0    166,153    465,875     20
C1       selection     200,000   1.0  13.35%  13.72% -36.73%   0.36     465   44.3     82,821    170,437     20
C1       selection      50,000   1.0   9.33%  13.72% -40.88%   0.23     432   41.7     40,003     28,955     20
C1       selection     500,000   1.5  13.00%  13.72% -37.74%   0.34     464   46.1    236,960    426,308     20
C1       selection     500,000   2.0  12.07%  13.72% -39.07%   0.31     463   45.1    302,150    394,193     20
C1       validation    500,000   1.0  25.69%  14.43% -30.79%   0.83     269   47.6     71,635    346,894      5
C1       validation    200,000   1.0  26.35%  14.43% -30.83%   0.85     269   47.6     40,273    141,661      5
C1       validation     50,000   1.0  21.34%  14.43% -34.71%   0.61     260   45.8     22,573     28,327      5
C1       validation    500,000   1.5  24.61%  14.43% -31.83%   0.77     269   47.2    104,955    328,803      5
C1       validation    500,000   2.0  22.76%  14.43% -33.00%   0.69     271   46.5    136,595    299,476      5
C1       report        500,000   1.0 -12.42%   1.26% -24.90%  -0.50      69   39.1     14,396          0      5
C1       report        200,000   1.0 -13.49%   1.26% -25.00%  -0.54      67   37.3      8,565          0      5
C1       report         50,000   1.0 -17.43%   1.26% -27.53%  -0.63      61   26.2      5,364          0      5
C1       report        500,000   1.5 -13.86%   1.26% -25.81%  -0.54      69   34.8     21,394          0      5
C1       report        500,000   2.0 -15.41%   1.26% -26.88%  -0.57      69   34.8     28,240          0      5
C2       selection     500,000   1.0  15.74%  13.72% -36.05%   0.44     421   51.8     89,171    295,019      0
C2       selection     200,000   1.0  15.52%  13.72% -34.15%   0.45     409   46.7     50,447    103,818      0
C2       selection      50,000   1.0  11.50%  13.72% -35.99%   0.32     383   45.4     29,960     13,367      0
C2       selection     500,000   1.5  15.12%  13.72% -38.27%   0.40     425   50.6    134,947    255,300      0
C2       selection     500,000   2.0  14.51%  13.72% -38.92%   0.37     426   48.6    176,019    233,012      0
C2       validation    500,000   1.0  24.42%  14.43% -36.31%   0.67     271   51.3     63,267    308,415      0
C2       validation    200,000   1.0  25.13%  14.43% -37.03%   0.68     273   51.6     37,132    127,590      0
C2       validation     50,000   1.0  23.20%  14.43% -38.59%   0.60     257   51.8     21,822     29,836      0
C2       validation    500,000   1.5  23.43%  14.43% -38.08%   0.62     270   50.7     93,447    297,732      0
C2       validation    500,000   2.0  22.32%  14.43% -37.44%   0.60     271   50.2    121,220    280,623      0
C2       report        500,000   1.0  19.74%   1.26% -18.65%   1.06      76   43.4     10,833     50,153      0
C2       report        200,000   1.0  18.70%   1.26% -18.23%   1.03      75   48.0      7,354     19,460      0
C2       report         50,000   1.0  11.26%   1.26% -19.41%   0.58      72   38.9      5,430      3,675      0
C2       report        500,000   1.5  18.09%   1.26% -19.29%   0.94      77   44.2     16,260     48,104      0
C2       report        500,000   2.0  17.13%   1.26% -19.86%   0.86      77   41.6     21,586     47,153      0
C1_top12 selection     500,000   1.0  13.94%  13.72% -41.24%   0.34     369   49.1    161,568    474,279     20
C1_top18 selection     500,000   1.0  13.76%  13.72% -39.18%   0.35     571   48.3    178,191    443,503     20
C1_hold30 selection     500,000   1.0  14.84%  13.72% -33.65%   0.44     530   48.3    191,404    496,559     20
C1_hold60 selection     500,000   1.0  12.94%  13.72% -38.41%   0.34     423   45.4    151,222    380,651     20
C1_vol15 selection     500,000   1.0  14.44%  13.72% -36.91%   0.39     401   48.1    162,588    479,908     20
C1_vol21 selection     500,000   1.0  14.44%  13.72% -36.47%   0.40     490   48.2    173,133    488,867     20
----------------------------------------------------------------------------------------------------------------
C1 selection sub-periods (strategy vs NIFTY): 2009-12  17.51% vs  18.13%; 2013-16   8.13% vs   8.31%; 2017-19  16.62% vs  14.20%
C1 2020 DD -23.25%; MC p95 DD -55.91%; DSR 0.8191 (Sharpe 0.2142/month, threshold 0.1376, trials 10); PBO 0.5139 over 8 variants, 251 splits
C1 year DD (selection): 2009:-11.02%, 2010:-16.84%, 2011:-15.36%, 2012:-7.27%, 2013:-24.00%, 2014:-9.81%, 2015:-21.54%, 2016:-21.70%, 2017:-12.95%, 2018:-30.56%, 2019:-14.75%
Gates (C1, Rs 5L): [ ] 1 sel CAGR >= NIFTY+4  [x] 2 sel CAGR >= 14%  [ ] 3 sel DD <= 20%  [ ] 4 sel MAR >= 0.8  [ ] 5 2020 DD <= 20%  [ ] 6 beat NIFTY each sub-period  [ ] 7 MC p95 DD <= 25%  [ ] 8 DSR >= 0.90  [ ] 9 PBO < 0.35  [x] 10 val CAGR > NIFTY  [x] 11 val CAGR >= 60% of sel  [ ] 12 val DD <= 22%
=> FAIL
================================================================================================================
```

C1 FAIL: 3 of 12 gates pass (2, 10, 11). Selection after-tax CAGR 14.05% vs NIFTY 13.72% with -36.4% drawdown; validation 25.7% vs 14.4% but -30.8%. The switch cost more than it saved (C2 beat C1 in selection and in the report window). The JSON write failed on a container file permission after the report printed; the printed report above is complete. Median month-end universe is 266 shares (the Rs 5 crore floor binds), not 500.
