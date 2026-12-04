# Phase A: monthly portfolio desk, pre-registration (2 Dec 2026, before any run)

## Question

With a ₹1 lakh monthly contribution, does a rules-based NIFTY 200 portfolio beat
a NIFTY 50 SIP by enough, and steadily enough, after delivery costs and capital
gains tax, to earn paper trading as the system's core desk?

Target context: 15-20% a year (`docs/plans/systematic-system-plan-2026-12-02.md`).

## Honest prior

`factor.py` (29 Nov) already looked at MOM, LOWVOL and MOM-LV on this same
2009-25 data, with these results:
- MOM-LV: 17.7% a year;
- MOM: 16.5% a year;
- equal-weight universe: 14.7% a year;
- the excess was not significant (t 1.07).

The selection-period numbers below are therefore **not** independent evidence.
They test whether the SIP mechanics, costs and tax keep or lose the edge.

The independent checks are:
- the sealed validation data (Jul 2025 - Nov 2026, fetched, never read), used
  once;
- forward paper trading.

## Data

- NSE cash bhavcopy 2008-01 .. 2025-06, every share including later-delisted
  ones (`cm_data/day`).
- Prices are back-adjusted as in `pro_swing_study.py` (amendment A2 of the
  fresh-system pre-registration).
- NIFTY 50 daily closes (`NIFTY_day.json`).
- Dividends are ignored for both the strategies and the benchmark (a price
  index). This biases both down by about 1-1.5% a year.

## Universe (point in time, at each month end)

- EQ series, close ≥ ₹20.
- At least 230 own sessions in the last 252 market days.
- Top 200 by median traded value over the last 126 own sessions.

## Signals

All use adjusted closes, at the last session of the month.

- **MOM:** return from 252 to 21 sessions ago (12-1 month).
- **VOL:** standard deviation of daily returns over the last 252 sessions.
- **MOM-LV:** average percentile rank of MOM (high is good) and VOL (low is
  good).
- **LOWVOL:** lowest VOL.

## Variants (four, fixed; 20 names, equal-weight target)

| Variant | Rule |
|---|---|
| V1 MOM20 | top 20 by MOM |
| V2 MOMLV20 | top 20 by MOM-LV |
| V3 MOMLV20-REGIME | as V2, but if NIFTY closes the month below its 200-day SMA: no buying, all holdings sold, cash held; back in when NIFTY closes a month above it |
| V4 LOWVOL20 | top 20 by LOWVOL |

**Benchmark B: NIFTY 50 SIP.**
- ₹1 lakh into the index each month at the first session's open.
- NIFTYBEES-like cost: 0.05% a buy, no sells until the end.

## SIP mechanics (all variants)

**Contributions.**
- ₹1,00,000 at the first session of each month, January 2010 .. June 2025: 186
  contributions.

**Monthly rebalance.**
- The signal is computed at the previous month's last close. Trades fill at the
  first session's open, with 10 bps of slippage a side.
- A holding is sold when it leaves the top 40 by the variant's score, or the
  universe (a buffer that cuts turnover).
- The cash available (contribution plus sale proceeds, minus tax due) buys:
  - entrants from the top 20, until 20 names are held;
  - then the names furthest below an equal weight of the portfolio value, in
    order.
- Overweight names are not sold.
- Whole shares only. A name whose single share costs more than its target is
  skipped.

**Costs.**
- Delivery charges per order as in `pro_swing_study.charges`: ₹20 brokerage,
  STT 0.1% each side, exchange, SEBI and GST, stamp 0.015% on buys, ₹21.83 DP
  charge on each sell.

**Delisting.**
- A held share that stops trading is sold at its last close. The count of such
  sales is reported.

**Tax** (current Indian rates applied to the whole period, FIFO lots).
- STCG 20% on lots held 365 days or less.
- LTCG 12.5% on gains above ₹1.25 lakh per financial year.
- Within a financial year, short-term losses offset any gains, and long-term
  losses offset long-term gains. No carry-forward.
- Tax is paid from the next April contribution.

**End of period.**
- Value is reported both as held and after selling everything (with tax).

## Measures

- **XIRR** (money-weighted) after costs, before tax and after liquidation tax.
- **Time-weighted monthly returns:** CAGR, max drawdown, calendar-year returns.
- **Turnover,** costs paid, tax paid.

## Pass rule (four trials, Bonferroni: 98.75% intervals)

A variant **PASSES** into Phase B paper only if all of these hold:

1. After-tax XIRR ≥ benchmark after-tax XIRR + 2.0 points.
2. Monthly time-weighted excess over NIFTY is positive in at least 2 of 3
   sub-periods: 2010-14, 2015-19, 2020-Jun 25.
3. Max drawdown is not worse than the benchmark's by more than 10 points.
4. At 1.5× costs (slippage and charges), after-tax XIRR is still ≥ the
   benchmark + 1.0 point.
5. Mean monthly excess over NIFTY has a month-block bootstrap 98.75% CI low
   above 0.

A variant that meets 1-4 but not 5 is reported as **PROMISING (not proven)**.
Shamseer may choose to paper trade it, labelled as such.

**Validation (once, unchanged).**
- Only the variant with the highest after-tax XIRR among PASS, or failing that
  PROMISING, is run on Jul 2025 .. Nov 2026.
- It is CONSISTENT if its time-weighted return beats NIFTY over that window.
- Seventeen months cannot prove anything; this checks that the effect has not
  reversed.

## Selection results (2 Dec 2026, run once, commit 5de8727)

| Variant | XIRR after tax | NIFTY SIP | TWR CAGR | Max DD (NIFTY -29.4%) | Monthly excess [98.75% CI] | Verdict |
|---|---|---|---|---|---|---|
| V1 MOM20 | 18.63% | 11.47% | 16.44% | -37.1% | +0.58% [-0.34, +1.58] | PROMISING |
| V2 MOMLV20 | 16.18% | 11.47% | 17.91% | -21.9% | +0.52% [-0.15, +1.13] | PROMISING |
| V3 MOMLV20-REGIME | 12.78% | 11.47% | 14.66% | -18.0% | +0.24% [-0.60, +1.08] | FAIL |
| V4 LOWVOL20 | 11.04% | 11.47% | 11.85% | -15.9% | +0.03% [-0.42, +0.51] | FAIL |

By the pre-registered rule, the variant for the one-time validation run is the one
with the highest after-tax XIRR among PROMISING: **V1 MOM20**.

Amendment V1, made before the validation run: the window ends on 2026-11-26, the
last day of NIFTY data held (taken from the 5-minute file's daily first open and
last close), so both sides are valued on the same day.

## Validation result (2 Dec 2026, run once, commit 290a61c): V1 MOM20 CONSISTENT

SIP from 2025-07-01 to 2026-11-26 (17 months, ₹17 lakh invested):

| | V1 MOM20 | NIFTY 50 SIP |
|---|---|---|
| Time-weighted return | **+21.5%** | +1.3% |
| XIRR after tax | **14.7%** | 6.8% |
| Max drawdown | -11.3% | -14.3% |
| Value after tax | ₹18.83 lakh | — |

Costs over the window were ₹23,671 and tax ₹40,843.

- The month-by-month record was mixed: V1 lagged in Oct and Nov 2026, when NIFTY
  rallied 12% in November.
- Seventeen months cannot prove an edge. This shows only that the effect did
  not reverse out of sample.
- The validation data is now spent for V1.
- V2 (PROMISING, not validated) may be paper traded alongside V1, labelled as
  such, at Shamseer's choice.

## Amendment V2 (3 Dec 2026, before the run): a second validation run, for V2 MOMLV20

Shamseer plans to put the portfolio desk live on 1 January 2027 with ₹5 lakh
and asked for V2 to be checked the same way, because its selection drawdown
(-21.9%) is much smaller than V1's (-37.1%).

- Same rule, unchanged: V2 is CONSISTENT if its time-weighted return beats
  NIFTY over 2025-07-01 .. 2026-11-26. Run once, with the same script and data
  as the V1 run (commit 290a61c), nothing tuned.
- This is a weaker check than V1's. The window's prices were already seen in
  the V1 run and the E1/turn-of-month holdout runs; V2's own result there was
  not. Seventeen months still cannot prove an edge.
- Whatever the result, the window is then spent for V2 as well.

## Validation result V2 (3 Dec 2026, run once, script as 290a61c): CONSISTENT by the rule, but weak

| | V2 MOMLV20 | V1 MOM20 (2 Dec) | NIFTY 50 |
|---|---|---|---|
| Time-weighted return | +2.8% | +21.5% | +1.3% |
| XIRR after tax (SIP) | 1.6% | 14.7% | 6.8% |
| Max drawdown | -12.9% | -11.3% | -14.3% |

- By the pre-registered rule (time-weighted return above NIFTY) V2 is CONSISTENT,
  by 1.5 points.
- Its SIP return after tax (1.6%) is well below NIFTY's (6.8%); money added
  in later months did badly (Mar 2026 -12.9%, Sep 2026 -5.7%).
- It did not protect better than V1 in this window (-12.9% against -11.3%).
- Reading: the effect has not reversed, but the window gives V2 no support
  over V1. The window is now spent for V2 too.
