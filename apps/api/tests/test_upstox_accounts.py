"""Two Upstox accounts, one active (December 2026: the live account moves to a second person).

The claims that matter, because each is a way an order reaches the wrong account:

* nothing switched means account 1, exactly as before;
* account 2 never borrows account 1's ``.env`` values or its static token;
* the token read and written is the active account's own row;
* an unreadable active-account record fails closed, never as account 1;
* a switch is refused in the trading window, while armed, and while a live
  trade or order is open -- and is recorded with who, when and why.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import delete

from app.api.routes import connections as routes
from app.core.config import get_settings
from app.db.models import AuditLog, BrokerCredential
from app.db.session import SessionLocal
from app.services import credential_store, upstox_accounts, upstox_oauth
from app.services.credential_store import effective_settings
from app.services.trading_calendar import MARKET_TIMEZONE, TradingCalendar
from app.services.upstox_accounts import ACTIVE_ROW, CREDENTIAL_ROWS, PRIMARY, SECOND, TOKEN_ROWS

ADMIN = SimpleNamespace(id=None)
KEY = Fernet.generate_key().decode()
ROWS = (ACTIVE_ROW, *CREDENTIAL_ROWS.values(), *TOKEN_ROWS.values())
# A Saturday evening: outside every trading window.
SATURDAY = datetime(2026, 12, 5, 18, 0, tzinfo=MARKET_TIMEZONE)


def env(**overrides):
    base = {
        "upstox_token_encryption_key": KEY,
        "upstox_access_token": "env-static-token-of-account-1",
        "upstox_api_key": "env-api-key-111",
        "upstox_api_secret": "env-secret",
        "upstox_redirect_uri": "https://env.example/cb",
        "upstox_mobile_number": "9000000001",
        "upstox_pin": "111111",
        "upstox_totp_secret": "JBSWY3DPEHPK3PXP",
        "upstox_auto_auth_enabled": True,
    }
    return get_settings().model_copy(update={**base, **overrides})


@pytest.fixture(autouse=True)
async def clean_rows(monkeypatch):
    async with SessionLocal() as session:
        await session.execute(delete(BrokerCredential).where(BrokerCredential.provider.in_(ROWS)))
        await session.commit()
    # Unit tests decide the clock and the open-trade state themselves.
    monkeypatch.setattr(upstox_accounts, "_open_live_trades", _none)
    monkeypatch.setattr(upstox_accounts, "_unresolved_orders", _zero)
    yield
    async with SessionLocal() as session:
        await session.execute(delete(BrokerCredential).where(BrokerCredential.provider.in_(ROWS)))
        await session.commit()


async def _none(*_args):
    return []


async def _zero(*_args):
    return 0


async def switch(settings, account, now=SATURDAY):  # noqa: ANN001
    return await upstox_accounts.switch_to(settings, account, user_id=None, reason="test switch", now=now)


async def save(settings, account, values):  # noqa: ANN001
    return await routes.save_upstox(routes.UpstoxSave(values=values), settings, ADMIN, account)


# --- nothing switched -------------------------------------------------------------------


async def test_with_no_record_account_1_is_active_and_env_applies():
    settings = env()
    assert await upstox_accounts.active_account() == PRIMARY
    effective = await effective_settings(settings)
    assert effective.upstox_api_key == "env-api-key-111"
    assert effective.upstox_auto_auth_is_configured
    assert await upstox_oauth.load_access_token(settings) == "env-static-token-of-account-1"


# --- account 2 is isolated -------------------------------------------------------------------


async def test_account_2_never_borrows_account_1_values():
    settings = env()
    await save(settings, SECOND, {"api_key": "wife-api-key-222", "api_secret": "wife-secret"})
    await switch(settings, SECOND)
    effective = await effective_settings(settings)
    assert effective.upstox_api_key == "wife-api-key-222"
    assert effective.upstox_redirect_uri == "https://env.example/cb"  # the server's URL is shared
    # Not saved for account 2, so empty -- never account 1's mobile, PIN or TOTP.
    assert effective.upstox_mobile_number is None
    assert effective.upstox_pin is None
    assert effective.upstox_totp_secret is None
    assert effective.upstox_auto_auth_enabled is False
    assert not effective.upstox_auto_auth_is_configured
    # and never account 1's static token
    assert await upstox_oauth.load_access_token(settings) is None


async def test_account_2_screen_shows_no_env_values():
    settings = env()
    view = await routes.connections(settings, ADMIN)
    second = next(item for item in view.upstox_accounts.accounts if item.account == SECOND)
    fields = {field.name: field for field in second.fields}
    assert fields["api_key"].configured is False and fields["api_key"].source is None
    assert fields["redirect_uri"].source == "server file"
    first = next(item for item in view.upstox_accounts.accounts if item.account == PRIMARY)
    assert first.active and not second.active
    assert view.upstox.account == PRIMARY


async def test_each_account_has_its_own_token_row():
    settings = env()
    await upstox_oauth.store_access_token(settings, "token-of-account-1", None)
    await switch(settings, SECOND)
    assert await upstox_oauth.load_access_token(settings) is None  # account 2 has not logged in
    await upstox_oauth.store_access_token(settings, "token-of-account-2", None)
    assert await upstox_oauth.load_access_token(settings) == "token-of-account-2"
    await switch(settings, PRIMARY, now=SATURDAY + timedelta(minutes=5))
    assert await upstox_oauth.load_access_token(settings) == "token-of-account-1"
    async with SessionLocal() as session:
        assert await session.get(BrokerCredential, TOKEN_ROWS[SECOND]) is not None


# --- fail closed ---------------------------------------------------------------------------


async def test_an_unreadable_record_fails_closed_not_as_account_1():
    settings = env()
    async with SessionLocal() as session:
        session.add(
            BrokerCredential(
                provider=ACTIVE_ROW, encrypted_access_token="{not json", expires_at=datetime.max.replace(tzinfo=UTC)
            )
        )
        await session.commit()
    with pytest.raises(upstox_oauth.UpstoxOAuthError):
        await upstox_oauth.load_access_token(settings)
    with pytest.raises(upstox_oauth.UpstoxOAuthError):
        await upstox_oauth.store_access_token(settings, "whose-token", None)
    effective = await effective_settings(settings)
    assert effective.upstox_api_key is None and effective.upstox_access_token is None
    assert not effective.upstox_auto_auth_is_configured


def test_a_record_naming_no_known_account_is_refused():
    with pytest.raises(upstox_accounts.UpstoxAccountError):
        upstox_accounts.parse_state('{"active": "3"}')


# --- the switch --------------------------------------------------------------------------


def test_the_trading_window_is_closed_on_a_weekday_and_open_at_the_weekend():
    calendar = TradingCalendar.from_settings(get_settings())
    monday = datetime(2026, 12, 7, tzinfo=MARKET_TIMEZONE)
    assert upstox_accounts.window_refusal(calendar, monday.replace(hour=8, minute=14)) is None
    assert upstox_accounts.window_refusal(calendar, monday.replace(hour=8, minute=15)) is not None
    assert upstox_accounts.window_refusal(calendar, monday.replace(hour=15, minute=39)) is not None
    assert upstox_accounts.window_refusal(calendar, monday.replace(hour=15, minute=40)) is None
    assert upstox_accounts.window_refusal(calendar, SATURDAY.replace(hour=11)) is None


async def test_a_switch_in_the_trading_window_is_refused():
    settings = env()
    with pytest.raises(upstox_accounts.UpstoxAccountError, match="8:15 AM"):
        await switch(settings, SECOND, now=datetime(2026, 12, 7, 10, 0, tzinfo=MARKET_TIMEZONE))
    assert await upstox_accounts.active_account() == PRIMARY


async def test_a_switch_with_an_open_live_trade_is_refused(monkeypatch):
    async def open_trades(*_args):
        return ["TATASTEEL"]

    monkeypatch.setattr(upstox_accounts, "_open_live_trades", open_trades)
    with pytest.raises(upstox_accounts.UpstoxAccountError, match="TATASTEEL"):
        await switch(env(), SECOND)


async def test_a_switch_with_an_unresolved_order_is_refused(monkeypatch):
    async def one(*_args):
        return 1

    monkeypatch.setattr(upstox_accounts, "_unresolved_orders", one)
    with pytest.raises(upstox_accounts.UpstoxAccountError, match="not resolved"):
        await switch(env(), SECOND)


async def test_a_switch_while_armed_is_refused(monkeypatch):
    from app.services import live_activation

    async def armed(_session):
        return SimpleNamespace(expires_at=datetime.now(UTC) + timedelta(hours=1))

    monkeypatch.setattr(live_activation, "current_activation", armed)
    with pytest.raises(upstox_accounts.UpstoxAccountError, match="armed"):
        await switch(env(), SECOND)


async def test_switching_to_the_active_account_is_refused():
    with pytest.raises(upstox_accounts.UpstoxAccountError, match="already active"):
        await switch(env(), PRIMARY)


async def test_the_history_says_which_account_was_active_when():
    settings = env()
    await switch(settings, SECOND)
    state = await switch(settings, PRIMARY, now=SATURDAY + timedelta(days=1))
    assert [entry["account"] for entry in state.history] == [SECOND, PRIMARY]
    assert upstox_accounts.account_on(state, SATURDAY - timedelta(hours=1)) == PRIMARY
    assert upstox_accounts.account_on(state, SATURDAY + timedelta(hours=1)) == SECOND
    assert upstox_accounts.account_on(state, SATURDAY + timedelta(days=2)) == PRIMARY


async def test_the_route_refuses_with_409_and_audits_a_switch(monkeypatch):
    settings = env()

    async def closed(*_args, **_kwargs):
        return "Switching is closed from 8:15 AM to 3:40 PM IST on a trading day."

    monkeypatch.setattr(upstox_accounts, "switch_refusal", closed)
    with pytest.raises(HTTPException) as refused:
        await routes.switch_upstox_account(routes.AccountSwitch(account=SECOND, reason="move"), settings, ADMIN)
    assert refused.value.status_code == 409

    async def allowed(*_args, **_kwargs):
        return None

    monkeypatch.setattr(upstox_accounts, "switch_refusal", allowed)
    view = await routes.switch_upstox_account(
        routes.AccountSwitch(account=SECOND, reason="NRI rules: move to spouse account"), settings, ADMIN
    )
    assert view.upstox_accounts.active == SECOND and view.upstox.account == SECOND
    assert view.upstox_accounts.switches[0].reason == "NRI rules: move to spouse account"
    async with SessionLocal() as session:
        from sqlalchemy import select

        audit = await session.scalar(
            select(AuditLog)
            .where(AuditLog.event_type == "connections.upstox_account_switched")
            .order_by(AuditLog.created_at.desc())
            .limit(1)
        )
    assert audit.metadata_json["from"] == PRIMARY and audit.metadata_json["to"] == SECOND


async def test_saving_account_2_does_not_touch_account_1_or_switch():
    settings = env()
    await save(settings, SECOND, {"api_key": "wife-api-key-222"})
    assert await upstox_accounts.active_account() == PRIMARY
    assert (await effective_settings(settings)).upstox_api_key == "env-api-key-111"
    assert await credential_store.load_saved(settings, CREDENTIAL_ROWS[PRIMARY]) == {}


async def test_the_renewal_alert_names_the_active_account(monkeypatch):
    """The Telegram renewal alert says which account logged in, not only a masked mobile."""
    from app.services import scheduler, telegram

    sent: list[str] = []

    class Recorder:
        def __init__(self, _settings):
            pass

        async def send_message(self, text, parse_mode=None):  # noqa: ANN001
            sent.append(text)

    monkeypatch.setattr(telegram, "TelegramNotificationService", Recorder)
    settings = env(telegram_bot_token="111:token", telegram_chat_id="-100chat")
    await scheduler.send_auto_auth_telegram_alert(settings, "Manual", True, datetime.now(UTC))
    await switch(settings, SECOND)
    await scheduler.send_auto_auth_telegram_alert(settings, "Manual", False, error="boom")
    assert "Upstox account:</b> Account 1" in sent[0]
    assert "Upstox account:</b> Account 2" in sent[1]
    assert "Mobile:</b> 900****001" in sent[0]


# --- a named account (the swing desk's own, 7 Dec 2026) -------------------------------------


async def test_a_named_accounts_token_is_its_own_whichever_account_is_active():
    settings = env()
    await upstox_oauth.store_access_token(settings, "token-of-account-2", None, account=SECOND)
    # account 1 is active; its reader does not see account 2's token
    assert await upstox_oauth.load_access_token(settings) == "env-static-token-of-account-1"
    assert await upstox_oauth.load_access_token(settings, SECOND) == "token-of-account-2"
    # and account 2 named never falls back to account 1's .env token
    async with SessionLocal() as session:
        await session.execute(delete(BrokerCredential).where(BrokerCredential.provider == TOKEN_ROWS[SECOND]))
        await session.commit()
    assert await upstox_oauth.load_access_token(settings, SECOND) is None


async def test_an_unknown_named_account_is_refused():
    with pytest.raises(upstox_oauth.UpstoxOAuthError):
        await upstox_oauth.load_access_token(env(), "3")


async def test_account_settings_never_lend_account_1_values_to_account_2():
    named = await credential_store.account_settings(env(), SECOND)
    assert named.upstox_api_key is None and named.upstox_access_token is None
    assert named.upstox_redirect_uri is not None  # names this server, shared on purpose
