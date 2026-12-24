"""Settings > Desks & Trading: a desk's mode, and what each mode lets through (24 Dec 2026).

The rule that matters most is one-directional: no reading, saving or failing of
these settings may end in a real order the operator did not switch on.
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import delete

from app.api.routes import desks as routes
from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls, update_trading_controls
from app.db.models import ApplicationSetting, AuditLog, SettingRevision
from app.db.session import SessionLocal
from app.services import desk_accounts, swing_live, upstox_accounts
from app.services.desks import INTRADAY_DESK, SWING_DESK, desk_allows_live, desk_allows_paper, desk_mode
from app.services.strategy_registry import DEFAULT_STRATEGIES, STRATEGIES_KEY, StrategyRegistry

OPERATOR = SimpleNamespace(id=None)


@pytest.mark.parametrize(
    "controls,mode,live,paper",
    [
        ({}, "BOTH", True, True),  # a row from before the setting: exactly as it was
        ({"intraday_desk_trades": "PAPER"}, "PAPER", False, True),
        ({"intraday_desk_trades": "LIVE"}, "LIVE", True, False),
        ({"intraday_desk_enabled": False, "intraday_desk_trades": "BOTH"}, "OFF", False, False),
        ({"intraday_desk_trades": "nonsense"}, "PAPER", False, True),  # never a real order by accident
        ({"intraday_desk_trades": None}, "PAPER", False, True),
    ],
)
def test_what_a_mode_allows(controls, mode, live, paper):
    assert desk_mode(controls, INTRADAY_DESK) == mode
    assert desk_allows_live(controls, INTRADAY_DESK) is live
    assert desk_allows_paper(controls, INTRADAY_DESK) is paper


class Rows:
    """A session holding only application settings."""

    def __init__(self, **values):
        self.values = values

    async def get(self, _model, key):
        return SimpleNamespace(value=self.values[key]) if key in self.values else None


def strategies():
    first, second = dict(DEFAULT_STRATEGIES[0]), dict(DEFAULT_STRATEGIES[0])
    first.update(id="a", enabled=True, live_orders=True)
    second.update(id="b", enabled=True, live_orders=False)
    return [first, second]


async def test_the_scanner_runs_what_the_mode_allows():
    async def running(**controls):
        rows = Rows(**{STRATEGIES_KEY: strategies(), TRADING_KEY: controls})
        return {item.id: item.live_orders for item in await StrategyRegistry.enabled(rows)}

    assert await running() == {"a": True, "b": False}
    assert await running(intraday_desk_trades="PAPER") == {"a": False, "b": False}
    assert await running(intraday_desk_trades="LIVE") == {"a": True}


async def test_the_swing_desk_mode_stops_real_buys():
    assert await swing_live.desk_block(Rows(trading_controls={"swing_desk_enabled": True})) is None
    on = {"swing_desk_enabled": True, "swing_desk_trades": "PAPER"}
    assert "Paper only" in await swing_live.desk_block(Rows(trading_controls=on))
    assert "off" in await swing_live.desk_block(Rows(trading_controls={"swing_desk_enabled": False}))
    assert "off" in await swing_live.desk_block(Rows())


# --- which desk needs its broker ----------------------------------------------------------


@pytest.fixture
def quiet(monkeypatch):
    """Nothing held, no order today, swing live off, portfolio manual."""
    state = SimpleNamespace(orders=False, position=False, swing=False, book={}, portfolio="MANUAL")

    async def orders(*_a):
        return state.orders

    async def position(*_a):
        return state.position

    async def live(_s):
        return SimpleNamespace(enabled=state.swing)

    async def book(_s):
        return state.book

    async def portfolio(_s):
        return SimpleNamespace(enabled=True, mode=state.portfolio)

    async def plan(_s):
        return None

    monkeypatch.setattr(desk_accounts, "_orders_to_look_after", orders)
    monkeypatch.setattr(desk_accounts, "_intraday_position_open", position)
    monkeypatch.setattr(swing_live, "live_settings", live)
    monkeypatch.setattr(swing_live, "book", book)
    monkeypatch.setattr("app.services.portfolio_live.live_settings", portfolio)
    monkeypatch.setattr("app.services.portfolio_live.current_plan", plan)
    return state


async def test_a_paper_desk_with_nothing_open_needs_no_login(quiet):
    paper = Rows(trading_controls={"intraday_desk_trades": "PAPER", "swing_desk_enabled": True})
    assert await desk_accounts.desk_needs_broker(paper, INTRADAY_DESK) is False
    assert await desk_accounts.desk_needs_broker(paper, SWING_DESK) is False


async def test_real_money_already_out_keeps_the_login_whatever_the_mode(quiet):
    paper = Rows(trading_controls={"intraday_desk_trades": "PAPER", "swing_desk_trades": "PAPER"})
    quiet.position = True
    assert await desk_accounts.desk_needs_broker(paper, INTRADAY_DESK) is True
    quiet.book = {"positions": [{"token": "X", "remaining": 5}]}
    assert await desk_accounts.desk_needs_broker(paper, SWING_DESK) is True
    quiet.position, quiet.book, quiet.orders = False, {}, True
    assert await desk_accounts.desk_needs_broker(paper, INTRADAY_DESK) is True


async def test_a_live_desk_and_a_routed_portfolio_need_it(quiet):
    both = Rows(trading_controls={"swing_desk_enabled": True})
    assert await desk_accounts.desk_needs_broker(both, INTRADAY_DESK) is True
    assert await desk_accounts.desk_needs_broker(both, SWING_DESK) is False
    quiet.swing = True
    assert await desk_accounts.desk_needs_broker(both, SWING_DESK) is True
    quiet.swing, quiet.portfolio = False, "APPROVE_AND_SEND"
    assert await desk_accounts.desk_needs_broker(both, SWING_DESK) is True


async def test_what_cannot_be_read_is_needed():
    class Broken:
        async def get(self, *_a):
            raise ConnectionError("db down")

    assert await desk_accounts.desk_needs_broker(Broken(), SWING_DESK) is True


async def test_the_order_lookup_runs_on_the_real_tables():
    async with SessionLocal() as session:
        found = await desk_accounts._orders_to_look_after(
            session, SWING_DESK, desk_accounts.datetime.now(desk_accounts.UTC)
        )
    assert found in (True, False)


# --- the page's requests --------------------------------------------------------------------


@pytest.fixture
async def saved(monkeypatch):
    async def clean():
        async with SessionLocal() as session:
            await session.execute(delete(SettingRevision).where(SettingRevision.key == TRADING_KEY))
            await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == TRADING_KEY))
            await session.execute(delete(AuditLog).where(AuditLog.event_type == "settings.trading_updated"))
            await session.commit()

    async def active():
        return "1"

    async def allowed(*_a, **_k):
        return state["refusal"]

    async def view(_session, _settings):
        return None

    state = {"refusal": None}
    monkeypatch.setattr(upstox_accounts, "active_account", active)
    monkeypatch.setattr(upstox_accounts, "switch_refusal", allowed)
    monkeypatch.setattr(routes, "_view", view)
    await clean()
    async with SessionLocal() as session:
        value = {**DEFAULT_TRADING_CONTROLS, "live_broker": "UPSTOX", "swing_desk_enabled": True}
        session.add(ApplicationSetting(key=TRADING_KEY, value=value))
        await session.commit()
    yield state
    await clean()


async def change(desk, **body):
    async with SessionLocal() as session:
        await routes.change_desk(desk, routes.DeskChange(**body), session, None, OPERATOR)
    async with SessionLocal() as session:
        return (await session.get(ApplicationSetting, TRADING_KEY)).value


async def test_paper_only_and_off_need_no_confirmation_and_live_does(saved):
    assert (await change("intraday", mode="PAPER"))["intraday_desk_trades"] == "PAPER"
    assert (await change("intraday", mode="OFF"))["intraday_desk_enabled"] is False
    for mode in ("LIVE", "BOTH"):
        with pytest.raises(HTTPException) as refused:
            await change("intraday", mode=mode)
        assert refused.value.status_code == 422
    after = await change("intraday", mode="LIVE", confirm_live=True)
    assert (after["intraday_desk_enabled"], after["intraday_desk_trades"]) == (True, "LIVE")


async def test_moving_one_desk_never_moves_the_other(saved):
    after = await change("intraday", account="2", confirm_live=True)
    assert after["intraday_upstox_account"] == "2"
    assert (after["swing_upstox_account"], after["portfolio_live_broker"]) == ("1", "UPSTOX")
    after = await change("intraday", broker="NONE")
    assert (after["live_broker"], after["portfolio_live_broker"]) == ("NONE", "UPSTOX")


async def test_a_mode_can_change_in_the_market_window_and_a_route_cannot(saved):
    saved["refusal"] = "Switching is closed from 8:15 AM to 3:40 PM IST on a trading day."
    assert (await change("swing", mode="PAPER"))["swing_desk_trades"] == "PAPER"
    with pytest.raises(HTTPException) as refused:
        await change("swing", account="2", confirm_live=True)
    assert refused.value.status_code == 409


async def test_a_new_account_or_approval_for_real_orders_is_confirmed(saved):
    for body in ({"account": "2"}, {"approval_mode": "AUTOMATIC"}):
        with pytest.raises(HTTPException) as refused:
            await change("intraday", **body)
        assert refused.value.status_code == 422
    with pytest.raises(HTTPException):
        await change("swing", approval_mode="AUTOMATIC", confirm_live=True)


async def test_an_older_page_cannot_undo_paper_only(saved):
    await change("intraday", mode="PAPER")
    async with SessionLocal() as session:
        stored = dict((await session.get(ApplicationSetting, TRADING_KEY)).value)
    # A page that predates the setting does not send it: the desk stays Paper only.
    old_page = {k: v for k, v in stored.items() if k != "intraday_desk_trades"}
    async with SessionLocal() as session:
        controls = TradingControls.model_validate({**old_page, "daily_loss_limit": 500})
        after = await update_trading_controls(controls, session, OPERATOR)
    assert (after.intraday_desk_trades, after.daily_loss_limit) == ("PAPER", 500)
    # One that sends the value from before is refused, not obeyed.
    async with SessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await update_trading_controls(
                TradingControls.model_validate({**stored, "intraday_desk_trades": "BOTH"}), session, OPERATOR
            )
    assert refused.value.status_code == 409


async def test_the_page_renders_from_a_real_database():
    from app.core.config import get_settings

    async with SessionLocal() as session:
        view = await routes._view(session, get_settings())
    assert view.market_data_account in ("1", "2")
    assert {item.account for item in view.accounts} == {"1", "2"}
