# sidra-algo-trading

A trading system for NSE equities. Any intraday strategy switched to LIVE places
**real orders with real money** through Upstox, automatically, with no human
approval step (`execution_approval_mode: AUTOMATIC`). Treat every change as
safety-critical, even while nothing is live.

## Running things on the NAS

The app runs in Docker on a Synology NAS at `/volume1/docker/sidra-algo-trading`.
It is not on this machine. Reach it over SSH, and **always pass `-T`** — without
it `docker compose exec` allocates a TTY and hangs on a non-interactive SSH:

```
ssh nas "cd /volume1/docker/sidra-algo-trading && /usr/local/bin/docker compose exec -T api python scripts/<script>.py <args>"
```

**The absolute path to docker is not optional either.** `ssh host "command"` runs
a non-interactive shell, which on DSM does not put `/usr/local/bin` on PATH, so a
bare `docker` fails with `sh: docker: command not found`. It works when you ssh in
and type it, because that shell is interactive and reads the profile. The same
command through Claude is not.

**The application runs on three hosts.** All of them share the NAS's
Postgres and Redis, and every host is built from the same commit:

| Host | Services | Where |
|---|---|---|
| NAS (192.168.150.50) | `api`, `web`, plus `postgres`, `redis`, `caddy` | `/volume1/docker/sidra-algo-trading` |
| VM 161 `sidra-compute` (192.168.150.61, `ssh sidra@192.168.150.61`) | `scanner-worker`, `swing-worker` | `/opt/sidra-compute` (`compose.yml`, `src/`, `.env`, `compute.env`) |
| VM 160 research (192.168.150.60, `ssh research`) | `research-worker` (backtests, sweeps, backfills, experiments; no broker credentials) | `/opt/sidra` (`compose.yml`, `src/`) |

- **VM 161** has run the scanner and swing worker since 7 Dec 2026.
- **VM 160** has run research since 28 Nov 2026.
- **On the NAS** `scanner-worker` and `swing-worker` are not defined at all (removed 8 Dec 2026, along with their stopped containers and images). `research-worker` sits behind the `nas-research` profile and stays stopped. A plain `docker compose up -d` there starts no worker.
- **Never start `scanner-worker` or `swing-worker` on the NAS while VM 161 runs.** Two scanners on one account act twice on every signal.
- **Never run a sweep or backfill on the NAS.**
- `caddy` (LAN TLS) comes from `docker-compose.lan-https.yml` via `COMPOSE_FILE`.
- The scanner is `scanner-worker`, not `worker`.
- The Proxmox host itself is `ssh z2` (192.168.150.35).
- `pgrep` does not work on the NAS: wait on a log file's content instead.

## What may be run, and when

**Read-only. Safe any time, including during a live session.** They write
nothing and cannot place, cancel or modify an order:

```
check_settings.py      daily_review.py        inspect_live_day.py
why_no_trade.py        watchlist.py           candle_coverage.py
strategy_stats.py      trade_patterns.py      entry_edge.py
snapshot.py            audit_deployment.py    universe_applied.py
```

**Heavy. Read-only, but only after 15:30 IST.** `run_sweep.py` loads ~630k
candles (~400 MB) and runs for an hour; `backfill_history.py` hammers the
Upstox API. Either during market hours competes with the live path for RAM,
CPU, the database and the broker's rate limit. Run them on the research VM, never
on the NAS, with `nohup ... &` and a log file. A standalone study script on the
research VM host that reads only local bhavcopy files (no app, no database, no
broker) may run at any time.

**Never run without asking first.** These change live trading control values,
saved settings, or history:

```
apply_settings.py      live-control.sh        apply-*.sh
restore-*.sh           purge_history.py       repair_unbalanced_positions.py
apply_*.py             (e.g. apply_cpr_paper_strategy.py)
```

Shamseer changes trading settings himself. If one needs to change, say which
one and why, and wait.

**This list is enforced, not just written down.** `.claude/settings.json` has a
PreToolUse hook that refuses any Bash command whose text names one of them. It
matches the text, so it also refuses a command that merely mentions one -- that
is the safe direction and costs only the occasional `grep`. It is a guardrail
against a mistake, not a security boundary: anything that assembles the name
from pieces goes straight past it.

The twelve read-only scripts are allow-listed by their full command, so they
run without a prompt. Anything else still asks.

## Deploying a code change

```
ssh nas "cd /volume1/docker/sidra-algo-trading && git pull --ff-only origin main && scripts/run-tests.sh"
# read the result; only once the suite is green (never chain tests && up):
ssh nas 'cd /volume1/docker/sidra-algo-trading && SIDRA_BUILD_COMMIT=$(git rev-parse HEAD) /usr/local/bin/docker compose up -d --build --no-deps api web'
# the same commit to both VMs, from the NAS checkout:
ssh nas "cd /volume1/docker/sidra-algo-trading && git archive --format=tar HEAD" > /tmp/sidra.tar
# VM 161: replace src/ (keep the old one), stamp .env, rebuild both workers
#   scp /tmp/sidra.tar sidra@192.168.150.61:/tmp/ ; then on the VM, in /opt/sidra-compute:
#   mv src src.bak-<ts> && mkdir src && tar -xf /tmp/sidra.tar -C src
#   .env: SIDRA_BUILD_COMMIT=<full sha>  SIDRA_IMAGE_TAG=<short sha>
#   docker compose build && docker compose up -d
# VM 160: `docker top` the worker first (a rebuild kills a study run with exec)
#   same src/ swap in /opt/sidra; the commit and image tag are written in
#   compose.yml there (SIDRA_BUILD_COMMIT, image: sidra-research-worker:<short>)
#   docker compose build && docker compose up -d
# then prove every host runs that checkout (read-only, safe any time):
ssh nas "cd /volume1/docker/sidra-algo-trading && scripts/verify-deployment.sh"
```

**Every application service, every time, on every host.** On 27 November
2026 the swing worker had been running code 45 hours older than the API,
because the command rebuilt only `api scanner-worker`, and nothing on any
screen said so. `SIDRA_BUILD_COMMIT` stamps the commit into each image. On
the NAS never put it in `.env`, which would override it. On VM 161 `.env`
is where it goes, because that `.env` holds nothing else.

`verify-deployment.sh`:
- On the NAS it compares `api`'s source fingerprint and every NAS
  container's build commit with the checkout.
- It checks the VM workers through the host snapshot each publishes to
  Redis every 30-60 s (`infra:host:compute-scanner`,
  `infra:host:compute-swing`, `infra:host:research-vm`). That covers the
  commit they were built from and whether they reported in the last
  5 minutes.
- It fails if a VM worker is also running on the NAS.
- It exits 1 on any mismatch. `--remote-workers none` checks every worker
  on the NAS instead.

The NAS compose file no longer defines the scanner or swing worker, so no NAS
command can start one. `scripts/rotate-secrets.sh` recreates `api web` only.
After a Postgres password rotation, update `DATABASE_URL` in
`/opt/sidra-compute/compute.env` on VM 161 and restart both workers there.

Single quotes on the NAS `ssh` line, so `$(git rev-parse HEAD)` runs on the NAS.

Deploys are coordinated between sessions through `~/sidra-deploy/LOCK` and
`~/sidra-deploy/log.txt` on the NAS (protocol in `~/sidra-deploy/README.txt`):
deploy only from `main` (the shared line since 9 Dec 2026; merge the PR into it
first), never between
8:15 AM and 3:40 PM IST on a trading day, never while a job runs in `api`, and
only with Shamseer's approval.

**The one exception: a pinned VM worker.** When a change touches no code a
worker runs, and Shamseer approves leaving that VM alone, write
`~/sidra-deploy/expected.json` on the NAS (owner: the deploying user, `chmod
640`, folder not writable by group or others):

```
{"scanner-worker": {"commit": "<full 40-character sha the worker runs>",
                    "allow_changed": ["apps/web/features/manual/", "apps/api/app/services/manual_desk/rules.py"]}}
```

- `allow_changed` names every file that differs between that commit and the
  checkout (`git diff --name-only <sha> HEAD`). Exact files, or folders at least
  four levels deep. No wildcards.
- Only `scanner-worker`, `swing-worker`, `research-worker`. Never api or web.
- The worker shows `PINNED`, not `OK`, and must still report that commit and a
  heartbeat from the last 5 minutes.
- A file that is malformed, unreadable, writable by others or owned by another
  user fails the check.
- **Remove it** with `rm ~/sidra-deploy/expected.json` (or delete that worker's
  entry) as part of the next rebuild of that VM, then run
  `verify-deployment.sh` again: every worker must show `OK`.

**`docker compose exec` runs in the container that is already up, not in the
image you just built.** `scripts/run-tests.sh` builds the image and tests it in
a throwaway container, so a green suite says nothing about what the running API
is executing. Until `up -d --build` recreates them, `exec` is still the old
code. This has bitten twice: a suite reported 2217 passing against an image
that predated two of the commits under test, and a new report section silently
did not print.

Settings live in Postgres, so a setting changes without a deploy; code does not.

## Testing

`scripts/run-tests.sh` — never `pytest` against the trading database. The suite
writes to the same tables the live account's history lives in; pointed at
production it would pass and take the record of every trade with it. The script
resolves its own `_test` database and refuses if that equals the real one.
Before a merge, run it on the research VM in a separate directory with its own
`COMPOSE_PROJECT_NAME` and its own test Postgres, so it never collides with
another session's run. `tests/test_entry_race.py::test_without_the_lock_both_entries_go_through`
is flaky (fails about one run in three on `main` too).

Load tests are off the default path (`scripts/run-tests.sh tests/load/ -q` runs
them). They measure the NAS, not the code, and answered differently to the same
commit.

The NAS API image has no `pyarrow`/`duckdb`, the `research` extra. The Parquet
lake runs on VM 160, so on the NAS the two Parquet/DuckDB tests in
`test_phase6_quant_research.py` report as skipped, not failed. CI installs
`apps/api[dev,research]` and runs them.

The Windows workstation has Python 3.12 and Node 26, not the project's
versions. For lint and typecheck use a throwaway container on VM 160:
- `python:3.12-slim` with `ruff>=0.6,<1`
- `node:20` with `npm ci && npx tsc --noEmit && npx eslint .`

Run ruff on named files only, never `--fix` a directory.
`apps/api/scripts/verify_deployment.py` runs on the NAS host's plain
Python 3.8, so it keeps `typing.List`/`Optional` and `timezone.utc` with
`noqa` markers.

## The rules that are not negotiable

- **Order placement, the live risk gates and protective-stop logic** are not
  touched without asking first, however small the change looks.
- **One change per decision**, not per day. Two settings moved in one session
  means neither can be attributed, and `daily_review` says so in section D.
- **No new Alembic migration** unless there is no alternative; ask first.
- **Never print a secret.** Diagnostics report credentials as "configured: yes".
  A `printenv DATABASE_URL` once put the Postgres password into a chat window.
- A stop order does **not** guarantee the loss is bounded: Upstox converts SL-M
  into SL with its own 1-2% limit band, so a gap through it may not fill.
- Do not claim a strategy is profitable without out-of-sample and forward
  results. Forty trades is an anecdote.

## Context worth having

- Capital ₹50,000 (raised from ₹25,000 in Nov 2026), risk 0.75% (₹375) a
  trade, 3 trades a day, daily loss limit ₹1,125, 1:2, window 09:45-11:30,
  flat by 15:00. These live in Postgres; `check_settings.py` is the source
  of truth if this line drifts again.
- **As of 22 Dec 2026 no strategy trades live**; the last live trade was on
  15 Dec. `check_settings.py` section 0 shows the current modes.
  - Intraday: **My Gap-Up Fade 5-minute low** (`gap-fade-5m-v1`, SHORT only)
    runs on PAPER. Gap-Up Fade VWAP, My VWAP Pullback and My Results-day Opening
    Range Breakout are OFF. RS Pullback, ORB Retest, EMA Momentum and CPR
    Breakout no longer run.
  - Swing: Trend Pullback and Base Breakout on PAPER. Live swing orders need
    manual approval and are off.
  - A PAPER strategy never reaches the broker and its fills stay out of the live
    daily ceilings.
- **Switching an intraday strategy to LIVE sends real orders once the risk gates
  pass, with nobody asked per order.**
  The scanner on VM 161 runs `APPLICATION_MODE=LIVE`, `LIVE_TRADING_ENABLED=true`
  (`.env`-only master locks; the UI shows them read-only and must never be able
  to change them), and `execution_approval_mode` is `AUTOMATIC`: no Telegram tap.
- No strategy here has a proven edge. Gap-Up Fade VWAP's holdout was +0.0087R,
  t 0.27, and that holdout window (Jul 2025 - Nov 2026) is spent; only forward
  results count now.
- Active broker account: Upstox Account 1 (`check_settings.py` section 0). An
  intraday position the app did not open there blocks new live entries.
- **To end live exposure now:** Trading card › *Close all positions* (`POST /safety/close-all`, typed CLOSE ALL). It engages the emergency stop, cancels working intraday orders and market-closes every INTRADAY position; delivery is never touched. The emergency stop alone does not close anything.
- **Monthly portfolio desk** (`app/services/portfolio_live.py`, UI: Monthly
  portfolio):
  - Settings: ₹1 lakh a month SIP, NRI TDS, `V3_SHARPE_MOM20`, `MANUAL` mode on Zerodha Kite (read-only Kite: the app plans, Shamseer places the orders and books the fills).
  - OFF until January 2027. The plan is made on the first trading day on or after `plan_from_day` (10; Shamseer's salary arrives on the 10th).
  - The sleeve planner (60% V3 + 40% `V2_MOMLV20`) is a planner only: `propose()` plans one variant. Wiring sleeves into it changes order planning and needs Shamseer's go.
  - The V3G 70/30 book (`portfolio_gold.py`) is paper only and OFF until he enables it.
- `trading_calendar.py` fails closed for a year with no confirmed NSE holiday
  list: without the 2027 list the scanner will not trade from 1 Jan 2027 and no
  January portfolio plan is made. Once NSE publishes it, Shamseer confirms it in
  Monthly portfolio › Live, or Settings › Brokers & Data Hub › Data Hub.
- **Settings UI** has six tabs:
  - Setup & Status
  - Desks & Trading
  - Brokers & Data Hub
  - Notifications & Approvals
  - Charges & Rate Cards
  - Account, Access & Backups

  Old `#settings/<tab>` links still resolve (`settingsLocation` in `apps/web/lib/navigation.ts`). Give Shamseer UI steps for a settings change rather than a script.
- Most of the code from PR #79 onward was built in an external tool
  ("antigravity", branches `antigravity/*`). It is merged through this repo's
  PRs and CI like any other code: Release Gates CI (ruff, alembic, pytest,
  lint, typecheck, build, Playwright) must pass before a merge into
  the deploy line (`main` since 9 Dec 2026). It added:
  - the cost-aware risk gate (#82)
  - the Upstox portfolio streamer, live spread/depth checks and execution parity (#83)
  - the Parquet/DuckDB research lake with CPCV/PBO (#84)
  - the V3/V4 portfolio strategies (#85)
  - the portfolio live desk (#87)
  - live-safety hardening (#88)
  - the UI overhaul (#89-#92)
- Four daily ceilings, all counted from fills: account trades, per share, per
  sector (`app/services/sectors.py`), per strategy. The per-sector map is keyed
  by trading symbol and `watchlist.py` warns when the watchlist outgrows it.
- Explanations to Shamseer are written in **Malayalam**.
