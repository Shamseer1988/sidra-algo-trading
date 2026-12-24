"""Each desk on its own Upstox account, and the market data on its own.

What must hold, because each failure sends an order to the wrong account:

* SAME (the default) keeps what a deployment did before desks had a choice;
* moving the market data moves no desk's orders;
* changing a desk's account is a routing change, under the same window as a broker change;
* the settings accept only SAME, 1 and 2.
"""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TradingControls, broker_change_refusal
from app.services import upstox_accounts
from app.services.upstox_accounts import UpstoxAccountError, pinned_routes, resolve_account

UPSTOX = {**DEFAULT_TRADING_CONTROLS, "live_broker": "UPSTOX", "portfolio_live_broker": "SAME"}


@pytest.fixture
def active(monkeypatch):
    async def account():
        return "1"

    async def closed(*_args, **_kwargs):
        return "Switching is closed now."

    monkeypatch.setattr(upstox_accounts, "active_account", account)
    monkeypatch.setattr(upstox_accounts, "switch_refusal", closed)


def test_same_follows_and_a_named_account_is_itself():
    assert resolve_account("SAME", "1") == "1"
    assert resolve_account(None, "2") == "2"
    assert resolve_account("2", "1") == "2"
    with pytest.raises(UpstoxAccountError):
        resolve_account("3", "1")


@pytest.mark.parametrize(
    "intraday,swing,active_account,expected",
    [
        ("SAME", "SAME", "1", ("1", "1")),
        ("SAME", "2", "1", ("1", "2")),
        ("2", "SAME", "1", ("2", "2")),  # swing SAME follows the intraday desk, not the data
        ("2", "1", "1", ("2", "1")),
    ],
)
def test_what_each_desk_trades_on(intraday, swing, active_account, expected):
    routes = pinned_routes(
        {**UPSTOX, "intraday_upstox_account": intraday, "swing_upstox_account": swing}, active_account
    )
    assert (routes["intraday_upstox_account"], routes["swing_upstox_account"]) == expected
    assert (routes["live_broker"], routes["portfolio_live_broker"]) == ("UPSTOX", "UPSTOX")


@pytest.mark.parametrize("key", ["swing_upstox_account", "intraday_upstox_account"])
def test_the_settings_default_to_same_and_accept_only_known_accounts(key):
    assert getattr(TradingControls.model_validate(DEFAULT_TRADING_CONTROLS), key) == "SAME"
    assert getattr(TradingControls.model_validate({**DEFAULT_TRADING_CONTROLS, key: "2"}), key) == "2"
    with pytest.raises(ValidationError):
        TradingControls.model_validate({**DEFAULT_TRADING_CONTROLS, key: "3"})


async def test_a_new_account_is_a_routing_change(active):
    for key in ("swing_upstox_account", "intraday_upstox_account"):
        assert "closed" in (await broker_change_refusal(None, UPSTOX, {**UPSTOX, key: "2"}) or "")
    # naming the account a desk already uses moves nothing
    assert await broker_change_refusal(None, UPSTOX, {**UPSTOX, "swing_upstox_account": "1"}) is None
    # off Upstox the account is never read, so changing it moves nothing
    off = {**UPSTOX, "portfolio_live_broker": "NONE"}
    assert await broker_change_refusal(None, off, {**off, "swing_upstox_account": "2"}) is None


async def test_moving_the_market_data_first_pins_the_desks_that_followed_it(monkeypatch):
    row = SimpleNamespace(value=dict(UPSTOX))
    recorded = []

    class Session:
        async def get(self, _model, _key):
            return row

    async def record(_session, _key, _value, summary, changed_by_user_id=None):
        recorded.append(summary.changed_keys)

    monkeypatch.setattr("app.services.settings_history.record_revision", record)
    await upstox_accounts._pin_desks(Session(), "1", None)
    # Account 2 becomes the market data account; both desks still trade on Account 1.
    routes = pinned_routes(row.value, "2")
    assert (routes["intraday_upstox_account"], routes["swing_upstox_account"]) == ("1", "1")
    assert recorded == [["intraday_upstox_account", "portfolio_live_broker", "swing_upstox_account"]]
    await upstox_accounts._pin_desks(Session(), "2", None)
    assert len(recorded) == 1  # already named: nothing to write
