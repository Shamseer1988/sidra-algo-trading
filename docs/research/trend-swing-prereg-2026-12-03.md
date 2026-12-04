# Trend-following swing desk, S1: pre-registration (3 Dec 2026, before any run)

## Question

Can a long-only, daily-bar, trend-following swing portfolio on liquid NSE shares,
holding for weeks to months, beat a NIFTY 50 buy-and-hold by a clear margin, with
a smaller drawdown, **after delivery costs and capital-gains tax, without
leverage**, and does its entry signal beat a random entry with the same exits?

Prompted by a vendor report Shamseer shared (Trade Talks Algo, "Swing Strategy:
Results", 2 Dec 2026): NSE daily bars, Dec 2016 - Nov 2026, ₹10 lakh, 28.3% CAGR,
-20.2% max drawdown, 690 trades, 63% win rate, profit factor 1.9, average win
+10.6% / loss -8.3%, MTF leverage up to 2.38x (average 0.58x). Its rules are not
disclosed, so it cannot be reproduced. Its own notes say the result was selected
from many variants, delisted shares are missing and tax is excluded. This study
builds our own strategies of the same kind and tests them under stricter
conditions. Nothing from that report is used except its general shape.

## Honest prior (what our own work already says)

- **C3 momentum breakout** (1-2 Dec, `pro_swing_study.py`, top 500, 2010-25):
  **FAIL.** +0.32% a trade, but random uptrend shares with the same exits made
  +0.70%. Its holds were capped at 60 sessions, slots were ₹12,500 (0.77% round
  trip in costs) and it was scored per trade, not as a portfolio.
- **C5 RSI(2)**: a real entry signal (+0.44% over control), eaten by costs at
  ₹12,500.
- **Swing Trend Pullback** (NAS, NIFTY 200, 2 years): -₹33 a trade out of sample.
- **Factor study** (29 Nov) and **Phase A V1 MOM20**: cross-sectional momentum
  is the one effect that has held up here (V1 16.4% TWR CAGR 2010-25 vs NIFTY;
  validation Jul 2025 - Nov 2026 +21.5% vs +1.3%), though its excess was not
  statistically significant.

The prior is therefore: **momentum is real here, a breakout entry on its own has
not been, and costs at small sizes kill thin edges.** What this study changes
from C3:

1. Holds are not capped: winners run until the trend exit (the vendor's average
   win of +10.6% needs that).
2. Positions are sized for a ₹10 lakh account (about ₹70k-1L each), where
   delivery costs are about 0.25% round trip, not 0.77%.
3. It is judged as a portfolio (CAGR, drawdown, tax), as the vendor report is.
4. The random-entry control is kept, so the entry has to earn its place.

## Data

- NSE cash bhavcopy, EQ series, every share including later-delisted ones
  (`/opt/sidra-lab/cm_data/day`, 2008-01 .. 2025-06).
- Prices back-adjusted exactly as in amendment A2 of
  `pro-system-prereg-2026-12-01.md` (previous-close mismatch > 0.5%, or opening
  gap outside 0.72 .. 1.6). Indicators use adjusted prices; the ₹50 floor,
  liquidity ranks and volume tests use raw prices and traded value.
- NIFTY 50 daily closes (`NIFTY_day.json`), price index.
- Dividends are ignored for the strategies and the benchmark alike (both biased
  down by about 1-1.5% a year).
- Every script asserts that no row after its period end is loaded.

## Periods

- **Warm-up:** 2008-01 .. 2009-12 (indicators only, no trades).
- **Selection:** 2010-01-01 .. 2025-06-30. Sub-periods 2010-14, 2015-19,
  2020 - Jun 2025.
- **Validation, once, unchanged:** 2025-07-01 .. 2026-11-30 (`cm_data/val`).
  This window has already been used for V1 MOM20, E1 and turn-of-month, so for
  this study it is a weaker, "seen-market" check, not a clean holdout. That is
  stated in the final report.
- **Forward paper trading** on the swing desk is the real out-of-sample test.

## Universe (point in time, each session)

- EQ series, raw close ≥ ₹50.
- At least 252 own sessions of history.
- Top 500 by median traded value of the last 60 own sessions, including that
  day.

## Common portfolio rules (all three candidates)

**Account**
- ₹10,00,000 at 2010-01-01, no additions or withdrawals. Cash earns nothing.
- **No leverage.** Total position value at entry ≤ account equity.

**Regime**
- No new entries when NIFTY 50 closed below its 200-day SMA the day before.
- Positions already held are managed by their own exits; the regime never
  forces a sale.

**Sizing**
- Risk per trade: 1% of current equity = (entry price - initial stop) × shares.
- Capped at 10% of current equity per position. Whole shares.
- At most 12 open positions; at most 3 new entries a day.
- A signal is skipped if the cash available cannot buy at least one share, or if
  the share is already held. A share sold is not re-bought for 5 sessions.
- When more signals arrive than room, they are taken in the candidate's own
  rank order.

**Fills**
- Signals use completed daily bars. Entries fill at the next session's open.
- A stop is checked against the session's low; a gap through it fills at the
  open, otherwise at the stop.
- An exit signal on a close fills at the next session's open.
- No circuit or liquidity limits are modelled beyond the universe filter; this
  is stated as a limitation.

**Costs** (delivery, at the actual order size, as `portfolio_desk_study.py`)
- Brokerage ₹20 an order, STT 0.1% each side, stamp 0.015% on buys, exchange,
  SEBI and GST, DP ₹21.83 a sell.
- Slippage 5 bps a side for liquidity ranks 1-200, 15 bps for 201-500.

**Tax**
- FIFO per position. STCG 20% (held ≤ 365 days), LTCG 12.5% above ₹1.25 lakh a
  financial year. Losses set off within the year, short against short first.
- Tax for a financial year is paid out of the account on the first session of
  the next July (so it compounds as it would in life).
- Every figure is reported before and after tax; the pass rule uses after tax.

## The three candidates (one fixed rule each; nothing is tuned)

### T1. 52-week-high trend breakout

- **Entry** on the close of day t when all hold:
  - close is the highest close of the last 252 sessions;
  - close > SMA50 > SMA200, and SMA200 higher than 21 sessions ago;
  - traded value ≥ 1.5 × its 50-session average.
- **Rank:** 126-session return, highest first.
- **Initial stop:** entry - 2.5 × ATR(20).
- **Exit:** chandelier trail. Close below (highest close since entry -
  3 × ATR(20)) exits at the next open. The stop never moves down. No time limit.

### T2. Relative-strength leaders

- **Evaluated** on the last session of each week only.
- **Entry** when all hold:
  - 126-session return minus NIFTY's 126-session return is in the top 10% of the
    universe that day;
  - close > SMA50 > SMA200;
  - close within 15% of its 252-session high.
- **Rank:** that relative return, highest first.
- **Initial stop:** entry - 2.5 × ATR(20).
- **Exit:** a close below SMA50 exits at the next open; or the RS rank falls out
  of the top 30% on a weekly evaluation. No time limit.

### T3. Volatility-contraction breakout

- **Trend template** on day t:
  - close > SMA50 > SMA150 > SMA200, SMA200 higher than 21 sessions ago;
  - close ≥ 1.3 × the 252-session low and ≥ 0.75 × the 252-session high.
- **Contraction:** the 20 sessions before t have a high-low range ≤ 15% of their
  highest high, and ATR(10) ≤ 0.75 × ATR(50).
- **Breakout:** close on t above the highest high of those 20 sessions, with
  traded value ≥ 1.5 × its 50-session average.
- **Rank:** 252-session return, highest first.
- **Initial stop:** the lowest low of those 20 sessions. The signal is skipped
  if that is more than 10% below the close on t.
- **Exit:** chandelier trail as T1 (3 × ATR(20) from the highest close).
  No time limit.

## Controls and references

- **Random-entry control (the key check):** for each candidate, 20 seeded
  portfolios that on every day the candidate makes entries, enter the same number
  of random universe shares that are above their 200-day SMA (and not held), with
  the candidate's own initial stop, exit, sizing and costs.
  - Trade-level lead = trade net % minus the mean of that day's control trades.
  - Portfolio lead = candidate after-tax CAGR minus the control median.
- **NIFTY 50 buy-and-hold** of the same ₹10 lakh (index entry cost 0.05%).
- **Reference only, not part of the pass:** V1 MOM20 monthly rebalance on the
  same ₹10 lakh lump sum, to show whether daily trend timing adds anything to
  the momentum desk already on paper.

## Measures (as the vendor report, plus ours)

CAGR before and after tax; max drawdown; longest time below a previous peak;
Sharpe and Sortino (daily, risk-free 0); annual volatility; CAGR ÷ max drawdown;
trades; win rate; profit factor; average win and loss; average holding days;
profitable months; positive years; best and worst month and day; average and
maximum exposure; monthly return table with NIFTY by year; costs and tax paid;
return in NIFTY's up and down years.

## Pass rule (three candidates, Bonferroni: 98.33% intervals)

A candidate **PASSES** to validation only if all hold on 2010 - Jun 2025:

1. At least 150 trades.
2. After-tax CAGR ≥ NIFTY CAGR + 4.0 points.
3. Max drawdown no worse than NIFTY's over the same period, and no worse than
   -30%.
4. Mean monthly excess over NIFTY: month-block bootstrap (4,000 resamples)
   98.33% CI low > 0.
5. Trade-level lead over the random-entry control: month-block bootstrap
   98.33% CI low > 0, and after-tax CAGR above the control median.
6. Positive excess over NIFTY in at least 2 of the 3 sub-periods.
7. At 1.5× costs (charges and slippage), after-tax CAGR still ≥ NIFTY + 2.0.

A candidate that meets everything except 4 or 5 (one CI check) is
**PROMISING (not proven)**. Failing 5 alone means the exits and sizing make the
money and the entry does not; that is reported plainly.

Also reported, not part of the pass: the same rules with 1.5× MTF leverage at
12% a year interest (to compare with the vendor's figure), and at ₹2 lakh
capital (the realistic paper size, where costs are about 0.5% round trip).

**Validation (Jul 2025 - Nov 2026, once, unchanged).** Only the candidate with
the highest after-tax CAGR among PASS, or failing that PROMISING, is run. It is
**CONSISTENT** if its time-weighted return beats NIFTY over the window and its
max drawdown is within 10 points of NIFTY's. Seventeen months prove nothing; this
checks that the effect has not reversed.

## Work after this document (each step waits for Shamseer's go)

- **S2.** `apps/api/scripts/trend_swing_study.py` and tests, research only:
  reads the bhavcopies, imports nothing from the application, writes nothing to
  any database and cannot place an order. Runs on the research VM.
- **S3.** One run on the selection period; results appended here, unchanged
  rules.
- **S4.** One validation run, if a candidate qualifies.
- **S5.** The report, in the vendor report's layout (headline figures, account
  value vs NIFTY on a log scale, drawdown, monthly returns, portfolio
  statistics), as a PDF and a page. Unlike the vendor report it states: how many
  variants were tested (three, all shown), selection and validation separately,
  after-tax figures, the random-entry control, and the limitations above.
- **S6.** Only if a candidate is CONSISTENT: paper trading on the swing desk,
  with its own forward gate (50 trades and 6 months, measured against the
  backtest). Live is a separate decision.

## Amendments

### A1 (3 Dec 2026, S2, before any run on real data)

Implementation details the text above leaves open, fixed in
`trend_swing_study.py` before it was run on the bhavcopies. Only synthetic test
data has been through it.

**Indicators**
- ATR is the simple mean of true range (as `pro_swing_study.py`).
- The 252-session high and low (T1, T2, T3) are of adjusted closes.
- T3's base: the highest high and lowest low (adjusted) of the 20 sessions
  before t; ATR(10) and ATR(50) are measured at t-1, the base's last day.
- T2's RS percentile ranks the universe that day. A held share that has left
  the top 500 is placed among the universe's values.

**Portfolio**
- Sizing uses equity at the previous close.
- On the entry day the hard stop is checked against that day's low and fills at
  the stop (the open was the entry).
- A share with no session on a day is neither stopped nor exited that day; a
  pending exit fills at its next open.
- Delisted: sold at its last adjusted close on the first market day without a
  session.
- If a July tax payment exceeds cash, the shortfall is carried as negative cash
  at 12% a year until sales cover it.
- The after-tax end value sells everything on the last day: slippage, sell
  charges and tax on the open gains included.
- NIFTY's after-tax value pays LTCG on its gain at the end.

**Controls**
- 20 seeded portfolios per candidate. On each day the candidate's portfolio
  made entries, the control enters the same number, drawn at random from
  universe shares above their 200-day SMA on the signal day.
- Initial stop: T1/T2 controls use 2.5 × ATR(20) (5% of the price if ATR is
  missing). T3 controls use the 20-session low before the signal day, but no
  more than 10% below its close (random shares rarely have a base).
- Exits, sizing, costs and tax are the candidate's.

**Statistics**
- Sharpe and Sortino from daily equity changes, risk-free 0, × √252.
- Monthly returns from month-end equity; the first month against the starting
  capital.
- The leverage information run: 1.5% risk, 15% cap, cash floor -0.5 × equity,
  12% a year on borrowed money.

### A2 (3 Dec 2026, before any run on real data): a fourth candidate, T4

Added at Shamseer's request for a stronger candidate, before S3 and before any
result was seen. It combines the one effect that has held up in our data
(12-1 month momentum, V1 MOM20) with a trend-following exit that lets winners
run.

**T4. Momentum leaders with a trend exit**
- **Evaluated** on the last session of each week only.
- **Entry** when all hold:
  - MOM (adjusted close 21 sessions ago over 252 sessions ago, minus 1) is in
    the top 20 of the universe that day;
  - close > SMA200.
- **Rank:** MOM, highest first.
- **Initial stop:** entry - 2.5 × ATR(20).
- **Exit:** the chandelier trail of T1 (close below the highest close since
  entry - 3 × ATR(20), sold at the next open). No time limit.
- **Control:** as T1/T2 (2.5 × ATR(20) stop, the same exits).

With four candidates the Bonferroni level becomes **98.75%** (1 - 0.05/4) for
checks 4 and 5. Every other rule is unchanged.

## S3 selection results (3 Dec 2026, run once, commit e775956)

2010-01-04 .. 2025-06-30, ₹10 lakh, no leverage, after costs and tax. NIFTY 50
buy-and-hold: after-tax CAGR 10.09%, max drawdown -38.4% (23 Mar 2020).

| | T1 52w breakout | T2 RS leaders | T3 VCP breakout | T4 momentum + trend exit |
|---|---|---|---|---|
| After-tax CAGR | 8.55% | **22.10%** | 4.93% | **16.40%** |
| At 1.5x costs | 6.08% | 20.51% | 4.47% | 15.49% |
| ₹10L became (after tax) | ₹35.6L | **₹2.20 cr** | ₹21.1L | ₹1.05 cr |
| Max drawdown | -45.1% | **-56.0%** | -20.9% | -52.1% |
| Longest below a peak (sessions) | 1,065 | 900 | 1,469 | 864 |
| Trades / win rate / PF | 1,099 / 33% / 1.31 | 912 / 35% / 1.95 | 314 / 39% / 1.80 | 1,001 / 38% / 1.63 |
| Avg win / loss | +26.2% / -10.1% | +35.8% / -9.2% | +18.7% / -6.4% | +28.1% / -10.0% |
| Sharpe | 0.56 | 1.18 | 0.66 | 0.91 |
| Monthly excess [98.75% CI] | -0.08% [-1.12, +1.01] | +1.00% [-0.20, +2.24] | -0.53% [-1.42, +0.40] | +0.54% [-0.67, +1.79] |
| Lead over random entry [98.75% CI] | +1.35% [-0.94, +3.89] | **+5.68% [+2.04, +10.01]** | +1.45% [-1.49, +5.41] | **+4.05% [+1.86, +6.38]** |
| Random-entry control median CAGR | 7.63% | 2.22% | 2.83% | 7.15% |
| Checks passed (of 7) | 2 | 5 (fails 3, 4) | 2 | 5 (fails 3, 4) |
| **Verdict** | **FAIL** | **FAIL** | **FAIL** | **FAIL** |

Information only: with 1.5x MTF leverage, T2 28.66% (drawdown -72.0%), T4
20.54% (-69.7%). At ₹2 lakh capital, T2 21.56%, T4 15.26%.

Calendar years, T2: 2010 +43, 2011 -22, 2012 +12, 2013 -7, 2014 +99, 2015 +18,
2016 +13, 2017 +118, 2018 -37, 2019 -10, 2020 +84, 2021 +72, 2022 -4, 2023 +42,
2024 +35, 2025 (to June) +9.

What this says:
- **No candidate passes, so nothing goes to validation (S4).** The rule is applied
  as written.
- **For the first time in this project an entry signal beats random entry with
  the same exits, clearly:** T2 by +5.7% a trade and T4 by +4.1%, both with the
  98.75% interval above zero, across about 900-1,000 trades each. The random
  portfolios with T2's exits made only 2.2% a year. C3 (29 Nov, 1 Dec) failed
  exactly this check.
- **Both fail on drawdown.** T2 fell 56% in 2018-19 and T4 52% into 2020. The
  NIFTY 200-day filter did not protect them: in 2018 small and mid caps
  crashed while NIFTY stayed above its average. Their monthly excess interval
  also reaches just below zero, because the returns come in a few big years.
- T1 and T3 do not beat NIFTY after costs and tax.
- Compared with the vendor report: T2's 2017 - Jun 2025 years compound to about
  27% a year, close to its 28.3%, without leverage, but with a much deeper
  drawdown than the -20.2% it states. That figure could not be reproduced by
  any of these rules.

Any rule changed to cut the drawdown would now be designed after seeing this
data. It must be pre-registered as a new candidate, and its selection-period
result counts as in-sample; only the validation window and forward paper
trading can judge it.

## A3 (3 Dec 2026): S3b, drawdown control for T2 and T4 — written AFTER S3 was seen

**Status: in-sample.** These rules were designed after the S3 results above
were seen, to address the drawdown that failed T2 and T4. Their 2010-2025
result can therefore overstate what they will do. A PASS here is not proof.
It only earns the validation run (Jul 2025 - Nov 2026, once) and then forward
paper trading, which are the real tests.

**Candidates**
- **T2B_RS_BREADTH:** T2 with the two changes below.
- **T4B_MOM_BREADTH:** T4 with the two changes below.

**Changes**
1. **Universe:** only the 200 most liquid shares (60-session median traded
   value rank ≤ 200, the same ranking as before). RS percentiles (T2B), the
   momentum top 20 (T4B) and the random-entry controls are all drawn from
   these 200.
2. **Breadth filter:** new entries only on days when, in addition to NIFTY
   above its 200-day SMA, more than 50% of the top-500 universe closes above
   its own 200-day SMA (shares without a 200-day SMA are left out of the
   count). Open positions are not sold because of the filter; their exits are
   unchanged.

Everything else (sizing, stops, exits, costs, tax, controls, the seven checks)
is unchanged. Bonferroni over the two S3b candidates: **97.5%** intervals for
checks 4 and 5. No other variant will be run on the selection period.

### S3b results (3 Dec 2026, run once, commit 093d729): both FAIL

In-sample (see A3). NIFTY 50: 10.09% after tax, drawdown -38.4%. The breadth
filter allowed new entries on 69% of sessions.

| | T2 (S3) | **T2B** | T4 (S3) | **T4B** |
|---|---|---|---|---|
| After-tax CAGR | 22.10% | **14.23%** | 16.40% | **11.59%** |
| Max drawdown | -56.0% | **-35.7%** (31 Aug 2020) | -52.1% | **-43.5%** (22 May 2025) |
| ₹10L became | ₹2.20 cr | ₹78.5L | ₹1.05 cr | ₹54.7L |
| Trades / PF | 912 / 1.95 | 853 / 1.92 | 1,001 / 1.63 | 849 / 1.48 |
| Lead over random entry | +5.68% | +3.26% [+1.01, +5.89] | +4.05% | +3.73% [+1.82, +5.79] |
| Monthly excess [97.5% CI] | | +0.35% [-0.65, +1.32] | | +0.13% [-0.86, +1.17] |
| Checks passed | 5 | 5 (fails 3, 4) | 5 | 3 (fails 2, 3, 4, 7) |

- The filter cut T2's drawdown from -56% to -36%, now better than NIFTY's, but
  not to the -30% the rule demands, and it took 8 points a year of return
  with it.
- T4B is barely above NIFTY and falls 43.5%, the deepest in May 2025.
- The entry edge over random entry survives in both (interval above zero),
  so the stock selection is real; what fails is turning it into a portfolio
  that is smoother than the index.
- As A3 says, no further variant is run on the selection period. This study
  closes with no strategy passing; the next step is the report (S5).
