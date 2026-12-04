"""Fyers API v3 login: the browser login, the daily token refresh, and a read-only check.

Login only. Nothing here can place, modify or cancel an order, and no order path
reads these tokens yet: a Fyers order adapter is a separate, approved change.

The flow, as Fyers documents it for an individual app:

1. **Browser login** (``authorize_url``). Fyers asks the account owner to log in
   and sends the browser back to the app's redirect URL with ``auth_code`` and
   our ``state``. ``exchange_auth_code`` trades that for an **access token**
   (good for the day) and a **refresh token** (good for about 15 days).
2. **Morning refresh** (``refresh_access_token``). With the refresh token and
   the account's PIN, a new access token is issued without a browser. That is
   the official route; nothing here automates the browser login.
3. Every 15 days the refresh token runs out and step 1 is done once by hand.

Both tokens are stored encrypted with the server key (``broker_credentials``
rows ``FYERS`` and ``FYERS_REFRESH``). Neither is ever returned by an API route.
"""

import hashlib
from datetime import UTC, datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from cryptography.fernet import InvalidToken

from app.core.config import Settings
from app.db.models import BrokerCredential
from app.db.session import SessionLocal
from app.services.credential_store import server_fernet
from app.services.trading_calendar import MARKET_TIMEZONE

FYERS_API = "https://api-t1.fyers.in/api/v3"
AUTHORIZE_URL = f"{FYERS_API}/generate-authcode"
VALIDATE_AUTH_CODE_URL = f"{FYERS_API}/validate-authcode"
VALIDATE_REFRESH_URL = f"{FYERS_API}/validate-refresh-token"
PROFILE_URL = f"{FYERS_API}/profile"

ACCESS_ROW = "FYERS"
REFRESH_ROW = "FYERS_REFRESH"
# Fyers access tokens lapse early each morning; treat one as good until 6:00 AM
# IST, a little before the documented expiry, so a stale one is never relied on.
ACCESS_UNTIL = time(6, 0)
REFRESH_LIFETIME = timedelta(days=15)


class FyersAuthError(RuntimeError):
    """Safe error: messages never carry a token, the secret or the PIN."""


def app_id_hash(settings: Settings) -> str:
    """SHA-256 of ``app_id:secret_id``, which Fyers asks for instead of the secret itself."""
    if not (settings.fyers_app_id and settings.fyers_secret_id):
        raise FyersAuthError("The Fyers App ID and Secret ID are not both set.")
    return hashlib.sha256(f"{settings.fyers_app_id}:{settings.fyers_secret_id}".encode()).hexdigest()


def authorize_url(settings: Settings, state: str) -> str:
    if not settings.fyers_oauth_is_configured:
        raise FyersAuthError("The Fyers App ID, Secret ID and redirect URL are needed first.")
    query = urlencode(
        {
            "client_id": settings.fyers_app_id,
            "redirect_uri": settings.fyers_redirect_uri,
            "response_type": "code",
            "state": state,
        }
    )
    return f"{AUTHORIZE_URL}?{query}"


def next_access_expiry(now: datetime | None = None) -> datetime:
    local = (now or datetime.now(UTC)).astimezone(MARKET_TIMEZONE)
    expiry = datetime.combine(local.date(), ACCESS_UNTIL, tzinfo=MARKET_TIMEZONE)
    if local >= expiry:
        expiry += timedelta(days=1)
    return expiry.astimezone(UTC)


async def _post(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(url, json=payload, headers={"Accept": "application/json"})
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise FyersAuthError(f"Could not reach Fyers ({type(exc).__name__}).") from exc
    if not isinstance(body, dict) or body.get("s") != "ok":
        message = body.get("message") if isinstance(body, dict) else None
        code = body.get("code") if isinstance(body, dict) else None
        raise FyersAuthError(f"Fyers refused: {message or 'no reason given'} (code {code}).")
    return body


async def _store(settings: Settings, row: str, token: str, expires_at: datetime, user_id: Any) -> None:
    fernet = server_fernet(settings)
    if fernet is None:
        raise FyersAuthError("The server has no encryption key, so a Fyers token cannot be stored.")
    encrypted = fernet.encrypt(token.encode("utf-8")).decode("utf-8")
    async with SessionLocal() as session:
        stored = await session.get(BrokerCredential, row)
        if stored is None:
            session.add(
                BrokerCredential(
                    provider=row, encrypted_access_token=encrypted, expires_at=expires_at, updated_by_user_id=user_id
                )
            )
        else:
            stored.encrypted_access_token, stored.expires_at, stored.updated_by_user_id = encrypted, expires_at, user_id
        await session.commit()


async def _load(settings: Settings, row: str) -> str | None:
    fernet = server_fernet(settings)
    if fernet is None:
        return None
    async with SessionLocal() as session:
        stored = await session.get(BrokerCredential, row)
    if stored is None or stored.expires_at <= datetime.now(UTC):
        return None
    try:
        return fernet.decrypt(stored.encrypted_access_token.encode("utf-8")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError):
        raise FyersAuthError("The stored Fyers token cannot be decrypted.") from None


async def valid_until(row: str) -> datetime | None:
    async with SessionLocal() as session:
        stored = await session.get(BrokerCredential, row)
    if stored is None or stored.expires_at <= datetime.now(UTC):
        return None
    return stored.expires_at


async def load_access_token(settings: Settings) -> str | None:
    return await _load(settings, ACCESS_ROW)


async def exchange_auth_code(settings: Settings, auth_code: str, user_id: Any) -> datetime:
    """Turn the browser's ``auth_code`` into stored access and refresh tokens. Returns the access expiry."""
    body = await _post(
        VALIDATE_AUTH_CODE_URL,
        {"grant_type": "authorization_code", "appIdHash": app_id_hash(settings), "code": auth_code},
    )
    access, refresh = body.get("access_token"), body.get("refresh_token")
    if not isinstance(access, str) or not access:
        raise FyersAuthError("Fyers returned no access token.")
    expires_at = next_access_expiry()
    await _store(settings, ACCESS_ROW, access, expires_at, user_id)
    if isinstance(refresh, str) and refresh:
        await _store(settings, REFRESH_ROW, refresh, datetime.now(UTC) + REFRESH_LIFETIME, user_id)
    return expires_at


async def refresh_access_token(settings: Settings, user_id: Any = None) -> datetime:
    """A new access token from the stored refresh token and the PIN. Returns its expiry."""
    if not settings.fyers_pin:
        raise FyersAuthError("The Fyers PIN is not set, so the token cannot be refreshed.")
    refresh = await _load(settings, REFRESH_ROW)
    if not refresh:
        raise FyersAuthError("No valid Fyers refresh token. Log in to Fyers from Settings > Connections.")
    body = await _post(
        VALIDATE_REFRESH_URL,
        {
            "grant_type": "refresh_token",
            "appIdHash": app_id_hash(settings),
            "refresh_token": refresh,
            "pin": settings.fyers_pin,
        },
    )
    access = body.get("access_token")
    if not isinstance(access, str) or not access:
        raise FyersAuthError("Fyers returned no access token.")
    expires_at = next_access_expiry()
    await _store(settings, ACCESS_ROW, access, expires_at, user_id)
    return expires_at


async def profile(settings: Settings) -> dict[str, Any]:
    """Who the stored token belongs to. Read-only."""
    token = await load_access_token(settings)
    if not token:
        raise FyersAuthError("No valid Fyers access token. Log in to Fyers, or refresh the token.")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                PROFILE_URL, headers={"Accept": "application/json", "Authorization": f"{settings.fyers_app_id}:{token}"}
            )
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise FyersAuthError(f"Could not reach Fyers ({type(exc).__name__}).") from exc
    if not isinstance(body, dict) or body.get("s") != "ok":
        raise FyersAuthError(f"Fyers refused the token: {body.get('message') if isinstance(body, dict) else ''}")
    data = body.get("data")
    return data if isinstance(data, dict) else {}
