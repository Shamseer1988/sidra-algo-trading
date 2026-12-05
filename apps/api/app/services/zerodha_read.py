"""Zerodha Kite Connect, read-only: the daily login, who is logged in, holdings and today's trades.

For the monthly SIP desk in manual mode (``portfolio_manual``). **Nothing here can
place, modify or cancel an order**: the client below has GET calls and the one
POST that turns a login into a token, and Zerodha is not an order broker in
``LIVE_BROKERS``. Sending orders through Zerodha is a separate, approved change.

The login, as Kite Connect documents it:

1. The browser goes to ``kite.zerodha.com/connect/login`` with the API key, and
   our one-time ``state`` in ``redirect_params``. After the account owner logs in
   (password and TOTP), Kite sends the browser to the app's redirect URL with a
   ``request_token``.
2. ``exchange_request_token`` posts that token with a SHA-256 checksum of
   key + request_token + secret, and stores the **access token** it gets back,
   encrypted (``broker_credentials`` row ``ZERODHA``).
3. There is no refresh token: the access token lapses early each morning, so it
   is treated as good until 6:00 AM IST and the login is repeated on plan days.

Neither the token nor the secret is ever returned by an API route or logged.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode

import httpx
from cryptography.fernet import InvalidToken

from app.core.config import Settings
from app.db.models import BrokerCredential
from app.db.session import SessionLocal
from app.services.credential_store import server_fernet
from app.services.trading_calendar import MARKET_TIMEZONE

LOGIN_URL = "https://kite.zerodha.com/connect/login"
API_ROOT = "https://api.kite.trade"
SESSION_URL = f"{API_ROOT}/session/token"
PROFILE_URL = f"{API_ROOT}/user/profile"
HOLDINGS_URL = f"{API_ROOT}/portfolio/holdings"
TRADES_URL = f"{API_ROOT}/trades"
ACCESS_ROW = "ZERODHA"
ACCESS_UNTIL = time(6, 0)
VERSION_HEADER = {"X-Kite-Version": "3"}


class ZerodhaError(RuntimeError):
    """Safe error: messages never carry a token, the secret or a request token."""


def login_url(settings: Settings, state: str) -> str:
    if not settings.zerodha_oauth_is_configured:
        raise ZerodhaError("The Zerodha API key, API secret and redirect URL are needed first.")
    query = urlencode({"v": "3", "api_key": settings.zerodha_api_key, "redirect_params": urlencode({"state": state})})
    return f"{LOGIN_URL}?{query}"


def checksum(api_key: str, request_token: str, api_secret: str) -> str:
    return hashlib.sha256(f"{api_key}{request_token}{api_secret}".encode()).hexdigest()


def next_access_expiry(now: datetime | None = None) -> datetime:
    local = (now or datetime.now(UTC)).astimezone(MARKET_TIMEZONE)
    expiry = datetime.combine(local.date(), ACCESS_UNTIL, tzinfo=MARKET_TIMEZONE)
    if local >= expiry:
        expiry += timedelta(days=1)
    return expiry.astimezone(UTC)


def _data(response: httpx.Response) -> Any:
    try:
        body = response.json()
    except ValueError as exc:
        raise ZerodhaError(f"Zerodha answered HTTP {response.status_code} with no readable body.") from exc
    if not isinstance(body, dict) or body.get("status") != "success":
        message = body.get("message") if isinstance(body, dict) else None
        kind = body.get("error_type") if isinstance(body, dict) else None
        raise ZerodhaError(f"Zerodha refused: {message or 'no reason given'} ({kind or response.status_code}).")
    return body.get("data")


async def _store(settings: Settings, token: str, expires_at: datetime, user_id: Any) -> None:
    fernet = server_fernet(settings)
    if fernet is None:
        raise ZerodhaError("The server has no encryption key, so a Zerodha token cannot be stored.")
    encrypted = fernet.encrypt(token.encode("utf-8")).decode("utf-8")
    async with SessionLocal() as session:
        row = await session.get(BrokerCredential, ACCESS_ROW)
        if row is None:
            session.add(
                BrokerCredential(
                    provider=ACCESS_ROW,
                    encrypted_access_token=encrypted,
                    expires_at=expires_at,
                    updated_by_user_id=user_id,
                )
            )
        else:
            row.encrypted_access_token, row.expires_at, row.updated_by_user_id = encrypted, expires_at, user_id
        await session.commit()


async def load_access_token(settings: Settings) -> str | None:
    fernet = server_fernet(settings)
    if fernet is None:
        return None
    async with SessionLocal() as session:
        row = await session.get(BrokerCredential, ACCESS_ROW)
    if row is None or row.expires_at <= datetime.now(UTC):
        return None
    try:
        return fernet.decrypt(row.encrypted_access_token.encode("utf-8")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError):
        raise ZerodhaError("The stored Zerodha token cannot be decrypted.") from None


async def valid_until() -> datetime | None:
    async with SessionLocal() as session:
        row = await session.get(BrokerCredential, ACCESS_ROW)
    if row is None or row.expires_at <= datetime.now(UTC):
        return None
    return row.expires_at


async def exchange_request_token(settings: Settings, request_token: str, user_id: Any) -> datetime:
    """Turn the browser's ``request_token`` into a stored access token. Returns its expiry."""
    if not settings.zerodha_oauth_is_configured:
        raise ZerodhaError("The Zerodha API key, API secret and redirect URL are needed first.")
    payload = {
        "api_key": settings.zerodha_api_key,
        "request_token": request_token,
        "checksum": checksum(settings.zerodha_api_key, request_token, settings.zerodha_api_secret),
    }
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(SESSION_URL, data=payload, headers=VERSION_HEADER)
    except httpx.HTTPError as exc:
        raise ZerodhaError(f"Could not reach Zerodha ({type(exc).__name__}).") from exc
    data = _data(response)
    access = data.get("access_token") if isinstance(data, dict) else None
    if not isinstance(access, str) or not access:
        raise ZerodhaError("Zerodha returned no access token.")
    expires_at = next_access_expiry()
    await _store(settings, access, expires_at, user_id)
    return expires_at


class KiteReader:
    """GET calls only. There is deliberately no method that could send or change an order."""

    def __init__(self, settings: Settings, access_token: str) -> None:
        self._headers = {**VERSION_HEADER, "Authorization": f"token {settings.zerodha_api_key}:{access_token}"}

    @classmethod
    async def connect(cls, settings: Settings) -> KiteReader:
        token = await load_access_token(settings)
        if not token:
            raise ZerodhaError(
                "Not logged in to Zerodha today. Log in from the Portfolio screen or Settings > Connections."
            )
        return cls(settings, token)

    async def _get(self, url: str) -> Any:
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.get(url, headers=self._headers)
        except httpx.HTTPError as exc:
            raise ZerodhaError(f"Could not reach Zerodha ({type(exc).__name__}).") from exc
        return _data(response)

    async def profile(self) -> dict[str, Any]:
        data = await self._get(PROFILE_URL)
        return data if isinstance(data, dict) else {}

    async def holdings(self) -> list[dict[str, Any]]:
        data = await self._get(HOLDINGS_URL)
        return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []

    async def trades(self) -> list[dict[str, Any]]:
        data = await self._get(TRADES_URL)
        return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


def _int(value: Any) -> int:
    try:
        return int(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError):
        return 0


def normalise_holdings(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Shares per Upstox-style token (``NSE_EQ|<ISIN>``): settled plus T1, as the desk compares them."""
    out: dict[str, int] = {}
    for row in rows:
        isin = str(row.get("isin") or "").strip().upper()
        if not isin:
            continue
        token = f"NSE_EQ|{isin}"
        out[token] = out.get(token, 0) + _int(row.get("quantity")) + _int(row.get("t1_quantity"))
    return out


def normalise_trades(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Today's equity trades as the fill matcher reads them: symbol, side, quantity, price."""
    out = []
    for row in rows:
        side = str(row.get("transaction_type") or "").upper()
        exchange = str(row.get("exchange") or "").upper()
        if side not in {"BUY", "SELL"} or exchange not in {"NSE", "BSE"}:
            continue
        try:
            price = Decimal(str(row.get("average_price")))
        except (InvalidOperation, ValueError):
            continue
        quantity = _int(row.get("quantity"))
        if quantity <= 0 or price <= 0:
            continue
        out.append(
            {
                "symbol": str(row.get("tradingsymbol") or "").upper(),
                "side": side,
                "quantity": quantity,
                "price": price,
                "exchange": exchange,
                "trade_id": str(row.get("trade_id") or ""),
                "product": str(row.get("product") or "").upper(),
            }
        )
    return out
