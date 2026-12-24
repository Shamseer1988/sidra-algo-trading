"""A restart logs in the swing desk's own Upstox account too, when its token is gone.

9 Dec 2026: a restart at 03:36 renewed Account 1 only. Account 2's token had
lapsed at 03:30 and the dry-run open refused at "broker".
"""

from types import SimpleNamespace

import pytest

from app.services import scheduler as module


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch):
    import app.services.credential_store as credential_store
    import app.services.live_execution_gateway as gateway
    import app.services.upstox_oauth as oauth

    state = SimpleNamespace(accounts=["1", "2"], tokens={"1": "t1"}, configured=True, renewed=[], active_calls=0)

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    async def in_use(_session):
        return state.accounts

    async def named(_settings, account):
        return SimpleNamespace(upstox_auto_auth_is_configured=state.configured, account=account)

    async def token(_settings, account=None):
        return state.tokens.get(account)

    async def renew(settings, _calendar, trigger="", account=None):
        state.renewed.append((account, trigger))
        return {"expires_at": "x"}

    async def calendar(_settings, cal):
        return cal

    async def active(_settings):
        state.active_calls += 1

    monkeypatch.setattr(module, "SessionLocal", FakeSession)
    monkeypatch.setattr(gateway, "upstox_accounts_in_use", in_use)
    monkeypatch.setattr(credential_store, "account_settings", named)
    monkeypatch.setattr(oauth, "load_access_token", token)
    monkeypatch.setattr(module, "run_upstox_auto_renewal", renew)
    monkeypatch.setattr(module, "_effective_calendar", calendar)
    monkeypatch.setattr(module.TradingCalendar, "from_settings", staticmethod(lambda _s: "cal"))
    monkeypatch.setattr(module, "_renew_active_on_startup", active)
    return state


async def test_a_missing_swing_token_is_renewed_at_startup(world) -> None:
    await module.check_and_renew_on_startup(SimpleNamespace())
    assert world.active_calls == 1
    assert world.renewed == [("2", "Server Startup, live orders Account 2")]


async def test_a_valid_swing_token_is_left_alone(world) -> None:
    world.tokens["2"] = "t2"
    await module.check_and_renew_on_startup(SimpleNamespace())
    assert world.renewed == []


async def test_one_account_in_use_renews_nothing_extra(world) -> None:
    world.accounts = ["1"]
    await module.check_and_renew_on_startup(SimpleNamespace())
    assert world.renewed == []


async def test_not_configured_is_skipped(world) -> None:
    world.configured = False
    await module.check_and_renew_on_startup(SimpleNamespace())
    assert world.renewed == []


async def test_the_swing_account_is_tried_even_if_the_active_login_raises(world, monkeypatch) -> None:
    async def broken(_settings):
        raise RuntimeError("active login failed")

    monkeypatch.setattr(module, "_renew_active_on_startup", broken)
    with pytest.raises(RuntimeError):
        await module.check_and_renew_on_startup(SimpleNamespace())
    assert world.renewed == [("2", "Server Startup, live orders Account 2")]


async def test_a_failure_on_the_swing_account_never_raises(world, monkeypatch) -> None:
    async def boom(_session):
        raise ConnectionError("db down")

    import app.services.live_execution_gateway as gateway

    monkeypatch.setattr(gateway, "upstox_accounts_in_use", boom)
    await module.check_and_renew_on_startup(SimpleNamespace())
