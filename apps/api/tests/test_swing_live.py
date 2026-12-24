"""The live swing desk (plan of 7 Dec 2026): its rules, the gate's admission, stops, 2R and exits.

What each test protects, because each failure is real money:

* an entry is sent only as a line of an approved plan, at the moment it is sent;
* a holding always gets a stop for its full remaining quantity, or is sold;
* the 2R half never rests beside the stop (1.5x the holding);
* an exit replaces the stop rather than sitting beside it;
* the books add up (fills, charges, P&L).
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete

from app.db.models import ApplicationSetting
from app.db.session import SessionLocal
from app.services import swing_live as sl
from app.services.broker_adapter import BUY, LIMIT, SELL, STOP_LIMIT
from app.services.swing_backtest import CostModel, SwingRules
from app.services.swing_strategies import SwingSetup

COSTS = CostModel()
TODAY = date(2027, 1, 5)


def position(**over) -> dict:
    p = sl.position_from_line(
        {"id": uuid4().hex},
        {
            "n": 1,
            "token": "NSE_EQ|A",
            "symbol": "AAA",
            "sector": "Banks",
            "strategy": "swing-trend-pullback-v1",
            "trigger": "100",
            "initial_stop": "95",
            "target": "110",
            "trail": "ema20",
            "max_holding_days": 12,
            "risk": "250",
        },
        date(2027, 1, 4),
    )
    sl.apply_buy(p, 50, Decimal("100"), COSTS)
    p.update(over)
    return p


def line(**over) -> dict:
    base = {"n": 1, "token": "NSE_EQ|A", "trigger": "100", "quantity": 10, "status": sl.L_SENDING}
    base.update(over)
    return base


# ---------------------------------------------------------------- settings


def test_the_defaults_are_off_and_smaller_than_the_paper_desk():
    cfg = sl.SwingLiveSettings()
    assert cfg.enabled is False
    assert (cfg.capital, cfg.risk_per_trade_percent, cfg.max_open_positions, cfg.heat_cap_percent) == (
        50_000,
        0.5,
        3,
        2,
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"risk_per_trade_percent": 1.5, "heat_cap_percent": 1.0},  # not even one trade
        {"alert_drawdown_percent": 15, "halt_drawdown_percent": 10},  # alert after the stop
        {"capital": 1000},
    ],
)
def test_settings_that_cannot_work_are_refused(bad):
    with pytest.raises(ValidationError):
        sl.SwingLiveSettings(**bad)


def test_live_rules_keep_the_paper_desks_gap_rule_and_regime():
    paper = SwingRules(gap_skip=Decimal("0.03"), regime_sma=40)
    rules = sl.SwingLiveSettings().rules(paper, ("x",))
    assert rules.gap_skip == Decimal("0.03") and rules.regime_sma == 40
    assert rules.capital == Decimal("50000") and rules.risk_per_trade == Decimal("250")


# ---------------------------------------------------------------- entries


def test_below_the_trigger_the_entry_is_an_sl_buy_waiting_for_it():
    kind, price, trigger = sl.entry_order(line(), Decimal("98"), Decimal("0.02"), 1.0)
    assert kind == STOP_LIMIT and trigger == Decimal("100") and price == Decimal("101.00")


def test_above_the_trigger_inside_the_gap_rule_it_is_a_limit_capped_at_the_gap_limit():
    kind, price, trigger = sl.entry_order(line(), Decimal("101.5"), Decimal("0.02"), 1.0)
    assert kind == LIMIT and trigger == 0 and price == Decimal("102.00")  # 101.5 * 1.01 = 102.515, capped at 102


def test_a_gap_above_the_rule_skips_and_an_unknown_price_waits():
    assert sl.entry_order(line(), Decimal("102.5"), Decimal("0.02"), 1.0)[0] is None
    none, why = sl.entry_order(line(), None, Decimal("0.02"), 1.0)
    assert none is None and "price" in why


def test_build_lines_never_doubles_a_held_share_and_keeps_the_position_limit():
    setup = SwingSetup("s", TODAY, Decimal("100"), Decimal("95"), Decimal("110"), 1.0, 12, "ema20", {})
    held = position(token="NSE_EQ|A")
    book = {"positions": [held]}
    found = [("NSE_EQ|A", setup), ("NSE_EQ|B", setup), ("NSE_EQ|C", setup), ("NSE_EQ|D", setup)]
    sectors = {"NSE_EQ|A": "1", "NSE_EQ|B": "2", "NSE_EQ|C": "3", "NSE_EQ|D": "4"}
    rules = sl.SwingLiveSettings(heat_cap_percent=5).rules(SwingRules(), ("s",))
    lines, refused = sl.build_lines(found, book, sectors, {}, rules, {})
    assert [x["token"] for x in lines] == ["NSE_EQ|B", "NSE_EQ|C"]  # 3 positions: A held + 2
    assert all(x["quantity"] == 50 for x in lines)  # Rs 250 / Rs 5 a share
    assert ("NSE_EQ|D", "s", "position limit") in refused


# ---------------------------------------------------------------- the gate


@pytest.fixture
def desk_on(monkeypatch):
    """Settings > Desks & Trading allows real swing buys; test_desk_settings covers when it does not."""

    async def allowed(_session):  # noqa: ANN001
        return None

    monkeypatch.setattr(sl, "desk_block", allowed)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "line_status", "order", "enabled", "admitted"),
    [
        ("APPROVED", "SENDING", {}, True, True),
        ("APPROVED", "SENDING", {"order_type": "LIMIT"}, True, True),
        ("APPROVED", "PENDING", {}, True, False),  # not the line being sent now
        ("PROPOSED", "SENDING", {}, True, False),  # not approved
        ("APPROVED", "SENDING", {}, False, False),  # desk switched off after approval
        ("APPROVED", "SENDING", {"quantity": 11}, True, False),
        ("APPROVED", "SENDING", {"side": SELL}, True, False),
        ("APPROVED", "SENDING", {"order_type": "MARKET"}, True, False),
        ("APPROVED", "SENDING", {"product": "INTRADAY"}, True, False),
    ],
)
async def test_the_gate_admits_only_the_approved_line_being_sent(
    monkeypatch, desk_on, status, line_status, order, enabled, admitted
):
    plan = {"id": "p" * 32, "status": status, "for_session": TODAY.isoformat(), "lines": [line(status=line_status)]}

    async def current(_session):  # noqa: ANN001
        return plan

    async def settings(_session):  # noqa: ANN001
        return sl.SwingLiveSettings(enabled=enabled)

    monkeypatch.setattr(sl, "current_plan", current)
    monkeypatch.setattr(sl, "live_settings", settings)
    monkeypatch.setattr("app.services.trade_counter.current_session_date", lambda: TODAY)
    fields = {"instrument_token": "NSE_EQ|A", "side": BUY, "quantity": 10, "order_type": "SL", "product": "DELIVERY"}
    fields.update(order)
    ok, _ = await sl.plan_line_check(None, SimpleNamespace(**fields))
    assert ok is admitted


@pytest.mark.asyncio
async def test_paper_only_stops_a_buy_that_was_already_approved(monkeypatch):
    plan = {"id": "p" * 32, "status": "APPROVED", "for_session": TODAY.isoformat(), "lines": [line(status="SENDING")]}

    async def current(_session):  # noqa: ANN001
        return plan

    async def settings(_session):  # noqa: ANN001
        return sl.SwingLiveSettings(enabled=True)

    async def blocked(_session):  # noqa: ANN001
        return "The swing desk is Paper only in Settings > Desks & Trading."

    monkeypatch.setattr(sl, "current_plan", current)
    monkeypatch.setattr(sl, "live_settings", settings)
    monkeypatch.setattr(sl, "desk_block", blocked)
    monkeypatch.setattr("app.services.trade_counter.current_session_date", lambda: TODAY)
    order = SimpleNamespace(instrument_token="NSE_EQ|A", side=BUY, quantity=10, order_type="SL", product="DELIVERY")
    ok, why = await sl.plan_line_check(None, order)
    assert not ok and "Paper only" in why


@pytest.mark.asyncio
async def test_yesterdays_plan_admits_nothing_today(monkeypatch):
    plan = {"id": "p" * 32, "status": "APPROVED", "for_session": "2027-01-04", "lines": [line()]}

    async def current(_session):  # noqa: ANN001
        return plan

    monkeypatch.setattr(sl, "current_plan", current)
    monkeypatch.setattr("app.services.trade_counter.current_session_date", lambda: TODAY)
    order = SimpleNamespace(instrument_token="NSE_EQ|A", side=BUY, quantity=10, order_type="SL", product="DELIVERY")
    ok, why = await sl.plan_line_check(None, order)
    assert not ok and "another session" in why


@pytest.mark.asyncio
async def test_the_intraday_desk_is_kept_off_swing_shares(monkeypatch):
    from app.services.live_risk import swing_desk_tokens

    async def book(_session):  # noqa: ANN001
        return {"positions": [position(token="NSE_EQ|HELD"), position(token="NSE_EQ|GONE", remaining=0)]}

    async def plan(_session):  # noqa: ANN001
        return {"status": "PROPOSED", "lines": [{"token": "NSE_EQ|PLANNED"}]}

    monkeypatch.setattr(sl, "book", book)
    monkeypatch.setattr(sl, "current_plan", plan)
    assert await swing_desk_tokens(None) == {"NSE_EQ|HELD", "NSE_EQ|PLANNED"}


# ---------------------------------------------------------------- the books


def test_buys_average_and_a_closed_trade_nets_its_charges():
    p = position()
    sl.apply_buy(p, 50, Decimal("102"), COSTS)
    assert p["quantity"] == 100 and Decimal(p["entry_price"]) == Decimal("101.0000")
    sl.apply_sale(p, 50, Decimal("110"), COSTS)
    sl.apply_sale(p, 999, Decimal("101"), COSTS)  # never more than is held
    assert p["remaining"] == 0
    gross = Decimal("110") * 50 + Decimal("101") * 50 - Decimal("101") * 100
    charges = (
        COSTS.buy(Decimal("5000"))
        + COSTS.buy(Decimal("5100"))
        + COSTS.sell(Decimal("5500"))
        + COSTS.sell(Decimal("5050"))
    )
    assert sl.net_pnl(p) == gross - charges


def test_overnight_holdings_must_be_at_the_broker_but_todays_buys_need_not_be():
    book = {
        "positions": [
            position(token="T1", symbol="OLD"),
            position(token="T2", symbol="NEW", entry_date=TODAY.isoformat()),
        ]
    }
    assert sl.reconcile(book, {"T1": 50}, TODAY) == []
    assert sl.reconcile(book, {"T1": 49}, TODAY) == ["OLD: desk 50, broker 49"]


def test_the_evening_trails_after_the_half_and_sells_at_the_holding_limit():
    p = position(partial_done=True)
    sl.evening_update(p, TODAY, Decimal("104"), 105.0, None)
    assert p["exit_next_open"] == "trail" and p["holding_days"] == 1
    sl.evening_update(p, TODAY, Decimal("90"), 105.0, None)  # the same evening twice counts once
    assert p["holding_days"] == 1

    q = position(holding_days=11)
    sl.evening_update(q, TODAY, Decimal("104"), 105.0, None)  # no half yet: the trail does not apply
    assert q["exit_next_open"] == "time"

    r = position()
    sl.evening_update(r, TODAY, Decimal("104"), None, "results on 2027-01-07")
    assert r["exit_next_open"] == "results"


def test_drawdown_stops_buys_at_the_limit():
    cfg = sl.SwingLiveSettings()
    book = sl.new_book(Decimal("50000"), TODAY)
    book["peak_equity"] = "60000"
    state = sl.drawdown_state(book, {}, cfg)
    assert state["alert"] and state["halt"]  # 50k is 16.7% below 60k
    assert not sl.drawdown_state(sl.new_book(Decimal("50000"), TODAY), {}, cfg)["halt"]


# ---------------------------------------------------------------- the minute job, with a fake broker


class Sent:
    def __init__(self) -> None:
        self.orders: list[dict] = []
        self.cancelled: list[str] = []
        self.refuse = False

    async def send(self, _session, _adapter, **kw):  # noqa: ANN001, ANN003
        self.orders.append(kw)
        if self.refuse:
            return None, "refused"
        return SimpleNamespace(id=uuid4(), status="ACCEPTED"), "accepted"

    async def cancel(self, _adapter, sub):  # noqa: ANN001
        self.cancelled.append(str(sub.id) if sub else "none")
        return "cancel sent"


@pytest.fixture
def broker(monkeypatch):
    sent = Sent()
    monkeypatch.setattr(sl, "_send_direct", sent.send)
    monkeypatch.setattr(sl, "_cancel", sent.cancel)
    return sent


def run(now: datetime | None = None) -> sl.Tick:
    return sl.Tick(None, None, None, now or datetime(2027, 1, 5, 9, 20, tzinfo=UTC))


def working_sub() -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), status="ACCEPTED", broker_status="OPEN", broker_order_numbers=["1"])


@pytest.mark.asyncio
async def test_every_holding_gets_a_stop_for_its_full_quantity(broker):
    p = position()
    tick = run()
    await tick.protect({"positions": [p]}, {}, {"NSE_EQ|A": Decimal("99")}, sl.SwingLiveSettings(), None)
    [order] = broker.orders
    assert (order["side"], order["order_type"], order["quantity"]) == (SELL, STOP_LIMIT, 50)
    assert order["trigger"] == Decimal("95") and order["price"] == Decimal("92.15")  # 3% below
    assert p["protected_on"] == tick.today.isoformat()


@pytest.mark.asyncio
async def test_a_working_stop_is_not_placed_twice(broker):
    p = position()
    sub = working_sub()
    p["orders"].append({"kind": sl.K_STOP, "id": str(sub.id), "day": "2027-01-05", "at": "", "applied": 0})
    await run().protect({"positions": [p]}, {str(sub.id): sub}, {}, sl.SwingLiveSettings(), None)
    assert broker.orders == []


@pytest.mark.asyncio
async def test_below_the_stop_it_is_sold_not_stopped(broker):
    p = position()
    await run().protect({"positions": [p]}, {}, {"NSE_EQ|A": Decimal("94")}, sl.SwingLiveSettings(), None)
    [order] = broker.orders
    assert order["order_type"] == LIMIT and order["side"] == SELL and p["exit_next_open"] == "stop"


@pytest.mark.asyncio
async def test_a_stop_that_cannot_be_placed_three_times_closes_the_position(broker):
    broker.refuse = True
    p = position()
    for _ in range(sl.STOP_ATTEMPTS):
        await run().protect({"positions": [p]}, {}, {}, sl.SwingLiveSettings(), None)
    assert p["exit_next_open"] == "unprotected"


@pytest.mark.asyncio
async def test_an_exit_at_the_open_cancels_the_stop_first_and_never_sits_beside_it(broker):
    p = position(exit_next_open="time")
    sub = working_sub()
    p["orders"].append({"kind": sl.K_STOP, "id": str(sub.id), "day": "2027-01-05", "at": "", "applied": 0})
    tick = run()
    await tick.exits_at_open(
        {"positions": [p]}, {str(sub.id): sub}, {"NSE_EQ|A": Decimal("103")}, sl.SwingLiveSettings()
    )
    assert broker.cancelled == [str(sub.id)] and broker.orders == []
    await tick.exits_at_open({"positions": [p]}, {}, {"NSE_EQ|A": Decimal("103")}, sl.SwingLiveSettings())
    [order] = broker.orders
    assert order["order_type"] == LIMIT and order["quantity"] == 50 and order["price"] == Decimal("100.94")
    # and protect leaves a position being sold alone
    await tick.protect({"positions": [p]}, {}, {}, sl.SwingLiveSettings(), None)
    assert len(broker.orders) == 1


@pytest.mark.asyncio
async def test_an_unfilled_exit_is_repriced_after_ten_minutes(broker):
    p = position(exit_next_open="trail")
    sub = working_sub()
    at = datetime(2027, 1, 5, 9, 5, tzinfo=UTC).isoformat()
    p["orders"].append({"kind": sl.K_EXIT, "id": str(sub.id), "day": "2027-01-05", "at": at, "applied": 0})
    await run(datetime(2027, 1, 5, 9, 10, tzinfo=UTC)).exits_at_open(
        {"positions": [p]}, {str(sub.id): sub}, {}, sl.SwingLiveSettings()
    )
    assert broker.cancelled == []
    await run(datetime(2027, 1, 5, 9, 16, tzinfo=UTC)).exits_at_open(
        {"positions": [p]}, {str(sub.id): sub}, {}, sl.SwingLiveSettings()
    )
    assert broker.cancelled == [str(sub.id)]


@pytest.mark.asyncio
async def test_at_2r_the_stop_is_cancelled_before_half_is_sold(broker):
    p = position()
    stop = working_sub()
    p["orders"].append({"kind": sl.K_STOP, "id": str(stop.id), "day": "2027-01-05", "at": "", "applied": 0})
    prices = {"NSE_EQ|A": Decimal("110.5")}
    tick = run()
    await tick.take_target({"positions": [p]}, {str(stop.id): stop}, prices, sl.SwingLiveSettings())
    assert broker.cancelled == [str(stop.id)] and broker.orders == [] and p["target_step"] == "CANCEL_STOP"
    # the stop still shows working: no sale yet (never 1.5x the holding)
    await tick.take_target({"positions": [p]}, {str(stop.id): stop}, prices, sl.SwingLiveSettings())
    assert broker.orders == []
    # cancelled: half is sold, and protect stays out of the way meanwhile
    await tick.take_target({"positions": [p]}, {}, prices, sl.SwingLiveSettings())
    [half] = broker.orders
    assert half["quantity"] == 25 and half["order_type"] == LIMIT and p["target_step"] == "SELL_HALF"
    await tick.protect({"positions": [p]}, {}, prices, sl.SwingLiveSettings(), None)
    assert len(broker.orders) == 1


@pytest.mark.asyncio
async def test_after_the_half_fills_the_stop_moves_to_entry():
    p = position(target_step="SELL_HALF")
    sl.apply_sale(p, 25, Decimal("110"), COSTS)
    # what ``sync`` does on a filled half
    p["partial_done"] = True
    p["stop"] = str(max(Decimal(p["stop"]), Decimal(p["entry_price"])))
    assert p["remaining"] == 25 and Decimal(p["stop"]) == Decimal("100")


# ---------------------------------------------------------------- approval, against Postgres


async def _clean() -> None:
    async with SessionLocal() as session:
        await session.execute(
            delete(ApplicationSetting).where(ApplicationSetting.key.in_([sl.PLAN_KEY, sl.BOOK_KEY, sl.SETTINGS_KEY]))
        )
        await session.commit()


def _plan(status: str = sl.PROPOSED, session_day: date = TODAY) -> dict:
    return {
        "id": uuid4().hex,
        "created_on": (session_day - timedelta(days=1)).isoformat(),
        "for_session": session_day.isoformat(),
        "status": status,
        "lines": [line(status=sl.L_PENDING)],
        "warnings": [],
        "refused": [],
    }


@pytest.mark.asyncio
async def test_approval_needs_the_desk_on_the_plan_on_screen_and_the_time_before_925(desk_on):
    await _clean()
    early = datetime(2027, 1, 5, 3, 30, tzinfo=UTC)  # 9:00 AM IST
    late = datetime(2027, 1, 5, 4, 0, tzinfo=UTC)  # 9:30 AM IST
    async with SessionLocal() as session:
        plan = _plan()
        await sl.save_plan(session, plan)
        await session.commit()
        with pytest.raises(ValueError, match="switched off"):
            await sl.approve(session, plan["id"], None, TODAY, now=early)
        await sl._put(session, sl.SETTINGS_KEY, {"enabled": True})
        await session.commit()
        with pytest.raises(ValueError, match="no longer the current"):
            await sl.approve(session, "another", None, TODAY, now=early)
        with pytest.raises(ValueError, match="9:25"):
            await sl.approve(session, plan["id"], None, TODAY, now=late)
        approved = await sl.approve(session, plan["id"], None, TODAY, now=early)
        assert approved["status"] == sl.APPROVED
        rejected = await sl.reject(session, plan["id"], None, "not today")
        assert rejected["status"] == sl.REJECTED
    await _clean()


@pytest.mark.asyncio
async def test_a_plan_with_orders_at_the_broker_cannot_be_rejected():
    await _clean()
    async with SessionLocal() as session:
        plan = _plan(sl.APPROVED)
        plan["lines"][0]["status"] = sl.L_SENT
        await sl.save_plan(session, plan)
        await session.commit()
        with pytest.raises(ValueError, match="already at the broker"):
            await sl.reject(session, plan["id"], None, "")
    await _clean()


def test_the_evening_message_says_nothing_is_sent_without_approval():
    plan = _plan()
    plan["lines"] = [{**line(), "symbol": "AAA", "initial_stop": "95", "risk": "250"}]
    text = sl.evening_message(plan, {"positions": [position()]})
    assert "LIVE" in text and "Approve" in text and "9:25" in text and "Holding AAA" in text
    assert sl.evening_message(None, {"positions": []}) is None


# ---------------------------------------------------------------- the evening, against Postgres


class FakeSeries:
    def __init__(self, closes: list[str]) -> None:
        self.bars = [SimpleNamespace(close=Decimal(c)) for c in closes]
        self.ema20 = [100.0] * len(closes)


def _setup_fn(series, _bench, i):  # noqa: ANN001
    return SwingSetup("live-test", TODAY, Decimal("200"), Decimal("190"), Decimal("220"), 1.0, 12, "ema20", {})


async def _evening(regime_ok: bool = True, next_session: date | None = TODAY + timedelta(days=1)) -> dict | None:
    series = {"NSE_EQ|A": FakeSeries(["101", "104"]), "NSE_EQ|N": FakeSeries(["199", "198"])}
    position_of = {token: {TODAY - timedelta(days=1): 0, TODAY: 1} for token in series}
    async with SessionLocal() as session:
        plan = await sl.run_evening(
            session,
            TODAY,
            next_session=next_session,
            series=series,
            position_of=position_of,
            bench_close={},
            regime_ok=regime_ok,
            sectors={"NSE_EQ|A": "Banks", "NSE_EQ|N": "IT"},
            symbols={"NSE_EQ|A": "AAA", "NSE_EQ|N": "NNN"},
            results_soon={},
            avoid={},
            strategies={"live-test": _setup_fn},
            paper_rules=SwingRules(),
        )
        await session.commit()
    return plan


@pytest.mark.asyncio
async def test_the_evening_manages_holdings_and_plans_only_new_shares(desk_on):
    await _clean()
    async with SessionLocal() as session:
        await sl._put(session, sl.SETTINGS_KEY, {"enabled": True})
        book = sl.new_book(Decimal("50000"), date(2027, 1, 1))
        book["positions"] = [position()]
        await sl.save_book(session, book)
        await session.commit()
    plan = await _evening()
    assert plan["status"] == sl.PROPOSED and plan["for_session"] == "2027-01-06"
    assert [x["symbol"] for x in plan["lines"]] == ["NNN"]  # AAA is held
    assert plan["lines"][0]["quantity"] == 25  # Rs 250 / Rs 10 a share
    async with SessionLocal() as session:
        held = (await sl.book(session))["positions"][0]
    assert held["holding_days"] == 1 and held["last_close"] == "104"

    # NIFTY below its average: no lines, said why; the holding is not counted twice
    closed = await _evening(regime_ok=False)
    assert closed["status"] == sl.CLOSED and not closed["lines"] and "NIFTY" in closed["warnings"][0]
    async with SessionLocal() as session:
        assert (await sl.book(session))["positions"][0]["holding_days"] == 1
        # switched off: holdings are still managed, no plan is made
        await sl._put(session, sl.SETTINGS_KEY, {"enabled": False})
        await session.commit()
    assert await _evening() is None
    await _clean()


@pytest.mark.asyncio
async def test_a_halted_desk_makes_no_plan_and_says_why(desk_on):
    await _clean()
    async with SessionLocal() as session:
        await sl._put(session, sl.SETTINGS_KEY, {"enabled": True})
        book = sl.new_book(Decimal("50000"), date(2027, 1, 1))
        book["halted"] = "Holdings do not reconcile with the broker: AAA: desk 50, broker 0"
        await sl.save_book(session, book)
        await session.commit()
    plan = await _evening()
    assert plan["status"] == sl.CLOSED and not plan["lines"] and "reconcile" in plan["warnings"][0]
    await _clean()
