"""U4: the swing desk's data, backtest and corporate-event tools, run from the screens.

The claims that matter: a backtest is queued for the research VM and writes
only what the research database role may write (its own job row); the candle
fetch runs on the NAS, because it writes market_candles, and is refused during
market hours; one swing job at a time; a backtest uses the Settings > Charges
card and its result is listed; a recorded split or demerger adjusts prices and
a bad one is refused.
"""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import delete, event, select

from app.api.routes import swing_tools as routes
from app.core.config import get_settings
from app.db.models import ApplicationSetting, CorporateEvent, ResearchJob
from app.db.session import SessionLocal, engine
from app.services import research_jobs, research_runs, swing_tools
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.research_jobs import Gate
from app.services.swing_data import adjust_for_events, confirmed_adjustments
from app.services.swing_universe import nifty200

ADMIN = SimpleNamespace(id=None)
MEMBER = nifty200()[0]
REAL_MARKET_HOURS = swing_tools.market_hours
# What infra/sql/research_role.sql lets the research worker write. Anything else is refused there.
RESEARCH_WRITABLE = {
    "research_jobs",
    "research_job_events",
    "backtest_runs",
    "backtest_trades",
    "backtest_sweeps",
    "audit_logs",
}


async def _clear() -> None:
    async with SessionLocal() as session:
        keys = (swing_tools.JOBS_KEY, swing_tools.RUNS_KEY)
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key.in_(keys)))
        await session.execute(delete(ResearchJob).where(ResearchJob.job_type == swing_tools.BACKTEST_JOB))
        await session.execute(delete(CorporateEvent).where(CorporateEvent.source == "screen"))
        await session.commit()


def _gate(monkeypatch, answer: Gate) -> None:
    async def gate(session, settings, now=None):  # noqa: ANN001, ARG001
        return answer

    monkeypatch.setattr(swing_tools, "research_gate", gate)


@pytest.fixture(autouse=True)
async def clean(monkeypatch):
    monkeypatch.setattr(swing_tools, "market_hours", lambda now=None: False)
    _gate(monkeypatch, Gate(True, "Outside market hours."))
    await _clear()
    yield
    await _clear()


async def _view() -> dict:
    async with SessionLocal() as session:
        return await swing_tools.jobs(session)


async def _queue_backtest(**fields):
    async with SessionLocal() as session:
        return await routes.start_backtest(routes.BacktestRequest(**fields), get_settings(), session, ADMIN)


async def _finish_backtest(status: str, **kwargs) -> None:
    async with SessionLocal() as session:
        job = await session.scalar(select(ResearchJob).where(ResearchJob.job_type == swing_tools.BACKTEST_JOB))
        await research_jobs.finish(session, job.id, status, actor="test", **kwargs)
        await session.commit()


# --- the backtest: queued for the research VM ------------------------------------------------


async def test_starting_a_backtest_queues_a_research_job():
    view = await _queue_backtest(years=2, strategies=["swing-trend-pullback-v1"])
    assert view.jobs["backtest"]["status"] == "queued"
    async with SessionLocal() as session:
        job = await session.scalar(select(ResearchJob).where(ResearchJob.job_type == swing_tools.BACKTEST_JOB))
    assert job.status == research_jobs.QUEUED
    assert job.payload == {"years": 2, "strategies": ["swing-trend-pullback-v1"]}


def test_the_research_worker_runs_the_backtest_but_not_the_fetch():
    assert research_runs.HANDLERS[swing_tools.BACKTEST_JOB] is swing_tools.backtest_job
    assert "swing_backfill" not in research_runs.HANDLERS


async def test_during_market_hours_a_backtest_is_queued_and_the_screen_says_when_it_runs(monkeypatch):
    _gate(monkeypatch, Gate(False, "Market hours."))
    view = await _queue_backtest()
    assert view.research_window_open is False
    assert view.jobs["backtest"]["status"] == "queued" and "after 3:40 PM" in view.jobs["backtest"]["detail"]


async def test_a_second_backtest_is_refused_while_one_is_queued():
    await _queue_backtest()
    with pytest.raises(HTTPException) as refused:
        await _queue_backtest()
    assert refused.value.status_code == 409 and "already queued or running" in refused.value.detail
    await _finish_backtest(research_jobs.FAILED, detail="No NIFTY candles.")
    job = (await _view())["backtest"]
    assert job["status"] == "failed" and job["detail"] == "No NIFTY candles."
    await _queue_backtest()


async def test_an_unknown_strategy_is_refused():
    with pytest.raises(HTTPException):
        await _queue_backtest(strategies=["nope"])


# --- the fetch: on the NAS, never during market hours ------------------------------------------


@pytest.mark.parametrize(
    ("moment", "closed"),
    [
        (datetime(2026, 11, 23, 10, 0, tzinfo=MARKET_TIMEZONE), False),  # Monday, session
        (datetime(2026, 11, 23, 15, 35, tzinfo=MARKET_TIMEZONE), False),
        (datetime(2026, 11, 23, 15, 36, tzinfo=MARKET_TIMEZONE), True),
        (datetime(2026, 11, 23, 8, 59, tzinfo=MARKET_TIMEZONE), True),
        (datetime(2026, 11, 22, 11, 0, tzinfo=MARKET_TIMEZONE), True),  # Sunday
    ],
)
def test_market_hours_are_weekdays_from_nine_to_three_thirty_five(moment, closed):
    assert REAL_MARKET_HOURS(moment) is not closed


async def test_the_fetch_is_refused_during_market_hours(monkeypatch):
    monkeypatch.setattr(swing_tools, "market_hours", lambda now=None: True)
    async with SessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await routes.start_backfill(routes.BackfillRequest(), BackgroundTasks(), get_settings(), session, ADMIN)
    assert refused.value.status_code == 409 and "3:35 PM" in refused.value.detail
    assert await _view() == {}


async def test_the_fetch_runs_in_the_background_on_the_nas():
    background = BackgroundTasks()
    async with SessionLocal() as session:
        view = await routes.start_backfill(routes.BackfillRequest(), background, get_settings(), session, ADMIN)
    assert view.jobs["backfill"]["status"] == "running"
    assert len(background.tasks) == 1 and background.tasks[0].func is swing_tools.run_fetch


async def test_one_swing_job_at_a_time_across_fetch_and_backtest():
    await _queue_backtest()
    with pytest.raises(swing_tools.SwingToolError, match="backtest is queued"):
        await swing_tools.claim_fetch(None, {})
    await _finish_backtest(research_jobs.SUCCEEDED, result={"detail": "ok"})
    await swing_tools.claim_fetch(None, {})
    with pytest.raises(HTTPException) as refused:
        await _queue_backtest()
    assert "being fetched" in refused.value.detail


async def test_a_fetch_abandoned_by_a_restart_stops_blocking():
    job = await swing_tools.claim_fetch(None, {})
    old = (datetime.now(UTC) - swing_tools.STALE_AFTER - timedelta(minutes=1)).isoformat()
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, swing_tools.JOBS_KEY)
        row.value = {"backfill": {**job, "started_at": old}}
        await session.commit()
    assert (await _view())["backfill"]["status"] == "failed"
    await swing_tools.claim_fetch(None, {})


async def test_the_fetch_records_what_it_stored(monkeypatch):
    seen = {}

    async def fake_range(tokens, from_date, to_date, *, access_token):  # noqa: ANN001
        seen["count"] = len(list(tokens))
        return SimpleNamespace(failures=[], total_stored=5)

    async def no_token(settings):  # noqa: ANN001
        return None

    monkeypatch.setattr("app.services.swing_data.backfill_daily_range", fake_range)
    monkeypatch.setattr("app.services.upstox_oauth.load_access_token", no_token)
    await swing_tools.claim_fetch(None, {})
    await swing_tools.run_fetch(get_settings(), 1)
    job = (await _view())["backfill"]
    assert seen["count"] == len(nifty200()) + 1
    assert job["status"] == "done" and "5 new daily candles" in job["detail"]


# --- the backtest job, as the research worker runs it ------------------------------------------


async def test_a_backtest_without_enough_history_fails_with_the_reason(monkeypatch):
    async def nothing(session, token, **kwargs):  # noqa: ANN001, ANN003
        return []

    monkeypatch.setattr("app.services.swing_data.load_adjusted_daily", nothing)
    async with SessionLocal() as session:
        with pytest.raises(research_runs.ResearchInputError, match="fetch daily candles"):
            await swing_tools.backtest_job(
                session, {"years": 2, "strategies": ["swing-trend-pullback-v1"]}, get_settings(), None
            )


def _fake_backtest(monkeypatch, captured: dict) -> None:
    from app.services import swing_backtest

    bars = [SimpleNamespace(session_date=date(2025, 1, 1) + timedelta(days=i)) for i in range(300)]

    async def history(session, token, **kwargs):  # noqa: ANN001, ANN003
        return bars

    def fake_run(universe, sectors, benchmark, *, rules, costs):  # noqa: ANN001
        captured["costs"] = costs
        return swing_backtest.BacktestResult(trades=[], dates=[bar.session_date for bar in bars], skipped={"regime": 3})

    monkeypatch.setattr("app.services.swing_data.load_adjusted_daily", history)
    monkeypatch.setattr(swing_backtest, "run_backtest", fake_run)


async def test_the_backtest_job_writes_only_what_the_research_role_may_write(monkeypatch):
    """The research worker's role may not write application_settings (4 Dec: a run was refused for it)."""
    _fake_backtest(monkeypatch, {})
    written: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001, PLR0913
        match = re.match(r"\s*(?:INSERT INTO|UPDATE|DELETE FROM)\s+\"?(?:\w+\.)?\"?(\w+)", statement, re.IGNORECASE)
        if match:
            written.append(match.group(1))

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        async with SessionLocal() as session:
            job = await research_jobs.enqueue(session, swing_tools.BACKTEST_JOB, {}, user_id=None)
            await session.commit()
            written.clear()
            result = await swing_tools.backtest_job(
                session, {"years": 2, "strategies": ["swing-trend-pullback-v1"]}, get_settings(), None
            )
            await research_jobs.finish(session, job.id, research_jobs.SUCCEEDED, actor="test", result=result)
            await session.commit()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)
    assert written, "the job's result was never written"
    assert set(written) <= RESEARCH_WRITABLE, f"writes outside the research role: {set(written) - RESEARCH_WRITABLE}"


async def test_a_finished_backtest_is_listed_with_the_charges_it_used(monkeypatch):
    captured: dict = {}
    _fake_backtest(monkeypatch, captured)
    await _queue_backtest(years=2, strategies=["swing-trend-pullback-v1"])
    async with SessionLocal() as session:
        result = await swing_tools.backtest_job(
            session, {"years": 2, "strategies": ["swing-trend-pullback-v1"]}, get_settings(), None
        )
    await _finish_backtest(research_jobs.SUCCEEDED, result=result)
    assert "Out-of-sample: 0 trades" in (await _view())["backtest"]["detail"]
    runs = await swing_tools.backtest_runs()
    assert len(runs) == 1 and runs[0]["id"] == result["run_id"]
    assert runs[0]["charges"]["brokerage_per_order"] == 20
    assert runs[0]["out_of_sample"]["trades"] == 0
    assert runs[0]["skipped"] == {"regime": 3}
    assert captured["costs"].dp_charge_per_sale == Decimal("20")


async def test_runs_saved_before_the_move_are_still_listed_after_new_ones(monkeypatch):
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=swing_tools.RUNS_KEY, value=[{"id": "legacy"}]))
        await session.commit()
    _fake_backtest(monkeypatch, {})
    await _queue_backtest()
    async with SessionLocal() as session:
        result = await swing_tools.backtest_job(
            session, {"years": 2, "strategies": ["swing-trend-pullback-v1"]}, get_settings(), None
        )
    await _finish_backtest(research_jobs.SUCCEEDED, result=result)
    assert [run["id"] for run in await swing_tools.backtest_runs()] == [result["run_id"], "legacy"]


# --- corporate events ---------------------------------------------------------------------


async def record(**fields):
    async with SessionLocal() as session:
        return await routes.record_event(routes.EventRequest(**fields), session, ADMIN)


async def test_a_demerger_recorded_as_a_split_adjusts_prices_before_its_ex_date():
    await record(symbol=MEMBER.symbol, event_type="SPLIT", ex_date=date(2025, 4, 7), price_factor=2.01, note="Demerger")
    async with SessionLocal() as session:
        events = await confirmed_adjustments(session, MEMBER.instrument_token)
    assert [event.event_type for event in events if event.source == "screen"] == ["SPLIT"]
    before = SimpleNamespace(
        instrument_token="x",
        timeframe_seconds=86400,
        opened_at=None,
        closed_at=None,
        session_date=date(2025, 4, 4),
        open=Decimal("201"),
        high=Decimal("201"),
        low=Decimal("201"),
        close=Decimal("201"),
        volume=100,
        tick_count=0,
    )
    adjusted = adjust_for_events([before], [e for e in events if e.source == "screen"])
    assert adjusted[0].close == Decimal("100")


@pytest.mark.parametrize(
    "fields",
    [
        {"event_type": "SPLIT"},  # no factor
        {"event_type": "RESULTS", "price_factor": 2},  # a factor where none belongs
        {"event_type": "DIVIDEND"},  # no amount
        {"event_type": "MERGER", "price_factor": 2},  # unknown type
        {"event_type": "SPLIT", "price_factor": 2, "symbol": "NOTINDEX"},
    ],
)
async def test_a_wrong_event_is_refused(fields):
    with pytest.raises(HTTPException):
        await record(**{"symbol": MEMBER.symbol, "ex_date": date(2025, 4, 7), **fields})


async def test_the_same_event_twice_is_refused_and_a_recorded_one_can_be_removed():
    view = await record(symbol=MEMBER.symbol, event_type="SPLIT", ex_date=date(2025, 6, 1), price_factor=2)
    with pytest.raises(HTTPException) as duplicate:
        await record(symbol=MEMBER.symbol, event_type="SPLIT", ex_date=date(2025, 6, 1), price_factor=2)
    assert duplicate.value.status_code == 409
    async with SessionLocal() as session:
        await routes.delete_event(view.id, session, ADMIN)
    async with SessionLocal() as session:
        assert await session.get(CorporateEvent, view.id) is None


async def test_the_coverage_report_runs_and_lists_only_shares_that_need_attention():
    report = await routes.data_coverage(get_settings(), ADMIN, years=2)
    assert set(report["counts"]) == {"complete", "gaps", "short", "empty"}
    assert sum(report["counts"].values()) == len(nifty200())
    assert all(share["status"] != "complete" for share in report["shares"])
