# RSI(2) pullback as a ₹5 lakh portfolio (T6): pre-registration

Written 18 December 2026, **before any run**. The entry and exit rules are C5's from
`pro-system-prereg-2026-12-01.md`, unchanged. Only the account changes: C5 was
scored per trade at ₹12,500 slots, and this run is a ₹5 lakh portfolio with ₹60k+
positions.

## Why

C5 is the one swing entry that has beaten random entry here:

- +0.44% a trade over random liquid uptrend shares, CI [+0.19, +0.70].
- It failed only on cost: gross +0.38% against 0.77% of delivery costs at ₹12,500.

At ₹60-80k a position the fixed fees shrink, but STT (0.1% each side), stamp and
slippage still come to about 0.40%. So the honest prior is: **roughly
break-even, probably FAIL.** It is run once because Shamseer asked for new swing
research and this is the best-supported candidate.

## Rule (C5, unchanged)

- **Universe:** liquidity ranks 1-200, as defined in the 3 December study.
- **Entry on the close of day t,** when all of these hold:
  - NIFTY 50 > its 200-day SMA;
  - share close > its 200-day SMA;
  - Wilder RSI(2) < 5.
- **Fill** at the t+1 open.
- **Rank:** lowest RSI(2) first.
- **Exit, whichever comes first:**
  - a close above SMA5, sold at the next open;
  - 10 sessions, sold at the next open;
  - a disaster stop at -12% from the fill, checked against the low.

## Account (new; nothing tuned)

- ₹5,00,000. Each position is 12.5% of current equity (8 slots).
- At most 8 open and 3 new a day. A sold share is not re-bought for 5 sessions.
- No leverage.
- Costs, slippage, tax, fills and data as `trend-swing-prereg-2026-12-03.md`.

## Control and pass rule

- **Control:** 20 seeded portfolios. They enter the same number of random rank 1-200
  shares above their 200-day SMA on the same days, with the same exits and sizing.
- **Pass rule:** the seven checks of the 3 December pre-registration, unchanged,
  with **intervals at 99.375%** (Bonferroni: the eighth candidate on this period).
- **If it passes:** validation, once, then paper. If it fails, it is reported
  and closed.
