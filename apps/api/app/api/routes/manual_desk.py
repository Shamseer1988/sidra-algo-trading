"""The Manual Desk: its settings, the market facts it has read, and its price history.

PAPER ONLY. No route here can reach a broker or change another desk's setting.
"""

from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.deps import AppSettings, CurrentUser, DbSession, require_roles
from app.db.models import ApplicationSetting, AuditLog, User, UserRole
from app.services.manual_desk import briefs, collect, config, history
from app.services.settings_history import record_revision, summarise

router = APIRouter(prefix="/manual-desk", tags=["Manual Desk (paper)"])


class ManualSettingsRequest(config.ManualDeskSettings):
    reason: str = Field(min_length=10, max_length=500)


def _settings_view(value: config.ManualDeskSettings) -> dict:
    return {"settings": value.model_dump(), "limits": config.limits(value), "paper_only": True}


@router.get("/settings")
async def get_settings(session: DbSession, _: CurrentUser) -> dict:
    return _settings_view(await config.load(session))


@router.put("/settings")
async def save_settings(
    request: ManualSettingsRequest,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    before = (await config.load(session)).model_dump()
    new = config.ManualDeskSettings.model_validate(request.model_dump(exclude={"reason"}))
    after = new.model_dump()
    row = await session.get(ApplicationSetting, config.SETTINGS_KEY)
    if row is None:
        session.add(ApplicationSetting(key=config.SETTINGS_KEY, value=after, updated_by_user_id=user.id))
    else:
        row.value, row.updated_by_user_id = after, user.id
    await record_revision(session, config.SETTINGS_KEY, after, summarise(before, after), changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.manual_desk_changed",
            metadata_json={"from": before, "to": after, "reason": request.reason},
        )
    )
    await session.commit()
    return _settings_view(new)


@router.get("/market")
async def market(session: DbSession, settings: AppSettings, _: CurrentUser) -> dict:
    """The stored market facts, and how old each source is."""
    return await collect.market_view(session, settings)


@router.post("/market/collect", status_code=status.HTTP_202_ACCEPTED)
async def collect_now(
    background: BackgroundTasks,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Read NSE now instead of waiting for the next scheduled read. Works with the desk off."""
    session.add(AuditLog(user_id=user.id, event_type="manual_desk.collect_started", metadata_json={}))
    await session.commit()
    background.add_task(collect.run, settings, only_if_enabled=False)
    return {"detail": "Reading NSE. It takes a few seconds."}


@router.get("/data")
async def data(session: DbSession, settings: AppSettings, _: CurrentUser) -> dict:
    """How many shares have enough daily history, and which drops look like an unrecorded split."""
    return await history.data_view(session, settings)


@router.post("/data/history", status_code=status.HTTP_202_ACCEPTED)
async def fetch_history(
    background: BackgroundTasks,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Fetch the missing daily candles. Refused in market hours and while a swing job runs."""
    try:
        await history.claim(session)
    except history.HistoryError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    session.add(AuditLog(user_id=user.id, event_type="manual_desk.history_started", metadata_json={}))
    await session.commit()
    background.add_task(history.fetch, settings)
    return {"detail": "Fetching daily candles."}


class AnalysisRequest(BaseModel):
    kind: Literal["DAILY", "MORNING", "WEEKLY"] = "DAILY"


@router.get("/analysis")
async def analysis(session: DbSession, settings: AppSettings, _: CurrentUser) -> dict:
    """The last analysis, the open ideas, the watch list and what became of earlier ideas."""
    return await briefs.view(session, settings)


@router.post("/analysis", status_code=status.HTTP_202_ACCEPTED)
async def analyse_now(
    request: AnalysisRequest,
    background: BackgroundTasks,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Run one analysis now. It uses the owner's Claude plan, so one at a time."""
    if await briefs.busy(session):
        raise HTTPException(status.HTTP_409_CONFLICT, "An analysis is already running. Wait for it to finish.")
    session.add(
        AuditLog(user_id=user.id, event_type="manual_desk.analysis_started", metadata_json={"kind": request.kind})
    )
    await session.commit()
    background.add_task(briefs.start, settings, request.kind)
    return {"detail": "Reading the market. The AI usually answers within 5 to 15 minutes."}
