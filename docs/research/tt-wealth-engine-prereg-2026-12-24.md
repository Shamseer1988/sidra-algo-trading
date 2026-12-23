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

---

## Results (24 Dec 2026)

From 8158168. Log: `research_notes/tt-wealth-engine/` (main checkout, not committed). Self-check passed; the scripts have no pytest
tests because the API test image has no numpy.

**No reconstruction comes near the poster.** Of 108 variants none reached 39% in the poster's window (best 28.6%), and the smallest
drawdown was -38.6% against the claimed -16.1%. This does not show the poster is false: their rules are unknown and may use
fundamentals or something else we did not test.

NIFTY: P 12.2% (DD -38.4%), U 14.4% (DD -28.0%). P = Dec 2016 - Nov 2026, U = Feb 2009 - Nov 2016.

| | Primary | Replica | Best in P |
| --- | --- | --- | --- |
| Rules | N10/sma/breadth/rotate/week | N5/sma/nifty/rotate/month | N5/sma/none/liquid/month |
| P CAGR / DD before tax | 11.7% / -65.7% | 23.6% / -53.5% | 28.6% / -54.0% |
| P CAGR / DD after tax | 9.1% / -66.1% | 20.4% / -55.0% | 24.3% / -55.6% |
| P after tax, 3x costs | 5.4% | 17.3% | 20.7% |
| P without the 3 best shares (before tax) | 7.9% | 13.6% | 15.2% |
| P random-pick median (after tax) | 8.0% | 7.2% | 13.5% |
| U CAGR / DD before tax | 30.5% / -32.0% | 42.4% / -37.2% | 35.3% / -48.1% |
| U CAGR / DD after tax | 26.8% / -32.0% | 36.7% / -37.2% | 30.7% / -49.2% |
| U after tax, 3x costs | 23.6% | 34.2% | 27.5% |
| U without the 3 best shares (before tax) | 26.2% | 38.6% | 30.4% |
| U random-pick median (after tax) | 24.1% | 18.3% | 18.1% |
| Gates | 2/6 FAIL | 4/6 FAIL | 4/6 FAIL |

**All three FAIL**, each on the two drawdown gates; the Primary also on CAGR and 3x costs in P.

**Reading.**
- Median CAGR of the 108: P 15.5%, U 25.1%. Rank correlation of CAGR between the windows -0.30: the best rules in one period were not the best in the other.
- The Replica was chosen by its fit to the poster, and is still 25 points a year off (RMSE).
- Picking by momentum beat random eligible shares in both windows for the Replica and Best-in-P (38 to 40 of 40 runs). The selection effect looks real; the drawdown is the problem.
- Without RVNL, APARINDS and HEGAM the Replica's P result falls from 23.6% to 13.6%. The poster claims only a 3-point fall for its own.
- Parking idle money in the strongest ETF did not raise the median result in P.
- Monthly checks beat weekly ones in P.
- Price jumps were checked after the run: excluding every candidate share with a day beyond +25%/-30% moves CAGR by under a point.
- Returns exclude dividends. 108 trials were added to the month's count (271 now), so the best figures are flattered by choice.

**Earlier studies.** Only two sessions are missing from the lake, 1 Feb 2026 and 8 Nov 2026. Both fall in the report-only period of the
December portfolio studies, so their gates are unaffected, but their report-period figures (July 2025 - Nov 2026) hide those two days' moves.

### All 108 (before tax, Rs 10 lakh)

| Variant | P CAGR | P DD | U CAGR | U DD |
| --- | --- | --- | --- | --- |
| N5/sma/none/liquid/month | 28.6% | -54.0% | 35.3% | -48.1% |
| N5/sma/none/rotate/month | 27.7% | -54.5% | 35.6% | -48.2% |
| N5/sma/breadth/rotate/month | 25.6% | -53.1% | 25.5% | -41.7% |
| N5/sma/breadth/liquid/month | 24.9% | -48.8% | 18.3% | -41.9% |
| N15/sma/none/liquid/month | 24.8% | -54.5% | 24.5% | -33.3% |
| N15/sma/none/rotate/month | 24.4% | -54.1% | 24.5% | -33.3% |
| N5/sma/nifty/rotate/month | 23.6% | -53.5% | 42.4% | -37.2% |
| N5/sma/nifty/liquid/month | 23.5% | -47.1% | 42.3% | -37.2% |
| N5/trail/breadth/liquid/month | 22.6% | -41.9% | 10.5% | -59.7% |
| N5/trail/breadth/rotate/month | 22.4% | -46.0% | 17.0% | -52.7% |
| N15/trail/nifty/liquid/week | 22.0% | -52.7% | 24.6% | -38.6% |
| N5/trail/nifty/liquid/week | 21.8% | -61.2% | 15.3% | -51.5% |
| N10/trail/nifty/liquid/week | 21.4% | -57.2% | 26.0% | -45.9% |
| N5/trail/none/liquid/week | 21.1% | -58.3% | 24.1% | -33.8% |
| N5/trail/none/rotate/week | 21.1% | -58.0% | 24.4% | -33.5% |
| N10/sma/breadth/rotate/month | 21.0% | -48.8% | 19.2% | -42.5% |
| N10/sma/breadth/liquid/month | 20.5% | -38.6% | 11.8% | -42.7% |
| N10/trail/none/liquid/week | 20.5% | -59.6% | 20.0% | -34.8% |
| N10/trail/none/rotate/week | 20.3% | -59.7% | 20.0% | -34.7% |
| N15/trail/none/liquid/week | 19.8% | -57.7% | 22.0% | -29.6% |
| N10/sma/none/liquid/month | 19.7% | -58.3% | 27.9% | -31.6% |
| N10/rank/none/liquid/month | 19.6% | -54.2% | 23.1% | -37.8% |
| N15/trail/none/rotate/week | 19.6% | -57.8% | 21.9% | -29.6% |
| N5/rank/none/liquid/month | 19.5% | -59.4% | 18.7% | -60.0% |
| N10/rank/none/rotate/month | 19.2% | -53.4% | 23.1% | -37.9% |
| N10/sma/none/rotate/month | 18.9% | -58.7% | 28.0% | -31.7% |
| N15/trail/breadth/liquid/month | 18.7% | -42.3% | 17.8% | -34.6% |
| N15/sma/breadth/rotate/month | 18.5% | -50.5% | 25.3% | -36.0% |
| N15/sma/breadth/liquid/month | 18.4% | -40.4% | 17.2% | -36.1% |
| N15/trail/breadth/rotate/month | 18.4% | -53.2% | 24.5% | -34.5% |
| N5/rank/none/rotate/month | 18.3% | -62.2% | 19.1% | -59.9% |
| N15/trail/nifty/rotate/week | 18.2% | -58.1% | 28.0% | -38.6% |
| N10/trail/nifty/rotate/week | 17.9% | -62.2% | 29.5% | -46.0% |
| N15/rank/none/liquid/month | 17.8% | -56.8% | 24.0% | -35.1% |
| N5/trail/nifty/rotate/week | 17.7% | -68.6% | 18.1% | -51.6% |
| N15/rank/none/rotate/month | 17.6% | -56.2% | 24.2% | -35.3% |
| N5/rank/none/liquid/week | 17.6% | -78.2% | 22.8% | -51.4% |
| N5/rank/none/rotate/week | 17.3% | -78.2% | 23.3% | -51.7% |
| N10/sma/nifty/liquid/month | 17.2% | -55.6% | 28.7% | -31.3% |
| N10/rank/breadth/liquid/month | 17.2% | -43.2% | 13.0% | -39.0% |
| N10/sma/nifty/rotate/month | 17.0% | -61.4% | 29.2% | -30.5% |
| N15/trail/breadth/liquid/week | 16.9% | -44.3% | 26.6% | -33.2% |
| N10/trail/breadth/liquid/week | 16.9% | -47.8% | 22.8% | -41.0% |
| N5/rank/breadth/liquid/month | 16.7% | -47.2% | 10.9% | -51.6% |
| N10/rank/breadth/rotate/month | 16.6% | -53.8% | 19.6% | -40.5% |
| N15/trail/none/liquid/month | 16.5% | -52.3% | 23.4% | -32.1% |
| N15/trail/none/rotate/month | 16.3% | -50.9% | 23.4% | -32.1% |
| N10/trail/nifty/liquid/month | 16.3% | -43.8% | 35.0% | -23.8% |
| N10/rank/nifty/liquid/month | 16.2% | -40.8% | 25.8% | -32.9% |
| N10/trail/nifty/rotate/month | 16.0% | -46.4% | 34.0% | -25.5% |
| N15/trail/nifty/rotate/month | 15.7% | -49.6% | 32.4% | -28.8% |
| N15/trail/nifty/liquid/month | 15.7% | -46.6% | 32.9% | -28.1% |
| N15/sma/nifty/liquid/month | 15.7% | -54.0% | 30.3% | -27.6% |
| N5/trail/none/liquid/month | 15.5% | -55.4% | 25.9% | -51.9% |
| N5/rank/nifty/liquid/month | 15.4% | -49.6% | 26.1% | -44.0% |
| N10/trail/breadth/liquid/month | 15.4% | -44.9% | 12.8% | -48.3% |
| N15/sma/none/rotate/week | 15.2% | -66.1% | 27.5% | -38.0% |
| N10/rank/none/rotate/week | 15.2% | -74.2% | 23.7% | -39.9% |
| N15/sma/none/liquid/week | 15.1% | -66.1% | 27.4% | -38.0% |
| N15/sma/nifty/rotate/month | 15.1% | -59.9% | 31.0% | -27.6% |
| N10/trail/none/liquid/month | 15.1% | -52.3% | 23.3% | -37.7% |
| N5/rank/breadth/rotate/month | 15.0% | -60.3% | 16.9% | -52.9% |
| N10/trail/breadth/rotate/month | 14.7% | -56.2% | 19.9% | -40.1% |
| N15/rank/none/rotate/week | 14.7% | -71.7% | 24.9% | -40.8% |
| N5/rank/breadth/liquid/week | 14.6% | -47.7% | 19.7% | -47.1% |
| N10/trail/breadth/rotate/week | 14.6% | -59.7% | 28.3% | -41.3% |
| N10/trail/none/rotate/month | 14.6% | -51.2% | 23.4% | -37.8% |
| N5/trail/nifty/liquid/month | 14.4% | -47.3% | 36.4% | -33.4% |
| N15/trail/breadth/rotate/week | 14.4% | -57.2% | 31.3% | -33.2% |
| N5/trail/none/rotate/month | 14.4% | -56.1% | 26.4% | -52.0% |
| N10/rank/none/liquid/week | 14.2% | -74.4% | 23.3% | -39.7% |
| N5/trail/breadth/liquid/week | 14.2% | -44.3% | 20.4% | -54.7% |
| N15/rank/none/liquid/week | 14.1% | -71.9% | 24.9% | -40.7% |
| N10/sma/none/liquid/week | 13.8% | -66.9% | 26.9% | -40.5% |
| N10/rank/nifty/rotate/month | 13.7% | -52.8% | 25.7% | -33.0% |
| N15/rank/nifty/liquid/month | 13.7% | -49.2% | 25.7% | -32.2% |
| N5/rank/nifty/liquid/week | 13.6% | -67.7% | 18.1% | -50.0% |
| N10/sma/none/rotate/week | 13.6% | -66.9% | 27.0% | -40.6% |
| N10/sma/breadth/liquid/week | 13.5% | -54.0% | 24.0% | -32.7% |
| N5/trail/nifty/rotate/month | 13.3% | -52.0% | 35.4% | -33.9% |
| N15/rank/nifty/rotate/month | 12.6% | -53.4% | 26.1% | -32.4% |
| N15/sma/breadth/liquid/week | 12.5% | -48.8% | 26.4% | -29.6% |
| N10/rank/breadth/liquid/week | 12.3% | -49.5% | 20.3% | -34.1% |
| N15/rank/breadth/liquid/month | 11.9% | -44.7% | 16.8% | -32.6% |
| N5/rank/nifty/rotate/month | 11.8% | -61.4% | 25.8% | -44.0% |
| N15/rank/breadth/rotate/month | 11.8% | -54.3% | 24.1% | -32.6% |
| N10/sma/breadth/rotate/week | 11.7% | -65.7% | 30.5% | -32.0% |
| N5/trail/breadth/rotate/week | 11.6% | -64.6% | 27.8% | -51.6% |
| N10/sma/nifty/liquid/week | 11.2% | -58.6% | 33.5% | -35.0% |
| N5/sma/none/liquid/week | 11.2% | -69.0% | 37.3% | -39.4% |
| N10/rank/breadth/rotate/week | 11.0% | -61.8% | 26.9% | -34.1% |
| N10/rank/nifty/liquid/week | 10.8% | -66.1% | 23.5% | -36.7% |
| N15/rank/breadth/liquid/week | 10.6% | -51.9% | 19.0% | -34.6% |
| N5/sma/none/rotate/week | 10.5% | -69.5% | 37.5% | -39.3% |
| N15/sma/nifty/liquid/week | 10.5% | -58.9% | 30.0% | -34.5% |
| N5/rank/breadth/rotate/week | 10.5% | -61.8% | 25.7% | -47.8% |
| N15/sma/breadth/rotate/week | 10.4% | -61.8% | 33.0% | -29.6% |
| N15/rank/nifty/liquid/week | 10.3% | -65.3% | 23.3% | -36.8% |
| N15/rank/breadth/rotate/week | 8.9% | -60.7% | 24.9% | -34.8% |
| N5/sma/breadth/liquid/week | 8.8% | -55.0% | 28.2% | -43.8% |
| N5/sma/nifty/liquid/week | 7.1% | -64.0% | 31.8% | -45.8% |
| N10/sma/nifty/rotate/week | 7.1% | -68.8% | 37.5% | -34.8% |
| N10/rank/nifty/rotate/week | 6.8% | -72.3% | 27.5% | -36.8% |
| N5/rank/nifty/rotate/week | 6.6% | -75.6% | 22.0% | -50.4% |
| N15/sma/nifty/rotate/week | 6.4% | -68.8% | 33.7% | -34.4% |
| N15/rank/nifty/rotate/week | 6.1% | -73.0% | 26.6% | -36.9% |
| N5/sma/breadth/rotate/week | 5.5% | -67.7% | 35.4% | -43.5% |
| N5/sma/nifty/rotate/week | 2.9% | -72.4% | 36.1% | -45.7% |
