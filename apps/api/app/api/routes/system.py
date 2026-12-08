from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text

from app.api.deps import AppSettings, CurrentUser, DbSession
from app.api.routes.scanner import get_scanner_status
from app.core.config import get_settings
from app.db.session import engine
from app.services import build_info as build
from app.services.credential_store import effective_settings
from app.services.firstock.market_data import CONNECTION_STATE_KEY
from app.services.infra_telemetry import read_infrastructure_snapshot
from app.services.scheduler import active_scheduler
from app.services.strategy_governance import build_strategy_governance
from app.services.trading_calendar import MARKET_TIMEZONE, CalendarCoverageState, TradingCalendar, load_trading_calendar

router = APIRouter(prefix="/system", tags=["System"])


@lru_cache(maxsize=1)
def _this_build() -> dict[str, str]:
    """Computed once per process: the code on disk does not change while it runs."""
    return build.build_info()


class BuildStatus(BaseModel):
    commit: str
    source_fingerprint: str


_CALENDAR_STATUS = {
    CalendarCoverageState.OK: "healthy",
    CalendarCoverageState.WARNING: "warning",
    CalendarCoverageState.CRITICAL: "offline",
}


def calendar_status(checked_at: datetime, calendar: TradingCalendar | None = None) -> "ServiceStatus":
    """The NSE calendar's coverage, in the shape every other service card uses."""
    try:
        effective = calendar or TradingCalendar.from_settings(get_settings())
        coverage = effective.coverage(checked_at.astimezone(MARKET_TIMEZONE).date())
    except Exception as exc:  # noqa: BLE001 - a status card must not take the overview down
        return ServiceStatus(
            status="unknown", detail=f"Calendar unreadable: {type(exc).__name__}", checked_at=checked_at
        )
    return ServiceStatus(status=_CALENDAR_STATUS[coverage.state], detail=coverage.detail, checked_at=checked_at)


class VersionResponse(BaseModel):
    application: str
    version: str
    mode: str
    live_trading_enabled: bool


class ServiceStatus(BaseModel):
    status: str
    detail: str
    checked_at: datetime


class SystemOverview(BaseModel):
    mode: str
    live_trading_enabled: bool
    api: ServiceStatus
    database: ServiceStatus
    redis: ServiceStatus
    scanner: ServiceStatus
    market_data: ServiceStatus
    firstock: ServiceStatus
    telegram: ServiceStatus
    # Defaulted so a client or test that builds an overview without them keeps working.
    calendar: ServiceStatus | None = None
    build: BuildStatus | None = None


class MarketSessionStatus(BaseModel):
    phase: str
    trading_day: bool
    reason: str
    local_timestamp: datetime
    session_date: str | None
    regular_open: str | None
    regular_close: str | None
    is_special_session: bool


class ScheduledJobInfo(BaseModel):
    id: str
    name: str
    trigger: str
    next_run_at: datetime | None
    misfire_grace_time: int | None


class SchedulerStatusResponse(BaseModel):
    running: bool
    timezone: str
    jobs: list[ScheduledJobInfo]


@router.get("/scheduler", response_model=SchedulerStatusResponse)
async def scheduler_status(_: CurrentUser) -> SchedulerStatusResponse:
    scheduler = active_scheduler()
    if scheduler is None:
        return SchedulerStatusResponse(running=False, timezone="Asia/Kolkata", jobs=[])
    jobs = sorted(scheduler.get_jobs(), key=lambda job: (job.next_run_time is None, job.next_run_time or datetime.max.replace(tzinfo=UTC), job.id))
    return SchedulerStatusResponse(
        running=bool(getattr(scheduler, "running", False)),
        timezone="Asia/Kolkata",
        jobs=[
            ScheduledJobInfo(
                id=str(job.id),
                name=str(job.name or job.id),
                trigger=str(job.trigger),
                next_run_at=getattr(job, "next_run_time", None),
                misfire_grace_time=getattr(job, "misfire_grace_time", None),
            )
            for job in jobs
        ],
    )


@router.get("/version", response_model=VersionResponse)
async def version() -> VersionResponse:
    settings = get_settings()
    return VersionResponse(
        application="Intraday Sentinel",
        version="0.1.0",
        mode=settings.application_mode,
        live_trading_enabled=settings.live_trading_enabled,
    )


@router.get("/market-session", response_model=MarketSessionStatus)
async def market_session(_: CurrentUser, session: DbSession, at: datetime | None = None) -> MarketSessionStatus:
    settings = get_settings()
    calendar = await load_trading_calendar(session, settings)
    status = calendar.status_at(at or datetime.now(UTC))
    return MarketSessionStatus.model_validate(status.as_dict())


@router.get("/overview", response_model=SystemOverview)
async def overview(_: CurrentUser, session: DbSession) -> SystemOverview:
    settings = get_settings()
    effective = await effective_settings(settings)
    try:
        effective_calendar = await load_trading_calendar(session, settings)
    except Exception:  # noqa: BLE001 - calendar fallback must never fail /overview
        effective_calendar = None
    checked_at = datetime.now(UTC)
    database = ServiceStatus(status="offline", detail="Database unavailable", checked_at=checked_at)
    redis_status = ServiceStatus(status="offline", detail="Redis unavailable", checked_at=checked_at)
    scanner_status = ServiceStatus(status="offline", detail="Redis unavailable", checked_at=checked_at)
    market_data = ServiceStatus(
        status="not_configured",
        detail="Configure the selected market-data connector before starting the scanner",
        checked_at=checked_at,
    )
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        database = ServiceStatus(status="healthy", detail="PostgreSQL connection verified", checked_at=checked_at)
    except Exception:
        pass
    redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
    firstock = ServiceStatus(
        status="disconnected" if effective.firstock_is_configured else "not_configured",
        detail="Credentials configured; scanner is stopped"
        if effective.firstock_is_configured
        else "Set Firstock credentials in Settings › Connections to enable",
        checked_at=checked_at,
    )
    try:
        await redis.ping()
        redis_status = ServiceStatus(status="healthy", detail="Redis connection verified", checked_at=checked_at)
        scanner = await get_scanner_status(redis)
        scanner_status = ServiceStatus(status=scanner.status.lower(), detail=scanner.detail, checked_at=checked_at)
        market_data_state = await redis.hgetall(CONNECTION_STATE_KEY)
        if market_data_state:
            market_data = ServiceStatus(
                status=market_data_state.get("status", "unknown").lower(),
                detail=market_data_state.get("detail", "No connection detail"),
                checked_at=checked_at,
            )
    except Exception:
        pass
    finally:
        await redis.aclose()
    return SystemOverview(
        mode=settings.application_mode,
        live_trading_enabled=settings.live_trading_enabled,
        api=ServiceStatus(status="healthy", detail="FastAPI service is accepting requests", checked_at=checked_at),
        database=database,
        redis=redis_status,
        scanner=scanner_status,
        market_data=market_data,
        firstock=firstock,
        telegram=ServiceStatus(
            status="configured" if effective.telegram_is_configured else "not_configured",
            detail=(
                "Dedicated-bot alerts are configured"
                if effective.telegram_is_configured
                else "Set a dedicated Telegram bot token and chat ID to enable alerts"
            ),
            checked_at=checked_at,
        ),
        calendar=calendar_status(checked_at, effective_calendar),
        build=BuildStatus(**_this_build()),
    )


@router.get("/infrastructure")
async def infrastructure(settings: AppSettings, _: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Live NAS, Proxmox compute/research hosts, scanner latency, data-quality, and UPS telemetry."""
    redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
    try:
        try:
            await redis.ping()
            active_redis: Redis | None = redis
        except Exception:
            active_redis = None
        return await read_infrastructure_snapshot(active_redis, session)
    finally:
        await redis.aclose()


@router.get("/strategy-governance")
async def strategy_governance(settings: AppSettings, _: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Part 4/5/12/13 strategy audit matrix: Backtest vs Holdout vs Forward Paper vs Actual Live."""
    return await build_strategy_governance(session, settings)
