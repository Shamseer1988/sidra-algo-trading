"""The live portfolio desk: plan rules, the gate's admission, booking fills, approval."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.db.models import ApplicationSetting, AuditLog, LiveOrderSubmission
from app.db.session import SessionLocal
from app.services import portfolio_desk as pd
from app.services import portfolio_live as pl
from app.services.broker_adapter import BUY, SELL
from app.services.swing_backtest import CostModel

COSTS = CostModel()
CAP = Decimal("500000")


def scores(n: int = 50) -> list[pd.Score]:
    return [pd.Score(f"NSE_EQ|T{i:03d}", f"S{i:03d}", 1.0 - i / 100, 0.01) for i in range(n)]


def inputs(**over) -> pl.PlanInputs:
    ranking = pd.rank("V1_MOM20", scores())
    refs = {s.token: Decimal("100") for s in ranking}
    base = {
        "variant": "V1_MOM20",
        "ranking": ranking,
        "lots": [],
        "refs": refs,
        "signal_closes": dict(refs),
        "symbols": {s.token: s.symbol for s in ranking},
        "cash": CAP,
        "capital": CAP,
        "peak_value": CAP,
        "band": Decimal("0.005"),
        "broker_holdings": {},
    }
    base.update(over)
    return pl.PlanInputs(**base)


def test_a_first_plan_buys_twenty_inside_cash_and_the_ten_percent_cap():
    plan = pl.build_plan(inputs(), COSTS)
    buys = [line for line in plan["lines"] if line["side"] == BUY]
    assert plan["refused"] is None and len({line["token"] for line in buys}) == pd.N_HOLD  # plus any top-ups
    assert all(Decimal(line["limit_price"]) == Decimal("100.50") for line in buys)
    spend = sum(Decimal(line["limit_price"]) * line["quantity"] for line in buys)
    assert spend <= CAP
    assert all(Decimal(line["limit_price"]) * line["quantity"] <= CAP * Decimal("0.10") for line in buys)


def test_it_sells_only_its_own_shares_in_orders_of_at_most_ten_percent():
    out = "NSE_EQ|T049"  # ranked 50th: outside the top 40
    lots = [{"token": out, "symbol": "S049", "quantity": 1000, "buy_date": "2027-01-01", "price": "90"}]
    plan = pl.build_plan(inputs(lots=lots, cash=Decimal("400000"), broker_holdings={out: 1000}), COSTS)
    sells = [line for line in plan["lines"] if line["side"] == SELL]
    assert {line["token"] for line in sells} == {out}
    assert sum(line["quantity"] for line in sells) == 1000
    assert all(Decimal(line["limit_price"]) * line["quantity"] <= CAP * Decimal("0.10") for line in sells)
    assert len(sells) == 2


def test_holdings_that_do_not_reconcile_refuse_the_whole_plan():
    lots = [{"token": "NSE_EQ|T000", "symbol": "S000", "quantity": 100, "buy_date": "2027-01-01", "price": "90"}]
    plan = pl.build_plan(inputs(lots=lots, broker_holdings={"NSE_EQ|T000": 60}), COSTS)
    assert "do not reconcile" in plan["refused"] and plan["lines"] == []


def test_the_desk_breaker_alerts_at_15_and_stops_buys_at_40_for_v1():
    alert = pl.build_plan(inputs(cash=Decimal("400000"), peak_value=Decimal("500000")), COSTS)
    assert any("20.0% below its peak" in w for w in alert["warnings"])
    assert any(line["side"] == BUY for line in alert["lines"])

    halted = pl.build_plan(inputs(cash=Decimal("290000"), peak_value=Decimal("500000")), COSTS)
    assert halted["buys_halted"] is True
    assert not [line for line in halted["lines"] if line["side"] == BUY]


def test_v2_stops_buys_earlier_at_25():
    plan = pl.build_plan(inputs(variant="V2_MOMLV20", cash=Decimal("370000"), peak_value=CAP), COSTS)
    assert plan["buys_halted"] is True


class Calendar:
    def session_for(self, day: date):  # noqa: ANN201
        return object() if day.weekday() < 5 and day != date(2027, 1, 26) else None


def test_the_month_is_due_from_its_first_trading_day_until_done():
    book = pl.new_book(CAP, date(2026, 12, 28))
    assert pl.month_due(book, Calendar(), date(2027, 1, 1))
    book["months"]["2027-01"] = {"attempts": 1, "done": "FILLED"}
    assert not pl.month_due(book, Calendar(), date(2027, 1, 4))
    book["months"]["2027-02"] = {"attempts": pl.MAX_ATTEMPTS}
    assert not pl.month_due(book, Calendar(), date(2027, 2, 8))


def test_a_desk_switched_on_mid_month_starts_next_month():
    book = pl.new_book(CAP, date(2027, 1, 13))
    assert not pl.month_due(book, Calendar(), date(2027, 1, 14))
    assert pl.month_due(book, Calendar(), date(2027, 2, 1))


def _plan(status: str, line_status: str, today: date) -> dict:
    return {
        "id": uuid4().hex,
        "created_on": today.isoformat(),
        "status": status,
        "month": "2027-01",
        "lines": [
            {"n": 1, "side": BUY, "token": "NSE_EQ|T001", "quantity": 10, "status": line_status, "symbol": "S001"}
        ],
    }


def _order(**over) -> SimpleNamespace:
    base = {
        "instrument_token": "NSE_EQ|T001",
        "side": BUY,
        "quantity": 10,
        "order_type": "LIMIT",
        "product": "DELIVERY",
    }
    base.update(over)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "line_status", "order", "admitted"),
    [
        ("SENDING", "SENDING", {}, True),
        ("APPROVED", "PENDING", {}, False),  # not the line being sent now
        ("PROPOSED", "SENDING", {}, False),  # not approved
        ("SENDING", "SENDING", {"quantity": 11}, False),
        ("SENDING", "SENDING", {"side": SELL}, False),
        ("SENDING", "SENDING", {"order_type": "MARKET"}, False),
        ("SENDING", "SENDING", {"product": "INTRADAY"}, False),
    ],
)
async def test_the_gate_admits_only_the_approved_line_being_sent(monkeypatch, status, line_status, order, admitted):
    today = date(2027, 1, 4)
    plan = _plan(status, line_status, today)

    async def current(_session):  # noqa: ANN001
        return plan

    monkeypatch.setattr(pl, "current_plan", current)
    monkeypatch.setattr("app.services.trade_counter.current_session_date", lambda: today)
    ok, _ = await pl.plan_line_check(None, _order(**order))
    assert ok is admitted


@pytest.mark.asyncio
async def test_yesterdays_approval_does_not_admit_todays_order(monkeypatch):
    plan = _plan("SENDING", "SENDING", date(2027, 1, 4))

    async def current(_session):  # noqa: ANN001
        return plan

    monkeypatch.setattr(pl, "current_plan", current)
    monkeypatch.setattr("app.services.trade_counter.current_session_date", lambda: date(2027, 1, 5))
    ok, why = await pl.plan_line_check(None, _order())
    assert not ok and "earlier day" in why


def test_fills_are_booked_once_and_sells_take_the_oldest_lots_first():
    book = pl.new_book(CAP, date(2027, 1, 1))
    book["lots"] = [
        {"token": "A", "symbol": "A", "quantity": 30, "buy_date": "2027-01-01", "price": "100"},
        {"token": "A", "symbol": "A", "quantity": 30, "buy_date": "2027-02-01", "price": "110"},
    ]
    plan = {
        "lines": [
            {
                "side": SELL,
                "token": "A",
                "symbol": "A",
                "quantity": 40,
                "filled": 40,
                "average_price": "120",
                "applied": 0,
            },
            {
                "side": BUY,
                "token": "B",
                "symbol": "B",
                "quantity": 10,
                "filled": 6,
                "average_price": "50",
                "applied": 0,
            },
        ]
    }
    pl.apply_fills(book, plan, COSTS, date(2027, 3, 1))
    cash_once = Decimal(book["cash"])
    assert [(lot["token"], lot["quantity"], lot["buy_date"]) for lot in book["lots"]] == [
        ("A", 20, "2027-02-01"),
        ("B", 6, "2027-03-01"),
    ]
    assert cash_once == (
        CAP + Decimal("4800") - COSTS.sell(Decimal("4800")) - Decimal("300") - COSTS.buy(Decimal("300"))
    ).quantize(pl.PAISA)
    pl.apply_fills(book, plan, COSTS, date(2027, 3, 1))  # nothing new: nothing changes
    assert Decimal(book["cash"]) == cash_once and len(book["lots"]) == 2
    plan["lines"][1]["filled"] = 10  # the rest of the buy filled after the cancel was sent
    pl.apply_fills(book, plan, COSTS, date(2027, 3, 1))
    assert sum(lot["quantity"] for lot in book["lots"] if lot["token"] == "B") == 10


# ---------------------------------------------------------------- against Postgres


async def _clean_db() -> None:
    async with SessionLocal() as session:
        await session.execute(
            delete(ApplicationSetting).where(ApplicationSetting.key.in_([pl.PLAN_KEY, pl.BOOK_KEY, pl.SETTINGS_KEY]))
        )
        await session.execute(delete(LiveOrderSubmission).where(LiveOrderSubmission.client_order_id.like("pfl-%")))
        await session.commit()


@pytest.mark.asyncio
async def test_approve_takes_only_the_plan_on_screen_and_reject_skips_the_month():
    await _clean_db()
    today = date(2027, 1, 4)
    async with SessionLocal() as session:
        await pl._put(session, pl.BOOK_KEY, pl.new_book(CAP, date(2026, 12, 28)))
        plan = _plan("PROPOSED", "PENDING", today)
        await pl.save_plan(session, plan)
        await session.commit()

        with pytest.raises(ValueError):
            await pl.approve(session, "not-this-one", None, today)
        with pytest.raises(ValueError):
            await pl.approve(session, plan["id"], None, today + timedelta(days=1))
        approved = await pl.approve(session, plan["id"], None, today)
        assert approved["status"] == pl.APPROVED
        logged = await session.scalar(
            select(AuditLog)
            .where(AuditLog.event_type == "portfolio_live.approved")
            .order_by(AuditLog.created_at.desc())
        )
        assert logged is not None and logged.metadata_json["plan_id"] == plan["id"]

        other = _plan("PROPOSED", "PENDING", today)
        await pl.save_plan(session, other)
        await session.commit()
        await pl.reject(session, other["id"], None, "market too uncertain this month")
        assert (await pl.book(session))["months"]["2027-01"]["done"] == "SKIPPED"
    await _clean_db()


@pytest.mark.asyncio
async def test_the_intraday_exits_leave_a_portfolio_position_alone():
    """A portfolio order has no paper signal; the exit manager must still see whose position it is."""
    from app.services.live_exit_manager import HeldByAnotherDesk, _signal_for
    from app.services.trade_counter import session_bounds_utc

    await _clean_db()
    token = "NSE_EQ|INE0PFL00001"
    day = date(2031, 3, 7)
    async with SessionLocal() as session:
        session.add(
            LiveOrderSubmission(
                client_order_id=f"pfl-{uuid4().hex[:20]}",
                broker="UPSTOX",
                exchange="NSE_EQ",
                trading_symbol=token,
                product="D",
                price_type="LIMIT",
                transaction_type="BUY",
                quantity=5,
                status="ACCEPTED",
                desk="SWING",
                created_at=datetime(2031, 3, 7, 4, 30, tzinfo=UTC),
                request_snapshot={"canonical": {"instrumentToken": token}},
            )
        )
        await session.commit()
        position = SimpleNamespace(identifies=lambda t, s: t == token)
        start, end = session_bounds_utc(day)
        with pytest.raises(HeldByAnotherDesk):
            await _signal_for(session, position, start, end)
    await _clean_db()


@pytest.mark.asyncio
async def test_a_portfolio_order_marks_its_share_as_the_swing_desks():
    """No planned risk (no stop), still the swing desk's share for the intraday limits."""
    from app.services.live_risk import other_desk_tokens

    await _clean_db()
    token = "NSE_EQ|INE0PFL00002"
    async with SessionLocal() as session:
        session.add(
            LiveOrderSubmission(
                client_order_id=f"pfl-{uuid4().hex[:20]}",
                broker="UPSTOX",
                exchange="NSE_EQ",
                trading_symbol=token,
                product="D",
                price_type="LIMIT",
                transaction_type="SELL",
                quantity=5,
                status="ACCEPTED",
                desk="SWING",
                created_at=datetime(2031, 3, 7, 4, 30, tzinfo=UTC),
                request_snapshot={"canonical": {"instrumentToken": token}},
            )
        )
        await session.commit()
        assert token in await other_desk_tokens(session, date(2031, 3, 7))
    await _clean_db()
