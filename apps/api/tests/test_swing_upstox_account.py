"""The swing desk on its own Upstox account (plan amendment B1, 7 Dec 2026).

What must hold, because each failure sends an order to the wrong account:

* SAME (the default) keeps today's behaviour: the swing desk uses the active account;
* naming the intraday desk's own account for the swing desk is refused, at save
  and at an account switch, so the two books cannot merge without a setting saying so;
* changing the swing account is a routing change, under the same window as a broker change;
* the setting accepts only SAME, 1 and 2.
"""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.api.routes import settings as settings_routes
from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TradingControls, broker_change_refusal
from app.services import upstox_accounts
from app.services.upstox_accounts import UpstoxAccountError, resolve_swing_account, shared_account_refusal


def test_same_follows_the_active_account_and_a_named_account_is_itself():
    assert resolve_swing_account("SAME", "1") == "1"
    assert resolve_swing_account(None, "2") == "2"
    assert resolve_swing_account("2", "1") == "2"
    with pytest.raises(UpstoxAccountError):
        resolve_swing_account("3", "1")


@pytest.mark.parametrize(
    "intraday,swing,choice,active,refused",
    [
        ("UPSTOX", "UPSTOX", "2", "1", False),  # the separation this exists for
        ("UPSTOX", "UPSTOX", "1", "1", True),  # names the intraday account: refused
        ("UPSTOX", "UPSTOX", "SAME", "1", False),  # one account on purpose
        ("UPSTOX", "FYERS", "1", "1", False),  # swing not on Upstox: nothing shared
        ("NONE", "UPSTOX", "1", "1", False),  # intraday not on Upstox
    ],
)
def test_naming_the_intraday_account_for_swing_is_refused(intraday, swing, choice, active, refused):
    assert (shared_account_refusal(intraday, swing, choice, active) is not None) is refused


def test_the_setting_defaults_to_same_and_accepts_only_known_accounts():
    assert TradingControls.model_validate(DEFAULT_TRADING_CONTROLS).swing_upstox_account == "SAME"
    assert (
        TradingControls.model_validate({**DEFAULT_TRADING_CONTROLS, "swing_upstox_account": "2"}).swing_upstox_account
        == "2"
    )
    with pytest.raises(ValidationError):
        TradingControls.model_validate({**DEFAULT_TRADING_CONTROLS, "swing_upstox_account": "3"})


async def test_a_new_swing_account_is_a_routing_change(monkeypatch):
    async def closed(*_args, **_kwargs):
        return "Switching is closed now."

    monkeypatch.setattr(upstox_accounts, "switch_refusal", closed)
    before = {**DEFAULT_TRADING_CONTROLS, "live_broker": "UPSTOX", "portfolio_live_broker": "SAME"}
    after = {**before, "swing_upstox_account": "2"}
    assert "closed" in (await broker_change_refusal(None, before, after) or "")
    # off Upstox the account is never read, so changing it moves nothing
    off = {**before, "portfolio_live_broker": "NONE"}
    assert await broker_change_refusal(None, off, {**off, "swing_upstox_account": "2"}) is None


async def test_saving_the_intraday_account_for_swing_is_refused(monkeypatch):
    async def active():
        return "1"

    monkeypatch.setattr(upstox_accounts, "active_account", active)
    payload = {**DEFAULT_TRADING_CONTROLS, "live_broker": "UPSTOX", "portfolio_live_broker": "SAME"}
    assert await settings_routes.shared_account_save_refusal({**payload, "swing_upstox_account": "1"})
    assert await settings_routes.shared_account_save_refusal({**payload, "swing_upstox_account": "2"}) is None
    assert await settings_routes.shared_account_save_refusal({**payload, "swing_upstox_account": "SAME"}) is None


async def test_a_switch_onto_the_swing_desks_named_account_is_refused():
    controls = {**DEFAULT_TRADING_CONTROLS, "live_broker": "UPSTOX", "swing_upstox_account": "2"}

    class Session:
        async def get(self, _model, _key):
            return SimpleNamespace(value=controls)

    assert await upstox_accounts._swing_clash(Session(), "2")
    assert await upstox_accounts._swing_clash(Session(), "1") is None
