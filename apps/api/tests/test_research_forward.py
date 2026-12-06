"""Forward tests run as research jobs, so they show in Research Lab › Jobs and › Forward tests."""

from __future__ import annotations

import types
from datetime import date, timezone, timedelta

import pytest
from sqlalchemy import delete

from app.api.routes import research as routes
from app.db.models import ResearchJob, ResearchJobEvent
from app.db.session import SessionLocal
from app.services import research_forward, research_jobs, research_runs


@pytest.fixture
async def clean():
    async def wipe() -> None:
        async with SessionLocal() as session:
            ids = ResearchJob.__table__.select().with_only_columns(ResearchJob.id).where(ResearchJob.job_type == research_forward.GAP_FADE_JOB)
            await session.execute(delete(ResearchJobEvent).where(ResearchJobEvent.job_id.in_(ids)))
            await session.execute(delete(ResearchJob).where(ResearchJob.job_type == research_forward.GAP_FADE_JOB))
            await session.commit()

    await wipe()
    yield
    await wipe()


def test_the_research_worker_runs_the_forward_desk():
    assert research_runs.HANDLERS[research_forward.GAP_FADE_JOB] is research_forward.gap_fade_job


def test_the_desk_script_is_importable_from_the_job():
    module = research_forward._desk_module()
    assert module.PRIMARY == "A_FADE_2R"
    assert research_forward.describe(module)["forward_start"] == "2026-12-04"


async def test_one_run_is_queued_at_a_time(clean):
    async with SessionLocal() as session:
        first = await research_forward.queue_gap_fade(session, None)
        await session.commit()
        second = await research_forward.queue_gap_fade(session, None)
    assert first is not None and first.status == research_jobs.QUEUED
    assert second is None


async def test_the_job_stores_the_summary_and_ledger(monkeypatch, tmp_path):
    ledger = [{"day": "2026-12-07", "variant": "A_FADE_2R", "symbol": "XYZ", "net_r": "1.9", "pnl_rs": "1425"}]
    fake = types.SimpleNamespace(
        IST=timezone(timedelta(hours=5, minutes=30)),
        FORWARD_START=date(2026, 12, 4),
        PRIMARY="A_FADE_2R",
        DECISION_TRADES=100,
        process=lambda root, today: [f"{today}: universe 500, A_FADE_2R trades 1"],
        read_rows=lambda path: ledger if path.endswith("ledger.csv") else [],
        summarise=lambda rows: {"A_FADE_2R": {"trades": len(rows), "decision": "COLLECTING"}},
        report=lambda root: "summary",
    )
    monkeypatch.setattr(research_forward, "_desk_module", lambda: fake)
    monkeypatch.setenv("RESEARCH_DATA_DIR", str(tmp_path))
    (tmp_path / "forward" / "gap-fade").mkdir(parents=True)
    (tmp_path / "forward" / "gap-fade" / "done.txt").write_text("2026-12-04\n2026-12-07\n")
    result = await research_forward.gap_fade_job(None, {}, None, None)
    assert result["summary"]["A_FADE_2R"]["trades"] == 1
    assert result["trades"] == ledger
    assert result["sessions"] == 2 and result["last_session"] == "2026-12-07"
    assert result["primary"] == "A_FADE_2R" and result["log"]


async def test_the_card_shows_the_latest_good_result_and_the_latest_job(clean):
    async with SessionLocal() as session:
        good = await research_forward.queue_gap_fade(session, None)
        await session.commit()
        good.status = research_jobs.SUCCEEDED
        good.result = {"rule": "the rule", "summary": {}}
        good.finished_at = good.created_at
        await session.commit()
        newer = await research_forward.queue_gap_fade(session, None)
        await session.commit()
        desks = await routes.forward_tests(None, session)
    assert desks[0].result == {"rule": "the rule", "summary": {}}
    assert desks[0].rule == "the rule"
    assert desks[0].latest_job is not None and desks[0].latest_job.id == newer.id
