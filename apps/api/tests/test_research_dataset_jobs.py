"""Building and resuming a research dataset from the Research Lab.

The build itself is the existing ``backfill`` research job; these tests cover
what gets queued, what is refused, and what the Datasets tab is told.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete

from app.api.routes import research as routes
from app.core.config import get_settings
from app.db.models import AuditLog, ResearchDataset, ResearchJob, ResearchJobEvent, User, UserRole
from app.db.session import SessionLocal
from app.services import research_dataset_jobs as builds
from app.services import research_jobs, research_runs, user_admin
from app.services.research_data import NIFTY_50, month_ranges
from app.services.swing_universe import nifty200
from app.services.trading_calendar import MARKET_TIMEZONE


def _name() -> str:
    return f"test-ds-{uuid4().hex[:8]}"


def _request(dataset: str, **overrides) -> builds.DatasetBuildRequest:
    values = {"name": dataset, "universe": "nifty200", "timeframe": "day", "start": "2024-01-01", "end": "2024-03-31"}
    return builds.DatasetBuildRequest(**{**values, **overrides})


@pytest.fixture
async def names():
    created: list[str] = []
    yield created
    async with SessionLocal() as session:
        for name in created:
            await session.execute(
                delete(ResearchJobEvent).where(
                    ResearchJobEvent.job_id.in_(
                        ResearchJob.__table__.select()
                        .with_only_columns(ResearchJob.id)
                        .where(ResearchJob.payload["dataset"].as_string() == name)
                    )
                )
            )
            await session.execute(delete(ResearchJob).where(ResearchJob.payload["dataset"].as_string() == name))
            await session.execute(delete(ResearchDataset).where(ResearchDataset.name == name))
        await session.commit()


@pytest.fixture
async def admin():
    async with SessionLocal() as session:
        user = await user_admin.create_user(
            session, f"ds-{uuid4().hex[:8]}@test.invalid", "correct horse battery", UserRole.ADMIN
        )
        await session.commit()
        await session.refresh(user)
    yield user
    async with SessionLocal() as session:
        await session.execute(delete(AuditLog).where(AuditLog.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


async def test_a_build_queues_a_backfill_job_with_every_nifty200_share(names):
    name = _name()
    names.append(name)
    async with SessionLocal() as session:
        job = await builds.queue_build(session, _request(name), get_settings(), None)
        await session.commit()
    assert job.job_type == research_runs.BACKFILL
    assert job.timeout_seconds == builds.BUILD_TIMEOUT_SECONDS
    assert job.payload["dataset"] == name
    assert job.payload["timeframe"] == "day"
    assert job.payload["instruments"] == [member.instrument_token for member in nifty200()]
    assert research_runs.BACKFILL in research_runs.HANDLERS


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"name": "Has Spaces"}, "lower-case"),
        ({"start": "2010-01-01"}, "Start on or after"),
        ({"start": "2024-05-01", "end": "2024-04-01"}, "End must be on or after start"),
        # India's date, as the rule uses: date.today() is UTC on the servers and
        # disagreed with it from midnight to 5:30 AM IST.
        ({"end": datetime.now(MARKET_TIMEZONE).date().isoformat()}, "session is not finished"),
        ({"timeframe": "15minute"}, "timeframe"),
    ],
)
def test_a_bad_request_is_refused_before_anything_is_queued(overrides, message):
    with pytest.raises(ValidationError, match=message):
        _request("good-name", **overrides)


async def test_a_second_build_of_the_same_name_is_refused_while_the_first_waits(names):
    name = _name()
    names.append(name)
    async with SessionLocal() as session:
        await builds.queue_build(session, _request(name), get_settings(), None)
        await session.commit()
        with pytest.raises(builds.DatasetBuildError, match="already being built"):
            await builds.queue_build(session, _request(name), get_settings(), None)


async def test_a_complete_dataset_is_never_rebuilt_or_resumed(names):
    name = _name()
    names.append(name)
    async with SessionLocal() as session:
        dataset = ResearchDataset(
            name=name, source="upstox-public-v3", timeframe="day", price_adjustment="ADJUSTED_BY_PROVIDER",
            benchmark_key=NIFTY_50, start_date=date(2024, 1, 1), end_date=date(2024, 3, 31),
            status="COMPLETE", storage_path=name, provenance={},
        )
        session.add(dataset)
        await session.commit()
        with pytest.raises(builds.DatasetBuildError, match="complete and cannot change"):
            await builds.queue_build(session, _request(name), get_settings(), None)
        with pytest.raises(builds.DatasetBuildError, match="already complete"):
            await builds.queue_resume(session, dataset.id, None)


async def _unfinished(session, name: str) -> ResearchDataset:
    dataset = ResearchDataset(
        name=name, source="upstox-public-v3", timeframe="day", price_adjustment="ADJUSTED_BY_PROVIDER",
        benchmark_key=NIFTY_50, start_date=date(2024, 1, 1), end_date=date(2024, 3, 31),
        status="BUILDING", storage_path=name, provenance={},
    )
    session.add(dataset)
    await session.flush()
    return dataset


async def test_an_unfinished_dataset_resumes_with_the_same_shares_and_range(names):
    name = _name()
    names.append(name)
    async with SessionLocal() as session:
        first = await builds.queue_build(session, _request(name), get_settings(), None)
        await session.commit()
        first.status = research_jobs.CANCELLED
        dataset = await _unfinished(session, name)
        await session.commit()
        with pytest.raises(builds.DatasetBuildError, match="use Resume"):
            await builds.queue_build(session, _request(name), get_settings(), None)
        again = await builds.queue_resume(session, dataset.id, None)
        await session.commit()
    assert again.id != first.id
    assert again.payload == first.payload


async def test_resume_is_refused_while_a_build_is_queued(names):
    name = _name()
    names.append(name)
    async with SessionLocal() as session:
        await builds.queue_build(session, _request(name), get_settings(), None)
        dataset = await _unfinished(session, name)
        await session.commit()
        with pytest.raises(builds.DatasetBuildError, match="already being built"):
            await builds.queue_resume(session, dataset.id, None)


async def test_a_dataset_without_a_recorded_build_cannot_be_resumed(names):
    name = _name()
    names.append(name)
    async with SessionLocal() as session:
        dataset = await _unfinished(session, name)
        await session.commit()
        with pytest.raises(builds.DatasetBuildError, match="records its shares"):
            await builds.queue_resume(session, dataset.id, None)


def test_progress_counts_one_file_per_share_and_month_benchmark_included():
    payload = {"instruments": ["A", "B", NIFTY_50], "start": "2024-01-01", "end": "2024-03-31"}
    months = len(month_ranges(date(2024, 1, 1), date(2024, 3, 31)))
    assert builds.expected_files(payload) == 3 * months


async def test_the_datasets_tab_shows_the_build_and_why_it_stopped(names):
    name = _name()
    names.append(name)
    async with SessionLocal() as session:
        job = await builds.queue_build(session, _request(name), get_settings(), None)
        await _unfinished(session, name)
        await session.commit()
        job.result = {"stopped_early": "The research window closed; run the backfill again to continue."}
        job.status = research_jobs.SUCCEEDED
        await session.commit()
        listed = {row.name: row for row in await routes.list_datasets(None, session)}
    build = listed[name].build
    assert build["status"] == research_jobs.SUCCEEDED
    assert build["files"] == 0
    assert build["files_expected"] == (len(nifty200()) + 1) * 3
    assert "window closed" in build["stopped_early"]


async def test_the_routes_queue_with_an_audit_row_and_answer_409_on_a_refusal(names, admin):
    name = _name()
    names.append(name)
    async with SessionLocal() as session:
        response = await routes.build_dataset(_request(name), get_settings(), session, admin)
        assert response.job_type == research_runs.BACKFILL
        audit = await session.scalar(
            AuditLog.__table__.select()
            .with_only_columns(AuditLog.event_type)
            .where(AuditLog.user_id == admin.id)
        )
        assert audit == "research.dataset_build_queued"
        with pytest.raises(HTTPException) as refused:
            await routes.build_dataset(_request(name), get_settings(), session, admin)
        assert refused.value.status_code == 409
        await session.execute(delete(AuditLog).where(AuditLog.user_id == admin.id))
        await session.commit()


def test_end_must_be_before_today_in_india():
    tomorrow = date.today() + timedelta(days=1)
    with pytest.raises(ValidationError):
        _request("good-name", end=tomorrow.isoformat())


# --- the liquid-NSE universe and resuming across research windows ----------------------------


async def test_the_liquid_nse_universe_is_every_listed_share_as_an_nse_key():
    async with SessionLocal() as session:
        keys = await builds.instruments_for(session, "liquid_nse", get_settings())
    rows = builds.liquid_nse()
    assert len(keys) == len(rows) == len(set(keys)) == 1107
    assert all(key.startswith("NSE_EQ|INE") and len(key) == len("NSE_EQ|") + 12 for key in keys)


def test_a_split_share_is_fetched_by_its_current_isin_and_its_old_one_maps_to_it():
    """MAZDOCK split in December 2024: its old ISIN is unknown to Upstox, the new one has the whole history."""
    aliases = builds.liquid_nse_aliases()
    assert aliases["INE249Z01012"] == aliases["INE249Z01020"] == "INE249Z01020"
    current = {row["isin"] for row in builds.liquid_nse()}
    assert set(aliases.values()) == current
    unavailable = {row["isin"] for row in builds.liquid_nse_unavailable()}
    assert len(unavailable) == 16 and not unavailable & set(aliases)
    assert all(row["first_month"] <= row["last_month"] for row in builds.liquid_nse())


def _finished(status: str, *, minutes_ago: int = 30, result: dict | None = None, detail: str | None = None) -> ResearchJob:
    now = datetime.now(builds.UTC)
    return ResearchJob(status=status, result=result, failure_detail=detail, finished_at=now - timedelta(minutes=minutes_ago))


def test_only_a_window_stop_or_a_timeout_is_resumed_by_itself():
    now = datetime.now(builds.UTC)
    window = {"stopped_early": "The research window closed; run the backfill again to continue."}
    assert builds.should_resume(_finished(research_jobs.SUCCEEDED, result=window), now)
    assert builds.should_resume(_finished(research_jobs.FAILED, detail="Timed out after 64800 seconds"), now)
    assert not builds.should_resume(_finished(research_jobs.SUCCEEDED, result={"stopped_early": None}), now)
    assert not builds.should_resume(_finished(research_jobs.FAILED, detail="Upstox refused NSE_EQ|X"), now)
    assert not builds.should_resume(_finished(research_jobs.CANCELLED), now)
    assert not builds.should_resume(_finished(research_jobs.SUCCEEDED, result=window, minutes_ago=5 * 24 * 60), now)
    assert not builds.should_resume(None, now)


async def test_the_scheduler_resumes_a_build_the_window_stopped(names):
    name = _name()
    names.append(name)
    async with SessionLocal() as session:
        job = await builds.queue_build(session, _request(name), get_settings(), None)
        await _unfinished(session, name)
        await session.commit()
        job.status = research_jobs.SUCCEEDED
        job.result = {"stopped_early": "The research window closed; run the backfill again to continue."}
        job.finished_at = datetime.now(builds.UTC)
        await session.commit()
        resumed = await builds.resume_stopped_builds(session)
        await session.commit()
        again = await builds.latest_build(session, name)
        assert name in resumed
        assert again is not None and again.id != job.id and again.status == research_jobs.QUEUED
        # Queued already: the next pass leaves it alone.
        assert name not in await builds.resume_stopped_builds(session)
