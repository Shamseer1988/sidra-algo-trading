# Development phases for a stable systematic app (2 Dec 2026)

This plan implements `systematic-system-plan-2026-12-02.md`. Each phase ends with
a stop for Shamseer's approval. Development of a phase starts only after this
plan is approved.

The safety rules from CLAUDE.md apply throughout:
- deploys only with approval, after 3:40 PM IST, from the shared line;
- order placement, the risk gates and stop logic are changed only with explicit
  approval;
- no migration without asking;
- Shamseer changes settings himself.

## Phase 0: clean-up and stabilisation (about 1 day)

**0.1 Data clean-up.** Only the approved list is deleted (see the chat list of
2 Dec). Everything that a pre-registered study or the validation run still
needs is kept.

**0.2 Strategy clean-up (no deletion of code).**
- ORB Retest, VWAP Pullback, EMA Momentum, CPR Breakout and SIP Momentum are
  hidden from the Strategies screen as retired, with their research verdict.
  Their code and history stay.
- RS Pullback stays paper-only.
- Shamseer switches every live order off.

**0.3 Research branch into the shared line.**
- `claude/setup-study` holds research scripts, tests and docs only; no
  application code changes.
- It is merged by pull request, so the studies live in one place.

**0.4 Housekeeping from the 29 Nov audit, as separate decisions:**
- dead CI;
- secret rotation;
- the 2027 market calendar.

## Phase A: portfolio research (running now)

As pre-registered in `docs/research/portfolio-desk-prereg-2026-12-02.md`. The
result decides what Phase B builds:
- the winning variant goes to paper;
- if nothing passes, Shamseer decides whether to paper a PROMISING variant or a
  plain benchmark.

## Phase B: portfolio desk in the app, paper (about 1-2 weeks of work, then 2-3 monthly cycles)

**B1 Daily data.**
- The NAS keeps daily candles for the NIFTY 200 and NIFTY 50, reusing the swing
  desk's daily data service (`swing_data.py`).
- A daily coverage check is added to `candle_coverage.py`.

**B2 Engine.** A new `app/services/portfolio_desk.py`:
- pure functions for universe, scores, ranking, target and rebalance plan,
  costs and tax lots;
- ported from `portfolio_desk_study.py`, with shared test cases proving that the
  app and the study give the same plan on the same data.

**B3 Storage.**
- The paper holdings, lots, rebalance runs and contributions need tables:
  `portfolio_runs` and `portfolio_lots`.
- **This needs one Alembic migration, which needs Shamseer's approval.** The
  alternative, JSON in application settings, is fragile for tax lots.

**B4 Schedule.** In the swing worker:
- at the last session of the month, after 3:40 PM, compute the plan;
- at the first session's open, record paper fills at the official open price,
  with costs.
- The contribution amount (₹1 lakh) is a setting.

**B5 UI.** A Portfolio page showing:
- holdings and weights;
- this month's target;
- the buy/sell list with reasons;
- costs and a tax estimate;
- performance against a NIFTY SIP;
- a label: "mechanical output of rule X, not advice".

**B6 Release.**
- Tests and `scripts/run-tests.sh`.
- Deploy with approval.

Done when two monthly paper cycles (January and February 2027) run without
manual repair and match the study's engine.

## Phase C: NIFTY 200 scan list, live-eligible guard, results calendar, E1 paper (about 1 week of work; deadline mid-January)

- **C1.** Watchlist up to 200 shares, with a "NIFTY 200" button. A one-session
  load check on paper confirms the NAS keeps up.
- **C2.** Live-eligible guard. Strategies with live orders may signal only on a
  separate short list. This change is in the scanner and was approved in
  principle on 2 Dec.
- **C3.** Results calendar:
  - The NSE listings are read before 9:00 AM and after 3:30 PM.
  - A CSV upload is the fallback.
  - If the calendar is missing, E1 stands aside.
  - **Reading NSE from the NAS needs Shamseer's yes.**
- **C4.** `results-orb-v1`, paper only, exactly E1.
- **C5.** Tests, `scripts/run-tests.sh`, deploy with approval.

## Phase D: swing desk strategies in forward paper (ongoing)

- New swing hypotheses are pre-registered one at a time. For example: RSI(2)
  pullback at the position size the larger capital allows, where its proven
  signal (+0.44% against random) could clear costs.
- Each is checked once on the sealed validation data, then paper traded on the
  existing swing desk.
- Gate: 50 trades and 6 months, measured against the backtest.

## Phase E: allocator and evidence dashboard (after B and C have data)

- Capital buckets per desk (portfolio, swing, event), each with a risk budget.
- Kill switches per desk on drawdown.
- A monthly evidence report per strategy and desk:
  - return;
  - drawdown;
  - against a NIFTY SIP;
  - forward against the backtest.
- Capital moves only to strategies that have passed their forward gate.

## Phase F: live, one desk at a time (Shamseer's decision)

**F1. Portfolio desk live first**, because it has the lowest cost and the
longest evidence.
- It needs a delivery (CNC) order path for monthly rebalances.
- This touches order placement, so it is built only with explicit approval.
- It starts in approval mode: Shamseer confirms each month's order list.
- Small size first.

**F2.** Swing and event desks follow only after their forward gates.

## What Shamseer should expect

- Paper results for the portfolio desk from January 2027.
- E1 signals from the mid-January results season.
- No live money before at least two clean monthly paper cycles.
- Even then, monthly results will vary; the target is a yearly average, not a
  monthly figure.
