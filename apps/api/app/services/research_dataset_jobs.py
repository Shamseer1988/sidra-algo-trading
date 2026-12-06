"""Build or resume a research dataset from the Research Lab, instead of from a shell.

A dataset build is a ``backfill`` research job (``research_runs.run_backfill_job``):
the research worker on the VM fetches every month of every share from Upstox's
public historical-candle endpoint (no credentials), writes the files under its
own data root, and records them in the ``research`` schema -- the only place
its database role may write. A build stops between files when the research
window closes and is resumed by queuing the same job again; a month already on
disk with its recorded hash is kept, a missing one is fetched again.

This module only decides what to queue. It never fetches, and it cannot touch
a COMPLETE dataset: those are immutable, and a new range needs a new name.
"""

from __future__ import annotations

import csv
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResearchDataset, ResearchJob
from app.services import research_jobs
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.research_runs import BACKFILL

# A full NIFTY 200 one-minute build is about 12,000 requests at 2 a second, and
# the liquid-NSE one about 55,000: one overnight research window (15:40 to
# 09:00, 17 hours) is the most a single run can use, so the timeout covers it.
BUILD_TIMEOUT_SECONDS = 18 * 60 * 60
NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{2,79}$")
EARLIEST = date(2015, 1, 1)
Universe = Literal["nifty200", "watchlist", "liquid_nse"]

# Every NSE share (ETFs excluded) that was in the top 500 by 20-session median
# traded value, at least Rs 20 crore a day, at any month start from January 2023
# to November 2026, from NSE's daily bhavcopy (scripts/liquid_universe_build.py).
# Point-in-time membership is the file's first_month..last_month; the build
# fetches every month for every name, so a study can test the universe as it was.
# Upstox knows a share only by its current ISIN, which a split or bonus changes; that key carries
# the whole adjusted history. The file is keyed by the current ISIN and lists every ISIN the
# bhavcopy used for it (listed_isins), so a study can map point-in-time membership onto it.
# Shares Upstox no longer lists (merged or delisted) are in the _unavailable file: 16 shares,
# a survivorship gap every study report must state. scripts/liquid_universe_upstox_keys.py.
LIQUID_NSE_FILE = Path(__file__).resolve().parents[1] / "data" / "liquid_nse_2023_2026.csv"
LIQUID_NSE_UNAVAILABLE_FILE = LIQUID_NSE_FILE.with_name("liquid_nse_2023_2026_unavailable.csv")


def liquid_nse() -> list[dict[str, str]]:
    """The liquid-NSE universe file's rows."""
    with LIQUID_NSE_FILE.open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def liquid_nse_unavailable() -> list[dict[str, str]]:
    with LIQUID_NSE_UNAVAILABLE_FILE.open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def liquid_nse_aliases() -> dict[str, str]:
    """Every ISIN the bhavcopy used for a share, mapped to the current ISIN it is fetched by."""
    return {old: row["isin"] for row in liquid_nse() for old in {row["isin"], *row["listed_isins"].split(";")} if old}


class DatasetBuildError(ValueError):
    """The build cannot be queued; the message says why, for the screen."""


class DatasetBuildRequest(BaseModel):
    name: str = Field(min_length=3, max_length=80)
    universe: Universe
    timeframe: Literal["1minute", "5minute", "day"]
    start: date
    end: date

    @model_validator(mode="after")
    def _check(self) -> DatasetBuildRequest:
        if not NAME_PATTERN.match(self.name):
            raise ValueError("Name: lower-case letters, digits and hyphens, e.g. nifty200-5m-2022")
        if self.start < EARLIEST:
            raise ValueError(f"Start on or after {EARLIEST}")
        if self.end < self.start:
            raise ValueError("End must be on or after start")
        yesterday = datetime.now(MARKET_TIMEZONE).date() - timedelta(days=1)
        if self.end > yesterday:
            raise ValueError(f"End by {yesterday}: today's session is not finished")
        return self


async def instruments_for(session: AsyncSession, universe: Universe, settings) -> list[str]:  # noqa: ANN001
    """The instrument keys of the chosen universe, as of now."""
    if universe == "nifty200":
        from app.services.swing_universe import nifty200

        return [member.instrument_token for member in nifty200()]
    if universe == "liquid_nse":
        return [f"NSE_EQ|{row['isin']}" for row in liquid_nse()]
    from app.services import watchlist_store

    saved = await watchlist_store.load(session)
    return list(saved.instruments) if saved is not None else watchlist_store.env_instruments(settings)


def _for_dataset(name: str):  # noqa: ANN202 - a SQL expression
    return ResearchJob.payload["dataset"].as_string() == name


async def latest_build(session: AsyncSession, name: str) -> ResearchJob | None:
    """The most recent build job of the named dataset, whatever its status."""
    return await session.scalar(
        select(ResearchJob)
        .where(ResearchJob.job_type == BACKFILL, _for_dataset(name))
        .order_by(ResearchJob.created_at.desc())
        .limit(1)
    )


async def _refuse_if_active(session: AsyncSession, name: str) -> None:
    job = await latest_build(session, name)
    if job is not None and job.status in (research_jobs.QUEUED, research_jobs.RUNNING):
        raise DatasetBuildError(f"{name} is already being built (job {str(job.id)[:8]}, {job.status.lower()}).")


async def queue_build(
    session: AsyncSession, request: DatasetBuildRequest, settings, user_id: UUID | None  # noqa: ANN001
) -> ResearchJob:
    """Queue a new dataset's build. Refused if the name is taken by a different or finished dataset."""
    existing = await session.scalar(select(ResearchDataset).where(ResearchDataset.name == request.name))
    if existing is not None:
        if existing.status == "COMPLETE":
            raise DatasetBuildError(f"{request.name} is complete and cannot change; choose another name.")
        raise DatasetBuildError(f"{request.name} already exists; use Resume to continue it.")
    await _refuse_if_active(session, request.name)
    instruments = await instruments_for(session, request.universe, settings)
    if not instruments:
        raise DatasetBuildError("That universe has no shares.")
    payload = {
        "dataset": request.name,
        "timeframe": request.timeframe,
        "start": request.start.isoformat(),
        "end": request.end.isoformat(),
        "instruments": instruments,
        "universe": request.universe,
        "requests_per_second": 2.0,
    }
    return await research_jobs.enqueue(
        session, BACKFILL, payload, user_id=user_id, timeout_seconds=BUILD_TIMEOUT_SECONDS
    )


async def queue_resume(session: AsyncSession, dataset_id: UUID, user_id: UUID | None) -> ResearchJob:
    """Queue the unfinished dataset's last build again, with the same shares and range."""
    dataset = await session.get(ResearchDataset, dataset_id)
    if dataset is None:
        raise DatasetBuildError("Dataset not found.")
    if dataset.status == "COMPLETE":
        raise DatasetBuildError(f"{dataset.name} is already complete.")
    await _refuse_if_active(session, dataset.name)
    previous = await latest_build(session, dataset.name)
    if previous is None or not previous.payload.get("instruments"):
        raise DatasetBuildError(f"No earlier build of {dataset.name} records its shares; build a new dataset instead.")
    payload = {**previous.payload, "dataset": dataset.name}
    return await research_jobs.enqueue(
        session, BACKFILL, payload, user_id=user_id, timeout_seconds=BUILD_TIMEOUT_SECONDS
    )


def expected_files(payload: dict) -> int:
    """Files a complete build writes: one per instrument (benchmark included) per month."""
    from app.services.research_data import NIFTY_50, month_ranges

    keys = {payload.get("benchmark") or NIFTY_50, *payload.get("instruments", [])}
    months = month_ranges(date.fromisoformat(payload["start"]), date.fromisoformat(payload["end"]))
    return len(keys) * len(months)


def build_state(job: ResearchJob | None, files: int) -> dict | None:
    """What the Datasets tab says about a build: status, progress, and why it stopped."""
    if job is None:
        return None
    result = job.result or {}
    return {
        "job_id": str(job.id),
        "status": job.status,
        "files": files,
        "files_expected": expected_files(job.payload) if job.payload.get("instruments") else None,
        "stopped_early": result.get("stopped_early"),
        "failure_detail": job.failure_detail,
        "queued_at": job.created_at.isoformat() if job.created_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


# --- carrying a long build across research windows -----------------------------------------

# A build the research window stopped, or that ran out its timeout, is queued again by the
# scheduler when the next window opens, so a two-night build needs nobody to press Resume.
# A cancelled build, or one that failed for any other reason, is left for a person.
AUTO_RESUME_WITHIN = timedelta(days=4)


def should_resume(job: ResearchJob | None, now: datetime) -> bool:
    """Whether this build's last run stopped for a reason the next window fixes."""
    if job is None or job.finished_at is None or now - job.finished_at > AUTO_RESUME_WITHIN:
        return False
    if job.status == research_jobs.SUCCEEDED:
        return bool((job.result or {}).get("stopped_early"))
    if job.status == research_jobs.FAILED:
        return (job.failure_detail or "").startswith("Timed out")
    return False


async def resume_stopped_builds(session: AsyncSession, now: datetime | None = None) -> list[str]:
    """Queue every unfinished dataset whose last build the window or the timeout stopped."""
    now = now or datetime.now(UTC)
    resumed: list[str] = []
    datasets = (await session.scalars(select(ResearchDataset).where(ResearchDataset.status != "COMPLETE"))).all()
    for dataset in datasets:
        if should_resume(await latest_build(session, dataset.name), now):
            await queue_resume(session, dataset.id, None)
            resumed.append(dataset.name)
    return resumed
