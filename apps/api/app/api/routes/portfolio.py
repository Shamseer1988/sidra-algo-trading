"""The monthly portfolio desk (paper) for the Portfolio screens.

Reads write nothing. The one write is Settings > Portfolio desk (on/off, the
monthly contribution, which rules run), saved like every setting: a revision
plus an audit entry. Paper only: nothing here reaches a broker or a live risk
gate, and the desk's output is the mechanical result of the chosen rule, not
investment advice.
"""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ValidationError

from app.api.deps import AppSettings, CurrentUser, DbSession, require_roles
from app.db.models import ApplicationSetting, AuditLog, User, UserRole
from app.services import portfolio_desk as pd
from app.services import portfolio_runner as pr
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.settings_history import record_revision, summarise
from app.services.swing_universe import nifty200

router = APIRouter(prefix="/portfolio", tags=["Portfolio desk (paper)"])


def _today() -> date:
    from datetime import datetime

    return datetime.now(MARKET_TIMEZONE).date()


@router.get("")
async def portfolio_overview(session: DbSession, settings: AppSettings, _: CurrentUser) -> dict:
    """Each rule's paper book: holdings at the last stored close, against the same SIP in NIFTY."""
    data = await pr.overview(session, settings.upstox_nifty_benchmark_key, nifty200(), _today())
    data["variants"] = [
        {"id": v.id, "name": v.name, "evidence": v.evidence, "note": v.note} for v in pd.VARIANTS.values()
    ]
    data["disclaimer"] = "Paper only. The mechanical output of the rule chosen in Settings, not investment advice."
    return data


@router.get("/runs/{book_id}")
async def portfolio_runs(book_id: str, session: DbSession, _: CurrentUser) -> list[dict]:
    if book_id not in pd.VARIANTS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No portfolio rule with that id.")
    return await pr.runs(session, book_id)


@router.get("/preview")
async def portfolio_preview(session: DbSession, settings: AppSettings, _: CurrentUser) -> dict:
    """What each rule would hold from the last stored close. Information only; nothing is recorded or traded."""
    return await pr.preview(session, settings.upstox_nifty_benchmark_key, nifty200(), _today())


class PortfolioSettingsRequest(BaseModel):
    enabled: bool
    monthly_contribution: float
    variants: list[str]
    reason: str | None = None


@router.get("/settings")
async def get_portfolio_settings(session: DbSession, _: CurrentUser) -> dict:
    return (await pr.portfolio_settings(session)).model_dump()


@router.put("/settings")
async def save_portfolio_settings(
    request: PortfolioSettingsRequest,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    try:
        new = pr.PortfolioSettings(
            enabled=request.enabled, monthly_contribution=request.monthly_contribution, variants=request.variants
        )
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.errors()[0]["msg"]) from exc
    before = (await pr.portfolio_settings(session)).model_dump()
    after = new.model_dump()
    row = await session.get(ApplicationSetting, pr.PORTFOLIO_KEY)
    if row is None:
        session.add(ApplicationSetting(key=pr.PORTFOLIO_KEY, value=after, updated_by_user_id=user.id))
    else:
        row.value, row.updated_by_user_id = after, user.id
    await record_revision(session, pr.PORTFOLIO_KEY, after, summarise(before, after), changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.portfolio_desk_changed",
            metadata_json={"from": before, "to": after, "reason": request.reason},
        )
    )
    await session.commit()
    return after


# ---------------------------------------------------------------- live desk (real orders, after Approve)


class LiveSettingsRequest(BaseModel):
    enabled: bool
    variant: str
    capital: float
    limit_band_percent: float = 0.5
    reason: str


class PlanDecision(BaseModel):
    plan_id: str
    reason: str | None = None


@router.get("/live")
async def portfolio_live(session: DbSession, _: CurrentUser) -> dict:
    """The live desk: its settings, its book, and today's plan with every line's state."""
    from app.services import portfolio_live as pl

    return {
        "settings": (await pl.live_settings(session)).model_dump(),
        "book": await pl.book(session),
        "plan": await pl.current_plan(session),
        "today": _today().isoformat(),
        "disclaimer": "Real money. The mechanical output of the chosen rule, not investment advice. "
        "Nothing is sent until an administrator approves the plan.",
    }


@router.put("/live/settings")
async def save_portfolio_live_settings(
    request: LiveSettingsRequest,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    """A live trading setting: administrators only, with a reason, revisioned and audited."""
    from app.services import portfolio_live as pl

    if len(request.reason.strip()) < 10:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Give a reason of at least 10 characters.")
    try:
        new = pl.PortfolioLiveSettings(
            enabled=request.enabled,
            variant=request.variant,
            capital=request.capital,
            limit_band_percent=request.limit_band_percent,
        )
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.errors()[0]["msg"]) from exc
    before = (await pl.live_settings(session)).model_dump()
    after = new.model_dump()
    row = await session.get(ApplicationSetting, pl.SETTINGS_KEY)
    if row is None:
        session.add(ApplicationSetting(key=pl.SETTINGS_KEY, value=after, updated_by_user_id=user.id))
    else:
        row.value, row.updated_by_user_id = after, user.id
    await record_revision(session, pl.SETTINGS_KEY, after, summarise(before, after), changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.portfolio_live_changed",
            metadata_json={"from": before, "to": after, "reason": request.reason},
        )
    )
    await session.commit()
    return after


@router.post("/live/approve")
async def approve_portfolio_plan(
    request: PlanDecision, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """Approve exactly the plan on screen (by id). Orders go from 9:30 AM, sells first."""
    from app.services import portfolio_live as pl

    try:
        return await pl.approve(session, request.plan_id, user.id, _today())
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post("/live/reject")
async def reject_portfolio_plan(
    request: PlanDecision, session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> dict:
    """Skip this month's rebalance. Nothing is sent; the next plan is next month's."""
    from app.services import portfolio_live as pl

    if not request.reason or len(request.reason.strip()) < 10:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Give a reason of at least 10 characters.")
    try:
        return await pl.reject(session, request.plan_id, user.id, request.reason)
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
