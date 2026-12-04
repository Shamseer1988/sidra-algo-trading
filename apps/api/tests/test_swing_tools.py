"""U4: the swing desk's data, backtest and corporate-event tools, run from the screens.

The claims that matter: the two heavy jobs are queued for the research VM and
never run in the API; only one is queued or running at a time; they may be
queued during market hours and the screen says when they will run; the candle
fetch sends no broker credentials; a backtest uses the Settings > Charges card
and keeps its result; a recorded split or demerger adjusts prices and a bad one
is refused.
"""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.api.routes import swing_tools as routes
from app.core.config import get_settings
from app.db.models import ApplicationSetting, CorporateEvent, ResearchJob
from app.db.session import SessionLocal
from app.services import research_jobs, research_runs, swing_tools
from app.services.research_jobs import Gate
from app.services.swing_data import adjust_for_events, confirmed_adjustments
from app.services.swing_universe import nifty200

ADMIN = SimpleNamespace(id=None)
MEMBER = nifty200()[0]
SWING_TYPES = tuple(swing_tools.JOB_TYPES.values())


async def _clear() -> None:
    async with SessionLocal() as session:
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == swing_tools.RUNS_KEY))
        await session.execute(delete(ResearchJob).where(ResearchJob.job_type.in_(SWING_TYPES)))
        await session.execute(delete(CorporateEvent).where(CorporateEvent.source == "screen"))
        await session.commit()


@pytest.fixture(autouse=True)
async def clean(monkeypatch):
    monkeypatch.setattr(swing_tools, "research_gate", lambda settings, now=None: Gate(True, "Outside market hours."))
    await _clear()
    yield
    await _clear()


async def _view() -> dict:
    async with SessionLocal() as session:
        return await swing_tools.jobs(session)


# --- queued for the research VM, one at a time ---------------------------------------------


async def test_starting_a_backtest_queues_a_research_job_and_runs_nothing_in_the_api():
    async with SessionLocal() as session:
        view = await routes.start_backtest(
            routes.BacktestRequest(years=2, strategies=["swing-trend-pullback-v1"]), get_settings(), session, ADMIN
        )
    assert view.jobs["backtest"]["status"] == "queued"
    async with SessionLocal() as session:
        job = await session.scalar(select(ResearchJob).where(ResearchJob.job_type == swing_tools.BACKTEST_JOB))
    assert job.status == research_jobs.QUEUED
    assert job.payload == {"years": 2, "strategies": ["swing-trend-pullback-v1"]}


def test_the_research_worker_knows_both_swing_jobs():
    assert research_runs.HANDLERS[swing_tools.BACKFILL_JOB] is swing_tools.backfill_job
    assert research_runs.HANDLERS[swing_tools.BACKTEST_JOB] is swing_tools.backtest_job


async def test_only_one_swing_job_is_queued_or_running_at_a_time():
    async with SessionLocal() as session:
        await routes.start_backfill(routes.BackfillRequest(), get_settings(), session, ADMIN)
    async with SessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await routes.start_backtest(routes.BacktestRequest(), get_settings(), session, ADMIN)
    assert refused.value.status_code == 409 and "already queued or running" in refused.value.detail
    async with SessionLocal() as session:
        job = await session.scalar(select(ResearchJob).where(ResearchJob.job_type == swing_tools.BACKFILL_JOB))
        await research_jobs.finish(session, job.id, research_jobs.SUCCEEDED, actor="test", result={"detail": "ok"})
        await session.commit()
    async with SessionLocal() as session:
        view = await routes.start_backtest(routes.BacktestRequest(), get_settings(), session, ADMIN)
    assert view.jobs["backfill"]["status"] == "done" and view.jobs["backfill"]["detail"] == "ok"
    assert view.jobs["backtest"]["status"] == "queued"


async def test_during_market_hours_a_job_is_queued_and_the_screen_says_when_it_runs(monkeypatch):
    monkeypatch.setattr(swing_tools, "research_gate", lambda settings, now=None: Gate(False, "Market hours."))
    async with SessionLocal() as session:
        view = await routes.start_backfill(routes.BackfillRequest(), get_settings(), session, ADMIN)
    assert view.market_hours is True
    assert view.jobs["backfill"]["status"] == "queued"
    assert "after 3:40 PM" in view.jobs["backfill"]["detail"]


async def test_a_failed_or_cancelled_job_shows_as_failed_with_its_reason():
    async with SessionLocal() as session:
        job = await swing_tools.enqueue(session, "backtest", None, {})
        await session.commit()
        await research_jobs.finish(session, job.id, research_jobs.FAILED, actor="test", detail="No NIFTY candles.")
        await session.commit()
    job = (await _view())["backtest"]
    assert job["status"] == "failed" and job["detail"] == "No NIFTY candles."


async def test_an_unknown_strategy_is_refused():
    async with SessionLocal() as session:
        with pytest.raises(HTTPException):
            await routes.start_backtest(routes.BacktestRequest(strategies=["nope"]), get_settings(), session, ADMIN)


# --- the jobs, as the research worker runs them --------------------------------------------


async def test_the_candle_fetch_sends_no_broker_token(monkeypatch):
    seen = {}

    async def fake_range(tokens, from_date, to_date, *, access_token):  # noqa: ANN001
        seen["token"] = access_token
        seen["count"] = len(list(tokens))
        return SimpleNamespace(failures=[], total_stored=5)

    monkeypatch.setattr("app.services.swing_data.backfill_daily_range", fake_range)
    async with SessionLocal() as session:
        result = await swing_tools.backfill_job(session, {"years": 1}, get_settings(), None)
    assert seen["token"] is None
    assert seen["count"] == len(nifty200()) + 1
    assert result["stored"] == 5 and "5 new daily candles" in result["detail"]


async def test_a_fetch_that_stored_nothing_and_failed_fails_the_job(monkeypatch):
    async def fake_range(tokens, from_date, to_date, *, access_token):  # noqa: ANN001
        return SimpleNamespace(failures=["x"], total_stored=0)

    monkeypatch.setattr("app.services.swing_data.backfill_daily_range", fake_range)
    async with SessionLocal() as session:
        with pytest.raises(research_runs.ResearchInputError, match="failed window"):
            await swing_tools.backfill_job(session, {"years": 1}, get_settings(), None)


async def test_a_backtest_without_enough_history_fails_with_the_reason(monkeypatch):
    async def nothing(session, token, **kwargs):  # noqa: ANN001, ANN003
        return []

    monkeypatch.setattr("app.services.swing_data.load_adjusted_daily", nothing)
    async with SessionLocal() as session:
        with pytest.raises(research_runs.ResearchInputError, match="fetch daily candles"):
            await swing_tools.backtest_job(
                session, {"years": 2, "strategies": ["swing-trend-pullback-v1"]}, get_settings(), None
            )


async def test_a_finished_backtest_is_kept_with_the_charges_it_used(monkeypatch):
    from app.services import swing_backtest

    bars = [SimpleNamespace(session_date=date(2025, 1, 1) + timedelta(days=i)) for i in range(300)]

    async def history(session, token, **kwargs):  # noqa: ANN001, ANN003
        return bars

    captured = {}

    def fake_run(universe, sectors, benchmark, *, rules, costs):  # noqa: ANN001
        captured["costs"] = costs
        return swing_backtest.BacktestResult(trades=[], dates=[bar.session_date for bar in bars], skipped={"regime": 3})

    monkeypatch.setattr("app.services.swing_data.load_adjusted_daily", history)
    monkeypatch.setattr(swing_backtest, "run_backtest", fake_run)
    async with SessionLocal() as session:
        result = await swing_tools.backtest_job(
            session, {"years": 2, "strategies": ["swing-trend-pullback-v1"]}, get_settings(), None
        )
        await session.commit()
    assert "Out-of-sample: 0 trades" in result["detail"]
    runs = await swing_tools.backtest_runs()
    assert len(runs) == 1 and runs[0]["id"] == result["run_id"]
    assert runs[0]["charges"]["brokerage_per_order"] == 20
    assert runs[0]["out_of_sample"]["trades"] == 0
    assert runs[0]["skipped"] == {"regime": 3}
    assert captured["costs"].dp_charge_per_sale == Decimal("20")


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
