# From auto-profit machine to professional-style tool: roadmap (2 Dec 2026)

## Decisions

Shamseer decided the following on 2 Dec 2026, after research found no rule-based
setup with an edge that survives costs at ₹50k (see
`docs/research/pro-system-phase3-results-2026-12-02.md`):

- The system's purpose changes. It becomes a tool that finds candidates,
  measures them and journals the result. It stops being an automatic order
  machine.
- The focus is swing trading and a monthly SIP plan.
- **All live orders are switched off by Shamseer**, starting with RS Pullback
  (`live_orders: false`). Everything runs on paper.
- The watchlist can be NIFTY 200, or a set chosen from it, instead of the fixed
  33 shares.
- E1, the results-day ORB, becomes a paper strategy (Option A).
- ₹50,000 is a test capital. More capital is planned. Larger positions lower
  the fixed costs as a percentage, but they do not create an edge; rules are
  still judged on forward paper evidence first.

The working rules are unchanged:
- one phase at a time, with a stop for approval after each;
- deploys only with approval, after 3:40 PM IST, from the shared line;
- Shamseer changes settings himself.

## Phase 4: NIFTY 200 scanning, results calendar and E1 paper strategy (now)

**4.1 Scan list up to 200 shares.**
- Strategies > Subscriptions gets a "NIFTY 200" button that fills the list from
  `app/data/nifty200.csv`.
- `MAX_SHARES` rises from 100 to 200.
- Before trusting 200 shares, a one-session load check (paper only) confirms
  that the NAS scanner keeps up. If it does not, the list stays smaller.

**4.2 Live-eligible guard.**
- A strategy with `live_orders: true` may signal only on a separate, short
  "live-eligible" list, which defaults to the current 33 shares.
- Every other scanned share is paper-only.
- The guard only narrows what a live strategy may do. Order placement, the risk
  gates and stop logic are not changed.
- With all live orders off, the guard is a second lock behind the switch.

**4.3 Results calendar.**
- Each morning before 9:00 AM, and again after 3:30 PM, the app reads NSE's
  results listings: Integrated Filing - Financials, and Financial Results.
- From them it keeps the NIFTY 200 symbols whose results were released after
  the previous 3:30 PM and before 9:15 AM, the same rule as the backtest.
- The list is stored as one application setting; no migration.
- If NSE cannot be read, E1 stands aside with the reason "results calendar
  unavailable". It never trades on a guess.
- A manual fallback lets Shamseer upload NSE's CSV on the settings screen.

**4.4 `results-orb-v1`, paper only.**
- The rule is E1 exactly as backtested:
  - opening range 9:15-9:30;
  - entry on the first 5-minute close beyond the range between 9:30 and
    11:30 AM;
  - stop at the other side of the range, floored at 0.8%, and no trade when
    the stop would be more than 4% away;
  - no target, squared off at 3 PM;
  - risk per trade from the account setting.
- Its forward record is compared with the backtest under section 4 of the
  pre-registration.

**4.5 Tests and deploy.**
- Unit tests for the calendar parser, the time window, the guard and the
  strategy.
- `scripts/run-tests.sh` on the throwaway stack.
- Deploy only with approval.

Done when: E1 records paper signals on results days, from the NIFTY 200 feed,
before the Q3 season (mid-January 2027).

## Phase 5: morning "Stocks in Play" and swing scanner page

This is a read-only page, refreshed before the open and after the close, over
NIFTY 200 (later the top 500 by liquidity). It shows:
- today's results and block deals;
- gaps of 2% or more;
- volume of 2× normal or more;
- relative strength against NIFTY;
- 52-week highs;
- pullbacks in an uptrend, such as RSI(2) below 5 above the 200-day SMA;
- sector strength.

Each line shows why the share is on the list. The page gives no buy or sell
instruction; the trader chooses.

## Phase 6: discretionary paper trades and a journal

From the scanner page, Shamseer can open a paper trade with an entry, stop and
target, and a setup tag. The journal records:
- R multiple;
- holding time;
- the setup tag;
- what he saw.

After 100 trades, a per-setup report shows whether his own selection has an
edge after costs. This is how a professional desk measures a trader.

## Phase 7: swing desk

This builds on the existing swing desk (`swing_paper.py`):
- position sizing by risk;
- stops and trailing stops managed on paper;
- an exposure limit by sector;
- a weekly review page.

Delivery costs are shown on every trade, so the cost of a trade is always
visible.

## Phase 8: monthly SIP plan tracker

- Shamseer defines a plan: what, how much, which day.
- The app reminds him, records each instalment and tracks the result against a
  simple benchmark.
- It places no orders. It does not decide what to buy.
- Any optional tilt has to be one the research supports, and is labelled with
  its evidence (for example, low-volatility halved drawdowns in the factor
  study, but showed no proven extra return).

## Phase 9: when anything goes live again

A strategy or a setup goes live only with:
- its forward paper record meeting its pre-registered gate;
- Shamseer's explicit decision;
- half size at first.

The live-eligible list and every risk gate stay in force.
