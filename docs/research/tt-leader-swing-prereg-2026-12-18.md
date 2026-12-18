# Leader swing (T5), modelled on Trade Talks' open swing trades: pre-registration

Written 18 December 2026, **before any run**. Nothing here is tuned after a result.

## Why

Shamseer shared a screenshot of seven open Trade Talks swing trades (entries 6-8
December 2026: LTTS, MEDANTA, MARICO, BOSCHLTD, AEROPLANE, COFORGE, PARAGMILK).
Their rules are not published. From the daily candles
(`research_notes/tt-swing/`) every trade shared:

- close > EMA20 > EMA50 > EMA200;
- close within about 5% of the 52-week high;
- a strong close, near the day's high;
- entry at the signal day's close;
- stop just under the recent swing low, rounded (1.2-2.6 ATR, 3-11% away);
- target 2R or 3R, half sold there, the rest trailed;
- positions of about ₹45-80k on ₹5 lakh, risk shown as 0.5% or 1%.

He asked that this rule be backtested first, and only then built as a paper
strategy.

## Honest prior

T1 (52-week-high breakout) and T2 (RS leaders) in
`trend-swing-prereg-2026-12-03.md` are the same family. Both made good returns
(T2 22% CAGR) but drew down -52 to -56% and **failed**. T5 differs in its exit:
a swing-low stop, half sold at 2R with the stop moved to entry, and an EMA20
trail. The question is whether that exit keeps the drawdown inside the limits.
This is the seventh candidate tried on the same selection period.

## Data, periods, costs, tax, regime, fills

As `trend-swing-prereg-2026-12-03.md`, unchanged:

- Survivorship-free NSE bhavcopy, adjusted prices.
- Selection 2010-01-01 .. 2025-06-30, warm-up from 2008.
- Top 500 by 60-session median traded value, close ≥ ₹50, 252 sessions of history.
- Delivery costs and slippage of 5 or 15 bps.
- STCG/LTCG tax paid each July.
- No new entries while NIFTY 50 is below its 200-day SMA.
- Signals on completed daily bars fill at the next session's open.
- Stops are checked against the low, and a gap fills at the open.

## T5 rule (one fixed rule)

**Signal on the close of day t, when all of these hold** (adjusted prices):

1. close > EMA20 > EMA50 > EMA200;
2. close ≥ 0.95 × the highest high of the last 252 sessions (including t);
3. (close − low) / (high − low) ≥ 0.70 on day t;
4. stop level = min(0.995 × lowest low of the 10 sessions ending t,
   close − 1.0 × ATR20). The signal is skipped if that is more than 12% below
   the close.

**Rank:** 126-session return, highest first.

**Account:** ₹5,00,000. Risk 1% of equity per trade. Each position is capped at
16% of equity. At most 8 open and 3 new a day. A sold share is not re-bought for
5 sessions. No leverage.

**Exits:**

- The initial stop, until the target is hit.
- Target = fill + 2 × (fill − stop). When the day's high reaches it, sell half
  the shares there (at the open if it gaps above). The remaining stop moves up
  to the fill price. A one-share position sells whole.
- After the half is sold, a close below EMA20 exits the rest at the next open.
- If the stop and the target are both touched on the same day, the stop is
  assumed to fill first.
- No time limit.

**Random-entry control:**

- 20 seeded portfolios.
- On each day T5 enters, they enter the same number of random universe shares
  that are above their 200-day SMA.
- Each control entry uses the same stop rule (capped at 12%), the same exits,
  the same sizing and the same costs.

## Pass rule

The seven checks of the 3 December pre-registration, unchanged:

1. at least 150 trades;
2. after-tax CAGR ≥ NIFTY + 4 points;
3. max drawdown no worse than NIFTY's and no worse than -30%;
4. CI low of the monthly excess > 0;
5. CI low of the lead over random entry > 0, and CAGR above the control median;
6. excess > 0 in 2 of 3 sub-periods;
7. at 1.5× costs, after-tax CAGR ≥ NIFTY + 2 points.

**Intervals at 99.29%** (Bonferroni over the seven candidates now tried on this
period).

**Verdicts:**

- **PROMISING:** everything passes except one CI check.
- **PASS:** goes once, unchanged, to validation (Jul 2025 - Nov 2026, a seen
  window), and then to the paper desk.
- **PROMISING:** may go to paper, labelled unproven.
- **FAIL:** reported plainly. Building the paper strategy is then his decision,
  with the evidence in front of him.

**Information only, not part of the pass:**

- The same rule without the NIFTY regime filter (Trade Talks shows none).
- The same rule on ₹10 lakh.
