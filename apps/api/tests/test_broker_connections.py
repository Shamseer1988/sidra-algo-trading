"""Fyers and Firstock set up from Settings > Connections (one account each).

The claims: their credentials are saved encrypted and never sent back, and are
layered over ``.env`` like Upstox account 1; the Fyers login trades an auth code
for stored tokens only through a state an admin started; the morning refresh
sends the PIN and the app hash (never the secret) and stays silent when not set
up; and nothing on the order path reads any of it.
"""

import hashlib
import inspect
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import delete

from app.api.routes import connections as routes
from app.core.config import get_settings
from app.db.models import BrokerCredential, User, UserRole
from app.db.session import SessionLocal
from app.services import credential_store, fyers_auth, scheduler
from app.services.credential_store import FIRSTOCK_APP, FYERS_APP, effective_settings
from app.services.trading_calendar import MARKET_TIMEZONE, TradingCalendar

KEY = Fernet.generate_key().decode()
ROWS = (FYERS_APP, FIRSTOCK_APP, fyers_auth.ACCESS_ROW, fyers_auth.REFRESH_ROW)
SECRET, PIN = "fyers-secret-value", "4321"


def env(**overrides):
    base = {
        "upstox_token_encryption_key": KEY,
        "fyers_app_id": None,
        "fyers_secret_id": None,
        "fyers_redirect_uri": None,
        "fyers_client_id": None,
        "fyers_pin": None,
        "fyers_auto_refresh_enabled": False,
        "firstock_api_key": "env-firstock-key",
        "firstock_vendor_code": "env-vendor",
        "firstock_user_id": "ENVUSER1",
        "firstock_password": "env-password",
        "firstock_totp_secret": None,
    }
    return get_settings().model_copy(update={**base, **overrides})


@pytest.fixture(autouse=True)
async def clean_rows():
    async with SessionLocal() as session:
        await session.execute(delete(BrokerCredential).where(BrokerCredential.provider.in_(ROWS)))
        await session.commit()
    yield
    async with SessionLocal() as session:
        await session.execute(delete(BrokerCredential).where(BrokerCredential.provider.in_(ROWS)))
        await session.commit()


@pytest.fixture
async def admin():
    user = User(email=f"fyers-{uuid4().hex[:8]}@test.local", password_hash="x", role=UserRole.ADMIN, is_active=True)
    async with SessionLocal() as session:
        session.add(user)
        await session.commit()
        await session.refresh(user)
    yield user
    async with SessionLocal() as session:
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


async def save_fyers(settings, values):  # noqa: ANN001
    return await routes.save_fyers(routes.BrokerSave(values=values), settings, SimpleNamespace(id=None))


FYERS_VALUES = {
    "app_id": "XB12345-100",
    "secret_id": SECRET,
    "redirect_uri": "https://192.168.150.50:8443/fyers/callback",
    "client_id": "XB12345",
    "pin": PIN,
    "auto_refresh_enabled": True,
}


class FakeRedis:
    store: dict[str, str] = {}

    async def set(self, key, value, ex=None, nx=False):  # noqa: ANN001
        self.store[key] = value

    async def getdel(self, key):  # noqa: ANN001
        return self.store.pop(key, None)

    async def aclose(self):
        return None


# --- credentials ---------------------------------------------------------------------------


async def test_fyers_saved_encrypted_never_sent_back_and_ready():
    settings = env()
    view = await save_fyers(settings, FYERS_VALUES)
    assert view.fyers.login_ready and view.fyers.auto_refresh_ready
    async with SessionLocal() as session:
        stored = (await session.get(BrokerCredential, FYERS_APP)).encrypted_access_token
    dumped = view.model_dump_json()
    for secret in (SECRET, PIN):
        assert secret not in stored and secret not in dumped
    fields = {field.name: field for field in view.fyers.fields}
    assert fields["app_id"].shown == "••••100" and fields["secret_id"].shown == "Set"
    assert (await effective_settings(settings)).fyers_app_id == "XB12345-100"


async def test_firstock_screen_values_win_over_env_and_env_still_fills_the_rest():
    settings = env()
    view = await routes.save_firstock(
        routes.BrokerSave(values={"user_id": "SCREEN99", "totp_secret": "JBSWY3DPEHPK3PXP"}),
        settings,
        SimpleNamespace(id=None),
    )
    effective = await effective_settings(settings)
    assert effective.firstock_user_id == "SCREEN99"
    assert effective.firstock_api_key == "env-firstock-key"
    assert view.firstock.login_ready
    fields = {field.name: field for field in view.firstock.fields}
    assert fields["user_id"].source == "screen" and fields["vendor_code"].source == "server file"


async def test_a_short_fyers_pin_is_refused():
    with pytest.raises(HTTPException) as refused:
        await save_fyers(env(), {"pin": "12"})
    assert refused.value.status_code == 422


# --- Fyers login ---------------------------------------------------------------------------


def test_the_app_hash_is_sha256_of_app_id_and_secret():
    settings = env(fyers_app_id="XB12345-100", fyers_secret_id=SECRET)
    assert fyers_auth.app_id_hash(settings) == hashlib.sha256(f"XB12345-100:{SECRET}".encode()).hexdigest()


async def test_login_needs_the_admin_state_then_stores_both_tokens(monkeypatch, admin):
    settings = env()
    await save_fyers(settings, FYERS_VALUES)
    redis = FakeRedis()
    monkeypatch.setattr(routes, "_redis", lambda _settings: _async(redis))
    posted: list[tuple[str, dict]] = []

    async def fake_post(url, payload):  # noqa: ANN001
        posted.append((url, payload))
        return {"s": "ok", "access_token": "access-1", "refresh_token": "refresh-1"}

    monkeypatch.setattr(fyers_auth, "_post", fake_post)
    start = await routes.start_fyers_login(settings, admin)
    assert start.authorization_url.startswith(fyers_auth.AUTHORIZE_URL)
    assert "client_id=XB12345-100" in start.authorization_url
    state = start.authorization_url.split("state=")[1]

    with pytest.raises(HTTPException) as refused:
        await routes.complete_fyers_login(settings, auth_code="code-1", state="x" * 40)
    assert refused.value.status_code == 400

    result = await routes.complete_fyers_login(settings, auth_code="code-1", state=state)
    assert result.status == "configured"
    url, payload = posted[0]
    assert url == fyers_auth.VALIDATE_AUTH_CODE_URL
    assert payload["code"] == "code-1" and SECRET not in json.dumps(payload)
    effective = await effective_settings(settings)
    assert await fyers_auth.load_access_token(effective) == "access-1"
    assert await fyers_auth.valid_until(fyers_auth.REFRESH_ROW) is not None
    # the state is one-time
    with pytest.raises(HTTPException):
        await routes.complete_fyers_login(settings, auth_code="code-1", state=state)


async def test_refresh_sends_pin_and_hash_and_replaces_the_access_token(monkeypatch):
    settings = env(**{f"fyers_{k}": v for k, v in FYERS_VALUES.items()})
    await fyers_auth._store(settings, fyers_auth.REFRESH_ROW, "refresh-1", datetime.now(UTC) + timedelta(days=10), None)
    posted: list[dict] = []

    async def fake_post(url, payload):  # noqa: ANN001
        posted.append(payload)
        return {"s": "ok", "access_token": "access-2"}

    monkeypatch.setattr(fyers_auth, "_post", fake_post)
    await fyers_auth.refresh_access_token(settings)
    assert posted[0]["grant_type"] == "refresh_token"
    assert posted[0]["pin"] == PIN and posted[0]["refresh_token"] == "refresh-1"
    assert posted[0]["appIdHash"] == fyers_auth.app_id_hash(settings)
    assert SECRET not in json.dumps(posted[0])
    assert await fyers_auth.load_access_token(settings) == "access-2"


async def test_refresh_without_a_refresh_token_says_to_log_in():
    settings = env(**{f"fyers_{k}": v for k, v in FYERS_VALUES.items()})
    with pytest.raises(fyers_auth.FyersAuthError, match="Log in to Fyers"):
        await fyers_auth.refresh_access_token(settings)


def test_an_access_token_is_treated_as_good_only_until_six_in_the_morning():
    evening = datetime(2026, 12, 4, 19, 0, tzinfo=MARKET_TIMEZONE)
    assert fyers_auth.next_access_expiry(evening) == datetime(2026, 12, 5, 6, 0, tzinfo=MARKET_TIMEZONE)
    early = datetime(2026, 12, 7, 5, 0, tzinfo=MARKET_TIMEZONE)
    assert fyers_auth.next_access_expiry(early) == datetime(2026, 12, 7, 6, 0, tzinfo=MARKET_TIMEZONE)


async def test_the_morning_refresh_is_silent_when_not_set_up(monkeypatch):
    called = []

    async def refresh(*_args, **_kwargs):
        called.append(True)

    monkeypatch.setattr(fyers_auth, "refresh_access_token", refresh)
    monday = datetime(2026, 12, 7, 8, 25, tzinfo=MARKET_TIMEZONE)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ANN001
            return monday.astimezone(tz) if tz else monday

    monkeypatch.setattr(scheduler, "datetime", Clock)
    job = scheduler._make_fyers_refresh_job(env(), TradingCalendar.from_settings(get_settings()))
    await job()
    assert called == []


# --- the screen --------------------------------------------------------------------------------


async def test_the_view_lists_who_does_what():
    view = await routes.connections(env(), SimpleNamespace(id=None))
    jobs = {role.job: role.broker for role in view.roles}
    assert jobs["Swing desk"] == "Paper only"
    assert jobs["Market data (scanner feed)"].startswith("Upstox")


async def test_the_view_says_when_the_swing_desk_is_live(monkeypatch):
    from app.services import swing_live

    async def on(_session):
        return swing_live.SwingLiveSettings(enabled=True)

    monkeypatch.setattr(swing_live, "live_settings", on)
    view = await routes.connections(env(), SimpleNamespace(id=None))
    role = next(role for role in view.roles if role.job == "Swing desk")
    assert role.broker != "Paper only"
    assert "approve" in role.note


@pytest.mark.parametrize(
    ("mode", "plan", "badge"),
    [
        ("MANUAL", None, "Swing"),
        ("MANUAL", {"status": "OPEN"}, "Swing"),
        ("APPROVE_AND_SEND", None, "Swing & portfolio"),
        # Approved before the switch to manual: it still finishes at this broker.
        ("MANUAL", {"status": "SENDING"}, "Swing & portfolio"),
    ],
)
async def test_the_account_badge_names_the_portfolio_only_when_it_sends_orders(monkeypatch, mode, plan, badge):
    from app.services import live_execution_gateway, portfolio_live

    broker = "ZERODHA" if mode == "MANUAL" else "ROUTED"
    settings = portfolio_live.PortfolioLiveSettings(mode=mode, broker=broker)
    monkeypatch.setattr(portfolio_live, "live_settings", lambda _s: _async(settings))
    monkeypatch.setattr(portfolio_live, "current_plan", lambda _s: _async(plan))
    monkeypatch.setattr(live_execution_gateway, "selected_live_broker", lambda *_a: _async("UPSTOX"))
    monkeypatch.setattr(
        live_execution_gateway,
        "upstox_account_for",
        lambda _s, desk="INTRADAY": _async("2" if desk == "SWING" else "1"),
    )
    assert await routes._account_roles("1") == {"1": ["Intraday", "Market data"], "2": [badge]}
    jobs = {role.job: role for role in await routes._roles("Account 1")}
    if badge == "Swing":
        assert "manual mode" in jobs["Swing desk live orders"].note
    else:
        assert "manual mode" not in jobs["Swing & portfolio desk live orders"].note


def test_login_code_cannot_place_and_upstox_orders_ignore_other_brokers():
    # Phase 3 lets the live gateway read Fyers/Firstock screen credentials on
    # purpose. What must stay true: the login module cannot place, and the
    # Upstox order client never reaches for another broker's credentials.
    from app.services import upstox_orders

    source = inspect.getsource(upstox_orders)
    assert "fyers_auth" not in source and "FIRSTOCK_APP" not in source
    assert "place" not in "".join(name for name in dir(fyers_auth) if not name.startswith("_"))
    assert credential_store.FYERS_APP != fyers_auth.ACCESS_ROW


async def _async(value):  # noqa: ANN001
    return value
