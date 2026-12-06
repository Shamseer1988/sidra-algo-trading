# Swing desk with real money: plan (7 Dec 2026)

Asked for by Shamseer on 7 Dec 2026 ("Swing live plan go and start development
now"). Broker decided the same day: **Upstox**, the same account as the intraday
desk. Every phase below is built on its own branch, reviewed, and deployed only
with its own go, outside market hours. Phases that touch order placement, the
live risk gate or protective stops need an explicit go each (CLAUDE.md).

## What exists today

- `swing_paper` runs Trend Pullback each evening on paper, with the backtest's
  own rules (`swing_backtest`). The rules are as follows.
  - **Entry:** a buy-stop at the trigger, for the next session only. It is
    skipped if the session opens more than 2% above the trigger.
  - **Stop:** the stop is hit when the day's low reaches it.
  - **Target:** at 2R, half the position is sold and the stop on the rest moves
    to entry.
  - **Exit:** the rest is sold at the next open after a close below the
    trailing level, or once the 12-session holding limit is reached.
- `portfolio_live` already sends real DELIVERY orders for the monthly portfolio
  desk. It works as follows.
  - A plan is made and the operator presses **Approve**.
  - DELIVERY LIMIT orders go out, and are cancelled at 3:00 PM if unfilled.
  - The desk keeps its own book and its own breaker.
  - Those orders are recorded under the desk value `SWING`. The live risk gate
    admits a `SWING` order only when it matches a line of today's approved
    plan (`plan_line_check`).
- `desks.product_for_desk` always gives DELIVERY for the swing desk.
  `exit_product` refuses to guess for it.
- Upstox order types available in the adapter: MARKET, LIMIT, SL, SL-M. There
  is **no GTT support** in the code.

## The design

The swing desk gets a live mode built on the portfolio desk's pattern. The
same rules run on paper and live, so the paper desk remains its comparison.

1. **Evening (after 6 PM):** the swing worker computes tomorrow's plans from the
   *live* book and the desk's live limits. It also decides the exits that are
   due at the next open (trail break, holding limit, results).
2. **Morning approval:** the plan is shown on the Swing desk screen and sent on
   Telegram. **Nothing is sent until the operator presses Approve.** A plan not
   approved by 9:25 AM expires; a buy-stop is valid for one session only.
3. **Exits due at the open** (decided the evening before) are sent from 9:15 AM
   as DELIVERY LIMIT sells inside a price band. Exits that reduce risk do not
   wait for approval. They are shown and logged.
4. **Entries:** for each approved line, a DELIVERY **SL (stop-limit) BUY** is
   placed at the trigger, valid for the day. Before placing it, the desk reads
   the open: an open more than 2% above the trigger skips the line, as on
   paper. Unfilled entries are cancelled at 3:00 PM.
5. **Protective stops:** every morning, and again right after an entry fills,
   each live holding gets a DELIVERY **SL sell** for its full quantity at its
   stop. These are day orders, re-placed every morning.
   - Upstox converts SL-M into SL with its own limit band, so a gap through the
     stop may not fill. The stop limit is therefore set wide (a band below the
     trigger). The desk also checks at the evening run that every stop was in
     place.
6. **2R target:** the scanner, already running in market hours, watches the
   last price of each live swing holding. At 2R it does three things in order:
   - cancels the resting stop;
   - sells half with a LIMIT order;
   - places a new SL for the rest at entry.

   A resting target and a resting stop would together try to sell 1.5 times
   the holding, which the broker refuses. So the target is not left resting.
7. **Reconciliation:** each morning before any order, and each evening, the
   broker's holdings are compared with the desk's own book (its own lots, not
   the account's). Any mismatch stops the swing desk until it is resolved.
   The intraday desk is unaffected.

### Separation from the intraday desk (same Upstox account)

- The intraday desk will **not trade a share the swing desk holds**. Upstox
  nets the two into one position, and an intraday square-off could sell
  delivery shares.
- Separate capital:
  - The swing desk has its own capital and limits.
  - `check_settings` warns if intraday capital plus swing capital exceeds the
    funds Upstox reports.
- The swing desk has its own daily and drawdown limits. It never spends the
  intraday desk's daily budget, and the reverse is also true.

### Limits (Settings → Swing trading → Live)

| Setting | Default |
|---|---|
| Live mode | **off** |
| Broker | Upstox (fixed) |
| Live capital | ₹50,000 |
| Risk per trade | 0.5% |
| Maximum open positions | 3 |
| Per sector | 1 |
| Open-risk cap (heat) | 2% |
| Per-order cap | 35% of capital |
| Drawdown | alert at 10% below peak; stop buys at 15% |
| Approval | manual only; AUTOMATIC is not offered |

These defaults are deliberately smaller than the paper desk's (₹1 lakh, 0.75%,
5 positions). They are the operator's to change.

## Amendment B1 (7 Dec 2026): one Upstox account for each desk

Shamseer: use **Upstox Account 2 for swing**, so the two desks never share an
account. The broker selection moves to each desk's own settings, and the
Connections screen shows both accounts.

**What the code does today** (`upstox_accounts`):
- Exactly one Upstox account is *active*, today Account 1.
- Only the active account logs in at 8:30 AM.
- Only the active account's token is read by orders, market data,
  reconciliation and reports.
- `live_broker` (intraday) and `portfolio_live_broker` (the SWING desk, default
  SAME) both resolve `UPSTOX` to that active account.
- Account 2's credentials are saved (4 Dec), and its token row exists but has
  expired.

**What changes:**

1. **A broker per desk, with the Upstox account named.**
   - The broker choices become `UPSTOX_1` and `UPSTOX_2`, alongside
     NONE / FYERS / FIRSTOCK.
   - A stored `UPSTOX` keeps meaning "the active account", so nothing moves
     until the operator changes it.
   - Settings, Intraday section: **Intraday broker**.
   - Settings, Swing section: **Swing & portfolio desk broker**. It replaces
     "Portfolio desk broker", and both swing desks route through it.
   - The "Live orders, both desks" card keeps only the approval mode.
2. **No shared account.**
   - A save that puts both desks on the same Upstox account is refused, with
     the reason shown.
   - The existing refusal window still applies: 8:15 AM to 3:40 PM, while
     armed, or with an open trade or order.
3. **Both accounts log in.**
   - At 8:30 AM every Upstox account that a desk uses logs in, each with its
     own TOTP.
   - A failed login stops only that account's desk.
4. **The order gateway reads the desk's account.**
   - `selected_live_broker(desk)` returns the account.
   - `_upstox_client` loads that account's token row.
   - Reconciliation, broker books and the charges catch-up run per account.
5. **Market data stays on the intraday account.** It is one feed, and the
   scanner is the only reader that needs it in market hours.
6. **Connections screen.**
   - Both Upstox accounts are shown side by side, each with a role badge
     ("Intraday" or "Swing & portfolio"), Login, Check connection (client
     suffix and token expiry) and the auto-login status.
   - The old Active switch is replaced by the per-desk selection in Settings.
7. **Migration:** none. Routing lives in `trading_controls` and the token rows
   already exist.

**The operator's decision (not the system's).** Account 1's owner is an NRI and
may not trade intraday in the cash segment. That rule is why Account 2 was
added. Putting swing on Account 2 leaves intraday on Account 1. The defaults
change nothing, and the operator picks each desk's account.

This is phase **P1** below. It changes which account an order goes to, so it
needs its own go.

## Phases

| Phase | What | Touches the order path? |
|---|---|---|
| **P1** | Broker per desk (Amendment B1): Upstox Account 1/2 per desk, both log in, gateway per account, Connections and Settings screens | **Yes (routing): needs its own go** |
| **P1b** | Live settings and live book: the pure limit checks; the settings screen and API; the live mode stays off and nothing can send | No |
| **P2** | Evening live plan; Approve and Reject on the screen; Telegram; plan expiry | No (plan only) |
| **P3** | Entry orders: SL BUY at the trigger, gap skip, 3:00 PM cancel. The risk gate admits a swing order only on an approved swing plan line (extends `plan_line_check`). The intraday desk is blocked on swing holdings | **Yes: needs its own go** |
| **P4** | Protective stops each morning and after a fill; the 2R half-sell; trail and holding-limit exits at the open; reconciliation stop | **Yes: needs its own go** |
| **P5** | Screen and Telegram reporting; `check_settings` and `daily_review` sections for the swing live desk | No |
| **P6** | Suite on the VM, deploy outside hours, a 1-share live test with manual approval, then small capital | Deploy: needs its own go |

## Before live mode is switched on

This is the operator's decision. The system will not decide it. The evidence
today:
- Trend Pullback's backtest is −₹33 a trade after charges, out of sample, over
  40 trades. It did not pass the gate.
- On paper there is one closed trade so far.

The suggested bar is 30 to 50 closed paper trades, positive after charges.
Building the machinery does not need to wait for it, but switching live mode on
should.

## Known risks

- **A gap through a stop is not bounded.** A stop order does not guarantee the
  loss (SL band, overnight gaps). Position size is the only real bound.
- **Day orders must be re-placed every morning.** A missed morning means an
  unprotected holding. The morning job therefore checks itself, and the evening
  run reports any holding that went unprotected.
- **One Upstox account for two desks.** Reconciliation and the
  no-shared-shares rule are what keep the books apart.
