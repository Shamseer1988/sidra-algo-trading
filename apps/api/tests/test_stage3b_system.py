"""Regression tests for Stage 3 Phase B live scheduler endpoint and audit filtering."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.api.routes import auth as auth_routes
from app.api.routes import system as system_routes


async def test_system_scheduler_reports_live_jobs_and_stopped_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(system_routes, "active_scheduler", lambda: None)
    empty = await system_routes.scheduler_status(SimpleNamespace())
    assert empty.running is False
    assert empty.jobs == []

    now = datetime.now(UTC)
    fake_scheduler = SimpleNamespace(
        running=True,
        get_jobs=lambda: [
            SimpleNamespace(
                id="live_exit_sweep",
                name="Live exit sweep (every minute, 09:00-15:59 IST)",
                trigger="cron[hour='9-15', minute='*']",
                next_run_time=now,
                misfire_grace_time=30,
            ),
            SimpleNamespace(
                id="portfolio_live",
                name="Live portfolio desk",
                trigger="cron[hour='9-15', minute='*/2']",
                next_run_time=None,
                misfire_grace_time=60,
            ),
        ],
    )
    monkeypatch.setattr(system_routes, "active_scheduler", lambda: fake_scheduler)
    live = await system_routes.scheduler_status(SimpleNamespace())
    assert live.running is True
    assert [job.id for job in live.jobs] == ["live_exit_sweep", "portfolio_live"]


async def test_audit_logs_supports_search_and_event_type_filters() -> None:
    row = SimpleNamespace(
        id=uuid4(),
        event_type="live.submission_manually_cleared",
        created_at=datetime.now(UTC),
        user_id=uuid4(),
        ip_address="192.168.150.10",
        message="Cleared INFY",
        metadata_json={"confirmation": "NOT_AT_BROKER"},
    )
    session = AsyncMock()
    session.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: [row]))

    res = await auth_routes.list_audit_logs(
        session=session,
        _=SimpleNamespace(),
        limit=50,
        search="INFY",
        event_type="live.",
    )
    assert len(res) == 1
    assert res[0].message == "Cleared INFY"
    assert res[0].metadata_json == {"confirmation": "NOT_AT_BROKER"}
