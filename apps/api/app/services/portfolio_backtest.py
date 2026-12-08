"""Backtest a monthly portfolio rule from the UI (Monthly portfolio > Backtest).

The run is a research job (``portfolio_backtest``) on the research VM, because the
data lives there: the survivorship-free NSE bhavcopy lake (2008 onward, delisted
shares included) and NIFTY's daily history. The simulation is the one the
19-year study used, ``simulate_portfolio_variant`` in
``apps/api/scripts/alpha_discovery_19y.py``, loaded by path so the UI and the
study can never disagree about what a rule did.

Read-only research: it reads the lake, writes nothing but its own job row, and
nothing here can reach a broker, the live desk or a setting.

A rerun is a reproduction, not new evidence. The selection period was
2010-Jun 2025 and the sealed holdout (Jul 2025-Nov 2026) has been opened once;
a result over those dates says what the rule did, not that it will work.
"""

from __future__ import annotations

import importlib.util
import math
import os
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResearchJob
from app.services import research_jobs

BACKTEST_JOB = "portfolio_backtest"
TIMEOUT_SECONDS = 45 * 60
RUNS_SHOWN = 10
EARLIEST = date(2010, 1, 1)

# The desk's names for the rules -> the study's names for the same rules.
STUDY_NAMES: dict[str, str] = {
    "V1_MOM20": "P1_MOM20_BASE",
    "V2_MOMLV20": "P2_MOMLV20_BASE",
    "V3_SHARPE_MOM20": "P3_SHARPE_MOM_SECCAP20",
    "V4_COMPACT_MOMLV12": "P7_COMPACT_MOMLV12",
}

SCREEN_STATUS = {
    research_jobs.QUEUED: "queued",
    research_jobs.RUNNING: "running",
    research_jobs.SUCCEEDED: "done",
    research_jobs.FAILED: "failed",
    research_jobs.CANCELLED: "failed",
}

NOTE = (
    "Survivorship-free NSE bhavcopy data (delisted shares included), the 19-year study's own simulation: "
    "whole shares, 10 bps slippage a side, delivery charges, FIFO tax. A reproduction, not new evidence: "
    "the selection period (2010-Jun 2025) and the sealed holdout (Jul 2025-Nov 2026) have both been used."
)


class PortfolioBacktestError(RuntimeError):
    pass


class BacktestRequest(BaseModel):
    variant: str
    start_date: date = EARLIEST
    end_date: date
    initial_capital: float = Field(default=100_000, ge=10_000, le=100_000_000)
    monthly_sip: float = Field(default=0, ge=0, le=10_000_000)

    @field_validator("variant")
    @classmethod
    def _known(cls, value: str) -> str:
        if value not in STUDY_NAMES:
            raise ValueError(f"Unknown rule {value!r}; choose one of {', '.join(STUDY_NAMES)}.")
        return value

    @model_validator(mode="after")
    def _dates(self) -> BacktestRequest:
        if self.start_date < EARLIEST:
            raise ValueError(f"The data starts in {EARLIEST.year}; choose a start on or after {EARLIEST.isoformat()}.")
        if (self.end_date - self.start_date).days < 365:
            raise ValueError("Choose at least one year between the start and the end.")
        return self


# --- the queue ------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _detail(job: ResearchJob, gate_open: bool) -> str:
    if job.status == research_jobs.QUEUED:
        if gate_open:
            return "Queued for the research VM; it starts within a minute."
        return "Queued for the research VM; it starts after 3:40 PM IST (research never runs in market hours)."
    if job.status == research_jobs.RUNNING:
        return "Running on the research VM (about 2-4 minutes)."
    if job.status == research_jobs.SUCCEEDED:
        return str((job.result or {}).get("detail") or "Done.")
    return job.failure_detail or "Failed."


def view(job: ResearchJob, gate_open: bool) -> dict:
    """One run as the screen shows it. The result is attached only when the run is done."""
    out: dict[str, Any] = {
        "id": str(job.id),
        "status": SCREEN_STATUS.get(job.status, "failed"),
        "queued_at": _iso(job.created_at),
        "finished_at": _iso(job.finished_at),
        "params": job.payload,
        "detail": _detail(job, gate_open)[:500],
        "result": None,
    }
    if job.status == research_jobs.SUCCEEDED and isinstance(job.result, dict):
        out["result"] = job.result.get("run")
    return out


async def recent(session: AsyncSession) -> list[ResearchJob]:
    return list(
        (
            await session.scalars(
                select(ResearchJob)
                .where(ResearchJob.job_type == BACKTEST_JOB)
                .order_by(ResearchJob.created_at.desc())
                .limit(RUNS_SHOWN)
            )
        ).all()
    )


async def enqueue(session: AsyncSession, user_id: UUID | None, request: BacktestRequest) -> ResearchJob:
    """Queue one run, unless one is already queued or running."""
    busy = await session.scalar(
        select(ResearchJob.id)
        .where(ResearchJob.job_type == BACKTEST_JOB)
        .where(ResearchJob.status.in_((research_jobs.QUEUED, research_jobs.RUNNING)))
        .limit(1)
    )
    if busy is not None:
        raise PortfolioBacktestError("A portfolio backtest is already queued or running. Wait for it to finish.")
    return await research_jobs.enqueue(
        session, BACKTEST_JOB, request.model_dump(mode="json"), user_id=user_id, timeout_seconds=TIMEOUT_SECONDS
    )


# --- shaping the result (pure) --------------------------------------------------------


def curve(
    months: list[str], rets: list[float], excess: list[float], initial: float, sip: float
) -> list[dict[str, float | str]]:
    """Monthly points in the shape the portfolio charts draw (``PortfolioCurvePoint``).

    The study accounts like a fund: returns are time-weighted and a SIP buys units
    at that month's unit value. NIFTY's monthly return is the rule's minus its
    excess. Both indices start at 100; drawdown is measured on the index.
    """
    out: list[dict[str, float | str]] = []
    nav = bench = 100.0
    peak = bench_peak = 100.0
    units = bench_units = 1.0
    unit = bench_unit = initial
    contributed = initial
    for i, (month, r) in enumerate(zip(months, rets, strict=True)):
        n = r - excess[i]
        if i and sip > 0:
            units += sip / unit
            bench_units += sip / bench_unit
            contributed += sip
        nav *= 1 + r
        bench *= 1 + n
        unit *= 1 + r
        bench_unit *= 1 + n
        peak, bench_peak = max(peak, nav), max(bench_peak, bench)
        out.append(
            {
                "month": month[:7],
                "contributed": round(contributed, 2),
                "value": round(units * unit, 2),
                "benchmark_value": round(bench_units * bench_unit, 2),
                "nav_index": round(nav, 3),
                "benchmark_index": round(bench, 3),
                "drawdown_pct": round((nav / peak - 1) * 100, 2),
                "benchmark_drawdown_pct": round((bench / bench_peak - 1) * 100, 2),
            }
        )
    return out


def yearly(months: list[str], rets: list[float], excess: list[float]) -> list[dict[str, float | int]]:
    """Calendar-year returns, the rule against NIFTY, compounded from the monthly returns."""
    years: dict[int, list[float]] = {}
    for month, r, e in zip(months, rets, excess, strict=True):
        acc = years.setdefault(int(month[:4]), [1.0, 1.0, 0])
        acc[0] *= 1 + r
        acc[1] *= 1 + (r - e)
        acc[2] += 1
    return [
        {
            "year": year,
            "months": int(acc[2]),
            "return_pct": round((acc[0] - 1) * 100, 2),
            "nifty_pct": round((acc[1] - 1) * 100, 2),
            "excess_pct": round((acc[0] - acc[1]) * 100, 2),
        }
        for year, acc in sorted(years.items())
    ]


def summarise(raw: dict, request: BacktestRequest) -> dict:
    months = list(raw.get("_monthly_dates") or [])
    rets = [float(x) for x in raw.get("_monthly_rets") or []]
    excess = [float(x) for x in raw.get("_excess_rets") or []]
    if not months or len(months) != len(rets) or len(rets) != len(excess):
        raise PortfolioBacktestError("The simulation returned no months for these dates.")
    port, nifty = raw.get("portfolio") or {}, raw.get("nifty50") or {}

    def _num(value: Any) -> float | None:
        return None if value is None or (isinstance(value, float) and not math.isfinite(value)) else value

    return {
        "variant": request.variant,
        "study_name": STUDY_NAMES[request.variant],
        "start_date": request.start_date.isoformat(),
        "end_date": request.end_date.isoformat(),
        "first_month": months[0][:7],
        "last_month": months[-1][:7],
        "initial_capital": request.initial_capital,
        "monthly_sip": request.monthly_sip,
        "contributed": _num(raw.get("total_contributed_rs")),
        "final_value": _num(raw.get("final_nav_rs")),
        "fees": _num(raw.get("total_fees_rs")),
        "tax": _num(raw.get("total_tax_rs")),
        "portfolio": {k: _num(v) for k, v in port.items()},
        "nifty": {k: _num(v) for k, v in nifty.items()},
        "excess_cagr_pct": _num(raw.get("excess_cagr_pct")),
        "curve": curve(months, rets, excess, request.initial_capital, request.monthly_sip),
        "years": yearly(months, rets, excess),
        "note": NOTE,
        "finished_at": datetime.now(UTC).isoformat(),
    }


# --- the job (runs on the research VM) ------------------------------------------------


def _engine_module():
    """The study's script, loaded by path. It is in the image at /app/scripts."""
    path = Path(__file__).resolve().parents[2] / "scripts" / "alpha_discovery_19y.py"
    if not path.is_file():
        raise PortfolioBacktestError(f"The backtest engine is missing from this image ({path.name}).")
    name = "sidra_alpha_discovery_19y"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise PortfolioBacktestError("The backtest engine could not be loaded.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def run(request: BacktestRequest) -> dict:
    """Load the lake up to the end date and simulate the rule. Heavy: research VM only."""
    from app.services.research_parquet import DuckDBResearchEngine, parquet_root

    engine_mod = _engine_module()
    data_dir = Path(os.environ.get("RESEARCH_DATA_DIR", "/app/research_data"))
    nifty_json = Path(os.environ.get("RESEARCH_NIFTY_JSON", "/app/research_events/NIFTY_day.json"))
    with DuckDBResearchEngine(parquet_root(), memory_limit="5GB", threads=6) as engine:
        dates, px = engine_mod.load_19y_market(engine, request.end_date)
        nifty, above200 = engine_mod.load_nifty_19y(nifty_json, engine, data_dir, request.end_date)
    if not dates:
        raise PortfolioBacktestError("The bhavcopy lake has no sessions for these dates.")
    pairs = [(i, i + 1) for i in range(len(dates) - 1) if dates[i + 1].month != dates[i].month]
    universes = {
        sig: engine_mod.compute_monthly_universe(sig, px)
        for sig, ex in pairs
        if request.start_date <= dates[ex] <= request.end_date
    }
    raw = engine_mod.simulate_portfolio_variant(
        STUDY_NAMES[request.variant],
        dates,
        px,
        nifty,
        above200,
        universes,
        pairs,
        start_date=request.start_date,
        end_date=request.end_date,
        initial_capital=request.initial_capital,
        monthly_sip=request.monthly_sip,
    )
    # The simulation's empty answer is {"months": 0}; a full one carries its month list.
    if not raw.get("_monthly_dates"):
        raise PortfolioBacktestError("No month-end rebalance falls between these dates.")
    return summarise(raw, request)


async def backtest_job(session: AsyncSession, payload: dict, settings: Any, user_id: UUID | None) -> dict:
    """Research handler ``portfolio_backtest``. The result commits with the job's own row."""
    from app.services.research_runs import ResearchInputError

    try:
        request = BacktestRequest.model_validate(payload)
        result = run(request)
    except (ValueError, PortfolioBacktestError) as exc:
        raise ResearchInputError(str(exc)) from exc
    port = result["portfolio"]
    return {
        "detail": (
            f"{request.variant}: CAGR {port.get('cagr_pct')}% vs NIFTY {result['nifty'].get('cagr_pct')}%, "
            f"max drawdown {port.get('max_dd_pct')}%."
        ),
        "run": result,
    }
