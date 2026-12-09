"""The live portfolio: splits found before a plan is made, and SIP deposits never shown as profit."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from app.db.models import ApplicationSetting, CorporateEvent, MarketCandle
from app.db.session import SessionLocal
from app.services import portfolio_live as pl
from app.services.swing_data import DAILY_TIMEFRAME_SECONDS

TOKEN = "NSE_EQ|TESTSPLIT01"
TODAY = date(2026, 12, 8)


async def _clear() -> None:
    async with SessionLocal() as session:
        await session.execute(delete(MarketCandle).where(MarketCandle.instrument_token == TOKEN))
        await session.execute(delete(CorporateEvent).where(CorporateEvent.instrument_token == TOKEN))
        keys = (pl.SETTINGS_KEY, pl.BOOK_KEY, pl.PLAN_KEY)
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key.in_(keys)))
        await session.commit()


@pytest.fixture(autouse=True)
async def clean():
    await _clear()
    yield
    await _clear()


async def _book(**over) -> None:  # noqa: ANN003
    value = {
        "started_on": "2026-10-01",
        "contributed": "100000",
        "cash": "1000",
        "peak_value": "100000",
        "first_month": "2026-10",
        "months": {},
        "lots": [{"token": TOKEN, "symbol": "SPLT", "quantity": 10, "buy_date": "2026-10-01", "price": "1000.00"}],
    }
    async with SessionLocal() as session:
        await pl._put(session, pl.BOOK_KEY, {**value, **over})
        await session.commit()


def _candle(day: date, price: str) -> MarketCandle:
    at = datetime(day.year, day.month, day.day, 3, 45, tzinfo=UTC)
    level = Decimal(price)
    return MarketCandle(
        instrument_token=TOKEN,
        timeframe_seconds=DAILY_TIMEFRAME_SECONDS,
        session_date=day,
        opened_at=at,
        closed_at=at + timedelta(hours=6),
        open=level,
        high=level,
        low=level,
        close=level,
        volume=1000,
        tick_count=1,
    )


async def _propose(monkeypatch) -> dict:  # noqa: ANN001
    """The plan up to its candles: what is under test comes before them."""

    async def stop_here(*_args, **_kwargs):
        raise RuntimeError("no market in this test")

    member = SimpleNamespace(instrument_token=TOKEN, symbol="SPLT", industry="Test")
    monkeypatch.setattr("app.services.swing_universe.nifty200", lambda: [member])
    monkeypatch.setattr("app.services.portfolio_runner.load_market", stop_here)
    calendar = SimpleNamespace(session_for=lambda day: object() if day.weekday() < 5 else None)
    async with SessionLocal() as session:
        plan = await pl.propose(session, SimpleNamespace(upstox_nifty_benchmark_key="NSE_INDEX|X"), calendar, TODAY)
        await session.commit()
    return plan


async def test_a_split_in_the_candles_restates_the_live_lots_before_the_plan(monkeypatch):
    await _book()
    async with SessionLocal() as session:
        session.add_all([_candle(date(2026, 12, 3), "1000"), _candle(date(2026, 12, 4), "500")])
        await session.commit()
    plan = await _propose(monkeypatch)
    assert not [w for w in plan["warnings"] if "could not run" in w], plan["warnings"]
    async with SessionLocal() as session:
        event = await session.scalar(select(CorporateEvent).where(CorporateEvent.instrument_token == TOKEN))
        lot = (await pl.book(session))["lots"][0]
    assert (event.confirmed, event.price_factor) == (True, Decimal("2"))
    assert (lot["quantity"], Decimal(lot["price"])) == (20, Decimal("500.00"))


async def test_a_split_check_that_fails_is_said_on_the_plan(monkeypatch):
    async def broken(*_args, **_kwargs):
        raise RuntimeError("candles unreadable")

    monkeypatch.setattr("app.services.corporate_actions_sync.sync_corporate_actions_from_db_candles", broken)
    await _book()
    plan = await _propose(monkeypatch)
    assert [w for w in plan["warnings"] if "split and bonus check could not run" in w]


async def test_monthly_sips_are_money_paid_in_not_profit():
    from app.api.routes.portfolio import live_analytics

    await _book(lots=[], cash="300000", sip_total="200000")
    async with SessionLocal() as session:
        book = (await live_analytics(session, None))["book"]
    assert book["contributed"] == 300000
    assert book["gain"] == 0
