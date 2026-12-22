"""Pre-live audit of the monthly desk, 22 Dec 2026: money, races and the one-share rehearsal."""

from datetime import date, datetime, time
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.db.models import ApplicationSetting, AuditLog
from app.db.session import SessionLocal
from app.services import portfolio_desk as pd
from app.services import portfolio_live as pl
from app.services import portfolio_manual as pm
from app.services import zerodha_read as zr
from app.services.broker_adapter import BUY, SELL
from app.services.swing_backtest import CostModel
from app.services.trading_calendar import MARKET_TIMEZONE

COSTS = CostModel()
MON, TUE, WED = date(2027, 1, 11), date(2027, 1, 12), date(2027, 1, 13)
MORNING = time(10, 0)


class Calendar:
    def session_for(self, day: date):  # noqa: ANN201
        return object() if day.weekday() < 5 else None


CAL = Calendar()


def line(n: int, side: str, symbol: str, quantity: int, **over) -> dict:  # noqa: ANN003
    return {
        "n": n,
        "side": side,
        "token": f"NSE_EQ|{symbol}",
        "symbol": symbol,
        "quantity": quantity,
        "ref_price": "100",
        "limit_price": "100.50",
        "reason": "entered the top 20",
        "status": "PENDING",
        "filled": 0,
        "average_price": None,
        "applied": 0,
        **over,
    }


def open_plan(lines: list[dict], day: date = MON, **over) -> dict:  # noqa: ANN003
    return {
        "id": "plan-1",
        "created_on": day.isoformat(),
        "created_at": "2027-01-11T03:30:00+00:00",
        "month": "2027-01",
        "variant": "V1_MOM20",
        "mode": pm.MANUAL,
        "status": pm.OPEN,
        "lines": lines,
        "warnings": [],
        "refused": None,
        "sell_limits": {},
        **over,
    }


# ---------------------------------------------------------------- money (pure)


def test_shares_booked_later_are_booked_at_what_they_cost_not_the_days_average():
    book = pl.new_book(Decimal("100000"), MON)
    plan = open_plan([line(1, BUY, "ABC", 10, filled=5, average_price="100")])
    pl.apply_fills(book, plan, COSTS, MON)
    plan["lines"][0].update(filled=10, average_price="105")  # the last five cost 110 each
    pl.apply_fills(book, plan, COSTS, MON)
    spent = sum(Decimal(lot["price"]) * lot["quantity"] for lot in book["lots"])
    assert spent == Decimal("1050")
    assert Decimal(book["lots"][1]["price"]) == Decimal("110")
    charges = COSTS.buy(Decimal("500")) + COSTS.buy(Decimal("550"))
    assert abs(Decimal(book["cash"]) - (Decimal("100000") - 1050 - charges)) <= Decimal("0.02")


def test_a_price_changed_after_booking_is_said_and_not_shown_as_booked():
    plan = open_plan([line(1, BUY, "ABC", 5, filled=5, applied=5, average_price="100.00")])
    assert pm.apply_reading(plan, [{"n": 1, "filled": 5, "average_price": "101"}]) == []
    assert plan["lines"][0]["average_price"] == "100.00"
    assert "already booked at 100.00" in plan["warnings"][0]


def test_sale_money_stays_blocked_until_the_second_trading_day():
    book = pl.new_book(Decimal("100000"), MON)
    book["lots"] = [{"token": "NSE_EQ|ABC", "symbol": "ABC", "quantity": 100, "buy_date": "2026-06-01", "price": "100"}]
    plan = open_plan([line(1, SELL, "ABC", 100, filled=100, average_price="100")])
    booked = pm.book_confirmed(book, plan, COSTS, MON, pm.NRI_TDS)
    blocked = Decimal("10000") * pm.PROVISIONAL_TDS - Decimal(booked["tds"])
    assert pm.still_blocked(book, CAL, MON) == pm.still_blocked(book, CAL, TUE) == blocked
    assert pm.still_blocked(book, CAL, WED) == 0
    friday = {"blocked_sales": [{"date": "2027-01-15", "amount": "10"}]}
    assert pm.still_blocked(friday, CAL, date(2027, 1, 18)) == 10  # the weekend does not count
    assert pm.still_blocked(friday, CAL, date(2027, 1, 19)) == 0


def test_a_plan_does_not_spend_blocked_money():
    ranking = pd.rank("V1_MOM20", [pd.Score(f"NSE_EQ|T{i:03d}", f"S{i:03d}", 1.0 - i / 100, 0.01) for i in range(50)])
    refs = {s.token: Decimal("100") for s in ranking}
    base = {
        "variant": "V1_MOM20",
        "ranking": ranking,
        "lots": [],
        "refs": refs,
        "signal_closes": dict(refs),
        "symbols": {s.token: s.symbol for s in ranking},
        "cash": Decimal("100000"),
        "capital": Decimal("100000"),
        "peak_value": Decimal("100000"),
        "band": Decimal("0.005"),
        "broker_holdings": {},
    }
    plan = pl.build_plan(pl.PlanInputs(**base, held_back=Decimal("40000")), COSTS)
    spend = sum(Decimal(x["limit_price"]) * x["quantity"] for x in plan["lines"])
    assert 0 < spend <= Decimal("60000")
    assert Decimal(plan["value"]) == Decimal("100000")  # blocked is still the desk's
    assert any("still blocked" in w for w in plan["warnings"])


def test_an_entry_and_its_top_up_are_one_order_to_place():
    lines = [line(1, SELL, "OLD", 5), line(2, BUY, "ABC", 6), line(3, BUY, "DEF", 2), line(4, BUY, "ABC", 1)]
    merged = pm.merge_buys(lines)
    assert [(x["n"], x["symbol"], x["quantity"]) for x in merged] == [(1, "OLD", 5), (2, "ABC", 7), (3, "DEF", 2)]


def test_the_reason_no_plan_is_due_is_the_real_one():
    book = pl.new_book(Decimal("1"), date(2026, 12, 28))
    assert "not come yet" in pl.not_due_reason(book, CAL, date(2027, 1, 5), 10)
    assert pl.not_due_reason(book, CAL, MON, 10) is None
    late = pl.new_book(Decimal("1"), TUE)
    assert "begins next month" in pl.not_due_reason(late, CAL, TUE, 10)
    assert pl.next_plan_day(None, CAL, date(2026, 12, 22), 10) == MON
    assert pl.next_plan_day(None, CAL, TUE, 10) == date(2027, 2, 10)
    assert pl.next_plan_day(None, CAL, date(2026, 12, 22), 5) == date(2027, 1, 5)
    assert pl.next_plan_day(None, SimpleNamespace(session_for=lambda _d: None), MON, 10) is None


async def test_a_year_with_a_handful_of_holidays_is_refused():
    from app.api.routes.portfolio import CalendarOverridesRequest, save_calendar

    body = CalendarOverridesRequest(
        confirmed_years=[2027], holidays=[{"day": "2027-01-26"}], reason="only Republic Day typed"
    )
    with pytest.raises(HTTPException, match="whole circular"):
        await save_calendar(body, None, None)


# ---------------------------------------------------------------- against Postgres


async def _clear() -> None:
    async with SessionLocal() as session:
        keys = (pl.PLAN_KEY, pl.BOOK_KEY, pl.SETTINGS_KEY)
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key.in_(keys)))
        await session.commit()


@pytest.fixture
async def desk(monkeypatch):  # noqa: ANN001
    """A clean manual desk, a fake market of 100-rupee shares, a fake Zerodha, and captured messages."""
    await _clear()
    async with SessionLocal() as session:
        await pl._put(session, pl.SETTINGS_KEY, {"enabled": True, "capital": 100000, "plan_from_day": 10})
        await session.commit()
    state = SimpleNamespace(sent=[], trades=[], holdings=[], during=None, last=None)
    state.settings = SimpleNamespace(
        application_mode="PAPER", live_trading_enabled=False, upstox_nifty_benchmark_key="NSE_INDEX|X"
    )

    async def telegram(_settings, text):  # noqa: ANN001
        state.sent.append(text)

    class Reader:
        async def trades(self):  # noqa: ANN201
            if state.during:
                await state.during()
            return state.trades

        async def holdings(self):  # noqa: ANN201
            return state.holdings

    async def connect(_settings):  # noqa: ANN001
        return Reader()

    async def same(value):  # noqa: ANN001
        return value

    async def load_market(_session, _index, _members, _since, until):  # noqa: ANN001
        last = state.last or until
        while last.weekday() > 4:
            last = date.fromordinal(last.toordinal() - 1)
        return SimpleNamespace(
            index_days=[last],
            symbols={f"NSE_EQ|T{i:03d}": f"S{i:03d}" for i in range(200)},
            members_on=lambda _d: 200,
            scores=lambda _d: [pd.Score(f"NSE_EQ|T{i:03d}", f"S{i:03d}", 1 - i / 100, 0.01) for i in range(200)],
            close_on_or_before=lambda t, _d: (Decimal(100 + int(t[-3:])), last),
        )

    monkeypatch.setattr(pm, "_send", telegram)
    monkeypatch.setattr(zr.KiteReader, "connect", staticmethod(connect))
    monkeypatch.setattr("app.services.credential_store.effective_settings", same)
    monkeypatch.setattr("app.services.portfolio_runner.load_market", load_market)
    monkeypatch.setattr("app.services.swing_universe.nifty200", lambda: [])
    yield state
    await _clear()


async def test_replan_works_before_any_book_or_plan_exists(desk):
    async with SessionLocal() as session:
        with pytest.raises(ValueError, match="too late"):
            await pm.replan(session, desk.settings, CAL, MON, skip_broker_check=False, user_id=None, clock=time(20, 0))
        plan = await pm.replan(session, desk.settings, CAL, MON, skip_broker_check=False, user_id=None, clock=MORNING)
    assert plan["status"] == pm.OPEN and len(plan["lines"]) == 20
    assert len({x["token"] for x in plan["lines"]}) == 20


async def test_a_reading_that_finishes_after_a_confirm_does_not_undo_it(desk):
    desk.trades = [
        {"tradingsymbol": "ABC", "exchange": "NSE", "transaction_type": "BUY", "quantity": 5, "average_price": 100}
    ]
    async with SessionLocal() as session:
        await pl._put(session, pl.BOOK_KEY, pl.new_book(Decimal("100000"), MON))
        await pl.save_plan(session, open_plan([line(1, BUY, "ABC", 5)]))
        await session.commit()
    edits = [{"n": 1, "filled": 5, "average_price": "100"}]

    async def confirm_meanwhile() -> None:
        async with SessionLocal() as other:
            await pm.confirm(other, "plan-1", edits, None, MON)

    desk.during = confirm_meanwhile
    async with SessionLocal() as session:
        await pm.read_from_kite(session, desk.settings, "plan-1", MON)
    async with SessionLocal() as session:
        await pm.confirm(session, "plan-1", edits, None, MON)
    async with SessionLocal() as session:
        book = await pl.book(session)
    assert sum(lot["quantity"] for lot in book["lots"]) == 5  # not 10


async def test_a_later_plan_day_refuses_yesterdays_missing_candles(desk):
    desk.last = date(2027, 1, 8)
    async with SessionLocal() as session:
        await pl._put(session, pl.BOOK_KEY, pl.new_book(Decimal("100000"), date(2026, 12, 28)))
        plan = await pl.propose(session, desk.settings, CAL, TUE)
        await session.rollback()
    assert plan["status"] == pl.REJECTED and "stale" in plan["refused"]


async def test_the_fifth_unfilled_day_ends_the_month_and_says_so(desk):
    async with SessionLocal() as session:
        book = pl.new_book(Decimal("100000"), MON)
        book["months"]["2027-01"] = {"attempts": pl.MAX_ATTEMPTS}
        await pl._put(session, pl.BOOK_KEY, book)
        await pl.save_plan(session, open_plan([line(1, BUY, "ABC", 5)]))
        await session.commit()
        plan = await pm.close_day(session, "plan-1", False, None, "did not fill")
        assert (await pl.book(session))["months"]["2027-01"]["done"] == "GAVE_UP"
    assert any("next month" in w for w in plan["warnings"])


async def test_a_charge_is_a_cost_and_a_withdrawal_is_not_a_drawdown(desk):
    async with SessionLocal() as session:
        await pl._put(session, pl.BOOK_KEY, {**pl.new_book(Decimal("100000"), MON), "last_value": "100000"})
        await session.commit()
        book = await pl.adjust_cash(session, MON, Decimal("-50"), "contract note charges", None, "CORRECTION")
        assert (book["cash"], book.get("withdrawn"), book["contributed"]) == ("99950.00", None, "100000")
        book = await pl.adjust_cash(session, MON, Decimal("-40000"), "moved to savings", None)
    assert book["withdrawn"] == "40000.00" and Decimal(book["peak_value"]) == Decimal("60000")


async def test_a_rehearsal_buys_one_share_sells_it_and_leaves_an_empty_desk(desk, monkeypatch):
    async def candles(_session, _token, **_kw):  # noqa: ANN001, ANN003
        return [SimpleNamespace(close=Decimal("100"))]

    monkeypatch.setattr("app.services.swing_data.load_daily", candles)
    day1, day2 = date(2026, 12, 23), date(2026, 12, 24)
    async with SessionLocal() as session:
        plan = await pm.rehearse(session, desk.settings, CAL, day1, None, MORNING)
        assert [(x["side"], x["symbol"], x["quantity"]) for x in plan["lines"]] == [(BUY, "S000", 1)]
        assert plan["status"] == pm.OPEN and "REHEARSAL" in desk.sent[-1]
        await pm.confirm(session, plan["id"], [{"n": 1, "filled": 1, "average_price": "100.2"}], None, day1)
        await pm.close_day(session, plan["id"], False, None, "bought")
        with pytest.raises(ValueError, match="next trading day"):
            await pm.rehearse(session, desk.settings, CAL, day1, None, MORNING)
        with pytest.raises(ValueError, match="still holds"):
            await pm.clear_rehearsal(session, None, "rehearsal finished")
    async with SessionLocal() as session:
        with pytest.raises(ValueError, match="Zerodha shows 0"):
            await pm.rehearse(session, desk.settings, CAL, day2, None, MORNING)
    desk.holdings = [{"isin": "T000", "quantity": 0, "t1_quantity": 1}]
    async with SessionLocal() as session:
        plan = await pm.rehearse(session, desk.settings, CAL, day2, None, MORNING)
        assert [(x["side"], x["quantity"]) for x in plan["lines"]] == [(SELL, 1)]
        await pm.confirm(session, plan["id"], [{"n": 1, "filled": 1, "average_price": "101"}], None, day2)
        await pm.close_day(session, plan["id"], False, None, "sold")
        # Until it is cleared, the real month cannot be planned on this book, and it says so once.
        refused = await pl.propose(session, desk.settings, CAL, MON)
        assert "rehearsal" in refused["refused"]
        await session.rollback()
    at = lambda m: datetime(2027, 1, 11, 9, m, tzinfo=MARKET_TIMEZONE)  # noqa: E731
    assert await pl.tick(desk.settings, CAL, at(0)) == "rehearsal"
    assert await pl.tick(desk.settings, CAL, at(2)) == "idle"
    async with SessionLocal() as session:
        await pm.clear_rehearsal(session, None, "rehearsal finished")
        assert await pl.book(session) is None and await pl.current_plan(session) is None
        kept = await session.scalar(
            select(AuditLog).where(AuditLog.event_type == "portfolio_live.rehearsal_cleared").limit(1)
        )
        assert kept.metadata_json["book"]["rehearsal"] is True
        with pytest.raises(ValueError, match="no rehearsal"):
            await pm.clear_rehearsal(session, None, "rehearsal finished")
        real = await pm.replan(session, desk.settings, CAL, MON, skip_broker_check=False, user_id=None, clock=MORNING)
        book = await pl.book(session)
    assert len(real["lines"]) == 20 and book["cash"] == "100000.0" and book["first_month"] == "2027-01"


async def test_a_desk_switched_on_and_off_again_can_still_be_rehearsed(desk):
    """22 Dec 2026: a minute with the desk on left an empty book, and the rehearsal was gone."""
    async with SessionLocal() as session:
        await pl._put(session, pl.BOOK_KEY, pl.new_book(Decimal("100000"), MON))
        await session.commit()
        plan = await pm.rehearse(session, desk.settings, CAL, MON, None, MORNING)
        assert plan["rehearsal"] is True
        assert (await pl.book(session))["rehearsal"] is True


def test_a_book_with_anything_in_it_is_not_unused():
    fresh = pl.new_book(Decimal("100000.0"), MON)
    assert pl.book_unused(fresh)
    for change in (
        {"cash": "99999"},
        {"months": {"2027-01": {"attempts": 1}}},
        {"lots": [{"token": "T", "symbol": "X", "quantity": 1, "buy_date": "2027-01-11", "price": "10"}]},
        {"cash_adjustments": [{"amount": "0"}]},
        {"first_month": "2027-01"},
        {"rehearsal": True},
    ):
        assert not pl.book_unused({**fresh, **change}), change


async def test_a_real_book_cannot_be_rehearsed_on_or_cleared(desk):
    async with SessionLocal() as session:
        await pl._put(session, pl.BOOK_KEY, {**pl.new_book(Decimal("100000"), MON), "first_month": "2027-01"})
        await session.commit()
        with pytest.raises(ValueError, match="real book"):
            await pm.rehearse(session, desk.settings, CAL, MON, None, MORNING)
        with pytest.raises(ValueError, match="never removed"):
            await pm.clear_rehearsal(session, None, "clear it please", True)


async def test_the_evening_reminder_asks_for_a_morning_login(desk):
    now = datetime(2027, 1, 10, 19, 30, tzinfo=MARKET_TIMEZONE)
    assert await pm.remind(desk.settings, CAL, now) == "reminded"
    assert "between 6:00 and 9:00 AM" in desk.sent[-1]


def test_the_sale_day_reserve_is_what_zerodha_holds_that_day():
    """Zerodha frees 75% of a Non-PIS sale on the day itself, less than the 76.08% left after provisional TDS."""
    import inspect

    from app.services import portfolio_live as pl
    from app.services import portfolio_manual as pm

    assert pm.SALE_DAY_HELD == Decimal("0.25")
    assert pm.SALE_DAY_HELD > pm.PROVISIONAL_TDS
    assert "sale_reserve=pm.SALE_DAY_HELD" in inspect.getsource(pl.propose)
