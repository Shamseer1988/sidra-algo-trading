"""The live swing desk on the Swing screen: its settings, book and plan; Approve and Reject.

Reads write nothing. The writes are the settings (admin), and the operator's
Approve or Reject of the current plan. Nothing here sends an order: the minute
job (``swing_live.tick``) sends only the lines of a plan approved here.
"""

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, ValidationError

from app.api.deps import CurrentUser, DbSession, require_roles
from app.db.models import AuditLog, User, UserRole
from app.services import swing_live
from app.services.settings_history import record_revision, summarise
from app.services.trade_counter import current_session_date

router = APIRouter(prefix="/swing/live", tags=["Swing desk (live)"])


class SwingLiveView(BaseModel):
    settings: dict[str, Any]
    defaults: dict[str, Any]
    live_strategies: list[str]
    book: dict[str, Any] | None
    plan: dict[str, Any] | None
    today: date
    # Why Settings > Desks & Trading stops real buys, or None.
    desk_block: str | None = None


class PlanDecision(BaseModel):
    reason: str | None = Field(default=None, max_length=300)


async def _view(session) -> SwingLiveView:  # noqa: ANN001
    from app.services.swing_paper import swing_modes

    cfg = await swing_live.live_settings(session)
    return SwingLiveView(
        settings=cfg.model_dump(),
        defaults=swing_live.DEFAULT_SWING_LIVE,
        live_strategies=[name for name, mode in (await swing_modes(session)).items() if mode == "LIVE"],
        book=await swing_live.book(session),
        plan=await swing_live.current_plan(session),
        today=current_session_date(),
        desk_block=await swing_live.desk_block(session),
    )


@router.get("", response_model=SwingLiveView)
async def swing_live_state(_: CurrentUser, session: DbSession) -> SwingLiveView:
    return await _view(session)


@router.put("/settings", response_model=SwingLiveView)
async def update_swing_live_settings(
    payload: dict[str, Any],
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> SwingLiveView:
    """Save the live desk's settings. Switching it off stops new plans; holdings are still managed."""
    before = (await swing_live.live_settings(session)).model_dump()
    reason = payload.pop("reason", None)
    try:
        after = swing_live.SwingLiveSettings.model_validate({**before, **payload}).model_dump()
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.errors()[0]["msg"]) from exc
    await swing_live._put(session, swing_live.SETTINGS_KEY, after)
    await record_revision(session, swing_live.SETTINGS_KEY, after, summarise(before, after), changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.swing_live_changed",
            metadata_json={"before": before, "after": after, "reason": reason},
        )
    )
    await session.commit()
    return await _view(session)


@router.post("/plan/{plan_id}/approve", response_model=SwingLiveView)
async def approve_swing_plan(
    plan_id: str,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> SwingLiveView:
    try:
        await swing_live.approve(session, plan_id, user.id, current_session_date())
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return await _view(session)


@router.post("/plan/{plan_id}/reject", response_model=SwingLiveView)
async def reject_swing_plan(
    plan_id: str,
    decision: PlanDecision,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> SwingLiveView:
    try:
        await swing_live.reject(session, plan_id, user.id, decision.reason or "")
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return await _view(session)
