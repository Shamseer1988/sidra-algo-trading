# "TT 5 Star Wealth Engine" reconstruction: pre-registration (24 Dec 2026)

Research only. No merge, deploy, order or settings change. Committed before any backtest of this study.

## The claim
Trade Talks poster: Rs 10 lakh, Dec 2016 - Nov 2026, 39.0% CAGR, max drawdown -16.1%, Sharpe 1.55, before tax,
"not a live track record". **The rules are not published.** Web search and the operator's public pages give none. So the
claim itself cannot be checked; only a reconstruction of the *kind* of strategy can be tested.

## Clues used (from the poster, and prices looked up before writing this)
- "Rotation of idle money", "parked holding" that fell within 8 days in Jan-Feb 2026 (portfolio -15.3%): SILVERBEES fell
  37% and GOLDBEES 19% from 29 Jan to 2 Feb 2026. Idle cash seems to go to the strongest ETF.
- 4 June 2024, -15.2% in a day: PFC, REC, HUDCO, BHEL, BEL fell 18-25%. Nearly fully invested, concentrated, PSU-heavy.
- "Mostly out of stocks" in 2018-19 and 2022: a market or trend filter. "Multi-baggers": winners are held.
- Costs tripled cost 2.9 points a year: a low turnover, roughly three or four turns of the book a year.
- Fundamentals ("quality") may be used by them. We have none, so they are not tested.

## Reconstruction
Data: nse-bhavcopy-19y, stitched, survivorship-free. Universe: top 500 shares by 126-day median traded value, price >= Rs 20, a
year of history. Score: mean of the percentile ranks of the 6-month and 12-month returns. Eligible: above the 200-day average and
within 20% of the 52-week high. Signals at a close, fills at the next open; no fill on a one-price (locked) day. N equal slots, a
slot is NAV/N when bought, no trimming. Idle money: LIQUIDBEES (6% a year) or, with rotation, whichever of GOLDBEES, SILVERBEES,
MON100, NIFTYBEES has the best 6-month return, if above its 200-day average and that return is over 3%.
Costs: the house delivery charges; slippage 10 bps for the 200 most traded shares, 25 bps for the others, 5 bps for ETFs.

**Grid, all reported (108):** N 5/10/15; exit: below the 100-day average / 20% under the highest close since entry / rank worse than
3N; market filter for new buys: none / at least half the universe above its 200-day average / NIFTY above its 200-day average;
idle money: liquid / rotation; check: weekly / monthly.

**Primary (fixed now): N 10, 100-day average exit, breadth filter, rotation, weekly.**
**Replica:** the grid member whose ten calendar-year returns are closest (RMSE) to the poster's. Chosen by looking at the poster's
own window, so only its result outside that window is evidence.

## Windows, Rs 10 lakh
- P: 1 Dec 2016 - 30 Nov 2026, the poster's window.
- U: 1 Jan 2009 - 30 Nov 2016, which the poster does not show. No rule here was fitted on it.

## Gates (Primary and Replica, after tax: 20% / 12.5% above Rs 1.25 lakh, paid each April)
1. CAGR at least NIFTY + 2 points in P. 2. The same in U. 3. Max drawdown no worse than -25% in P (the poster's own "what to
expect"). 4. The same in U. 5. CAGR above the median of 40 random-pick runs (random order among eligible shares, same rules) in
both windows. 6. CAGR above NIFTY at 3x costs in both windows.

## Also reported
Pre-tax figures as on the poster; the spread of all 108 in both windows; rank correlation of CAGR between windows (does the best
in P stay good in U?); how the best-CAGR-in-P member did in U; result without its three best shares; 4 June 2024 and
29 Jan - 6 Feb 2026 falls. This adds 108 trials to the month's count (163 before).

## Data repair
The lake lacks some sessions (1 Feb 2026, a Sunday Budget session, at least). The old loader reads a previous-close mismatch as a
corporate action and so hides that day's move. Here, on a day when over 30% of shares mismatch, only gaps outside 0.72-1.60 count as
corporate actions. The missing sessions are listed in the results.

## Amendment 1 (before any result was seen)
The first run stopped with an error before printing anything: the lake starts in January 2008, so a year of history does not
exist on 1 January 2009. Window U starts on 1 February 2009 instead.
