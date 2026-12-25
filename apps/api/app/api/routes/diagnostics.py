"""Reports > Diagnostics: list the read-only reports, and run one. See ``app.services.report_runner``."""

from dataclasses import asdict
from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.deps import AppSettings, CurrentUser, require_roles
from app.core.request_redis import request_redis
from app.db.models import AuditLog, User, UserRole
from app.db.session import SessionLocal
from app.services import report_runner, today_checks

router = APIRouter(prefix="/diagnostics", tags=["Diagnostics"])


class ReportInfo(BaseModel):
    name: str
    title: str
    help: str
    options: list[str]
    when: str


class RunRequest(BaseModel):
    session_date: date | None = None
    from_date: date | None = None
    to_date: date | None = None
    after: str | None = Field(default=None, max_length=5)
    no_broker: bool = False


class RunView(BaseModel):
    name: str
    command: str
    exit_code: int
    output: str
    started_at: datetime
    seconds: float
    truncated: bool


class CheckView(BaseModel):
    key: str
    title: str
    status: str
    detail: str


class TodayView(BaseModel):
    checked_at: datetime
    checks: list[CheckView]


@router.get("/today", response_model=TodayView)
async def today(settings: AppSettings, _: CurrentUser) -> TodayView:
    """Check today: read-only, and safe at any time of the session."""
    now = datetime.now(UTC)
    redis = request_redis(settings.redis_url)
    try:
        async with SessionLocal() as session:
            facts = await today_checks.gather(session, redis, settings, now)
    finally:
        await redis.aclose()
    return TodayView(checked_at=now, checks=[CheckView(**asdict(c)) for c in today_checks.evaluate(facts)])


@router.get("/reports", response_model=list[ReportInfo])
async def reports(_: CurrentUser) -> list[ReportInfo]:
    return [
        ReportInfo(name=r.name, title=r.title, help=r.help, options=list(r.options), when=r.when)
        for r in report_runner.REPORTS.values()
    ]


@router.post("/reports/{name}", response_model=RunView)
async def run_report(
    name: str,
    request: RunRequest,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> RunView:
    """Run one read-only report. It writes nothing and cannot place, change or cancel an order."""
    try:
        result = await report_runner.run(
            settings,
            name,
            day=request.session_date,
            start=request.from_date,
            end=request.to_date,
            after=request.after,
            no_broker=request.no_broker,
        )
    except report_runner.ReportError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    async with SessionLocal() as session:
        session.add(
            AuditLog(
                user_id=user.id,
                event_type="diagnostics.report_run",
                metadata_json={"report": name, "command": result.command},
            )
        )
        await session.commit()
    return RunView(
        name=result.name,
        command=result.command,
        exit_code=result.exit_code,
        output=result.output,
        started_at=result.started_at,
        seconds=result.seconds,
        truncated=result.truncated,
    )
