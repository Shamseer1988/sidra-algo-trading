"""The Manual Desk: its settings, the market facts it has read, and its price history.

PAPER ONLY. No route here can reach a broker or change another desk's setting.
"""

from collections.abc import Awaitable
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.deps import AppSettings, CurrentUser, DbSession, require_roles
from app.db.models import ApplicationSetting, AuditLog, User, UserRole
from app.services.manual_desk import (
    briefs,
    collect,
    config,
    fundamentals,
    history,
    paper,
    records,
    scorecard,
    tickets,
    universe,
)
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


class FundamentalsFile(BaseModel):
    filename: str = Field(max_length=200)
    text: str = Field(min_length=1, max_length=3_000_000)


@router.get("/fundamentals")
async def fundamentals_state(session: DbSession, settings: AppSettings, _: CurrentUser) -> dict:
    """The company figures in use, their age, and the shares they do not cover."""
    return await fundamentals.view(session, await universe.shares(session, settings, await config.load(session)))


@router.post("/fundamentals", status_code=status.HTTP_201_CREATED)
async def upload_fundamentals(
    request: FundamentalsFile,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Keep a CSV file of company figures. A file that cannot be read changes nothing."""
    shares = await universe.shares(session, settings, await config.load(session))
    try:
        saved = await fundamentals.save(session, request.text, request.filename, shares)
    except fundamentals.FundamentalsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="manual_desk.fundamentals_uploaded",
            metadata_json={"filename": request.filename, "shares": saved["shares"]},
        )
    )
    await session.commit()
    return {"detail": f"Figures saved for {saved['shares']} of {len(shares)} shares."}


@router.get("/scorecard")
async def score(session: DbSession, _: CurrentUser) -> dict:
    """How the AI's ideas and the paper trades have done, beside what they are measured against."""
    return await scorecard.view(session)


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


# --- morning DROPs ---------------------------------------------------------------------------


@router.get("/drops")
async def drop_history(session: DbSession, _: CurrentUser) -> list[dict]:
    """Every morning DROP with the reason given when it was set aside, newest first."""
    rows = await records.drops(session)
    return [{name: value for name, value in row.items() if name != "token"} for row in rows[:200]]


@router.post("/drops/{drop_id}/resolution", status_code=status.HTTP_201_CREATED)
async def resolve_drop(
    drop_id: UUID,
    request: tickets.Resolution,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Set a morning DROP aside, with a reason. It places no order."""
    work = tickets.resolve_drop(session, drop_id, request, user.id)
    facts = {"drop_id": str(drop_id), **request.model_dump(mode="json")}
    return {"detail": await _done(session, user, "drop_resolved", work, **facts)}


@router.post("/ideas/{idea_id}/reject")
async def reject_idea(
    idea_id: UUID,
    request: tickets.Rejection,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Turn down an idea, with a reason. It places and cancels no waiting order."""
    work = tickets.reject(session, idea_id, request, user.id)
    facts = {"idea_id": str(idea_id), **request.model_dump()}
    return {"detail": await _done(session, user, "idea_rejected", work, **facts)}


# --- paper orders and holdings ---------------------------------------------------------------


async def _done(session: DbSession, user: User, event: str, work: Awaitable[Any], **facts: Any) -> Any:
    """Carry out one change, with its audit row, or say why it is refused."""
    try:
        result = await work
    except tickets.DeskError as exc:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    session.add(AuditLog(user_id=user.id, event_type=f"manual_desk.{event}", metadata_json=facts))
    await session.commit()
    return result


@router.get("/shares")
async def share_list(session: DbSession, settings: AppSettings, _: CurrentUser) -> list[dict]:
    """The shares a ticket may name."""
    found = await universe.shares(session, settings, await config.load(session))
    rows = [{"symbol": share.symbol, "name": share.name, "sector": share.sector} for share in found]
    return sorted(rows, key=lambda row: row["symbol"])


@router.get("/book")
async def paper_book(session: DbSession, _: CurrentUser) -> dict:
    """Holdings, paper orders and the money in use."""
    return await tickets.view(session)


@router.post("/ticket/review")
async def review_ticket(
    request: tickets.Ticket,
    session: DbSession,
    settings: AppSettings,
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """What the ticket would cost and risk, against every limit. Stores nothing."""
    try:
        return await tickets.review(session, settings, request)
    except tickets.DeskError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post("/orders", status_code=status.HTTP_201_CREATED)
async def approve_ticket(
    request: tickets.Ticket,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Submit & Approve: a PAPER order. It is played on daily candles and reaches no broker."""
    work = tickets.approve(session, settings, request, user.id)
    await _done(session, user, "paper_order_approved", work, **request.model_dump(mode="json"))
    return {"detail": f"Paper order for {request.quantity} {request.symbol} placed."}


@router.post("/orders/{order_id}/cancel")
async def cancel_order(
    order_id: UUID,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    work = tickets.cancel(session, settings, order_id)
    return {"detail": await _done(session, user, "paper_order_cancelled", work, order_id=str(order_id))}


@router.post("/holdings", status_code=status.HTTP_201_CREATED)
async def add_holding(
    request: tickets.OwnHolding,
    background: BackgroundTasks,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """Watch a share held at a broker. The app never sells it."""
    work = tickets.add_own(session, settings, request)
    await _done(session, user, "own_holding_added", work, **request.model_dump(mode="json"))
    background.add_task(paper.settle, settings)
    return {"detail": f"{request.symbol} added. Its stop loss must be placed at your broker."}


@router.delete("/holdings/{position_id}")
async def remove_holding(
    position_id: UUID, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    work = tickets.remove_own(session, position_id)
    symbol = await _done(session, user, "own_holding_removed", work, position_id=str(position_id))
    return {"detail": f"{symbol} removed."}


@router.post("/holdings/{position_id}/sell")
async def sell_holding(
    position_id: UUID,
    request: tickets.Sale,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """A paper sale at the next open; for a share held at a broker, the record of a sale made there."""
    work = tickets.sell(session, position_id, request, user.id)
    facts = {"position_id": str(position_id), **request.model_dump(mode="json")}
    return {"detail": await _done(session, user, "holding_sold", work, **facts)}


@router.put("/holdings/{position_id}/levels")
async def change_levels(
    position_id: UUID,
    request: tickets.Levels,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """A new stop, never lower, or a new target. They count from the next session's open."""
    work = tickets.change_levels(session, position_id, request)
    facts = {"position_id": str(position_id), **request.model_dump(mode="json")}
    await _done(session, user, "levels_changed", work, **facts)
    return {"detail": "Saved. It counts from the next session."}
