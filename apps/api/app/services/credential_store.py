"""Broker and Telegram credentials entered in Settings > Connections, encrypted at rest.

Until now every one of these lived only in the server's ``.env``. Now each can be
entered on the Connections screen. What is entered there is:

* **encrypted** with the server's key (``UPSTOX_TOKEN_ENCRYPTION_KEY``, the key
  that already protects the daily Upstox token) before it reaches the database;
* **never sent back**: the screen is told only whether a field is set, where it
  came from, and for identifiers the last few characters;
* **layered over ``.env``**: a field saved on the screen wins; a field never
  saved there keeps its ``.env`` value. With nothing saved, every reader sees
  exactly the settings it saw before this module existed.

The server key itself stays in ``.env``. It is the one thing that cannot live in
the database it protects.

Readers call ``effective_settings(settings)`` instead of using ``settings``
directly. Today those are the Upstox web login and its callback, the morning
auto-login and its startup check, and the Telegram sender. Order placement
reads only the daily access token (``upstox_oauth.load_access_token``), which
this module does not touch.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import Settings
from app.db.models import BrokerCredential
from app.db.session import SessionLocal

logger = structlog.get_logger("credentials")

UPSTOX_APP = "UPSTOX_APP"


@dataclass(frozen=True)
class FieldSpec:
    name: str  # as the screen and the API name it
    setting: str  # the Settings attribute it overrides
    label: str
    kind: str  # "secret" (never shown), "identifier" (last characters shown), "text" (shown), "boolean"
    help: str


UPSTOX_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("api_key", "upstox_api_key", "API key", "identifier", "From Upstox Developer Apps > your app."),
    FieldSpec(
        "api_secret",
        "upstox_api_secret",
        "API secret",
        "secret",
        "From the same app page. Never shown again once saved.",
    ),
    FieldSpec(
        "redirect_uri",
        "upstox_redirect_uri",
        "Redirect URL",
        "text",
        "Must match the app's redirect URL in Upstox exactly, e.g. https://your-host/api/v1/market-data/upstox/callback.",
    ),
    FieldSpec(
        "mobile_number",
        "upstox_mobile_number",
        "Mobile number",
        "identifier",
        "The Upstox login mobile, for the morning auto-login.",
    ),
    FieldSpec("pin", "upstox_pin", "Login PIN", "secret", "The 6-digit Upstox PIN, for the morning auto-login."),
    FieldSpec(
        "totp_secret",
        "upstox_totp_secret",
        "TOTP secret",
        "secret",
        "The key behind your authenticator app's Upstox code (Upstox > Profile > 2FA setup).",
    ),
    FieldSpec(
        "auto_auth_enabled",
        "upstox_auto_auth_enabled",
        "Morning auto-login",
        "boolean",
        "Log in to Upstox by itself at 8:30 AM on trading days, so live trading has a fresh token.",
    ),
)
# The second Upstox account (``upstox_accounts``). Same fields, but isolated:
# nothing falls back to ``.env`` except the redirect URL, which names this
# server rather than a person.
UPSTOX_APP_2 = "UPSTOX_APP_2"
SHARED_WITH_ENV = frozenset({"redirect_uri"})
FYERS_APP = "FYERS_APP"
FYERS_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "app_id", "fyers_app_id", "App ID", "identifier", "From the Fyers API dashboard > your app, e.g. XB12345-100."
    ),
    FieldSpec(
        "secret_id", "fyers_secret_id", "Secret ID", "secret", "From the same app. Never shown again once saved."
    ),
    FieldSpec(
        "redirect_uri",
        "fyers_redirect_uri",
        "Redirect URL",
        "text",
        "Must match the app's redirect URL in Fyers exactly, e.g. https://192.168.150.50:8443/fyers/callback.",
    ),
    FieldSpec("client_id", "fyers_client_id", "Fyers client ID", "identifier", "Your Fyers login ID, e.g. XB12345."),
    FieldSpec("pin", "fyers_pin", "Login PIN", "secret", "The 4-digit Fyers PIN, used for the morning token refresh."),
    FieldSpec(
        "auto_refresh_enabled",
        "fyers_auto_refresh_enabled",
        "Morning token refresh",
        "boolean",
        "Renew the access token by itself at 8:25 AM on trading days, from the refresh token and the PIN. "
        "Log in by hand once every 15 days, when the refresh token runs out.",
    ),
)

FIRSTOCK_APP = "FIRSTOCK_APP"
FIRSTOCK_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("user_id", "firstock_user_id", "Firstock user ID", "identifier", "Your Firstock client ID."),
    FieldSpec("password", "firstock_password", "Password", "secret", "Your Firstock login password. Sent only hashed."),
    FieldSpec(
        "totp_secret",
        "firstock_totp_secret",
        "TOTP secret",
        "secret",
        "The key behind your authenticator app's Firstock code (shown when you set up TOTP).",
    ),
    FieldSpec("vendor_code", "firstock_vendor_code", "Vendor code", "identifier", "From the Firstock API key page."),
    FieldSpec("api_key", "firstock_api_key", "API key", "secret", "From the Firstock API key page."),
)

ZERODHA_APP = "ZERODHA_APP"
ZERODHA_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("api_key", "zerodha_api_key", "API key", "identifier", "From developers.kite.trade > your Personal app."),
    FieldSpec(
        "api_secret",
        "zerodha_api_secret",
        "API secret",
        "secret",
        "From the same app page. Never shown again once saved.",
    ),
    FieldSpec(
        "redirect_uri",
        "zerodha_redirect_uri",
        "Redirect URL",
        "text",
        "Must match the app's redirect URL in Kite exactly, e.g. https://192.168.150.50:8443/zerodha/callback.",
    ),
)

FIELDS = {
    UPSTOX_APP: UPSTOX_FIELDS,
    UPSTOX_APP_2: UPSTOX_FIELDS,
    FYERS_APP: FYERS_FIELDS,
    FIRSTOCK_APP: FIRSTOCK_FIELDS,
    ZERODHA_APP: ZERODHA_FIELDS,
}


def _isolated(provider: str) -> bool:
    return provider == UPSTOX_APP_2


class CredentialError(RuntimeError):
    pass


def server_fernet(settings: Settings) -> Fernet | None:
    """The server key, or None when ``.env`` has none (then nothing can be saved here)."""
    key = settings.upstox_token_encryption_key
    if not key:
        return None
    try:
        return Fernet(key.encode("utf-8"))
    except (TypeError, ValueError):
        return None


async def load_saved(settings: Settings, provider: str) -> dict[str, Any]:
    """What the screen saved for ``provider``, decrypted; empty when nothing (or unreadable)."""
    fernet = server_fernet(settings)
    if fernet is None:
        return {}
    async with SessionLocal() as session:
        row = await session.get(BrokerCredential, provider)
    if row is None:
        return {}
    try:
        value = json.loads(fernet.decrypt(row.encrypted_access_token.encode("utf-8")))
    except (InvalidToken, ValueError, UnicodeDecodeError):
        logger.warning("credentials.unreadable", provider=provider)
        return {}
    return value if isinstance(value, dict) else {}


def _clean(spec: FieldSpec, value: Any) -> Any:
    if spec.kind == "boolean":
        if not isinstance(value, bool):
            raise CredentialError(f"{spec.label} must be on or off.")
        return value
    if not isinstance(value, str):
        raise CredentialError(f"{spec.label} must be text.")
    value = value.strip()
    if len(value) > 512:
        raise CredentialError(f"{spec.label} is too long.")
    if spec.name == "redirect_uri" and value and not value.startswith(("https://", "http://")):
        raise CredentialError("Redirect URL must start with https://.")
    if spec.name == "pin" and value and not (value.isdigit() and 4 <= len(value) <= 8):
        raise CredentialError("Login PIN must be 4 to 8 digits.")
    if spec.name == "mobile_number" and value and not (value.isdigit() and len(value) == 10):
        raise CredentialError("Mobile number must be 10 digits.")
    return value


async def save(
    settings: Settings,
    provider: str,
    values: dict[str, Any],
    clear: list[str],
    user_id: Any,
) -> list[str]:
    """Merge ``values`` into what is saved, drop the fields in ``clear``, and store it encrypted.

    A blank text value means "leave as it is", so a form that shows secrets as
    empty boxes cannot wipe them by being saved. Removing a saved value is an
    explicit ``clear``, after which ``.env`` applies again. Returns the names of
    the fields that changed -- names only, never values.
    """
    fernet = server_fernet(settings)
    if fernet is None:
        raise CredentialError(
            "The server has no encryption key (UPSTOX_TOKEN_ENCRYPTION_KEY), so credentials cannot be stored safely. "
            "This is a one-time server setup step."
        )
    specs = {spec.name: spec for spec in FIELDS[provider]}
    unknown = sorted((set(values) | set(clear)) - set(specs))
    if unknown:
        raise CredentialError(f"Unknown field: {', '.join(unknown)}")
    saved = await load_saved(settings, provider)
    changed: list[str] = []
    for name, raw in values.items():
        value = _clean(specs[name], raw)
        if value == "":
            continue
        if saved.get(name) != value:
            saved[name] = value
            changed.append(name)
    for name in clear:
        if name in saved:
            del saved[name]
            changed.append(name)
    encrypted = fernet.encrypt(json.dumps(saved).encode("utf-8")).decode("utf-8")
    async with SessionLocal() as session:
        row = await session.get(BrokerCredential, provider)
        if row is None:
            session.add(
                BrokerCredential(
                    provider=provider,
                    encrypted_access_token=encrypted,
                    expires_at=datetime.max.replace(tzinfo=UTC),
                    updated_by_user_id=user_id,
                )
            )
        else:
            row.encrypted_access_token, row.updated_by_user_id = encrypted, user_id
        await session.commit()
    return sorted(set(changed))


def apply(settings: Settings, provider: str, saved: dict[str, Any]) -> Settings:
    if _isolated(provider):
        # Every person-specific field is account 2's own or empty -- never
        # account 1's from .env -- and so is the static .env token.
        update: dict[str, Any] = {"upstox_access_token": None}
        for spec in FIELDS[provider]:
            if spec.name in saved:
                update[spec.setting] = saved[spec.name]
            elif spec.name not in SHARED_WITH_ENV:
                update[spec.setting] = False if spec.kind == "boolean" else None
        return settings.model_copy(update=update)
    update = {spec.setting: saved[spec.name] for spec in FIELDS[provider] if spec.name in saved}
    return settings.model_copy(update=update) if update else settings


def without_upstox(settings: Settings) -> Settings:
    """``settings`` with no Upstox login at all: what a reader gets when it cannot tell which account is active."""
    update: dict[str, Any] = {"upstox_access_token": None}
    for spec in UPSTOX_FIELDS:
        if spec.name not in SHARED_WITH_ENV:
            update[spec.setting] = False if spec.kind == "boolean" else None
    return settings.model_copy(update=update)


async def account_settings(settings: Settings, account: str) -> Settings:
    """``settings`` with one named Upstox account's credentials layered in.

    The same layering ``effective_settings`` gives the active account, for an
    account named outright: the swing desk can trade on the account that is not
    active, and its login and orders must use that account's own key, secret and
    TOTP -- never the active account's. Account 2 is isolated (no ``.env``
    fallback); a load failure for it returns no Upstox login rather than account
    1's. Raises on an unknown account.
    """
    from app.services import upstox_accounts

    provider = upstox_accounts.CREDENTIAL_ROWS[account]
    try:
        return apply(settings, provider, await load_saved(settings, provider))
    except Exception:  # noqa: BLE001 - fail closed for the isolated account
        logger.warning("credentials.load_failed", provider=provider)
        return settings if provider == UPSTOX_APP else without_upstox(settings)


async def effective_settings(settings: Settings) -> Settings:
    """``settings`` with every credential saved on the Connections screen layered over ``.env``.

    Never raises. A database that cannot be read leaves ``.env`` in charge for
    account 1, which is what the system ran on before the screen existed.

    The Upstox credentials are the *active* account's (``upstox_accounts``).
    When the active account cannot be read, no Upstox login is returned at
    all: falling back to ``.env`` then could log account 1 in while account 2
    is the one meant to trade.
    """
    from app.services import upstox_accounts
    from app.services.telegram_config import configured_settings

    try:
        account = await upstox_accounts.active_account()
    except Exception:  # noqa: BLE001 - fail closed for Upstox, keep Telegram working
        logger.warning("credentials.active_account_unreadable")
        settings = without_upstox(settings)
    else:
        provider = upstox_accounts.CREDENTIAL_ROWS[account]
        try:
            settings = apply(settings, provider, await load_saved(settings, provider))
        except Exception:  # noqa: BLE001
            logger.warning("credentials.load_failed", provider=provider)
            # Account 1 falls back to .env, as it always did; account 2 has no fallback.
            if provider != UPSTOX_APP:
                settings = without_upstox(settings)
    # Fyers, Firstock and Zerodha: one account each, layered over .env like account 1.
    for provider in (FYERS_APP, FIRSTOCK_APP, ZERODHA_APP):
        try:
            settings = apply(settings, provider, await load_saved(settings, provider))
        except Exception:  # noqa: BLE001 - .env stays in charge, as before the screen
            logger.warning("credentials.load_failed", provider=provider)
    try:
        settings = await configured_settings(settings)
    except Exception:  # noqa: BLE001
        logger.warning("credentials.load_failed", provider="TELEGRAM")
    return settings


def masked(spec: FieldSpec, value: Any) -> str | None:
    """What the screen may see of a value: nothing of a secret, the last characters of an identifier."""
    if value in (None, ""):
        return None
    if spec.kind == "boolean":
        return "On" if value else "Off"
    if spec.kind == "text":
        return str(value)
    if spec.kind == "identifier":
        text = str(value)
        return "•" * 4 + text[-3:] if len(text) > 3 else "•" * 4
    return "Set"


def describe(settings: Settings, provider: str, saved: dict[str, Any]) -> list[dict[str, Any]]:
    """Each field: whether it is set, from where, and what may be shown of it."""
    rows = []
    for spec in FIELDS[provider]:
        env_value = getattr(settings, spec.setting)
        if _isolated(provider) and spec.name not in SHARED_WITH_ENV:
            env_value = False if spec.kind == "boolean" else None
        if spec.name in saved:
            source, value = "screen", saved[spec.name]
        elif env_value not in (None, "", False):
            source, value = "server file", env_value
        else:
            source, value = None, env_value
        rows.append(
            {
                "name": spec.name,
                "label": spec.label,
                "kind": spec.kind,
                "help": spec.help,
                "configured": value not in (None, "") if spec.kind != "boolean" else bool(value),
                "source": source,
                "shown": masked(spec, value),
                "value": bool(value) if spec.kind == "boolean" else None,
            }
        )
    return rows
