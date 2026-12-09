"""The swing desk's maintenance jobs, run from the Swing screens instead of from a shell.

Three things that were scripts:

* **Coverage** (``scripts/swing_data_coverage.py``): how complete the daily
  history is, and which overnight drops look like an unrecorded split.
  Read-only, answered by the API at once.
* **Fetch daily candles** (``scripts/swing_backfill.py``): about 200 shares
  from Upstox's historical-candle endpoint. Runs **on the NAS**, in the API, as
  a background task, and is refused on a weekday between 09:00 and 15:35 IST.
  It writes ``market_candles`` -- the table the live scanner reads -- and the
  research VM's database role may only read that table, by design
  (``infra/sql/research_role.sql``). The work is network-bound and light.
* **Backtest** (``scripts/run_swing_backtest.py``): the same ``run_backtest``
  with the charges from Settings > Charges. CPU- and memory-heavy, so it runs
  **on the research VM** as a ``research_jobs`` row of type ``swing_backtest``,
  and like every research job starts only outside 9:00 AM - 3:40 PM IST on a
  trading day. It may be queued at any time. Its result is stored on the job's
  own row (``research_jobs.result``), which the research role may write;
  ``application_settings`` it may not.

One swing job at a time: a fetch is refused while a backtest is queued or
running, and a backtest while a fetch runs, so a backtest never reads a
half-fetched history.

Nothing here can place, change or cancel an order. Fetching writes only daily
candles, never over a day already stored; a backtest writes only its result.
"""

from collections import Counter
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import ApplicationSetting, ResearchJob
from app.db.session import SessionLocal
from app.services import research_jobs
from app.services.market_calculations import MARKET_TIMEZONE

logger = structlog.get_logger("swing.tools")

JOBS_KEY = "swing_jobs"  # the fetch's state (the backtest's is its research job)
RUNS_KEY = "swing_backtest_runs"  # legacy: runs made before backtests moved to the research VM
KEEP_RUNS = 10
STALE_AFTER = timedelta(hours=2)
MIN_SESSIONS = 250  # 200 sessions of warm-up for the 200-day average, and some to test
BACKTEST_JOB = "swing_backtest"
# The research job's status, in the words the Swing screen uses.
SCREEN_STATUS = {
    research_jobs.QUEUED: "queued",
    research_jobs.RUNNING: "running",
    research_jobs.SUCCEEDED: "done",
    research_jobs.FAILED: "failed",
    research_jobs.CANCELLED: "failed",
}


class SwingToolError(RuntimeError):
    pass


def market_hours(now: datetime | None = None) -> bool:
    """A weekday between 09:00 and 15:35 IST: the candle fetch waits for the close."""
    current = (now or datetime.now(MARKET_TIMEZONE)).astimezone(MARKET_TIMEZONE)
    return current.weekday() < 5 and time(9, 0) <= current.time() <= time(15, 35)


MARKET_HOURS_REFUSAL = "Market hours: this waits until after 3:35 PM IST, so it never slows the intraday scanner."


async def research_gate(session: AsyncSession, settings: Settings, now: datetime | None = None) -> research_jobs.Gate:
    """Whether the research worker may start a job now: the window every research job waits for."""
    from app.services.trading_calendar import load_trading_calendar

    return research_jobs.research_allowed(now or datetime.now(UTC), await load_trading_calendar(session, settings))


# --- job state ---------------------------------------------------------------------


async def _get(session: AsyncSession, key: str, default: Any) -> Any:
    row = await session.get(ApplicationSetting, key)
    return row.value if row is not None and row.value is not None else default


async def _put(session: AsyncSession, key: str, value: Any) -> None:
    row = await session.get(ApplicationSetting, key)
    if row is None:
        session.add(ApplicationSetting(key=key, value=value))
    else:
        row.value = value


def _fetch_running(job: dict | None, now: datetime) -> bool:
    if not job or job.get("status") != "running":
        return False
    return now - datetime.fromisoformat(job["started_at"]) < STALE_AFTER


def _detail(job: ResearchJob, gate_open: bool) -> str:
    if job.status == research_jobs.QUEUED:
        if gate_open:
            return "Queued for the research VM; it starts within a minute."
        return "Queued for the research VM; it starts after 3:40 PM IST."
    if job.status == research_jobs.RUNNING:
        return "Running on the research VM."
    if job.status == research_jobs.SUCCEEDED:
        return str((job.result or {}).get("detail") or "Done.")
    if job.status == research_jobs.CANCELLED:
        return job.failure_detail or "Cancelled."
    return job.failure_detail or "Failed."


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


async def _latest_backtest(session: AsyncSession) -> ResearchJob | None:
    return await session.scalar(
        select(ResearchJob)
        .where(ResearchJob.job_type == BACKTEST_JOB)
        .order_by(ResearchJob.created_at.desc())
        .limit(1)
    )


async def jobs(session: AsyncSession, *, gate_open: bool = True) -> dict[str, dict]:
    """The latest fetch (from its setting) and the latest backtest (from the research queue)."""
    view: dict[str, dict] = {}
    now = datetime.now(UTC)
    fetch = dict(await _get(session, JOBS_KEY, {})).get("backfill")
    if fetch:
        if fetch.get("status") == "running" and not _fetch_running(fetch, now):
            fetch = {**fetch, "status": "failed", "detail": "Stopped without finishing (the server restarted)."}
        view["backfill"] = fetch
    job = await _latest_backtest(session)
    if job is not None:
        view["backtest"] = {
            "id": str(job.id),
            "status": SCREEN_STATUS.get(job.status, "failed"),
            "started_at": _iso(job.started_at or job.created_at),
            "finished_at": _iso(job.finished_at),
            "detail": _detail(job, gate_open)[:500],
            "params": job.payload,
        }
    return view


async def _backtest_busy(session: AsyncSession) -> bool:
    job = await _latest_backtest(session)
    return job is not None and job.status in (research_jobs.QUEUED, research_jobs.RUNNING)


async def enqueue_backtest(session: AsyncSession, user_id: UUID | None, params: dict) -> ResearchJob:
    """Queue a backtest for the research VM, unless a swing job is already queued or running."""
    if await _backtest_busy(session):
        raise SwingToolError("A backtest is already queued or running. Wait for it to finish.")
    fetch = dict(await _get(session, JOBS_KEY, {})).get("backfill")
    if _fetch_running(fetch, datetime.now(UTC)):
        raise SwingToolError("Daily candles are being fetched. Run the backtest when the fetch has finished.")
    return await research_jobs.enqueue(session, BACKTEST_JOB, params, user_id=user_id)


async def claim_fetch(user_id: Any, params: dict) -> dict:
    """Mark the fetch as running, or refuse: market hours, or a swing job already queued or running."""
    if market_hours():
        raise SwingToolError(MARKET_HOURS_REFUSAL)
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        if await _backtest_busy(session):
            raise SwingToolError("A backtest is queued or running. Fetch when it has finished.")
        stored = dict(await _get(session, JOBS_KEY, {}))
        if _fetch_running(stored.get("backfill"), now):
            raise SwingToolError("A fetch is already running. Wait for it to finish.")
        job = {
            "id": uuid4().hex,
            "status": "running",
            "started_at": now.isoformat(),
            "finished_at": None,
            "detail": "Fetching on the NAS.",
            "params": params,
            "user_id": str(user_id) if user_id else None,
        }
        stored["backfill"] = job
        await _put(session, JOBS_KEY, stored)
        await session.commit()
    return job


async def finish_fetch(status: str, detail: str) -> None:
    async with SessionLocal() as session:
        stored = dict(await _get(session, JOBS_KEY, {}))
        job = dict(stored.get("backfill") or {})
        job.update(status=status, detail=detail[:500], finished_at=datetime.now(UTC).isoformat())
        stored["backfill"] = job
        await _put(session, JOBS_KEY, stored)
        await session.commit()


# --- coverage (read-only) ----------------------------------------------------------


async def coverage_report(settings: Settings, years: int = 2) -> dict:
    from app.services.swing_data import (
        confirmed_adjustments_many,
        coverage,
        load_daily,
        load_daily_many,
        suspected_splits,
    )
    from app.services.swing_universe import nifty200

    to_date = datetime.now(MARKET_TIMEZONE).date()
    from_date = to_date - timedelta(days=365 * max(years, 1))
    members = nifty200()
    shares, suspects = [], []
    async with SessionLocal() as session:
        index = await load_daily(session, settings.upstox_nifty_benchmark_key, from_date=from_date)
        reference = [bar.session_date for bar in index]
        tokens = [member.instrument_token for member in members]
        daily = await load_daily_many(session, tokens, from_date=from_date)
        events = await confirmed_adjustments_many(session, tokens)
        for member in members:
            bars = daily[member.instrument_token]
            result = coverage(member.instrument_token, bars, reference)
            status = (
                "empty"
                if result.sessions == 0
                else "gaps"
                if result.missing
                else "short"
                if result.sessions < MIN_SESSIONS
                else "complete"
            )
            shares.append(
                {
                    "symbol": member.symbol,
                    "instrument_token": member.instrument_token,
                    "sessions": result.sessions,
                    "first": result.first,
                    "last": result.last,
                    "missing": len(result.missing),
                    "status": status,
                }
            )
            confirmed = {event.ex_date for event in events[member.instrument_token]}
            for suspect in suspected_splits(bars):
                suspects.append(
                    {
                        "symbol": member.symbol,
                        "instrument_token": member.instrument_token,
                        "ex_date": suspect.ex_date,
                        "previous_close": float(suspect.previous_close),
                        "open": float(suspect.open),
                        "jump": float(suspect.jump),
                        "nearest_factor": float(suspect.nearest_factor),
                        "confirmed": suspect.ex_date in confirmed,
                    }
                )
    counts = Counter(share["status"] for share in shares)
    return {
        "from_date": from_date,
        "to_date": to_date,
        "index_days": len(reference),
        "last_index_day": reference[-1] if reference else None,
        "minimum_sessions": MIN_SESSIONS,
        "counts": {status: counts.get(status, 0) for status in ("complete", "gaps", "short", "empty")},
        "shares": [share for share in shares if share["status"] != "complete"],
        "suspects": suspects,
    }


# --- fetch daily candles (on the NAS) --------------------------------------------------


async def run_fetch(settings: Settings, years: int) -> None:
    """The background half of a fetch, in the NAS API. ``claim_fetch`` must have succeeded."""
    from app.services.swing_data import backfill_daily_range
    from app.services.swing_universe import nifty200
    from app.services.upstox_oauth import load_access_token

    try:
        token = await load_access_token(settings)
        to_date = datetime.now(MARKET_TIMEZONE).date() - timedelta(days=1)
        from_date = to_date - timedelta(days=365 * max(years, 1))
        tokens = [settings.upstox_nifty_benchmark_key] + [member.instrument_token for member in nifty200()]
        # The historical-candle endpoint is public; the token is sent when there is one.
        report = await backfill_daily_range(tokens, from_date, to_date, access_token=token or None)
        failed = len(report.failures)
        detail = (
            f"{report.total_stored:,} new daily candles stored for {len(tokens)} instruments, {from_date} to {to_date}."
        )
        if failed:
            detail += f" {failed} instrument(s) had a failed window; fetch again to fill only what is missing."
        await finish_fetch("failed" if failed and report.total_stored == 0 else "done", detail)
    except Exception as exc:  # noqa: BLE001 - recorded for the screen, never raised into the API
        logger.exception("swing.backfill_failed")
        await finish_fetch("failed", f"{type(exc).__name__}: {exc}")


# --- backtest (on the research VM) -----------------------------------------------------


def _metrics_dict(m) -> dict:  # noqa: ANN001
    return {
        "trades": m.trades,
        "wins": m.wins,
        "win_rate": round(m.win_rate, 4),
        "net_pnl": float(m.net_pnl),
        "charges": float(m.charges),
        "per_trade": float(m.expectancy),
        "average_r": float(m.average_r),
        "profit_factor": round(m.profit_factor, 3) if m.profit_factor is not None else None,
        "max_drawdown": float(m.max_drawdown),
        "average_holding_days": round(m.average_holding_days, 1),
    }


def summarise_result(result, rules, card: dict, symbols: dict[str, str]) -> dict:  # noqa: ANN001
    """A backtest as the screen shows it: in-sample and out-of-sample, overall and per strategy."""
    from app.services.swing_backtest import metrics, split

    cut, inside, outside = split(result, 0.7)
    per_strategy = {
        name: {
            "in_sample": _metrics_dict(metrics([t for t in inside if t.setup.strategy == name])),
            "out_of_sample": _metrics_dict(metrics([t for t in outside if t.setup.strategy == name])),
        }
        for name in rules.strategies
    }
    trades = [
        {
            "symbol": symbols.get(t.token, t.token),
            "strategy": t.setup.strategy,
            "entry_date": t.entry_date,
            "entry_price": float(t.entry_price),
            "exit_date": t.exit_date,
            "exit_reason": t.exit_reason,
            "quantity": t.quantity,
            "net_pnl": float(t.net_pnl),
            "r": float(t.r_multiple),
            "out_of_sample": t.entry_date >= cut if cut else False,
        }
        for t in sorted(result.trades, key=lambda trade: trade.entry_date)
    ]
    return {
        "from_date": result.dates[0] if result.dates else None,
        "to_date": result.dates[-1] if result.dates else None,
        "out_of_sample_from": cut,
        "strategies": list(rules.strategies),
        "capital": float(rules.capital),
        "risk_per_trade": float(rules.risk_per_trade),
        "charges": card,
        "in_sample": _metrics_dict(metrics(inside)),
        "out_of_sample": _metrics_dict(metrics(outside)),
        "per_strategy": per_strategy,
        "exits": dict(Counter(t.exit_reason for t in result.trades).most_common()),
        "skipped": dict(sorted(result.skipped.items(), key=lambda kv: -kv[1])),
        "trades": trades[-300:],
    }


async def backtest_job(session: AsyncSession, payload: dict, settings: Settings, user_id: UUID | None) -> dict:
    """Research handler ``swing_backtest``. Runs on the research VM; the result commits with the job."""
    from app.services.charges import swing_charges
    from app.services.research_runs import ResearchInputError
    from app.services.swing_backtest import run_backtest
    from app.services.swing_data import load_adjusted_daily
    from app.services.swing_settings import swing_rules
    from app.services.swing_universe import nifty200

    years = int(payload.get("years", 2))
    strategies = tuple(payload.get("strategies") or ())
    to_date = datetime.now(MARKET_TIMEZONE).date()
    from_date = to_date - timedelta(days=365 * max(years, 1))
    members = nifty200()
    rules = await swing_rules(session, strategies)
    card = await swing_charges(session)
    benchmark = await load_adjusted_daily(session, settings.upstox_nifty_benchmark_key, from_date=from_date)
    if len(benchmark) < MIN_SESSIONS:
        raise ResearchInputError(
            f"Only {len(benchmark)} NIFTY daily candles are stored; fetch daily candles first (Swing > Data)."
        )
    universe = {
        member.instrument_token: await load_adjusted_daily(session, member.instrument_token, from_date=from_date)
        for member in members
    }
    sectors = {member.instrument_token: member.industry for member in members}
    symbols = {member.instrument_token: member.symbol for member in members}
    result = run_backtest(universe, sectors, benchmark, rules=rules, costs=card.cost_model())
    summary = summarise_result(result, rules, card.model_dump(), symbols)
    summary.update(
        id=uuid4().hex,
        finished_at=datetime.now(UTC).isoformat(),
        years=years,
        shares_with_data=sum(1 for bars in universe.values() if bars),
    )
    # The result goes on this job's own row (research_jobs.result), committed with
    # its SUCCEEDED status. The research role may not write application_settings.
    out = summary["out_of_sample"]
    return {
        "detail": f"Out-of-sample: {out['trades']} trades, Rs {out['per_trade']:,.0f} a trade after charges.",
        "run_id": summary["id"],
        "run": _jsonable(summary),
    }


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


async def backtest_runs() -> list[dict]:
    """The last ``KEEP_RUNS`` backtests, newest first: finished research jobs, then any legacy runs."""
    async with SessionLocal() as session:
        rows = (
            await session.scalars(
                select(ResearchJob)
                .where(ResearchJob.job_type == BACKTEST_JOB, ResearchJob.status == research_jobs.SUCCEEDED)
                .order_by(ResearchJob.finished_at.desc())
                .limit(KEEP_RUNS)
            )
        ).all()
        runs = [row.result["run"] for row in rows if isinstance(row.result, dict) and row.result.get("run")]
        legacy = list(await _get(session, RUNS_KEY, []))
    return (runs + legacy)[:KEEP_RUNS]
