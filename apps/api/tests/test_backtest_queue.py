"""Backtests and sweeps queued from the screen answer at once.

The waiting routes held a browser request open for up to ten minutes (a
backtest) or gave up after sixty seconds (a sweep) while the research worker
ran. The queue routes hand the same payload to the same worker and return the
job id straight away; the screen follows the job.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.api.routes import backtesting as routes
from app.core.config import get_settings
from app.db.models import AuditLog, ResearchJob, ResearchJobEvent, User, UserRole
from app.db.session import SessionLocal
from app.services import research_jobs, research_runs, user_admin
from app.services.strategy_registry import DEFAULT_STRATEGIES, StrategyConfiguration

STRATEGY = StrategyConfiguration.model_validate({**DEFAULT_STRATEGIES[0], "enabled": True})


@pytest.fixture
async def admin():
    async with SessionLocal() as session:
        user = await user_admin.create_user(
            session, f"bq-{uuid4().hex[:8]}@test.invalid", "correct horse battery", UserRole.ADMIN
        )
        await session.commit()
        await session.refresh(user)
    yield user
    async with SessionLocal() as session:
        jobs = select(ResearchJob.id).where(ResearchJob.created_by_user_id == user.id)
        await session.execute(delete(ResearchJobEvent).where(ResearchJobEvent.job_id.in_(jobs)))
        await session.execute(delete(ResearchJob).where(ResearchJob.created_by_user_id == user.id))
        await session.execute(delete(AuditLog).where(AuditLog.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.fixture
def window(monkeypatch):
    state = {"open": True}

    def gate(now, calendar):  # noqa: ANN001, ARG001
        reason = "Market hours: research runs after 3:40 PM IST."
        return SimpleNamespace(open=state["open"], reason=None if state["open"] else reason)

    monkeypatch.setattr(routes.research_jobs, "research_allowed", gate)
    return state


@pytest.fixture
def strategies(monkeypatch):
    async def selected(request, session):  # noqa: ANN001, ARG001
        return [STRATEGY], {}, routes.PaperExecutionControls()

    async def load(session):  # noqa: ANN001, ARG001
        return [STRATEGY]

    monkeypatch.setattr(routes, "_backtest_inputs", selected)
    monkeypatch.setattr(routes, "_load_strategies", load)


def _backtest() -> routes.BacktestRunRequest:
    return routes.BacktestRunRequest(
        start_date=date(2026, 11, 2), end_date=date(2026, 11, 27), instrument_tokens=["NSE_EQ|INE002A01018"]
    )


def _sweep() -> routes.SweepRequest:
    return routes.SweepRequest(
        strategy_id=STRATEGY.id,
        start_date=date(2026, 11, 2),
        end_date=date(2026, 11, 27),
        instrument_tokens=["NSE_EQ|INE002A01018"],
        parameter_grid={"minimum_rr": [1.5, 2.0]},
    )


async def test_a_queued_backtest_returns_its_job_without_waiting(admin, window, strategies, monkeypatch):
    async def never(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("the queue route must not wait for the worker")

    monkeypatch.setattr(routes.research_jobs, "wait_for", never)
    async with SessionLocal() as session:
        queued = await routes.queue_backtest(_backtest(), get_settings(), session, admin)
        job = await session.get(ResearchJob, queued.job_id)
        audit = await session.scalar(select(AuditLog.event_type).where(AuditLog.user_id == admin.id))
    assert queued.job_type == research_runs.BACKTEST
    assert queued.status == research_jobs.QUEUED
    assert queued.research_window_open
    assert job.payload["strategies"][0]["id"] == STRATEGY.id
    assert job.payload["request"]["instrument_tokens"] == ["NSE_EQ|INE002A01018"]
    assert audit == "research.backtest_queued"


async def test_the_queued_backtest_carries_the_same_payload_as_the_waiting_route(admin, window, strategies):
    async with SessionLocal() as session:
        queued = await routes.queue_backtest(_backtest(), get_settings(), session, admin)
        job = await session.get(ResearchJob, queued.job_id)
    expected = research_runs.backtest_payload(
        _backtest().model_dump(mode="json"), [STRATEGY], {}, routes.PaperExecutionControls()
    )
    assert job.payload == expected


async def test_during_market_hours_the_job_is_queued_and_the_screen_says_when_it_runs(admin, window, strategies):
    window["open"] = False
    async with SessionLocal() as session:
        queued = await routes.queue_backtest(_backtest(), get_settings(), session, admin)
    assert queued.status == research_jobs.QUEUED
    assert not queued.research_window_open
    assert "research window opens" in queued.detail


async def test_a_queued_sweep_returns_its_job_without_waiting(admin, window, strategies):
    async with SessionLocal() as session:
        queued = await routes.queue_sweep(_sweep(), get_settings(), session, admin)
        job = await session.get(ResearchJob, queued.job_id)
    assert queued.job_type == research_runs.SWEEP
    assert job.payload["strategy"]["id"] == STRATEGY.id


async def test_a_sweep_on_an_unknown_strategy_is_refused_before_anything_is_queued(admin, window, strategies):
    request = _sweep().model_copy(update={"strategy_id": "no-such-strategy"})
    async with SessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await routes.queue_sweep(request, get_settings(), session, admin)
        queued = await session.scalar(select(ResearchJob.id).where(ResearchJob.created_by_user_id == admin.id))
    assert refused.value.status_code == 404
    assert queued is None


async def test_a_backtest_of_an_unknown_strategy_type_is_refused_before_anything_is_queued(admin, window, monkeypatch):
    broken = STRATEGY.model_copy(update={"strategy_type": "no-such-type"})

    async def selected(request, session):  # noqa: ANN001, ARG001
        return [broken], {}, routes.PaperExecutionControls()

    monkeypatch.setattr(routes, "_backtest_inputs", selected)
    async with SessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await routes.queue_backtest(_backtest(), get_settings(), session, admin)
        queued = await session.scalar(select(ResearchJob.id).where(ResearchJob.created_by_user_id == admin.id))
    assert refused.value.status_code == 422
    assert queued is None
