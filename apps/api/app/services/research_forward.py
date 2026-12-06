"""Forward tests: a backtested rule, applied each evening to the session just traded, on paper.

RESEARCH ONLY. The desk runs as a research job on the research VM, so it shows in Research Lab
› Jobs like every other job, and its ledger in Research Lab › Forward tests. It sends no
credentials and cannot place an order: the job calls ``scripts/gap_fade_forward.py`` (NSE's
public bhavcopy and Upstox's public candle endpoints), whose files live under the worker's own
data root. The API never runs it; it only queues the job and reads the result the job stored.

From 4 Dec 2026 to 7 Dec 2026 the same script ran from cron on the VM (``~/gapfwd``); its files
were moved under the data root unchanged, so the ledger continues from its first day.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResearchJob
from app.services import research_jobs

GAP_FADE_JOB = "forward_gap_fade"
DESK = "gap-fade"
TIMEOUT_SECONDS = 2 * 60 * 60
SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
LEDGER_TAIL = 300
SETUPS_TAIL = 100


def desk_root() -> Path:
    from app.services.research_data import data_root

    return Path(data_root()) / "forward" / DESK


def _desk_module():  # noqa: ANN202 - the script module
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    return importlib.import_module("gap_fade_forward")


def describe(module: Any) -> dict:
    """The desk's fixed terms, for the card."""
    return {
        "desk": DESK,
        "title": "Gap-up fade",
        "rule": (
            "Top 500 by 20-day traded value; gap up 1%+; a red first 5-minute candle on 5x its usual "
            "volume. The 5 strongest by relative volume get a sell-stop below that candle's low "
            "(valid till 12:15), stop at its high, 2R target, out at 15:15, Rs 750 risk."
        ),
        "forward_start": module.FORWARD_START.isoformat(),
        "primary": module.PRIMARY,
        "decision_trades": module.DECISION_TRADES,
        "decision_rule": f"After {module.DECISION_TRADES} {module.PRIMARY} trades: a real-time build only if mean net R - 2 SE > 0.",
    }


async def gap_fade_job(session: AsyncSession, payload: dict, settings: Any, user_id: UUID | None) -> dict:
    """Process every session since the last run, then store the summary and the ledger on the job."""
    module = _desk_module()
    root = desk_root()
    (root / "bhav").mkdir(parents=True, exist_ok=True)
    today = datetime.now(module.IST).date()
    log = await asyncio.to_thread(module.process, str(root), today)
    ledger = module.read_rows(str(root / "ledger.csv"))
    setups = module.read_rows(str(root / "setups.csv"))
    done_path = root / "done.txt"
    sessions = sorted(done_path.read_text().split()) if done_path.exists() else []
    summary = module.summarise(ledger)
    (root / "summary.txt").write_text(module.report(str(root)) + "\n")
    return {
        **describe(module),
        "ran_at": datetime.now(UTC).isoformat(),
        "log": log,
        "sessions": len(sessions),
        "last_session": sessions[-1] if sessions else None,
        "summary": summary,
        "trades": ledger[-LEDGER_TAIL:],
        "setups": setups[-SETUPS_TAIL:],
    }


async def queue_gap_fade(session: AsyncSession, user_id: UUID | None) -> ResearchJob | None:
    """Queue tonight's run, unless one is already waiting or running."""
    active = await session.scalar(
        select(ResearchJob).where(
            ResearchJob.job_type == GAP_FADE_JOB,
            ResearchJob.status.in_((research_jobs.QUEUED, research_jobs.RUNNING)),
        )
    )
    if active is not None:
        return None
    return await research_jobs.enqueue(session, GAP_FADE_JOB, {"desk": DESK}, user_id=user_id, timeout_seconds=TIMEOUT_SECONDS)


async def latest(session: AsyncSession) -> tuple[ResearchJob | None, ResearchJob | None]:
    """The newest run of any status, and the newest that succeeded (whose result the card shows)."""
    newest = await session.scalar(
        select(ResearchJob).where(ResearchJob.job_type == GAP_FADE_JOB).order_by(ResearchJob.created_at.desc()).limit(1)
    )
    good = await session.scalar(
        select(ResearchJob)
        .where(ResearchJob.job_type == GAP_FADE_JOB, ResearchJob.status == research_jobs.SUCCEEDED)
        .order_by(ResearchJob.finished_at.desc())
        .limit(1)
    )
    return newest, good
