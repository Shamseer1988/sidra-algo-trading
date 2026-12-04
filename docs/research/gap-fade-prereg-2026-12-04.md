# Gap Fade study (Trade Talks baskets): pre-registration

Written 4 December 2026, before any data was looked at for it.

## Question

Shamseer sent screenshots of three intraday baskets sold by Trade Talks
(smallcase.tradetalks.co.in, data as of 23 Nov 2026, "sized for ₹1 lakh"):

| Basket | Claimed CAGR since 2023 | Max DD | Win | Trades |
|---|---|---|---|---|
| Gap-Up Fade | +22.2% | −13.3% | 57% | 4,144 |
| Gap-Up Fade 1:1.5 | +20.8% | −13.9% | 58% | 4,144 |
| Gap Fade + Gap-Down Continuation | +33.9% | −15.5% | 54% | 5,367 |

Only the card text is visible without a Trade Talks login: "short NSE stocks
that gap up 1%+ on heavy volume but open weak: short the break of the first
5-minute candle low"; "fade a weak gap-up (1%+ up, red first candle)" plus a
gap-down continuation short. The claims are backtests; costs are not stated.

Do these rules, as written below, make money after costs, and does the
"red first candle on heavy volume" filter beat ordinary gapping shares?

Shamseer chose the defaults below ("Go Default") instead of sending the full
rules. This is therefore a test of the stated idea, not a replication of
their exact system.

Prior: low. Gap fade failed three times here: watchlist33 −0.059R
(29 Nov), NIFTY 200 gross +0.03..+0.08R below costs, results-day gap fade
(1 Dec). A first-candle stop is tight, so cost per R is large.

## Data

- **Universe, each day:** the top 500 NSE EQ shares by 60-session median
  traded value, close the day before ≥ ₹50 (the same survivorship-free
  universe as the Intraday Recovery study, 4 Dec).
- **Prices:** the Upstox 5-minute candles already on the research VM for that
  universe (1,163 shares). Universe share-days without candles are counted
  and reported.
- **Selection:** 2022-04-01 .. 2025-06-30, sub-periods 2022-04..2023-06,
  2023-07..2024-06, 2024-07..2025-06.
- **Validation:** 2025-07-01 .. 2026-11-26, run once, only if a variant
  passes selection. Partly seen (NIFTY 200 shares were in earlier holdouts).

## The rule

First bar = 09:15-09:20. `gap = open / prev_close − 1` (open of the first bar).

- **Heavy volume:** first-bar volume ≥ 2 × the mean first-bar volume of that
  share over its previous 20 sessions with candles (skip if fewer than 20).
- **Red first candle:** first-bar close < first-bar open.
- **Band filter:** skip if the first bar's high or low is within 1% of
  prev_close × (1 ± b) for b in 5%, 10%, 20%.
- **Entry (short):** the first bar from 09:20 whose low trades below the first
  bar's low, up to the bar ending 10:30. Fill at the first bar's low, or at
  the bar's open if it opens below it.
- **Stop:** the first bar's high. Skip if it is more than 5% above entry. A
  bar opening above the stop fills at its open.
- **Target:** entry − k × R. **Exit** at 15:00 (open of the 15:00 bar) if
  neither is hit.
- **Same-bar rule (pessimistic):** if a bar reaches both stop and target, it is
  a stop; in the entry bar, a high at or above the stop is a stop.
- **At most 3 trades a day** per variant, first triggered first; ties by
  volume ratio, highest first.
- **Size:** 1R = stop − entry. Rupees reported at ₹500 risk a trade (₹1 lakh,
  0.5%), quantity capped so notional ≤ ₹5 lakh (5x intraday leverage).

**Variants (the only ones; Bonferroni 98.75% intervals):**

| | Gap | Target |
|---|---|---|
| A Gap-up fade | gap ≥ +1% | k = 2 |
| B Gap-up fade 1:1.5 | gap ≥ +1% | k = 1.5 |
| C Gap-down continuation | gap ≤ −1% | k = 2 |
| D Combo | A and C signals pooled, 3 a day | k = 2 |

## Costs

Live-measured intraday charges (about 14 bps round trip) plus slippage of
2 bps a side for universe ranks 1-200 and 8 bps a side for ranks 201-500.
Also run at 1.5x costs.

## Control

For each signal day: 20 random draws, as many as the rule took, from universe
shares with the same gap condition that do NOT meet the red-candle and volume
filters, traded with the same entry, stop, target, exit and costs. If a drawn
share never breaks its first-bar low, it is redrawn. Lead = rule mean R −
control mean R.

## Pass (all must hold, per variant)

1. ≥ 300 trades in selection;
2. mean net R > 0 and month-block bootstrap 98.75% CI low > 0;
3. lead over the control: CI low > 0;
4. mean net R > 0 in at least 2 of the 3 sub-periods;
5. mean net R > 0 at 1.5x costs.

PROMISING if only check 2 or 3 fails on its interval. Otherwise FAIL.

If a variant passes: validation once; then forward paper in the app (paper
fills match live within 0.02R), live only after 100 paper trades with mean −
2 SE > 0. Also reported for comparison with the claims: win rate, trades a
year, and rupee CAGR / max drawdown on ₹1 lakh without compounding.

## What will not be done

No other gaps, volume multiples, windows, stops or targets will be tried on
the selection period. If all four fail, the idea is closed. No live setting,
NAS job or deploy is involved.
