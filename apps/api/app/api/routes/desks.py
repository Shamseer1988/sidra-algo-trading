"""Settings > Desks & Trading: what each desk may do, and where its real orders go.

One request changes one desk. The routes write the same ``trading_controls`` row
as every other setting, through the same path, so each change is validated,
versioned and audited; what this adds is that a desk is never given real money
without an explicit confirmation, and that moving one desk never moves the other.
"""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.api.deps import AppSettings, CurrentUser, DbSession, require_roles
from app.api.routes.settings import (
    TradingControls,
    _desk_books,
    _get_controls,
    _persist_controls,
    _stored_strategies,
)
from app.db.models import User, UserRole
from app.services import upstox_accounts
from app.services.desk_accounts import desk_needs_broker
from app.services.desks import INTRADAY_DESK, MODE_OFF, SWING_DESK, desk_allows_live, desk_mode

router = APIRouter(prefix="/settings/desks", tags=["Settings"])

Broker = Literal["NONE", "UPSTOX", "FIRSTOCK", "FYERS"]
# (enabled, trades, broker, Upstox account) keys of each desk.
KEYS = {
    INTRADAY_DESK: ("intraday_desk_enabled", "intraday_desk_trades", "live_broker", "intraday_upstox_account"),
    SWING_DESK: ("swing_desk_enabled", "swing_desk_trades", "portfolio_live_broker", "swing_upstox_account"),
}


class DeskView(BaseModel):
    mode: Literal["OFF", "PAPER", "LIVE", "BOTH"]
    broker: Broker
    account: Literal["1", "2"]
    # Each strategy's own mode; the desk's mode is applied on top of it.
    live_strategies: list[str]
    paper_strategies: list[str]
    needs_login: bool


class AccountView(BaseModel):
    account: Literal["1", "2"]
    label: str
    logged_in_until: datetime | None
    auto_login_ready: bool


class DesksView(BaseModel):
    market_data_account: Literal["1", "2"]
    accounts: list[AccountView]
    # Why no account or broker can change right now, or None.
    change_blocked: str | None
    intraday: DeskView
    swing: DeskView
    approval_mode: str
    # Swing > Live: its own switch for real money, with its capital and limits.
    swing_live_on: bool


class DeskChange(BaseModel):
    mode: Literal["OFF", "PAPER", "LIVE", "BOTH"] | None = None
    broker: Broker | None = None
    account: Literal["1", "2"] | None = None
    # Intraday only: a swing buy always waits for the operator.
    approval_mode: Literal["DISABLED", "TELEGRAM_APPROVAL", "AUTOMATIC"] | None = None
    # Required, and true, when the change lets the desk send real orders.
    confirm_live: bool = False


async def _view(session, settings) -> DesksView:  # noqa: ANN001
    from app.api.routes.connections import _account_view
    from app.services import swing_live
    from app.services.swing_paper import SWING_NAMES, swing_modes

    controls = await _get_controls(session)
    values = controls.model_dump()
    active = await upstox_accounts.active_account()
    pinned = upstox_accounts.pinned_routes(values, active)
    configured = [item for item in (await _stored_strategies(session)).values() if item.enabled]
    swing = await swing_modes(session)
    strategies = {
        INTRADAY_DESK: (
            [item.name for item in configured if item.live_orders],
            [item.name for item in configured if not item.live_orders],
        ),
        SWING_DESK: tuple(
            [SWING_NAMES.get(name, name) for name, mode in swing.items() if mode == wanted]
            for wanted in ("LIVE", "PAPER")
        ),
    }

    async def desk_view(desk: str) -> DeskView:
        _, _, broker, account = KEYS[desk]
        live, paper = strategies[desk]
        return DeskView(
            mode=desk_mode(controls, desk),
            broker=pinned[broker],
            account=pinned[account],
            live_strategies=live,
            paper_strategies=paper,
            needs_login=pinned[broker] != "NONE" and await desk_needs_broker(session, desk),
        )

    accounts = [await _account_view(settings, account, active) for account in upstox_accounts.ACCOUNTS]
    return DesksView(
        market_data_account=active,
        accounts=[
            AccountView(
                account=item.account,
                label=item.label,
                logged_in_until=item.token_valid_until,
                auto_login_ready=item.auto_login_ready,
            )
            for item in accounts
        ],
        change_blocked=await upstox_accounts.switch_refusal(session, settings),
        intraday=await desk_view(INTRADAY_DESK),
        swing=await desk_view(SWING_DESK),
        approval_mode=controls.execution_approval_mode,
        swing_live_on=(await swing_live.live_settings(session)).enabled,
    )


@router.get("", response_model=DesksView)
async def desks(_: CurrentUser, session: DbSession, settings: AppSettings) -> DesksView:
    return await _view(session, settings)


@router.put("/{desk}", response_model=DesksView)
async def change_desk(
    desk: Literal["intraday", "swing"],
    change: DeskChange,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> DesksView:
    """Change one desk's mode, broker, account or approval. Nothing of the other desk moves."""
    name = desk.upper()
    enabled, trades, broker, account = KEYS[name]
    controls = await _get_controls(session)
    values = controls.model_dump()
    updated = dict(values)
    if change.mode is not None:
        updated[enabled] = change.mode != MODE_OFF
        if change.mode != MODE_OFF:
            updated[trades] = change.mode
    if change.broker is not None or change.account is not None:
        # SAME would drag the other desk along, so every route is written out first.
        updated.update(upstox_accounts.pinned_routes(values, await upstox_accounts.active_account()))
        if change.broker is not None:
            updated[broker] = change.broker
        if change.account is not None:
            updated[account] = change.account
    if change.approval_mode is not None:
        if name != INTRADAY_DESK:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "A swing buy always waits for your approval; that cannot change."
            )
        updated["execution_approval_mode"] = change.approval_mode
    after = TradingControls.model_validate(updated)
    if await _opens_real_money(name, values, after.model_dump()) and not change.confirm_live:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "This lets the desk send real orders with real money. Confirm to continue.",
        )
    await _persist_controls(session, after, user)
    return await _view(session, settings)


async def _opens_real_money(desk: str, before: dict, after: dict) -> bool:
    """Whether real orders become possible, go somewhere new, or stop asking first."""
    books = 0 if desk == INTRADAY_DESK else 1
    old, new = (await _desk_books(before))[books], (await _desk_books(after))[books]
    if not desk_allows_live(after, desk) or new[0] == "NONE":
        return False
    if not desk_allows_live(before, desk) or old != new:
        return True
    return (
        after["execution_approval_mode"] != before["execution_approval_mode"]
        and after["execution_approval_mode"] != "DISABLED"
    )
