from datetime import UTC, datetime

from fastapi import APIRouter, Response, status
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import engine
from app.services.research_worker_status import WORKER_HEARTBEAT_KEY, parse_heartbeat

router = APIRouter(prefix="/health", tags=["System"])


class DependencyHealth(BaseModel):
    status: str
    detail: str | None = None


class HealthResponse(BaseModel):
    status: str
    mode: str
    live_trading_enabled: bool
    timestamp: datetime
    database: DependencyHealth
    redis: DependencyHealth


class LivenessResponse(BaseModel):
    status: str
    timestamp: datetime


async def _database_health() -> DependencyHealth:
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        return DependencyHealth(status="healthy")
    except Exception:
        return DependencyHealth(status="offline", detail="Database unavailable")


async def _redis_health() -> DependencyHealth:
    redis = Redis.from_url(str(get_settings().redis_url), decode_responses=True)
    try:
        await redis.ping()
        return DependencyHealth(status="healthy")
    except Exception:
        return DependencyHealth(status="offline", detail="Redis unavailable")
    finally:
        await redis.aclose()


async def readiness_report() -> HealthResponse:
    settings = get_settings()
    database, redis = await _database_health(), await _redis_health()
    is_healthy = database.status == "healthy" and redis.status == "healthy"
    return HealthResponse(
        status="healthy" if is_healthy else "degraded",
        mode=settings.application_mode,
        live_trading_enabled=settings.live_trading_enabled,
        timestamp=datetime.now(UTC),
        database=database,
        redis=redis,
    )


@router.get("", response_model=HealthResponse)
async def health() -> HealthResponse:
    return await readiness_report()


@router.get("/ready", response_model=HealthResponse)
async def readiness(response: Response) -> HealthResponse:
    report = await readiness_report()
    if report.status != "healthy":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return report


@router.get("/live", response_model=LivenessResponse)
async def liveness() -> LivenessResponse:
    """Process-level probe; dependency readiness remains available from the main health endpoint."""
    return LivenessResponse(status="healthy", timestamp=datetime.now(UTC))


# --- workers -------------------------------------------------------------------------
#
# For the outside monitor (Uptime Kuma on the research VM) that sends the phone alert.
# The scanner's own Telegram alert needs the scanner to be running, so nothing inside
# the system says so when its container dies or hangs. The workers' heartbeats are
# shown here instead, and a monitor polling this page notices their silence.
#
# Each heartbeat is a Redis key the worker refreshes with an expiry, so a missing key
# is a worker that stopped writing. Nothing here reads a secret or a setting.

SCANNER_HEARTBEAT_KEY = "scanner:heartbeat"  # written every 30 s, expires after 90 s
SWING_HEARTBEAT_KEY = "swing:heartbeat"  # written every 60 s, expires after 180 s


class WorkerHealth(BaseModel):
    name: str
    status: str  # healthy | silent | unknown
    required: bool
    last_seen: datetime | None = None
    detail: str


class WorkersResponse(BaseModel):
    status: str  # healthy | degraded
    timestamp: datetime
    workers: list[WorkerHealth]


def _seen(raw: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def workers_report(scanner: str | None, swing: str | None, research: str | None, now: datetime) -> WorkersResponse:
    """The three heartbeats as one verdict. Pure, so it is tested without Redis.

    The research worker is listed but never fails the page: it runs backtests on
    another machine and its absence costs no trade, so it should not wake anyone.
    """
    workers = [
        WorkerHealth(
            name="scanner-worker",
            status="healthy" if scanner else "silent",
            required=True,
            last_seen=_seen(scanner),
            detail="Running." if scanner else "No heartbeat for over 90 seconds: the scanner is not running.",
        ),
        WorkerHealth(
            name="swing-worker",
            status="healthy" if swing else "silent",
            required=True,
            last_seen=_seen(swing),
            detail="Running." if swing else "No heartbeat for over 3 minutes: the swing worker is not running.",
        ),
    ]
    seen = parse_heartbeat(research, now)
    workers.append(
        WorkerHealth(
            name="research-worker",
            status={"healthy": "healthy", "unknown": "unknown"}.get(seen.status, "silent"),
            required=False,
            last_seen=seen.last_seen,
            detail=seen.detail,
        )
    )
    degraded = any(worker.required and worker.status != "healthy" for worker in workers)
    return WorkersResponse(status="degraded" if degraded else "healthy", timestamp=now, workers=workers)


@router.get("/workers", response_model=WorkersResponse)
async def workers(response: Response) -> WorkersResponse:
    """503 when the scanner or the swing worker has stopped, or Redis cannot be read."""
    redis = Redis.from_url(str(get_settings().redis_url), decode_responses=True)
    try:
        scanner, swing, research = await redis.mget(SCANNER_HEARTBEAT_KEY, SWING_HEARTBEAT_KEY, WORKER_HEARTBEAT_KEY)
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return WorkersResponse(status="degraded", timestamp=datetime.now(UTC), workers=[])
    finally:
        await redis.aclose()
    report = workers_report(scanner, swing, research, datetime.now(UTC))
    if report.status != "healthy":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return report
