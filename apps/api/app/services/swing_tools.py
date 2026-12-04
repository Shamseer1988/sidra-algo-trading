"""The swing desk's maintenance jobs, run from the Swing screens instead of from a shell.

Three things that were scripts:

* **Coverage** (``scripts/swing_data_coverage.py``): how complete the daily
  history is, and which overnight drops look like an unrecorded split.
  Read-only, answered by the API at once.
* **Fetch daily candles** (``scripts/swing_backfill.py``): heavy -- about 200
  shares from Upstox's public historical-candle endpoint, which needs no login.
* **Backtest** (``scripts/run_swing_backtest.py``): the same ``run_backtest``
  with the charges from Settings > Charges. The result is kept, the last
  ``KEEP_RUNS`` of them, so it can be read later.

**The two heavy jobs run on the research VM, never in the API.** Pressing the
button writes a ``research_jobs`` row (types ``swing_backfill`` and
``swing_backtest``); the research worker claims it and, like every research
job, starts it only outside 9:00 AM - 3:40 PM IST on a trading day. They used
to run as background tasks inside the NAS API process -- the process that also
squares live positions off -- which is what the research worker exists to stop.
A job may be queued at any time; it waits for the window.

One swing job at a time: a second is refused while one is queued or running.
The job's state is the research job's state, so the Swing screen and Research
Lab > Jobs show the same thing, and a cancel there stops it here.

Nothing here can place, change or cancel an order. Fetching writes only daily
candles, never over a day already stored, and sends no credentials; a backtest
writes only its result.
"""

from collections import Counter
from datetime import UTC, datetime, timedelta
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

RUNS_KEY = "swing_backtest_runs"
KEEP_RUNS = 10
MIN_SESSIONS = 250  # 200 sessions of warm-up for the 200-day average, and some to test
BACKFILL_JOB = "swing_backfill"
BACKTEST_JOB = "swing_backtest"
# The screen's name for a job -> its research job type.
JOB_TYPES = {"backfill": BACKFILL_JOB, "backtest": BACKTEST_JOB}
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


def research_gate(settings: Settings, now: datetime | None = None) -> research_jobs.Gate:
    """Whether the research worker may start a job now: the window every research job waits for."""
    from app.services.trading_calendar import TradingCalendar

    return research_jobs.research_allowed(now or datetime.now(UTC), TradingCalendar.from_settings(settings))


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


async def jobs(session: AsyncSession, *, gate_open: bool = True) -> dict[str, dict]:
    """Each kind's latest job, read from the research job queue."""
    view: dict[str, dict] = {}
    for kind, job_type in JOB_TYPES.items():
        job = await session.scalar(
            select(ResearchJob)
            .where(ResearchJob.job_type == job_type)
            .order_by(ResearchJob.created_at.desc())
            .limit(1)
        )
        if job is None:
            continue
        view[kind] = {
            "id": str(job.id),
            "status": SCREEN_STATUS.get(job.status, "failed"),
            "started_at": _iso(job.started_at or job.created_at),
            "finished_at": _iso(job.finished_at),
            "detail": _detail(job, gate_open)[:500],
            "params": job.payload,
        }
    return view


async def enqueue(session: AsyncSession, kind: str, user_id: UUID | None, params: dict) -> ResearchJob:
    """Queue ``kind`` for the research worker, or refuse while a swing job is queued or running."""
    if kind not in JOB_TYPES:
        raise SwingToolError(f"Unknown job: {kind}")
    busy = await session.scalar(
        select(ResearchJob)
        .where(
            ResearchJob.job_type.in_(tuple(JOB_TYPES.values())),
            ResearchJob.status.in_((research_jobs.QUEUED, research_jobs.RUNNING)),
        )
        .limit(1)
    )
    if busy is not None:
        name = next(key for key, value in JOB_TYPES.items() if value == busy.job_type)
        raise SwingToolError(f"A {name} is already queued or running. Wait for it to finish.")
    return await research_jobs.enqueue(session, JOB_TYPES[kind], params, user_id=user_id)


# --- coverage (read-only) ----------------------------------------------------------


async def coverage_report(settings: Settings, years: int = 2) -> dict:
    from app.services.swing_data import confirmed_adjustments, coverage, load_daily, suspected_splits
    from app.services.swing_universe import nifty200

    to_date = datetime.now(MARKET_TIMEZONE).date()
    from_date = to_date - timedelta(days=365 * max(years, 1))
    members = nifty200()
    shares, suspects = [], []
    async with SessionLocal() as session:
        index = await load_daily(session, settings.upstox_nifty_benchmark_key, from_date=from_date)
        reference = [bar.session_date for bar in index]
        for member in members:
            bars = await load_daily(session, member.instrument_token, from_date=from_date)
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
            confirmed = {event.ex_date for event in await confirmed_adjustments(session, member.instrument_token)}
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


# --- fetch daily candles -------------------------------------------------------------


async def backfill_job(session: AsyncSession, payload: dict, settings: Settings, user_id: UUID | None) -> dict:
    """Research handler ``swing_backfill``: fetch NIFTY 200's daily candles. Runs on the research VM.

    Upstox's historical-candle endpoint is public, so this sends no token: the
    research worker holds no broker credentials and must never need any.
    """
    from app.services.research_runs import ResearchInputError
    from app.services.swing_data import backfill_daily_range
    from app.services.swing_universe import nifty200

    years = int(payload.get("years", 2))
    to_date = datetime.now(MARKET_TIMEZONE).date() - timedelta(days=1)
    from_date = to_date - timedelta(days=365 * max(years, 1))
    tokens = [settings.upstox_nifty_benchmark_key] + [member.instrument_token for member in nifty200()]
    report = await backfill_daily_range(tokens, from_date, to_date, access_token=None)
    failed = len(report.failures)
    detail = f"{report.total_stored:,} new daily candles stored for {len(tokens)} instruments, {from_date} to {to_date}."
    if failed:
        detail += f" {failed} instrument(s) had a failed window; fetch again to fill only what is missing."
        if report.total_stored == 0:
            raise ResearchInputError(detail)
    return {"detail": detail, "stored": report.total_stored, "failed_windows": failed}


# --- backtest ------------------------------------------------------------------------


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
    runs = list(await _get(session, RUNS_KEY, []))
    runs.insert(0, _jsonable(summary))
    await _put(session, RUNS_KEY, runs[:KEEP_RUNS])
    await session.flush()
    out = summary["out_of_sample"]
    return {
        "detail": f"Out-of-sample: {out['trades']} trades, Rs {out['per_trade']:,.0f} a trade after charges.",
        "run_id": summary["id"],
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
    async with SessionLocal() as session:
        return list(await _get(session, RUNS_KEY, []))
