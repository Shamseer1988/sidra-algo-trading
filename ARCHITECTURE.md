# Sidra Algo Trading architecture

Last checked against the code at `26f73d7` (29 Nov 2026).

## What it is

A self-hosted intraday trading system for NSE equities. It **places real orders
with real money** through Upstox, automatically, when the deployment is armed:
`APPLICATION_MODE=LIVE`, `LIVE_TRADING_ENABLED=true`, a live broker selected, and
`execution_approval_mode` set to `AUTOMATIC` or `TELEGRAM_APPROVAL`. A deployment
with any of those unset runs as a paper scanner and sends nothing to a broker.

Each strategy is set Off, Paper or Live on its own. Paper strategies run beside
live ones on the same feed and never reach the broker.

## Machines

```text
                 Internet: Upstox REST + market websocket, Telegram
                        ▲                           ▲
┌───────────────────────┼───────────────────────────┼─────────────────────┐
│ Synology NAS (live)   │  compose project intraday-sentinel              │
│                       │                                                 │
│  browser ─► caddy :8443 ─► web (Next.js) ─► api (FastAPI + scheduler)   │
│                                              │  live entry / protection │
│                                              │  / exits / reconcile     │
│  scanner-worker: feed ─► 1-min candles ─► strategies ─► paper engine    │
│                                              └─► live_entry_bridge ─► api│
│  swing-worker: swing desk, paper only                                   │
│  postgres 16 ◄─────── everything durable ───────► redis 7 (ephemeral)   │
└──────────────────────────────────▲──────────────────────────────────────┘
                                   │ SSH forced command (relay.py),
                                   │ Postgres :5433 and Redis :6379 only
┌──────────────────────────────────┴──────────────────────────────────────┐
│ HP Z2, Proxmox VM 160 "research" (192.168.150.60)                       │
│  research-worker: backtests, sweeps, experiments. No broker or Telegram │
│  credentials; Postgres role sidra_research; public Upstox history only. │
└─────────────────────────────────────────────────────────────────────────┘
```

The NAS publishes only the web UI (127.0.0.1:3001) and Caddy (:8443, LAN HTTPS
with an internal CA). Postgres and Redis sit on an `internal` Docker network with
no internet route and are bound to loopback. App containers run with
`cap_drop: ALL`, `no-new-privileges` and pid limits.

## Services

| Service | Where | Does |
|---|---|---|
| `api` | NAS | REST API, auth, settings, and the APScheduler jobs below. Owns every broker write: entries, protective stops, exits. |
| `scanner-worker` | NAS | Upstox websocket feed, 1-minute candles, universe ranking, strategy evaluation on completed candles, paper fills, hand-off of qualified signals to the live path. |
| `swing-worker` | NAS | Swing desk (paper only). Idle while the market is open. |
| `web` | NAS | Next.js UI, same-origin proxy to the API. |
| `caddy` | NAS | LAN HTTPS edge (`docker-compose.lan-https.yml`). |
| `postgres` | NAS | Source of truth: users, settings and their revisions, candles, signals, orders, fills, trades, audit log, research tables. |
| `redis` | NAS | Ticks, partial candles, locks, cooldowns, scanner events, job wake-ups. Losing it loses nothing durable. |
| `research-worker` | Z2 VM | Claims `research_jobs` rows (`FOR UPDATE SKIP LOCKED`), runs each in a child process with heartbeat, timeout and cancel. Behind the `nas-research` profile on the NAS, so it does not start there. |

All application services are built from one image (`infra/docker/api.Dockerfile`,
python 3.12-slim, non-root) with `SIDRA_BUILD_COMMIT` baked in;
`scripts/verify-deployment.sh` checks every container reports the same commit.

## Scheduled jobs (api, Mon–Fri, IST, skipped on NSE holidays)

| Time | Job | Does |
|---|---|---|
| 8:30 AM | `upstox_morning_renewal` | Headless Upstox login (TOTP + PIN), token stored encrypted |
| 8:40 AM | `broker_settlement_catchup` | Pulls the broker's figures for days not yet recorded |
| 8:45 AM | `live_session_open` | Checks mode, reconciles broker vs ledger, arms, starts the scanner last. Any failure leaves it disarmed and says why on Telegram |
| 9 AM–3:59 PM, every minute | `live_exit_sweep` | Targets and the square-off time |
| every 2 min | `live_submission_recovery` | Resolves orders whose outcome is UNKNOWN |
| every 10 min | `live_reconciliation_refresh` | Keeps the reconciliation verdict fresh |
| 6:00 PM | `broker_day_figures` | The broker's own day totals and charges |

## A live trade

1. A strategy signals on a completed candle. The paper engine records it first,
   always; nothing on the live side can stop or alter that record.
2. `live_entry_bridge` offers it to the live path and reports every refusal.
3. `live_risk` authorises or refuses, **deny by default**: daily loss limit and
   profit target against the broker's P&L, open positions from the broker's
   book, trades counted from fills (`trade_counter`), per-share, per-sector
   (`sectors.py`) and per-strategy ceilings, reconciliation freshness,
   activation, emergency stop.
4. Entry is a LIMIT order capped at a fraction of R past the signal, sized from
   that capped price. A write-ahead row is committed before the request is sent,
   and the result is ACCEPTED, REJECTED or UNKNOWN, never guessed.
5. On a fill, `live_protection` places an SL-M stop at the broker. If it cannot,
   it closes the position. Exits deliberately skip the entry gates.
6. `live_exit_manager` closes at the target or the square-off time: cancel the
   stop first, then send a market exit. If the cancel fails, nothing is sent and
   the operator is alerted, because a double exit would open a reversed position.
7. `live_reconciliation` compares broker and ledger; anything unexplained blocks
   new entries.

Known limit: Upstox converts SL-M into SL with its own 1-2% limit band, so a gap
through the stop may not fill. The stop does not strictly bound the loss.

## Code layout

| Path | Holds |
|---|---|
| `apps/api/app/api/routes` | HTTP and websocket endpoints. No trading rules. |
| `apps/api/app/services` | Everything else: market data, candles, strategies (`extra_strategies.py`, `paper_strategy.py`, `swing_strategies.py`), paper engine, live path (`live_*`, `upstox_orders.py`, `broker_adapter.py`), research (`research_*`, `backtest*`, `portfolio_simulation.py`). |
| `apps/api/app/db` | SQLAlchemy models. Migrations in `apps/api/alembic`. |
| `apps/api/app/worker.py`, `swing_worker.py`, `research_worker.py` | Process entry points. |
| `apps/api/scripts` | Operator scripts. See `CLAUDE.md` for which are read-only. |
| `apps/web` | Next.js UI. Navigation in `lib/navigation.ts`. |
| `infra` | Dockerfiles, Caddyfiles, `sql/research_role.sql`. |
| `docs/research-lab` | Research Lab design and phase reports. |

`live_risk.py` never imports the paper risk engine and the paper engine never
imports it: a paper sizing bug should produce a wrong journal entry, not a wrong
order.

## Data and time

Times are stored in UTC and session logic uses `Asia/Kolkata`. The NSE calendar
(`trading_calendar.py`) fails closed for any year not listed in
`NSE_CALENDAR_CONFIRMED_YEARS` with its holiday list.

Settings live in Postgres (`application_settings`, every change recorded in
`setting_revisions` with a reason) and change without a deploy. Credentials set
in Settings › Connections are stored encrypted and layered over `.env`.

## Security

- Browser auth uses HttpOnly cookies and Argon2id passwords, with login lockout
  and rate limits. Roles are checked by the API.
- Broker and Telegram secrets stay server-side and are never returned in full.
- The research worker cannot trade, by three separate means: its credentials are
  blanked in compose, it refuses to start if any are set, and it replaces the
  order-sending functions with ones that raise. It also does no heavy work from
  9:00 AM to 3:40 PM on trading days, and claims no job while its code's
  migration head differs from the database's.

## Deploy and test

See `CLAUDE.md`: `scripts/run-tests.sh` (never `pytest` against the trading
database), then `docker compose up -d --build`, then
`scripts/verify-deployment.sh`. GitHub Actions runs the same suite on PRs.
Deploys come from `claude/epic-knuth-g8brv1`, never during 8:15 AM - 3:40 PM on
a trading day, and take the shared lock in `~/sidra-deploy`.
