# Fresh trading system, Phase 1: research design and pre-registration (1 Dec 2026)

Shamseer approved this list of six candidates unchanged on 1 Dec 2026. It covers
three desks: intraday, swing and F&O. The universe is not limited to the
33-share watchlist. Everything runs paper-only until a candidate earns live
trading under the rules below.

This file fixes the following before any of the new tests is run:
- each rule,
- its universe, data, costs and control,
- what counts as a pass.

A rule that fails is not re-tuned and re-tested under the same name. Any change
made before data is seen is added as a dated amendment at the end.

## 0. What earlier work already says (honest priors)

| Candidate | Closest earlier test | Result |
|---|---|---|
| 1 Results-day ORB | E1, results-day-prereg + holdout-prereg | Selection +0.061R, holdout +0.008R, lead over ordinary days +0.075R (CI > 0). CONSISTENT, paper only. |
| 2 News catalyst | none | nothing yet |
| 3 Momentum breakout | swing.py S1/S2 (29 Nov), NIFTY 200 current members, 2021-25 | Gross +0.3 to +0.6R, but random long entries with the same exits made +0.49R. The signal added nothing; the result was bull market plus survivorship. factor.py MOM: t 1.07. |
| 4 Post-results drift | E4 (5 days, delivery) | +37 bps, ordinary days +48 bps. Beta, not a catalyst. |
| 5 RSI(2) pullback | swing.py S3 | Gross about 0 |
| 6 NIFTY option premium | fo_f1.py (29 Nov), weekly condors and butterflies held to expiry | All FAIL. Credits of 6-25 points against about ₹325 of costs. |

Three of the candidates are therefore re-tests of families that have already
failed. They are re-tested only because the design here removes the specific
weakness found earlier:
- **3 and 5:** survivorship-free data and 2010-2025, which includes the bear and
  flat years 2011, 2015-16 and 2018-20, instead of current members over a 2021-25
  bull run. Position-based sizing replaces ₹250-risk sizing, which charged a fixed
  ₹67 against a ₹250 R.
- **4:** a 20-session hold, a quality filter on the reaction day, and a control
  that separates "results" from "any big up-day".
- **6:** a single-sided put credit spread, which was not tested before and
  collects the skew premium.

The expected pass rate is low, and the report will say so if nothing passes.

## 1. Common ground rules

**Periods**
- **Selection (backtest):** data up to 2025-06-30 only.
  - Swing: 2010-01-01 .. 2025-06-30 (2008-09 is warm-up).
  - Intraday: 2022-04-01 .. 2025-06-30.
  - F&O: 2019-02-01 .. 2025-06-30.
- **Validation (one shot, new rules only):** 2025-07-01 .. 2026-11-30.
  - This window was spent on E1 and turn-of-month only. Its NIFTY 200 5-minute
    prices have been looked at, so for the new rules it counts as a weaker,
    "seen-market" check, not a clean holdout.
  - Only candidates that pass selection are run on it, once, unchanged.
- **Forward paper trading** is the real out-of-sample test (section 4).

**Universes**
- Intraday: the NIFTY 200 5-minute set on the research VM (192 usable shares).
- Swing: a point-in-time universe from the survivorship-free NSE cash bhavcopy
  (`/opt/sidra-lab/cm_data/day`, 2008-2025, delisted names included). On each
  date it is the top 500 EQ-series shares by 60-session median traded value, with
  a close of at least ₹50. Corporate-action gaps are handled as in `factor.py`.
- F&O: NIFTY index options from the NSE F&O bhavcopy (`/opt/sidra-lab/fo_data/opt`).

**Costs**
- Intraday: the live charge schedule plus 2 bps slippage a side (as `edge_scan.py`).
- Swing: delivery charges at the actual position size:
  - brokerage ₹20 an order,
  - STT 0.1% each side,
  - stamp 0.015% on the buy,
  - exchange, SEBI and GST,
  - DP charge ₹21.83 a sell.
  - Slippage 5 bps a side for universe ranks 1-200 and 15 bps for 201-500.
- F&O: ₹20 an order, STT on option sells, exchange, SEBI, stamp and GST, plus
  0.75 point of slippage a leg (as `fo_f1.py`).

**Swing capital and sizing**
- Four slots of ₹12,500 out of ₹50,000. At most 2 new entries a day.
- When more signals arrive than slots, they are ranked by the rule's own ranking.
- Fixed costs are about 0.5% round trip at this size, and this is charged.

**Statistics**
- Session-block bootstrap for intraday; month-block bootstrap for swing and F&O.
- Five candidates are backtested (2-6), so the confidence intervals are Bonferroni
  99% (1 - 0.05/5).

**Fills**
- Signals come from completed bars only.
- Entries fill at the next bar's or next session's open.
- A stop is checked against the bar's low or high. A gap through the stop fills
  at the open.
- Every script asserts that no row after its period end is loaded.

## 2. The six candidates (one fixed rule each)

### C1 Results-day ORB (intraday). No new backtest.

- Exactly E1 at commit efc5844: opening range 09:15-09:30; first 5-minute close
  beyond it between 09:30 and 11:30; enter at the next open; stop at the other
  side of the range; stop floored at 0.8% and skipped above 4%; flat at 15:00.
- Events: results released before 09:15, or after 15:30 on the previous session;
  first filing per (symbol, quarter); filings more than 75 days after the period
  end are dropped.
- Goes straight to forward paper trading.
- Needs a live results feed: the NSE Integrated Filing / Financial Results listing
  read before 09:15.
- Earliest useful date: the Q3 FY27 results season, mid-January 2027.

### C2 News catalyst "Stocks in Play" (intraday)

- **Event:** an NSE corporate announcement from a NIFTY 200 company, disseminated
  between 15:30 on the previous session and 09:00, in one of these subjects:
  - award or receipt of order/contract,
  - buyback,
  - acquisition or merger/amalgamation,
  - bonus or stock split (board approval),
  - credit rating upgrade or downgrade.

  Also an event: a block deal in the share on the previous session.

  Results are excluded here (they are C1).
- **Trade:** C1's mechanics, unchanged, on the event day, so C2 tests only
  whether a non-results catalyst does what results did.
- **Control:**
  - the same mechanics on the same share, on 5 random non-event sessions within
    ±60 sessions;
  - a second control: E1's ordinary-day control numbers, for reference.
- **Data needed:** the NSE corporate announcements archive and the block-deals
  archive, 2022-04 .. 2025-06, downloaded through the NSE pages with Shamseer's
  approval.
- **Feasibility gate:** if no reliable pre-09:15 announcement source can be read
  by the app, C2 is reported but cannot be paper traded.

### C3 Momentum breakout (swing, long only)

- **Entry**, on the close of day t, when all of these hold:
  - NIFTY 50 close > its 200-day SMA (regime);
  - the share's close is its highest close of the last 252 sessions;
  - close > SMA50 > SMA200;
  - traded value ≥ 1.5 × its 50-session average;
  - 126-session return in the top 20% of the universe that day.
- **Buy** at the t+1 open.
- **Rank:** 126-session return, highest first.
- **Exit, whichever comes first:**
  - initial stop at entry − 2 × ATR(20), checked intraday;
  - close below SMA50, exit at the next open;
  - 60 sessions.
- **Control:** for each signal date, a random share from the universe that day
  that is above its 200-day SMA, entered and exited by the same exit rules. The
  lead over this control is the key check that failed on 29 Nov.

### C4 Post-results drift (swing, long only)

- **Event:** C1's event definition. Intraday releases are allowed here, with the
  reaction session being the release day.
- **Entry**, on the reaction session, when all of these hold:
  - close / previous close − 1 ≥ +4%;
  - close in the top 25% of the day's range;
  - traded value ≥ 2 × its 50-session average.
- **Buy** at the next session's open.
- **Exit:** stop at the reaction day's low, checked intraday; otherwise at the
  close of the 20th session after entry.
- **Controls:**
  - (a) the same share on random non-event sessions, entered and exited the same
    way;
  - (b) non-results days in the universe that meet the same price, range and
    value conditions, entered and exited the same way. This tests whether results
    matter or any big up-day does.

  The pass needs the lead over (a). The lead over (b) is reported.
- **Data:** the results calendar from 2022 is already held. Phase 2 extends it
  back to 2015 through the NSE Financial Results archive, so the test covers more
  than one market regime. If that archive cannot be fetched, the test runs on
  2022-25 only.

### C5 RSI(2) pullback in an uptrend (swing, long only)

- **Universe:** ranks 1-200 only (mean reversion needs liquidity).
- **Entry**, on the close of day t, when all of these hold:
  - NIFTY 50 close > its 200-day SMA;
  - share close > its 200-day SMA;
  - Wilder RSI(2) < 5.
- **Buy** at the t+1 open.
- **Rank:** lowest RSI(2) first.
- **Exit, whichever comes first:**
  - a close above SMA5, exit at the next open;
  - 10 sessions;
  - a disaster stop at −12% from entry.
- **Control:** a random share from ranks 1-200 that is above its 200-day SMA, on
  the same date, with the same exits.

### C6 NIFTY weekly put credit spread (F&O)

- **Entry:** at the close 4 trading days before each weekly expiry.
  - Sell the put whose strike is nearest to spot × (1 − σ_w), where σ_w is the
    India VIX on that close / 100 × √(5/252).
  - Buy the put 100 points lower.
  - 1 lot.
- **Exit:** hold to expiry and settle at intrinsic value. Daily bhavcopy has no
  intraday prices, so no management rule is tested.
- **Control:** none applies; the entry dates are fixed by the calendar. In its
  place:
  - the same spread on the call side is reported for comparison;
  - the result is reported by year.
- **Capital fit:** the maximum loss is (100 − credit) × lot. At a 75 lot that is
  about ₹7,000, or 14% of ₹50,000 on one trade, against 0.5% on intraday. C6 can
  therefore be paper traded only. Live trading would need more capital or a
  separate risk rule, which is Shamseer's decision. The current NIFTY lot size is
  checked in Phase 2.

## 3. Backtest pass rule (selection period, C2-C6)

All six checks:

1. n ≥ 100 trades.
2. Mean net return > 0, with the 99% CI low > 0.
   - Intraday is scored in R.
   - Swing and F&O are scored in % of position, or ₹ per lot.
3. Lead over the control, with the 99% CI low > 0. For C6, this is replaced by
   "positive in at least 4 of the 6 full years".
4. Profit factor ≥ 1.1.
5. Mean > 0 at 1.5× costs.
6. Positive in at least 2 of 3 sub-periods:
   - Swing: 2010-14, 2015-19, 2020-Jun 25.
   - Intraday: FY23, FY24, Apr 24-Jun 25.
   - F&O: 2019-20, 2021-22, 2023-Jun 25.

Also reported, but not part of the pass: max drawdown in ₹ at the sizing above,
worst single trade, and trades a month.

**Validation (a pass only), 2025-07 .. 2026-11, once, unchanged.**
- CONSISTENT: mean net > 0 and the lead CI low > 0 at 95%.
- Otherwise the candidate is dropped.

## 4. Forward paper trading: the gate to live

Every candidate that reaches paper trading (C1 now, the others after
validation):

- **Runs as a paper strategy in the app.** It is a separate strategy with
  `live_orders: false`. Its fills are kept out of the live ceilings. It uses the
  same costs as the backtest.
- **The minimum sample before any live decision:**
  - intraday: 100 paper trades;
  - swing and F&O: 50 trades and 6 months.
- **Live is proposed only if all of these hold:**
  - forward mean net > 0;
  - forward mean is not below the backtest mean minus 2 standard errors;
  - paper fills and costs match the model within 20%;
  - there are no risk-rule breaches.
- **Kill rule:** after 50 forward trades, a forward mean below the backtest mean
  minus 2.5 standard errors stops that strategy's paper trading.
- **Live is Shamseer's decision.** It would start at half size, one strategy at a
  time.

Paper trading can falsify a rule quickly, but 100 trades cannot prove a small
edge. The comparison with the backtest expectation is what carries weight.

## 5. Order of work

1. **Phase 2 (data):**
   - cash bhavcopy Jul 2025 .. Nov 2026, for validation only, kept sealed until a
     candidate passes;
   - NSE results archive 2015-2021;
   - corporate announcements and block deals 2022-2025;
   - India VIX daily;
   - the current NIFTY lot size.
2. **Phase 3 (backtests):** C4, C3, C5, C2, C6 in that order. Scripts and tests
   go on a research branch and run on the research VM in a network-less
   container.
3. **Phase 4 (paper engine):** C1 first, ready before mid-January 2027, then any
   survivors. These are code changes on a branch; deployment needs Shamseer's
   approval and happens after 3:40 PM IST.
4. **Phase 5 (forward paper):** section 4.

The research VM holds no Upstox credentials and places no orders. No live
setting is changed by Claude. Pausing RS Pullback's live orders
(`rs-pullback-v1`, `live_orders: false`) is recommended, and Shamseer applies it.

## Amendments

### A1 (1 Dec 2026, Phase 2 data, before any C2-C6 test was run)

What was fetched:

- **Validation cash bhavcopy**, 2025-07-01 .. 2026-11-30.
  - Fetched from the public NSE archives by `cm_fetch_val.py` into
    `/opt/sidra-lab/cm_data/val`.
  - 349 sessions. The 21 weekdays missing are all NSE holidays.
  - Not read by any script yet. It stays sealed until a candidate passes
    selection.
- **NSE Financial Results archive**, 2015-01 .. 2021-12.
  - 8 CSVs, 73,305 rows, in `research_data/nse_results_archive/`.
  - The columns are the same as the 2022-25 file (company name, no symbol), so
    the name matching of `results_day_study.py` applies.
  - With the existing files, C4's calendar covers 2015 .. 2026.
- **NSE block deals**, Dec 2021 .. Dec 2026.
  - 5 CSVs, 9,170 rows, in `research_data/nse_block_deals/`.
- **NIFTY lot size:** 65 since Jan 2026 (75 before). C6 uses the lot size in the
  data for each date.

Not fetched:

- **NSE corporate announcements** (C2). The NSE page freezes for minutes even on
  a one-month range, and the subject filter does not reduce the load. Only April
  2022 was downloaded (11,508 rows), in `research_data/nse_announcements/`.
- C2's announcement-based events therefore have no historical data.
- Proposed, awaiting Shamseer's decision: until a bulk source is found, test C2
  on its block-deal events alone. This would narrow C2; the rule and the pass
  criteria would be unchanged.

India VIX and NIFTY option data for 2025-07 onward are deferred until C6 passes
selection.

**Decision (Shamseer, 1 Dec 2026):** option (a). C2 is tested on block-deal
events only.

### A2 (1 Dec 2026, before the first run of `pro_swing_study.py`)

Implementation details that the text above leaves open. All of them were fixed
before any C3-C5 result was seen.

**Prices**
- Prices are back-adjusted per share. A session counts as a corporate action when
  either:
  - NSE's previous close differs from the stored close by more than 0.5%; or
  - the opening gap is outside 0.72 .. 1.6.

  That level change is removed from all earlier prices.
- Indicators and returns use adjusted prices.
- Raw prices and traded value are used for the ₹50 floor, liquidity ranks and
  the volume tests.

**Universe**
- A share needs 60 own sessions of history.
- On each date it is ranked by the median traded value of its last 60 sessions,
  including that date.

**Holds and exits**
- Holds count the entry session as session 1:
  - C3 exits at the close of session 60 at the latest.
  - C5 exits at the close of session 10 at the latest.
  - C4 exits at the close of the 20th session after the entry session.
- An exit signal on a close fills at the next open.

**Slots and ranking**
- A signal is skipped when one share costs more than the ₹12,500 slot.
- A slot is busy up to and including its exit day.
- A share already held is not bought again.
- C4 has no ranking in the text above. Its ranking is the reaction-day return,
  highest first.

**Controls**
- 5 control draws per trade.
- Controls are not slot-limited.
- The lead is the trade's net minus the mean of its controls.

**Costs**
- Charges are computed at ₹12,500 per leg: about ₹97, or 0.77% round trip, not
  the "about 0.5%" estimated in section 1.
- At 1.5×, both the slippage and the charges are multiplied by 1.5.

**Data gaps**
- Results-calendar names are matched through NSE's current `EQUITY_L.csv` and
  the NIFTY 200 list. Companies delisted since 2015 are not matched; the count
  is reported.

**Sub-periods and C4 control (b)**
- C4's calendar starts in 2015, so its 2010-14 sub-period is empty. C4 can
  therefore pass check 6 only if both 2015-19 and 2020-Jun 25 are positive.
- C4 control (b) covers all qualifying non-results days from 2015.

**Intervals**
- Month-block bootstrap, 4,000 resamples, percentile interval at 99%.

### A3 (2 Dec 2026, before the first run of `pro_put_spread_study.py`)

These were written after C2-C5 had been seen, and before C6 was run.

**Lot size**
- The option extract has no lot-size column, so C6 is scored per 75-unit lot
  throughout, as `fo_f1.py` was.
- Every check is a sign or a ratio, so the lot size changes only the fixed ₹20
  an order slightly.

**Entry and data handling**
- "Nearest strike" breaks a tie toward the lower strike.
- An expiry is skipped when either leg has no close or the sold leg did not
  trade that day.
- A week with fewer sessions than the rule needs (entry before the previous
  expiry) is skipped.
- The exercise STT on a long leg that finishes in the money is charged.

**Checks**
- The 1.5× check multiplies the slippage and the fees by 1.5.
- The year check uses 2019-2024, by expiry year.
