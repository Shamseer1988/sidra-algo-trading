# Pre-registration: gap fade exit at 3:00, 3:10 or 3:15 PM (24 December 2026, before any run)

Asked by Shamseer. Research only; no setting, merge or deploy follows from it by itself.

- Data: liquid-nse-1m-2023, 1-minute, Jan 2023 - May 2026. Already seen by earlier gap-fade studies. Jun - Nov 2026 stays sealed.
- Rule: the published Trade Talks one now in the app. Top 500 by 20-session mean traded value to the day before, previous close
  Rs 50 or more, gap +1% or more, red first 5 minutes on 5x or more the usual volume (20 sessions), the 5 strongest by relative volume, sell as the
  first-candle low breaks from 9:20 AM to 12:15 PM, stop at its high, target 1.5R, no price-band filter, Rs 750 risk, Rs 1 lakh a position.
- Only the exit time changes: a trade still open is bought back at the open of the 3:00, 3:10 or 3:15 PM minute. Stop before target
  within a minute. The first minute that breaks the low is the entry minute; exits are read from the next one.
- Charges as in the lab report, slippage 2 bps a side, and 8 bps as a stress.
- Primary comparison, paired on the same trades: net R at 3:10 minus 3:00, and at 3:15 minus 3:00, with a month-block bootstrap 95% range.
- Reading: a later exit is called better only if that range is above zero, and the difference is not negative in 2025 or Jan - May 2026.
  Otherwise the three are called equal, and the earlier time is kept for live orders because it leaves more margin before Upstox's own
  square-off (3:20 PM, Rs 88.50).
- Second look, not decisive: the same on the 97 published trades of 7 Oct - 24 Dec 2026.
