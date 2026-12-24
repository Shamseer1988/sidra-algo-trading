"""The Manual Desk, Phase 3: tickets, paper orders and holdings.

The claims that matter: nothing is bought without an approval inside every limit;
an order is never decided by prices already seen; the worse case comes first; a
stop is never moved down; and a run may be repeated without changing anything.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete, select

from app.api.routes import manual_desk as routes
from app.core.config import get_settings
from app.db.models import (
    ApplicationSetting,
    AuditLog,
    CorporateEvent,
    ManualBrief,
    ManualFill,
    ManualIdea,
    ManualNews,
    ManualOrder,
    ManualPosition,
    MarketCandle,
)
from app.db.session import SessionLocal
from app.services.manual_desk import config, history, nse, paper, tickets, universe
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from app.services.trading_calendar import TradingCalendar

TOKENS = [f"NSE_EQ|INE000MANPP{n}" for n in range(4)]
SHARES = [
    universe.Share(token, f"PAPER{n}", f"Paper {n}", "Realty" if n < 3 else "Power") for n, token in enumerate(TOKENS)
]
SUN = date(2026, 12, 6)
MON, TUE, WED, THU, FRI = (SUN + timedelta(days=n) for n in range(1, 6))
CALENDAR = TradingCalendar(confirmed_years={2026}, holiday_labels={date(2026, 1, 26): "Republic Day"})
SETTINGS = get_settings()


def at(day: date, hour: int = 19, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MARKET_TIMEZONE)


def bar(day: date, open_: float, high: float, low: float, close: float, token: str = TOKENS[0]) -> CompletedCandle:
    prices = [Decimal(str(value)) for value in (open_, high, low, close)]
    return CompletedCandle(token, 86400, at(day, 9, 15), at(day, 15, 30), *prices, volume=2_000_000, tick_count=1)


@pytest.fixture
async def desk(monkeypatch):
    async def clear() -> None:
        async with SessionLocal() as session:
            for model in (ManualFill, ManualOrder, ManualPosition, ManualIdea, ManualBrief, ManualNews):
                await session.execute(delete(model))
            keys = (config.SETTINGS_KEY, paper.STATE_KEY)
            await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key.in_(keys)))
            await session.execute(delete(MarketCandle).where(MarketCandle.instrument_token.in_(TOKENS)))
            await session.execute(delete(CorporateEvent).where(CorporateEvent.instrument_token.in_(TOKENS)))
            await session.commit()

    async def shares(session, settings, desk):  # noqa: ANN001, ARG001
        return SHARES

    async def calendar(settings, fallback=None):  # noqa: ANN001, ARG001
        return CALENDAR

    async def last_price(token, now):  # noqa: ANN001, ARG001
        return None

    monkeypatch.setattr(universe, "shares", shares)
    monkeypatch.setattr(universe, "describe", lambda token, *_: SHARES[TOKENS.index(token)])
    monkeypatch.setattr(history, "runtime_calendar", calendar)
    monkeypatch.setattr(tickets, "runtime_calendar", calendar)
    monkeypatch.setattr(history, "last_price", last_price)
    await clear()
    await configure()
    async with SessionLocal() as session:
        session.add(
            ManualBrief(
                kind="DAILY",
                session_date=SUN,
                status="DONE",
                started_at=at(SUN),
                facts={"market": {"stance": "STRONG"}},
            )
        )
        await session.commit()
    yield
    await clear()


async def configure(**changes) -> None:  # noqa: ANN003
    value = config.ManualDeskSettings(**{"enabled": True, **changes}).model_dump()
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, config.SETTINGS_KEY)
        if row:
            row.value = value
        else:
            session.add(ApplicationSetting(key=config.SETTINGS_KEY, value=value))
        await session.commit()


async def store(*bars: CompletedCandle) -> None:
    names = ("instrument_token", "timeframe_seconds", "session_date", "opened_at", "closed_at")
    names += ("open", "high", "low", "close", "volume", "tick_count")
    async with SessionLocal() as session:
        session.add_all(MarketCandle(**{name: getattr(row, name) for name in names}) for row in bars)
        await session.commit()


async def past(token: str = TOKENS[0], close: float = 100) -> None:
    """A quiet year up to Sunday: every day's range is 4, so 1 ATR is 4."""
    days = [SUN - timedelta(days=n) for n in range(259, -1, -1)]
    await store(*[bar(day, close, close + 2, close - 2, close, token) for day in days])


def form(**changes) -> tickets.Ticket:  # noqa: ANN003
    value = {"symbol": "PAPER0", "order_type": "MARKET", "stop": "92", "target": "120", "quantity": 400}
    return tickets.Ticket(**{**value, **changes})


async def place(now: datetime | None = None, **changes):  # noqa: ANN003, ANN201
    async with SessionLocal() as session:
        order = await tickets.approve(session, SETTINGS, form(**changes), None, now or at(SUN))
        await session.commit()
        return order.id


async def look(now: datetime | None = None, **changes) -> dict:  # noqa: ANN003
    async with SessionLocal() as session:
        return await tickets.review(session, SETTINGS, form(**changes), now or at(SUN))


async def play(day: date, *bars: CompletedCandle) -> None:
    await store(*bars)
    async with SessionLocal() as session:
        await paper.play(session, day)
        await session.commit()


async def only(model):  # noqa: ANN001, ANN201
    async with SessionLocal() as session:
        return (await session.scalars(select(model))).one()


async def act(work, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN201
    async with SessionLocal() as session:
        result = await work(session, *args, **kwargs)
        await session.commit()
        return result


# --- the ticket --------------------------------------------------------------------------


async def test_the_form_shows_the_rupees_and_the_size_the_limits_allow(desk):
    await past()
    found = await look()
    assert (found["entry"], found["amount"], found["risk"], found["capital_percent"]) == (100, 40_000, 3200, 8)
    assert found["suggested"] == 468  # Rs 3,750 over Rs 8
    assert found["blocks"] == [] and all(row["ok"] for row in found["checks"])
    assert found["charges"] > 0 and 2.4 < found["reward"] < 2.5
    assert (found["first_session"], found["expires_on"]) == (MON, FRI)
    async with SessionLocal() as session:
        assert (await session.scalars(select(ManualOrder))).all() == []


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"quantity": 469}, "Risk on this trade is over"),
        ({"stop": "99", "quantity": 1001}, "Money in this share is over"),
        ({"order_type": "TRIGGER", "price": "99"}, "A trigger must be above"),
        ({"order_type": "LIMIT", "price": "101"}, "A limit must be below"),
        ({"stop": "100"}, "below the entry"),
        ({"target": "100"}, "above the entry"),
        ({"order_type": "LIMIT"}, "Give the entry price"),
        ({"symbol": "NOTOURS"}, "not one of the shares"),
        ({"symbol": "PAPER1"}, "less than a year"),
    ],
)
async def test_an_order_outside_a_limit_is_not_stored(desk, changes, words):
    await past()
    with pytest.raises(tickets.DeskError, match=words):
        await place(**changes)
    async with SessionLocal() as session:
        assert (await session.scalars(select(ManualOrder))).all() == []


async def test_orders_that_wait_count_against_every_shared_limit(desk):
    for token in TOKENS:
        await past(token)
    narrow = {"stop": "98", "target": "110"}
    await place(quantity=1000, **narrow)  # Rs 1,00,000 in Realty, risk Rs 2,000
    second = await look(symbol="PAPER1", quantity=501, **narrow)
    assert [row["id"] for row in second["checks"] if not row["ok"]] == ["sector"]
    assert second["suggested"] == 500
    assert (await look(symbol="PAPER3", quantity=501, **narrow))["blocks"] == []
    assert "already held or ordered" in " ".join((await look())["blocks"])
    await configure(max_positions=1)
    assert "the most is 1" in " ".join((await look(symbol="PAPER3"))["blocks"])
    await configure(max_open_risk_percent=0.8)
    assert "Risk open in all" in " ".join((await look(symbol="PAPER3"))["blocks"])
    await configure(invested_strong_percent=20, invested_range_percent=20)
    assert "Money invested in all" in " ".join((await look(symbol="PAPER3", quantity=1))["blocks"])


async def test_without_a_recent_analysis_the_weak_limit_is_used(desk):
    await past()
    found = await look(at(SUN + timedelta(days=9)))
    assert found["stance"] == "WEAK" and "No analysis" in " ".join(found["warnings"])
    assert next(row for row in found["checks"] if row["id"] == "invested")["limit"] == 100_000


async def test_the_desk_must_be_on_and_the_calendar_known(desk):
    await past()
    await configure(enabled=False)
    with pytest.raises(tickets.DeskError, match="desk is off|Desk is off"):
        await place()
    found = await look(at(date(2026, 12, 31)))
    assert found["first_session"] is None and "holiday list" in " ".join(found["blocks"])


async def test_what_a_person_should_know_first_is_said(desk):
    await past()
    async with SessionLocal() as session:
        shares = {TOKENS[0]: {"symbol": "PAPER0", "measure": "ASM"}}
        session.add(ManualNews(kind=nse.SURVEILLANCE, external_id="s", day=SUN, headline="", detail={"shares": shares}))
        session.add(CorporateEvent(instrument_token=TOKENS[0], symbol="PAPER0", event_type="RESULTS", ex_date=TUE))
        await session.commit()
    said = " ".join((await look(target=None, stop="99"))["warnings"])
    for words in ("No target", "0.2 times a normal day", "Results on 08 Dec", "ASM or GSM"):
        assert words in said


@pytest.mark.parametrize("changes", [{"quantity": 0}, {"stop": "nan"}, {"stop": "-1"}, {"broker": "UPSTOX"}])
def test_a_form_that_makes_no_sense_is_not_read(changes):
    with pytest.raises(ValidationError):
        form(**changes)


# --- filling -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "days", "status", "bought", "end"),
    [
        ({}, [(101, 105, 99, 104)], "FILLED", 101, None),
        ({}, [(101, 121, 91, 110)], "FILLED", 101, ("STOP", 92)),  # both in a day: the worse
        ({}, [(101, 121, 99, 119)], "FILLED", 101, ("TARGET", 120)),
        ({}, [(101, 105, 99, 104), (85, 90, 84, 88)], "FILLED", 101, ("STOP", 85)),  # a gap through the stop
        ({}, [(101, 105, 99, 104), (125, 126, 120, 121)], "FILLED", 101, ("TARGET", 125)),
        ({}, [(90, 95, 89, 94)], "CANCELLED", None, None),
        ({"order_type": "TRIGGER", "price": "103", "quantity": 300}, [(101, 102, 99, 101)], "PENDING", None, None),
        ({"order_type": "TRIGGER", "price": "103", "quantity": 300}, [(101, 121, 99, 119)], "FILLED", 103, None),
        ({"order_type": "TRIGGER", "price": "103", "quantity": 300}, [(104, 106, 103, 105)], "FILLED", 104, None),
        ({"order_type": "LIMIT", "price": "97"}, [(101, 121, 96, 119)], "FILLED", 97, None),
        ({"order_type": "LIMIT", "price": "97"}, [(101, 104, 99, 102)] * 5, "EXPIRED", None, None),
    ],
)
async def test_orders_are_filled_from_the_day_after(desk, changes, days, status, bought, end):
    await past()
    await place(**changes)
    for n, prices in enumerate(days):
        await play(MON + timedelta(days=n), bar(MON + timedelta(days=n), *prices))
    async with SessionLocal() as session:
        entry = (await session.scalars(select(ManualOrder).where(ManualOrder.side == "BUY"))).one()
        position = (await session.scalars(select(ManualPosition))).one_or_none()
        assert entry.status == status and (position is None) == (bought is None)
        if position is None:
            return
        assert position.entry_price == bought
        sale = await session.scalar(select(ManualOrder).where(ManualOrder.side == "SELL"))
        assert (sale is None) == (end is None) and (position.status == "CLOSED") == bool(end)
        if end:
            fill = await session.scalar(select(ManualFill).where(ManualFill.order_id == sale.id))
            assert (sale.purpose, fill.price, position.open_quantity) == (*end, 0)
            assert position.realized_pnl == (fill.price - bought) * 400


async def test_a_day_that_had_opened_is_not_used_and_a_repeat_changes_nothing(desk):
    await past()
    await place(at(MON, 11))
    await play(MON, bar(MON, 100, 130, 80, 100))
    assert (await only(ManualOrder)).status == "PENDING"
    await play(TUE, bar(TUE, 102, 104, 100, 103))
    await play(TUE)
    async with SessionLocal() as session:
        assert len((await session.scalars(select(ManualFill))).all()) == 1
        position = (await session.scalars(select(ManualPosition))).one()
        assert (position.entry_date, position.entry_price, position.open_quantity) == (TUE, 102, 400)


async def test_a_missed_day_is_played_when_its_price_comes(desk):
    await past()
    await place()
    await play(MON, bar(MON, 100, 104, 98, 103))
    await play(TUE)  # its price is late
    assert (await only(ManualPosition)).detail["through"] == MON.isoformat()
    await play(WED, bar(TUE, 100, 101, 91, 95), bar(WED, 95, 99, 94, 98))
    position = await only(ManualPosition)
    assert (position.status, position.exit_date) == ("CLOSED", TUE)


async def test_a_split_changes_the_count_and_not_the_money(desk):
    await past()
    await place()
    await play(MON, bar(MON, 100, 104, 98, 103))
    await play(TUE, bar(TUE, 51, 53, 50, 52))
    position = await only(ManualPosition)
    assert (position.status, position.open_quantity, position.entry_price) == ("OPEN", 800, 50)
    assert (position.stop_price, position.target_price) == (46, 60)
    await play(WED, bar(WED, 50, 51, 45, 46))
    assert (await only(ManualPosition)).exit_reason == "Stop reached."
    async with SessionLocal() as session:
        sale = await session.scalar(select(ManualFill).where(ManualFill.session_date == WED))
        assert (sale.quantity, sale.price) == (800, 46)


async def test_a_split_before_the_entry_cancels_the_order(desk):
    await past()
    await place(order_type="LIMIT", price="97")
    await play(MON, bar(MON, 50, 52, 49, 51))
    order = await only(ManualOrder)
    assert order.status == "CANCELLED" and "split" in order.reason


# --- cancelling, selling, moving the stop ------------------------------------------------


async def test_an_order_can_be_cancelled_only_while_its_prices_are_unknown(desk):
    await past()
    first = await place(order_type="LIMIT", price="97")
    assert "cancelled" in await act(tickets.cancel, SETTINGS, first, at(MON, 9))
    with pytest.raises(tickets.DeskError, match="no longer waiting"):
        await act(tickets.cancel, SETTINGS, first, at(MON, 9))
    second = await place(order_type="LIMIT", price="97")
    assert "07 Dec" in await act(tickets.cancel, SETTINGS, second, at(MON, 14))
    await play(MON, bar(MON, 100, 101, 96, 97))  # it had been bought by then
    assert (await only(ManualPosition)).entry_price == 97
    async with SessionLocal() as session:
        bought = await session.get(ManualOrder, second)
        assert (bought.status, bought.reason) == ("FILLED", None)


async def test_a_late_cancel_ends_with_the_day_when_the_price_was_not_reached(desk):
    await past()
    order = await place(order_type="LIMIT", price="97")
    await act(tickets.cancel, SETTINGS, order, at(MON, 14))
    await play(MON, bar(MON, 100, 101, 99, 100))
    row = await only(ManualOrder)
    assert (row.status, row.reason) == ("CANCELLED", paper.YOU_CANCELLED)


async def _holding() -> ManualPosition:
    await past()
    await place()
    await play(MON, bar(MON, 100, 104, 98, 103))
    return await only(ManualPosition)


async def test_booking_half_moves_the_stop_to_the_entry(desk):
    held = await _holding()
    await act(tickets.sell, held.id, tickets.Sale(purpose="BOOK"), None, at(MON))
    with pytest.raises(tickets.DeskError, match="already waiting"):
        await act(tickets.sell, held.id, tickets.Sale(purpose="EXIT"), None, at(MON))
    await play(TUE, bar(TUE, 110, 112, 108, 111))
    held = await only(ManualPosition)
    assert (held.open_quantity, held.stop_price, held.initial_stop) == (200, 100, 92)
    assert held.realized_pnl == 2000
    await play(WED, bar(WED, 104, 105, 99, 101))
    held = await only(ManualPosition)
    assert (held.status, held.exit_reason, held.realized_pnl) == ("CLOSED", "Stop reached.", 2000)
    nets = [sale["net"] for sale in held.detail["sales"]]
    assert sum(nets) == pytest.approx(2000 - float(held.charges), abs=60)


async def test_an_exit_is_sold_at_the_next_open_and_not_taken_back_after_it(desk):
    held = await _holding()
    await act(tickets.sell, held.id, tickets.Sale(purpose="EXIT"), None, at(MON))
    async with SessionLocal() as session:
        waiting = await session.scalar(select(ManualOrder).where(ManualOrder.side == "SELL"))
    with pytest.raises(tickets.DeskError, match="has opened since"):
        await act(tickets.cancel, SETTINGS, waiting.id, at(TUE, 10))
    await play(TUE, bar(TUE, 105, 125, 80, 90))
    held = await only(ManualPosition)
    assert (held.status, held.exit_reason, held.realized_pnl) == ("CLOSED", "You sold it.", 2000)


async def test_the_stop_only_goes_up_and_counts_from_the_next_session(desk):
    held = await _holding()
    for stop, words in ((None, "never moved down"), ("91", "never moved down"), ("103", "below the last price")):
        with pytest.raises(tickets.DeskError, match=words):
            await act(tickets.change_levels, held.id, tickets.Levels(stop=stop, target="120"), at(TUE, 11))
    await act(tickets.change_levels, held.id, tickets.Levels(stop="99", target="130"), at(TUE, 11))
    await play(TUE, bar(TUE, 103, 104, 95, 102))  # through the new stop, which did not count yet
    assert (await only(ManualPosition)).status == "OPEN"
    await play(WED, bar(WED, 102, 103, 98, 100))
    async with SessionLocal() as session:
        assert (await session.scalar(select(ManualFill).where(ManualFill.session_date == WED))).price == 99


async def test_a_month_of_losses_stops_new_trades(desk):
    await _holding()
    await play(TUE, bar(TUE, 90, 91, 85, 88))
    await past(TOKENS[3])
    assert (await look(at(TUE), symbol="PAPER3"))["blocks"] == []
    await configure(monthly_loss_stop_percent=0.8)
    assert "month's loss" in " ".join((await look(at(TUE), symbol="PAPER3"))["blocks"])


# --- shares held elsewhere ---------------------------------------------------------------


async def test_a_share_at_a_broker_is_watched_never_sold_and_counts_to_no_limit(desk):
    await past()
    own = tickets.OwnHolding(symbol="paper0", quantity=5000, price="100", bought_on=SUN, stop="95")
    held = await act(tickets.add_own, SETTINGS, own, at(SUN))
    assert all(row["ok"] for row in (await look())["checks"]) and (await look())["blocks"] == []
    await play(MON, bar(MON, 97, 98, 90, 91))
    row = await only(ManualPosition)
    assert row.status == "OPEN" and row.detail["advice"]["action"] == "EXIT"
    with pytest.raises(tickets.DeskError, match="price and the day"):
        await act(tickets.sell, held.id, tickets.Sale(purpose="EXIT"), None, at(MON))
    sale = tickets.Sale(purpose="BOOK", quantity=1000, price="94", sold_on=MON)
    await act(tickets.sell, held.id, sale, None, at(MON))
    row = await only(ManualPosition)
    assert (row.open_quantity, row.realized_pnl) == (4000, -6000)
    with pytest.raises(tickets.DeskError, match="nothing sold"):
        await act(tickets.remove_own, held.id)
    assert (await act(tickets.view))["summary"]["month"] == 0


async def test_a_mistake_can_be_removed_but_a_paper_trade_cannot(desk):
    held = await _holding()
    with pytest.raises(tickets.DeskError, match="you added yourself"):
        await act(tickets.remove_own, held.id)
    own = tickets.OwnHolding(symbol="PAPER3", quantity=5, price="100", bought_on=SUN)
    added = await act(tickets.add_own, SETTINGS, own, at(MON))
    assert await act(tickets.remove_own, added.id) == "PAPER3"


# --- advice ------------------------------------------------------------------------------


def _position(**changes) -> ManualPosition:  # noqa: ANN003
    value = {
        "source": "PAPER",
        "entry_date": MON,
        "entry_price": Decimal(100),
        "initial_stop": Decimal(92),
        "stop_price": Decimal(92),
        "open_quantity": 10,
        "detail": {},
    }
    return ManualPosition(**{**value, **changes})


def _days(*closes: float) -> list[CompletedCandle]:
    before = [bar(MON - timedelta(days=n), 100, 101, 99, 100) for n in range(60, 0, -1)]
    return before + [bar(MON + timedelta(days=n), c, c + 1, c - 1, c) for n, c in enumerate(closes)]


BOOKED = {"sales": [{"purpose": "BOOK"}]}


@pytest.mark.parametrize(
    ("changes", "closes", "results", "action", "words"),
    [
        ({}, [101, 103], None, "HOLD", "Nothing"),
        ({}, [101, 116], None, "BOOK", "twice the risk"),
        ({"open_quantity": 1}, [101, 116], None, "HOLD", "Nothing"),
        ({}, [101, 103], 3, "EXIT", "Results on"),
        ({}, [101, 103], 4, "HOLD", "Nothing"),
        ({"detail": BOOKED}, [110, 116], None, "HOLD", "Nothing"),
        ({"detail": BOOKED}, [110, 98], None, "EXIT", "20-day average"),
        ({"detail": {"holding_days": 3}}, [101, 102, 103], None, "EXIT", "Held for 3"),
        ({"source": "OWN"}, [101, 90], None, "EXIT", "at your broker"),
    ],
)
def test_advice_follows_the_rules(changes, closes, results, action, words):
    due = results and MON + timedelta(days=len(closes) - 1 + results)
    found = paper.advise(_position(**changes), _days(*closes), due, 15)
    assert found["action"] == action and words in found["why"]


# --- the evening run and the screen ------------------------------------------------------


async def test_the_evening_run_reads_the_price_plays_it_once_and_stores_no_candle(desk, monkeypatch):
    await past()
    await place()
    asked = []

    async def unstored(settings, tokens, day, now):  # noqa: ANN001, ARG001
        asked.append(day)
        return {TOKENS[0]: [bar(day, 101, 105, 99, 104)]}, []

    monkeypatch.setattr(history, "unstored", unstored)
    assert await paper.settle(SETTINGS, at(MON, 14)) is None  # the market is open
    assert await paper.settle(SETTINGS, at(MON, 18, 15)) == MON
    assert await paper.settle(SETTINGS, at(MON, 19, 15)) == MON
    assert asked == [MON]
    async with SessionLocal() as session:
        assert await paper.played_through(session) == MON
        days = select(MarketCandle.session_date).where(MarketCandle.instrument_token == TOKENS[0])
        assert max((await session.scalars(days)).all()) == SUN
        shown = await tickets.view(session)
    [held] = shown["holdings"]
    assert (held["quantity"], held["last"]["close"], held["advice"]["action"]) == (400, 104, "HOLD")
    assert held["pnl"] == pytest.approx(1200 - held["charges"])
    assert shown["summary"]["positions"] == 1 and shown["orders"] == []
    assert shown["order_history"][0]["filled_price"] == 101


async def test_bad_news_asks_for_a_look(desk):
    held = await _holding()
    async with SessionLocal() as session:
        row = {"kind": nse.FILING, "instrument_token": TOKENS[0], "symbol": "PAPER0", "category": "Fraud"}
        today = datetime.now(MARKET_TIMEZONE).date()
        session.add(ManualNews(**row, external_id="f", day=today, headline="A fraud was found", detail={}))
        shares = {TOKENS[0]: {"symbol": "PAPER0", "measure": "ASM"}}
        session.add(ManualNews(kind=nse.SURVEILLANCE, external_id="s", day=TUE, headline="", detail={"shares": shares}))
        await session.commit()
        shown = await tickets.view(session)
    [row] = shown["holdings"]
    assert row["id"] == str(held.id) and row["advice"]["action"] == "REVIEW"
    assert row["news"][0]["headline"] == "A fraud was found"


async def test_a_refusal_reaches_the_screen_and_an_approval_is_audited(desk, monkeypatch):
    await past()
    monkeypatch.setattr(tickets, "_now", lambda: at(SUN))
    user = type("User", (), {"id": None})()
    async with SessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await routes.approve_ticket(form(quantity=5000), session, SETTINGS, user)
        assert refused.value.status_code == 409 and "over the limit" in refused.value.detail
        await routes.approve_ticket(form(), session, SETTINGS, user)
        query = select(AuditLog).where(AuditLog.event_type == "manual_desk.paper_order_approved")
        rows = (await session.scalars(query)).all()
        assert rows[-1].metadata_json["quantity"] == 400
        await session.execute(delete(AuditLog).where(AuditLog.id.in_([row.id for row in rows])))
        await session.commit()
