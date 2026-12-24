"""Settings > Connections: broker and Telegram credentials, entered and checked from the screen.

Nothing secret is ever returned: each field says whether it is set, whether it
came from this screen or the server's ``.env``, and for identifiers the last
characters. Saves record the names of the fields that changed, never values.
"""

from datetime import UTC, datetime
from typing import Annotated, Any

import httpx
import structlog
from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel, Field

from app.api.deps import AppSettings, CurrentUser, require_roles
from app.core.request_redis import request_redis
from app.db.models import AuditLog, BrokerCredential, User, UserRole
from app.db.session import SessionLocal
from app.services import credential_store, fyers_auth, upstox_accounts
from app.services.telegram_config import load_telegram_config, save_telegram_config
from app.services.upstox_oauth import UpstoxOAuthError, load_access_token

logger = structlog.get_logger("connections")

router = APIRouter(prefix="/connections", tags=["Connections"])

UPSTOX_PROFILE_URL = "https://api.upstox.com/v2/user/profile"


class FieldView(BaseModel):
    name: str
    label: str
    kind: str
    help: str
    configured: bool
    source: str | None
    shown: str | None
    value: bool | None


class UpstoxView(BaseModel):
    fields: list[FieldView]
    login_ready: bool
    auto_login_ready: bool
    token_valid_until: datetime | None
    account: str = upstox_accounts.PRIMARY
    label: str = upstox_accounts.LABELS[upstox_accounts.PRIMARY]
    active: bool = True
    # What this account does today: "Intraday", "Market data", "Swing", or
    # "Swing & portfolio" when the monthly portfolio also sends its orders here.
    roles: list[str] = []


class SwitchView(BaseModel):
    account: str
    at: datetime
    reason: str


class UpstoxAccountsView(BaseModel):
    active: str
    # Why a switch would be refused right now, or None when it would be allowed.
    switch_blocked: str | None
    accounts: list[UpstoxView]
    switches: list[SwitchView]


class TelegramView(BaseModel):
    fields: list[FieldView]
    ready: bool


class FyersView(BaseModel):
    fields: list[FieldView]
    login_ready: bool
    auto_refresh_ready: bool
    token_valid_until: datetime | None
    refresh_valid_until: datetime | None


class FirstockView(BaseModel):
    fields: list[FieldView]
    login_ready: bool


class ZerodhaView(BaseModel):
    fields: list[FieldView]
    login_ready: bool
    token_valid_until: datetime | None


class BrokerRole(BaseModel):
    job: str
    broker: str
    note: str


class ConnectionsView(BaseModel):
    encryption_ready: bool
    # The active account, so a reader that knows one account keeps working.
    upstox: UpstoxView
    upstox_accounts: UpstoxAccountsView
    fyers: FyersView
    firstock: FirstockView
    zerodha: ZerodhaView
    # Which broker does which job today. Read-only here: the live broker is a
    # trading setting, changed in Settings, not on this screen.
    roles: list[BrokerRole]
    telegram: TelegramView


class UpstoxSave(BaseModel):
    values: dict[str, str | bool] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)
    reason: str | None = Field(default=None, max_length=300)


class AccountSwitch(BaseModel):
    account: str = Field(pattern=r"^[12]$")
    reason: str = Field(min_length=3, max_length=300)


class TelegramSave(BaseModel):
    bot_token: str = Field(default="", max_length=256)
    chat_id: str = Field(default="", max_length=64)
    reason: str | None = Field(default=None, max_length=300)


class CheckResult(BaseModel):
    ok: bool
    detail: str
    checked_at: datetime


def _telegram_fields(settings, saved: dict[str, str]) -> list[FieldView]:  # noqa: ANN001
    rows = []
    for name, label, kind, help_text in (
        ("bot_token", "Bot token", "secret", "From @BotFather after /newbot. Never shown again once saved."),
        (
            "chat_id",
            "Chat ID",
            "identifier",
            "Where alerts go: your own chat with the bot, or a group. Send the bot a message first.",
        ),
    ):
        env_value = getattr(settings, f"telegram_{name}")
        if name in saved:
            source, value = "screen", saved[name]
        elif env_value:
            source, value = "server file", env_value
        else:
            source, value = None, None
        spec = credential_store.FieldSpec(name, f"telegram_{name}", label, kind, help_text)
        rows.append(
            FieldView(
                name=name,
                label=label,
                kind=kind,
                help=help_text,
                configured=bool(value),
                source=source,
                shown=credential_store.masked(spec, value),
                value=None,
            )
        )
    return rows


async def _account_view(settings, account: str, active: str, roles: list[str] | None = None) -> UpstoxView:  # noqa: ANN001
    provider = upstox_accounts.CREDENTIAL_ROWS[account]
    saved = await credential_store.load_saved(settings, provider)
    effective = credential_store.apply(settings, provider, saved)
    async with SessionLocal() as session:
        token_row = await session.get(BrokerCredential, upstox_accounts.TOKEN_ROWS[account])
    valid_until = token_row.expires_at if token_row and token_row.expires_at > datetime.now(UTC) else None
    return UpstoxView(
        fields=[FieldView(**row) for row in credential_store.describe(settings, provider, saved)],
        login_ready=effective.upstox_oauth_is_configured,
        auto_login_ready=effective.upstox_auto_auth_is_configured,
        token_valid_until=valid_until,
        account=account,
        label=upstox_accounts.LABELS[account],
        active=account == active,
        roles=roles or [],
    )


async def _portfolio_sends_orders(session) -> bool:  # noqa: ANN001
    """Whether the monthly portfolio's orders go through the swing desk's broker.

    In MANUAL mode the app only plans; Shamseer places the orders himself. A
    plan approved in Approve & send mode still finishes at the broker after a
    switch to MANUAL (``portfolio_live.tick``), so it counts until it is done.
    """
    from app.services import portfolio_live

    if (await portfolio_live.live_settings(session)).mode != "MANUAL":
        return True
    plan = await portfolio_live.current_plan(session)
    return plan is not None and plan.get("status") in (*portfolio_live.ACTIVE, portfolio_live.CLOSING)


async def _account_roles(active: str) -> dict[str, list[str]]:
    """Each Upstox account's jobs today, for its badge. Never raises: a screen must still render."""
    from app.services.desks import SWING_DESK
    from app.services.live_execution_gateway import selected_live_broker, upstox_account_for

    roles: dict[str, list[str]] = {}
    try:
        async with SessionLocal() as session:
            if (await selected_live_broker(session) or "").upper() == "UPSTOX":
                roles.setdefault(await upstox_account_for(session), []).append("Intraday")
            if (await selected_live_broker(session, SWING_DESK) or "").upper() == "UPSTOX":
                job = "Swing & portfolio" if await _portfolio_sends_orders(session) else "Swing"
                roles.setdefault(await upstox_account_for(session, SWING_DESK), []).append(job)
    except Exception:  # noqa: BLE001
        logger.warning("connections.roles_unreadable")
    roles.setdefault(active, []).append("Market data")
    return roles


async def _view(settings) -> ConnectionsView:  # noqa: ANN001
    state = await upstox_accounts.load_state()
    roles = await _account_roles(state.active)
    accounts = [
        await _account_view(settings, account, state.active, roles.get(account)) for account in upstox_accounts.ACCOUNTS
    ]
    async with SessionLocal() as session:
        blocked = await upstox_accounts.switch_refusal(session, settings)
    switches = [
        SwitchView(account=entry["account"], at=datetime.fromisoformat(entry["at"]), reason=entry.get("reason") or "")
        for entry in reversed(state.history[-10:])
    ]
    telegram_saved = await load_telegram_config(settings)
    telegram_fields = _telegram_fields(settings, telegram_saved)
    active_upstox = next(view for view in accounts if view.active)
    return ConnectionsView(
        encryption_ready=credential_store.server_fernet(settings) is not None,
        upstox=active_upstox,
        upstox_accounts=UpstoxAccountsView(
            active=state.active, switch_blocked=blocked, accounts=accounts, switches=switches
        ),
        fyers=await _fyers_view(settings),
        firstock=await _firstock_view(settings),
        zerodha=await _zerodha_view(settings),
        roles=await _roles(active_upstox.label),
        telegram=TelegramView(fields=telegram_fields, ready=all(field.configured for field in telegram_fields)),
    )


async def _fyers_view(settings) -> FyersView:  # noqa: ANN001
    saved = await credential_store.load_saved(settings, credential_store.FYERS_APP)
    effective = credential_store.apply(settings, credential_store.FYERS_APP, saved)
    return FyersView(
        fields=[FieldView(**row) for row in credential_store.describe(settings, credential_store.FYERS_APP, saved)],
        login_ready=effective.fyers_oauth_is_configured,
        auto_refresh_ready=effective.fyers_auto_refresh_is_configured,
        token_valid_until=await fyers_auth.valid_until(fyers_auth.ACCESS_ROW),
        refresh_valid_until=await fyers_auth.valid_until(fyers_auth.REFRESH_ROW),
    )


async def _firstock_view(settings) -> FirstockView:  # noqa: ANN001
    saved = await credential_store.load_saved(settings, credential_store.FIRSTOCK_APP)
    effective = credential_store.apply(settings, credential_store.FIRSTOCK_APP, saved)
    return FirstockView(
        fields=[FieldView(**row) for row in credential_store.describe(settings, credential_store.FIRSTOCK_APP, saved)],
        login_ready=effective.firstock_is_configured,
    )


async def _zerodha_view(settings) -> ZerodhaView:  # noqa: ANN001
    from app.services import zerodha_read

    saved = await credential_store.load_saved(settings, credential_store.ZERODHA_APP)
    effective = credential_store.apply(settings, credential_store.ZERODHA_APP, saved)
    return ZerodhaView(
        fields=[FieldView(**row) for row in credential_store.describe(settings, credential_store.ZERODHA_APP, saved)],
        login_ready=effective.zerodha_oauth_is_configured,
        token_valid_until=await zerodha_read.valid_until(),
    )


async def _roles(upstox_label: str) -> list[BrokerRole]:
    from app.services.desks import SWING_DESK
    from app.services.live_execution_gateway import selected_live_broker, upstox_account_for
    from app.services.swing_live import live_settings

    async with SessionLocal() as session:
        swing_live = (await live_settings(session)).enabled
        live = (await selected_live_broker(session) or "NONE").upper()
        portfolio = (await selected_live_broker(session, SWING_DESK) or "NONE").upper()
        portfolio_routed = await _portfolio_sends_orders(session)
        try:
            intraday_label = upstox_accounts.LABELS[await upstox_account_for(session)]
        except Exception:  # noqa: BLE001 - a screen must still render
            intraday_label = "account unreadable"
        try:
            swing_label = upstox_accounts.LABELS[await upstox_account_for(session, SWING_DESK)]
        except Exception:  # noqa: BLE001 - a screen must still render
            swing_label = "account unreadable"

    def label(broker: str, account_label: str = upstox_label) -> str:
        return f"Upstox ({account_label})" if broker == "UPSTOX" else broker.title()

    return [
        BrokerRole(
            job="Market data (scanner feed)", broker=f"Upstox ({upstox_label})", note="Candles and live quotes."
        ),
        BrokerRole(
            job="Intraday live orders",
            broker=label(live, intraday_label),
            note=(
                "Settings > Desks & Trading. Upstox is proven live; Fyers and Firstock adapters "
                "are built but have not yet placed a real order."
            ),
        ),
        BrokerRole(
            job="Swing & portfolio desk live orders" if portfolio_routed else "Swing desk live orders",
            broker=label(portfolio, swing_label),
            note=(
                "Settings > Desks & Trading, Swing desk."
                + ("" if portfolio_routed else " The monthly portfolio is in manual mode and sends nothing here.")
            ),
        ),
        BrokerRole(
            job="Swing desk",
            broker=label(portfolio, swing_label) if swing_live else "Paper only",
            note=(
                "Swing > Live desk is on: an order you approve is sent to this broker."
                if swing_live
                else "No swing order reaches any broker: Swing > Live desk is off."
            ),
        ),
        BrokerRole(
            job="Monthly SIP desk (manual mode)",
            broker="Zerodha, read-only",
            note="Holdings and the day's trades are read; you place the orders on Kite yourself.",
        ),
    ]


async def _audit(user: User, event_type: str, metadata: dict[str, Any]) -> None:
    async with SessionLocal() as session:
        session.add(AuditLog(user_id=user.id, event_type=event_type, metadata_json=metadata))
        await session.commit()


@router.get("", response_model=ConnectionsView)
async def connections(settings: AppSettings, _: CurrentUser) -> ConnectionsView:
    return await _view(settings)


@router.put("/upstox", response_model=ConnectionsView)
async def save_upstox(
    request: UpstoxSave,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
    account: Annotated[str, Query(pattern=r"^[12]$")] = upstox_accounts.PRIMARY,
) -> ConnectionsView:
    """Save one account's credentials. Saving never changes which account is active."""
    try:
        changed = await credential_store.save(
            settings, upstox_accounts.CREDENTIAL_ROWS[account], request.values, request.clear, user.id
        )
    except credential_store.CredentialError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await _audit(user, "connections.upstox_updated", {"account": account, "changed": changed, "reason": request.reason})
    return await _view(settings)


@router.post("/upstox/active", response_model=ConnectionsView)
async def switch_upstox_account(
    request: AccountSwitch, settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))
) -> ConnectionsView:
    """Take the market data from the other Upstox account. Each desk keeps the account its orders go to.

    Refused inside the trading window, while live submission is armed, and while
    any live trade or order is open (``upstox_accounts.switch_refusal``). The new
    account has no token until it logs in, so nothing can be sent until then.
    """
    previous = await upstox_accounts.active_account()
    try:
        await upstox_accounts.switch_to(settings, request.account, user_id=user.id, reason=request.reason)
    except upstox_accounts.UpstoxAccountError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await _audit(
        user,
        "connections.upstox_account_switched",
        {"from": previous, "to": request.account, "reason": request.reason},
    )
    return await _view(settings)


@router.put("/telegram", response_model=ConnectionsView)
async def save_telegram(
    request: TelegramSave, settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))
) -> ConnectionsView:
    """Save the bot token and chat id; a blank box keeps what is there (saved, else ``.env``)."""
    saved = await load_telegram_config(settings)
    bot_token = request.bot_token.strip() or saved.get("bot_token") or settings.telegram_bot_token or ""
    chat_id = request.chat_id.strip() or saved.get("chat_id") or settings.telegram_chat_id or ""
    if not bot_token or not chat_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Both the bot token and the chat ID are needed.")
    if ":" not in bot_token:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "That does not look like a bot token (123456:ABC...)."
        )
    try:
        await save_telegram_config(settings, bot_token, chat_id, user.id)
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    changed = [
        name for name, value in (("bot_token", request.bot_token), ("chat_id", request.chat_id)) if value.strip()
    ]
    await _audit(user, "connections.telegram_updated", {"changed": changed, "reason": request.reason})
    return await _view(settings)


@router.post("/upstox/check", response_model=CheckResult)
async def check_upstox(
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
    account: Annotated[str | None, Query(pattern=r"^[12]$")] = None,
) -> CheckResult:
    """Ask Upstox who an account's token belongs to: ``account``'s, or the active one's. Read-only."""
    now = datetime.now(UTC)
    try:
        active = await upstox_accounts.active_account()
        token = await load_access_token(settings, account)
    except (UpstoxOAuthError, upstox_accounts.UpstoxAccountError) as exc:
        return CheckResult(ok=False, detail=str(exc), checked_at=now)
    checked = account or active
    if not token:
        return CheckResult(
            ok=False,
            detail="No valid access token. Use 'Log in to Upstox' or the morning auto-login.",
            checked_at=now,
        )
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                UPSTOX_PROFILE_URL, headers={"Accept": "application/json", "Authorization": f"Bearer {token}"}
            )
    except httpx.HTTPError as exc:
        return CheckResult(ok=False, detail=f"Could not reach Upstox: {type(exc).__name__}", checked_at=now)
    if response.status_code == 401:
        return CheckResult(
            ok=False, detail="Upstox refused the token (expired or revoked). Log in again.", checked_at=now
        )
    if response.status_code != 200:
        return CheckResult(ok=False, detail=f"Upstox answered {response.status_code}.", checked_at=now)
    try:
        data = response.json().get("data", {}) or {}
    except ValueError:
        data = {}
    user_id = str(data.get("user_id") or "")
    exchanges = ", ".join(data.get("exchanges") or []) or "unknown"
    await _audit(user, "connections.upstox_checked", {"ok": True, "account": checked})
    which = " (active)" if checked == active else ""
    return CheckResult(
        ok=True,
        detail=(
            f"{upstox_accounts.LABELS[checked]}{which} is connected to Upstox client "
            f"••••{user_id[-3:] if user_id else '?'} (exchanges: {exchanges})."
        ),
        checked_at=now,
    )


# --- Fyers and Firstock: one account each -------------------------------------------------
#
# Login and a read-only check only. No order path reads these credentials or
# tokens yet: an order adapter for either broker is a separate, approved change.

FYERS_STATE_KEY = "fyers:oauth:state:"


class BrokerSave(BaseModel):
    values: dict[str, str | bool] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)
    reason: str | None = Field(default=None, max_length=300)


class OAuthStart(BaseModel):
    authorization_url: str


class FyersLoginResult(BaseModel):
    status: str
    expires_at: datetime


async def _save_broker(settings, provider: str, request: BrokerSave, user: User, event: str) -> ConnectionsView:  # noqa: ANN001
    try:
        changed = await credential_store.save(settings, provider, request.values, request.clear, user.id)
    except credential_store.CredentialError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await _audit(user, event, {"changed": changed, "reason": request.reason})
    return await _view(settings)


async def _fyers_settings(settings):  # noqa: ANN001, ANN202
    saved = await credential_store.load_saved(settings, credential_store.FYERS_APP)
    return credential_store.apply(settings, credential_store.FYERS_APP, saved)


async def _redis(settings):  # noqa: ANN001, ANN202
    return request_redis(settings.redis_url)


@router.put("/fyers", response_model=ConnectionsView)
async def save_fyers(
    request: BrokerSave, settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))
) -> ConnectionsView:
    return await _save_broker(settings, credential_store.FYERS_APP, request, user, "connections.fyers_updated")


@router.put("/firstock", response_model=ConnectionsView)
async def save_firstock(
    request: BrokerSave, settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))
) -> ConnectionsView:
    return await _save_broker(settings, credential_store.FIRSTOCK_APP, request, user, "connections.firstock_updated")


@router.post("/fyers/authorize", response_model=OAuthStart)
async def start_fyers_login(settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))) -> OAuthStart:
    import json
    import secrets

    effective = await _fyers_settings(settings)
    state = secrets.token_urlsafe(32)
    try:
        url = fyers_auth.authorize_url(effective, state)
    except fyers_auth.FyersAuthError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    redis = await _redis(settings)
    try:
        await redis.set(f"{FYERS_STATE_KEY}{state}", json.dumps({"user_id": str(user.id)}), ex=600, nx=True)
    finally:
        await redis.aclose()
    return OAuthStart(authorization_url=url)


@router.get("/fyers/callback", response_model=FyersLoginResult)
async def complete_fyers_login(
    settings: AppSettings,
    auth_code: str = Query(min_length=1, max_length=4096),
    state: str = Query(min_length=20, max_length=256),
) -> FyersLoginResult:
    """Finish the browser login. Trusted only through the one-time ``state`` an admin started."""
    import json
    from uuid import UUID

    redis = await _redis(settings)
    try:
        raw = await redis.getdel(f"{FYERS_STATE_KEY}{state}")
    finally:
        await redis.aclose()
    try:
        user_id = UUID(str(json.loads(raw)["user_id"])) if raw else None
    except (ValueError, KeyError, TypeError):
        user_id = None
    if user_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid or expired login state. Start the Fyers login again.")
    async with SessionLocal() as session:
        user = await session.get(User, user_id)
    if user is None or not user.is_active or user.role != UserRole.ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Unauthorized or inactive admin user")
    try:
        expires_at = await fyers_auth.exchange_auth_code(await _fyers_settings(settings), auth_code, user_id)
    except fyers_auth.FyersAuthError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    await _audit(user, "connections.fyers_logged_in", {"expires_at": expires_at.isoformat()})
    return FyersLoginResult(status="configured", expires_at=expires_at)


@router.post("/fyers/refresh", response_model=FyersLoginResult)
async def refresh_fyers(settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))) -> FyersLoginResult:
    try:
        expires_at = await fyers_auth.refresh_access_token(await _fyers_settings(settings), user.id)
    except fyers_auth.FyersAuthError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await _audit(user, "connections.fyers_refreshed", {"expires_at": expires_at.isoformat()})
    return FyersLoginResult(status="configured", expires_at=expires_at)


@router.post("/fyers/check", response_model=CheckResult)
async def check_fyers(settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))) -> CheckResult:
    """Ask Fyers who the stored token belongs to. Read-only."""
    now = datetime.now(UTC)
    try:
        data = await fyers_auth.profile(await _fyers_settings(settings))
    except fyers_auth.FyersAuthError as exc:
        return CheckResult(ok=False, detail=str(exc), checked_at=now)
    fy_id = str(data.get("fy_id") or "")
    await _audit(user, "connections.fyers_checked", {"ok": True})
    return CheckResult(ok=True, detail=f"Connected to Fyers client ••••{fy_id[-3:] if fy_id else '?'}.", checked_at=now)


@router.post("/firstock/check", response_model=CheckResult)
async def check_firstock(settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))) -> CheckResult:
    """Log in to Firstock with the saved details. Opens a session; places and changes nothing."""
    from app.services.firstock.client import FirstockClient, FirstockError

    now = datetime.now(UTC)
    saved = await credential_store.load_saved(settings, credential_store.FIRSTOCK_APP)
    effective = credential_store.apply(settings, credential_store.FIRSTOCK_APP, saved)
    try:
        session = await FirstockClient(effective).login()
    except FirstockError as exc:
        return CheckResult(ok=False, detail=str(exc), checked_at=now)
    await _audit(user, "connections.firstock_checked", {"ok": True})
    suffix = session.user_id[-3:] if session.user_id else "?"
    return CheckResult(ok=True, detail=f"Logged in to Firstock as ••••{suffix}.", checked_at=now)


# --- Zerodha: read-only, for the monthly SIP desk ------------------------------------------
#
# A daily browser login and a check. The token is read only by
# ``zerodha_read.KiteReader``, which has no order calls.

ZERODHA_STATE_KEY = "zerodha:oauth:state:"


async def _zerodha_settings(settings):  # noqa: ANN001, ANN202
    saved = await credential_store.load_saved(settings, credential_store.ZERODHA_APP)
    return credential_store.apply(settings, credential_store.ZERODHA_APP, saved)


@router.put("/zerodha", response_model=ConnectionsView)
async def save_zerodha(
    request: BrokerSave, settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))
) -> ConnectionsView:
    return await _save_broker(settings, credential_store.ZERODHA_APP, request, user, "connections.zerodha_updated")


@router.post("/zerodha/authorize", response_model=OAuthStart)
async def start_zerodha_login(settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))) -> OAuthStart:
    import json
    import secrets

    from app.services import zerodha_read

    state = secrets.token_urlsafe(32)
    try:
        url = zerodha_read.login_url(await _zerodha_settings(settings), state)
    except zerodha_read.ZerodhaError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    redis = await _redis(settings)
    try:
        await redis.set(f"{ZERODHA_STATE_KEY}{state}", json.dumps({"user_id": str(user.id)}), ex=600, nx=True)
    finally:
        await redis.aclose()
    return OAuthStart(authorization_url=url)


@router.get("/zerodha/callback", response_model=FyersLoginResult)
async def complete_zerodha_login(
    settings: AppSettings,
    request_token: str = Query(min_length=1, max_length=512),
    state: str = Query(min_length=20, max_length=256),
) -> FyersLoginResult:
    """Finish the Kite login. Trusted only through the one-time ``state`` an admin started."""
    import json
    from uuid import UUID

    from app.services import zerodha_read

    redis = await _redis(settings)
    try:
        raw = await redis.getdel(f"{ZERODHA_STATE_KEY}{state}")
    finally:
        await redis.aclose()
    try:
        user_id = UUID(str(json.loads(raw)["user_id"])) if raw else None
    except (ValueError, KeyError, TypeError):
        user_id = None
    if user_id is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Invalid or expired login state. Start the Zerodha login again."
        )
    async with SessionLocal() as session:
        user = await session.get(User, user_id)
    if user is None or not user.is_active or user.role != UserRole.ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Unauthorized or inactive admin user")
    try:
        expires_at = await zerodha_read.exchange_request_token(
            await _zerodha_settings(settings), request_token, user_id
        )
    except zerodha_read.ZerodhaError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    await _audit(user, "connections.zerodha_logged_in", {"expires_at": expires_at.isoformat()})
    return FyersLoginResult(status="configured", expires_at=expires_at)


@router.post("/zerodha/check", response_model=CheckResult)
async def check_zerodha(settings: AppSettings, user: User = Depends(require_roles(UserRole.ADMIN))) -> CheckResult:
    """Ask Zerodha who the stored token belongs to, and how many holdings it sees. Read-only."""
    from app.services import zerodha_read

    now = datetime.now(UTC)
    try:
        reader = await zerodha_read.KiteReader.connect(await _zerodha_settings(settings))
        profile = await reader.profile()
        held = zerodha_read.normalise_holdings(await reader.holdings())
    except zerodha_read.ZerodhaError as exc:
        return CheckResult(ok=False, detail=str(exc), checked_at=now)
    user_id = str(profile.get("user_id") or "")
    await _audit(user, "connections.zerodha_checked", {"ok": True})
    return CheckResult(
        ok=True,
        detail=f"Connected to Zerodha client ••••{user_id[-3:] if user_id else '?'}; {len(held)} holding(s) seen.",
        checked_at=now,
    )


# --- Phase 2: read-only account views ------------------------------------------------------


@router.get("/{broker}/account")
async def broker_account(
    broker: Annotated[str, Path(pattern=r"^(fyers|firstock)$")],
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict[str, Any]:
    """Funds, positions, holdings and today's orders, read from the broker. Changes nothing."""
    from app.services import broker_reports

    provider = credential_store.FYERS_APP if broker == "fyers" else credential_store.FIRSTOCK_APP
    effective = credential_store.apply(settings, provider, await credential_store.load_saved(settings, provider))
    try:
        snapshot = (
            await broker_reports.fyers_snapshot(effective)
            if broker == "fyers"
            else await broker_reports.firstock_snapshot(effective)
        )
    except (broker_reports.BrokerReportError, fyers_auth.FyersAuthError) as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await _audit(user, f"connections.{broker}_account_read", {"warnings": len(snapshot.warnings)})
    return snapshot.as_dict()
