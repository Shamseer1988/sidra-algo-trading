"""Server-only Upstox OAuth exchange and encrypted credential storage."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import Settings
from app.db.models import BrokerCredential
from app.db.session import SessionLocal

UPSTOX_TOKEN_URL = "https://api.upstox.com/v2/login/authorization/token"
# Account 1's token row. The row actually read or written is the active
# account's (``upstox_accounts.TOKEN_ROWS``); this name stays for account 1.
PROVIDER = "UPSTOX"


class UpstoxOAuthError(RuntimeError):
    pass


async def _active(account: str | None = None) -> tuple[str, str]:
    """(account, its token row): the one named, or the active one. Raises rather than guess an account.

    Named is how the swing desk reaches the account that is not active; every
    caller that names none gets the active account, exactly as before.
    """
    from app.services import upstox_accounts

    if account is not None:
        if account not in upstox_accounts.ACCOUNTS:
            raise UpstoxOAuthError(f"Unknown Upstox account: {account!r}")
        return account, upstox_accounts.TOKEN_ROWS[account]
    try:
        account = await upstox_accounts.active_account()
    except upstox_accounts.UpstoxAccountError as exc:
        raise UpstoxOAuthError(str(exc)) from exc
    return account, upstox_accounts.TOKEN_ROWS[account]


def _fernet(settings: Settings) -> Fernet:
    if not settings.upstox_token_encryption_key:
        raise UpstoxOAuthError("UPSTOX_TOKEN_ENCRYPTION_KEY is required for OAuth renewal")
    try:
        return Fernet(settings.upstox_token_encryption_key.encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise UpstoxOAuthError("UPSTOX_TOKEN_ENCRYPTION_KEY is not a valid Fernet key") from exc


def next_upstox_expiry(now: datetime | None = None) -> datetime:
    ist = ZoneInfo("Asia/Kolkata")
    current = (now or datetime.now(UTC)).astimezone(ist)
    expiry = datetime.combine(current.date(), time(3, 30), tzinfo=ist)
    if current >= expiry:
        expiry += timedelta(days=1)
    return expiry.astimezone(UTC)


async def exchange_authorization_code(settings: Settings, code: str) -> str:
    if not settings.upstox_oauth_is_configured:
        raise UpstoxOAuthError("Upstox OAuth settings are incomplete")
    payload = {
        "code": code,
        "client_id": settings.upstox_api_key,
        "client_secret": settings.upstox_api_secret,
        "redirect_uri": str(settings.upstox_redirect_uri),
        "grant_type": "authorization_code",
    }
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(UPSTOX_TOKEN_URL, data=payload, headers={"Accept": "application/json"})
        response.raise_for_status()
        token = response.json().get("access_token")
    except (httpx.HTTPError, ValueError) as exc:
        raise UpstoxOAuthError("Upstox token exchange failed") from exc
    if not isinstance(token, str) or not token:
        raise UpstoxOAuthError("Upstox token exchange returned no access token")
    return token


async def store_access_token(
    settings: Settings, token: str, updated_by_user_id, account: str | None = None
) -> datetime:
    """Save a token to ``account``'s row, or the active account's when none is named.

    A login for a named account must name it: the active account can change
    between the login starting and the token arriving, and a token written to
    the wrong row logs the wrong person in for every order after it.
    """
    expires_at = next_upstox_expiry()
    encrypted = _fernet(settings).encrypt(token.encode("utf-8")).decode("utf-8")
    _, row = await _active(account)
    async with SessionLocal() as session:
        stored = await session.get(BrokerCredential, row)
        if stored is None:
            session.add(
                BrokerCredential(
                    provider=row,
                    encrypted_access_token=encrypted,
                    expires_at=expires_at,
                    updated_by_user_id=updated_by_user_id,
                )
            )
        else:
            stored.encrypted_access_token = encrypted
            stored.expires_at = expires_at
            stored.updated_by_user_id = updated_by_user_id
        await session.commit()
    return expires_at


async def load_access_token(settings: Settings, account: str | None = None) -> str | None:
    """``account``'s token for today (the active account's when none is named), or None.

    ``.env``'s static ``UPSTOX_ACCESS_TOKEN`` belongs to account 1 and is never
    returned for account 2.
    """
    from app.services.upstox_accounts import PRIMARY

    account, row = await _active(account)
    if settings.upstox_token_encryption_key:
        async with SessionLocal() as session:
            stored = await session.get(BrokerCredential, row)
        if stored and stored.expires_at > datetime.now(UTC):
            try:
                return _fernet(settings).decrypt(stored.encrypted_access_token.encode("utf-8")).decode("utf-8")
            except (InvalidToken, UnicodeDecodeError):
                raise UpstoxOAuthError("Stored Upstox credential cannot be decrypted") from None
    return settings.upstox_access_token if account == PRIMARY else None
