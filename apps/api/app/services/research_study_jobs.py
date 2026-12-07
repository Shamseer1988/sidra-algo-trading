"""Pre-registered studies as research jobs, so a study is queued, followed and read in the Research Lab.

A study job runs on the research VM like a backtest: it reads a finished dataset's files under
the worker's data root, writes nothing but its own job row, and reports progress on that row while
it runs (Research Lab › Studies › Study runs, and › Jobs). Each study has two phases:

- ``selection`` reads the selection period only and applies the registered rule;
- ``holdout`` scores the chosen variant once. It is refused unless a selection run qualified, and
  refused for good once a holdout run has succeeded: the holdout is spent.
"""

from __future__ import annotations

import asyncio
import os
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResearchDataset, ResearchJob
from app.services import research_jobs

STUDY_JOB = "study"
TIMEOUT_SECONDS = 6 * 60 * 60
TRADES_KEPT = 400

STUDIES: dict[str, dict] = {
    "top_movers": {
        "title": "Top movers at 9:30",
        "dataset": "liquid-nse-1m-2023",
        "prereg": "docs/research/top-movers-prereg-2026-12-07.md",
    },
}
Phase = Literal["selection", "holdout"]


class StudyRequest(BaseModel):
    study: Literal["top_movers"]
    phase: Phase


class StudyRefused(ValueError):
    """The study cannot be queued; the message says why."""


def _runs(study: str, phase: str | None = None):  # noqa: ANN202 - a SQL query
    query = select(ResearchJob).where(ResearchJob.job_type == STUDY_JOB, ResearchJob.payload["study"].as_string() == study)
    if phase:
        query = query.where(ResearchJob.payload["phase"].as_string() == phase)
    return query.order_by(ResearchJob.created_at.desc())


async def queue(session: AsyncSession, request: StudyRequest, user_id: UUID | None) -> ResearchJob:
    spec = STUDIES[request.study]
    dataset = await session.scalar(select(ResearchDataset).where(ResearchDataset.name == spec["dataset"]))
    if dataset is None or dataset.status != "COMPLETE":
        raise StudyRefused(f"Dataset {spec['dataset']} is not complete yet; the study runs once it is.")
    active = await session.scalar(
        _runs(request.study).where(ResearchJob.status.in_((research_jobs.QUEUED, research_jobs.RUNNING))).limit(1)
    )
    if active is not None:
        raise StudyRefused("A run of this study is already queued or running.")
    payload: dict[str, Any] = {
        "study": request.study,
        "phase": request.phase,
        "dataset": spec["dataset"],
        "dataset_sha256": dataset.content_sha256,
        "run": uuid4().hex,
    }
    if request.phase == "holdout":
        spent = await session.scalar(
            _runs(request.study, "holdout").where(ResearchJob.status == research_jobs.SUCCEEDED).limit(1)
        )
        if spent is not None:
            raise StudyRefused("The holdout has been scored already; it cannot be scored twice.")
        selection = await session.scalar(
            _runs(request.study, "selection").where(ResearchJob.status == research_jobs.SUCCEEDED).limit(1)
        )
        choice = ((selection.result or {}).get("choice") or {}) if selection is not None else {}
        if not choice.get("qualifies"):
            raise StudyRefused("No selection run qualified a variant; the holdout stays sealed.")
        payload["variant"] = choice["variant"]
        payload["selection_job"] = str(selection.id)
    return await research_jobs.enqueue(session, STUDY_JOB, payload, user_id=user_id, timeout_seconds=TIMEOUT_SECONDS)


def _trade_row(trade: Any) -> dict:
    return {
        "day": trade.day.isoformat(),
        "share": trade.key.split("|")[-1],
        "variant": trade.variant,
        "side": "long" if trade.side > 0 else "short",
        "entry_time": trade.entry_time,
        "entry": round(trade.entry, 2),
        "stop": round(trade.stop, 2),
        "exit": round(trade.exit, 2),
        "reason": trade.reason,
        "net_r": round(trade.net_r, 3),
    }


async def study_job(session: AsyncSession, payload: dict, settings: Any, user_id: UUID | None) -> dict:
    """Run one phase of a registered study; progress goes on the job row while it runs."""
    from app.db.session import SessionLocal
    from app.services import research_dataset_jobs
    from app.services import study_top_movers as tm
    from app.services.research_data import data_root
    from app.services.research_jobs import research_allowed
    from app.services.trading_calendar import TradingCalendar

    if payload.get("study") != "top_movers":
        from app.services.research_runs import ResearchInputError

        raise ResearchInputError(f"Unknown study {payload.get('study')!r}")
    job_id = await session.scalar(
        select(ResearchJob.id).where(
            ResearchJob.job_type == STUDY_JOB, ResearchJob.payload["run"].as_string() == payload["run"]
        )
    )
    calendar = TradingCalendar.from_settings(settings)
    loop = asyncio.get_running_loop()
    progress: dict[str, Any] = {}

    async def save_progress() -> None:
        async with SessionLocal() as other:
            job = await other.get(ResearchJob, job_id)
            if job is not None and job.status == research_jobs.RUNNING:
                job.result = {"progress": dict(progress)}
                await other.commit()

    def on_progress(stage: str, done: int, total: int) -> None:
        progress.update(stage=stage, done=done, total=total, at=datetime.now(UTC).isoformat())
        asyncio.run_coroutine_threadsafe(save_progress(), loop)

    root = Path(data_root())
    on_progress("eligibility from the bhavcopy", 0, 1)
    eligible = await asyncio.to_thread(tm.eligibility, tm.bhav_files(root / "reference" / "bhavcopy"))
    # The bhavcopy names a share by the ISIN of the day; the dataset by its current one.
    aliases = research_dataset_jobs.liquid_nse_aliases()
    eligible = {day: {aliases.get(isin, isin) for isin in isins} for day, isins in eligible.items()}
    keys = [f"NSE_EQ|{row['isin']}" for row in research_dataset_jobs.liquid_nse()]
    holdout = payload["phase"] == "holdout"
    period = tm.HOLDOUT if holdout else tm.SELECTION
    variants = (payload["variant"],) if holdout else tm.VARIANTS
    workers = int(os.environ.get("RESEARCH_REPLAY_WORKERS", "4"))

    def run() -> dict:
        pool = ProcessPoolExecutor(max_workers=workers)

        def map_shares(fn, items):  # noqa: ANN001, ANN202
            dataset_root = str(root / payload["dataset"])
            return pool.map(fn, [dataset_root] * len(items), items, chunksize=4)

        try:
            return tm.run_selection(
                root / payload["dataset"],
                keys,
                eligible,
                period,
                map_shares,
                on_progress=on_progress,
                keep_going=lambda: research_allowed(datetime.now(UTC), calendar).open,
                variants=variants,
            )
        finally:
            # A stop between shares must not wait for the rest of the queue.
            pool.shutdown(wait=True, cancel_futures=True)

    outcome = await asyncio.to_thread(run)
    if "stopped_early" in outcome:
        return {**payload, **outcome}
    trades = outcome.pop("trades")
    result: dict[str, Any] = {
        **{k: v for k, v in payload.items() if k != "run"},
        **outcome,
        "finished": date.today().isoformat(),
        "trades_sample": [_trade_row(t) for t in trades[-TRADES_KEPT:]],
        "trades_total": len(trades),
        "unavailable_shares": [row["symbol"] for row in research_dataset_jobs.liquid_nse_unavailable()],
    }
    if holdout:
        result["verdict"] = tm.verdict(outcome["summary"][payload["variant"]])
    else:
        result["choice"] = tm.choose(outcome["summary"])
    return result


async def runs(session: AsyncSession, study: str) -> list[ResearchJob]:
    return list((await session.scalars(_runs(study).limit(20))).all())
