"""The results calendar the results-day breakout trades from (``app.services.results_calendar``).

Read it, or add NSE's results CSV to it. An upload is recorded in the audit log
with its reason; nothing here places an order.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.deps import AppSettings, CurrentUser, DbSession, require_roles
from app.db.models import AuditLog, User, UserRole
from app.services import results_calendar as rc
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.trading_calendar import load_trading_calendar

router = APIRouter(prefix="/results-calendar", tags=["Results calendar"])


@router.get("")
async def calendar(session: DbSession, _: CurrentUser) -> dict:
    return await rc.load(session)


class UploadRequest(BaseModel):
    csv_text: str = Field(min_length=10, max_length=30_000_000)
    reason: str = Field(min_length=1, max_length=300)


@router.post("/upload")
async def upload(
    request: UploadRequest,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Add the event days in an NSE Financial Results or Integrated Filing - Financials CSV."""
    filings, meta = rc.parse_filings(request.csv_text)
    if meta.get("kind") is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, meta.get("error", "Not an NSE results CSV"))
    today = datetime.now(MARKET_TIMEZONE).date()
    days = rc.event_days(filings, rc.trading_day_check(await load_trading_calendar(session, settings)))
    value = await rc.merge(session, days, f"upload:{meta['kind']}", today)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="results_calendar.uploaded",
            metadata_json={**meta, "event_days": len(days), "reason": request.reason},
        )
    )
    await session.commit()
    return {"parsed": meta, "event_days_added": sorted(d.isoformat() for d in days), "calendar": value}
