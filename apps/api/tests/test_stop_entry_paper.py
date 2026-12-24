"""A paper entry that sells the moment a level breaks, driven through the real order book.

The entry fills from the candle that broke the level, at the level (or at the
open when it opened beyond), and the exits start on the next candle.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, select

from app.db.models import PaperOrder, PaperPosition, PaperSignal
from app.db.session import SessionLocal
from app.services.market_calculations import CompletedCandle
from app.services.paper_execution import PaperOrderManager, slipped_price

TOKEN = "NSE:STOPENTRY"
OPENED = datetime(2026, 9, 2, 3, 50, tzinfo=UTC)  # 09:20 IST
KEY = "test-stop-entry-paper"


def candle(minute: int, open_, high, low, close, volume=100_000) -> CompletedCandle:
    opened = OPENED + timedelta(minutes=minute)
    prices = {k: Decimal(str(v)) for k, v in {"open": open_, "high": high, "low": low, "close": close}.items()}
    return CompletedCandle(
        instrument_token=TOKEN,
        timeframe_seconds=60,
        opened_at=opened,
        closed_at=opened + timedelta(minutes=1),
        volume=volume,
        tick_count=10,
        **prices,
    )


async def clean() -> None:
    async with SessionLocal() as session:
        await session.execute(delete(PaperSignal).where(PaperSignal.signal_key.like(f"{KEY}%")))
        await session.commit()


@pytest.fixture(autouse=True)
async def reset():
    await clean()
    yield
    await clean()


async def short_from(breaking: CompletedCandle, entry: str, quantity: int = 41) -> PaperSignal:
    signal = PaperSignal(
        signal_key=KEY,
        instrument_token=TOKEN,
        session_date=breaking.session_date,
        candle_opened_at=breaking.opened_at,
        strategy_version="gap-fade-5m-v1@8",
        side="SHORT",
        entry_price=Decimal(entry),
        stop_price=Decimal("513"),
        target_price=Decimal("468.25"),
        quantity=quantity,
        risk_amount=Decimal("750"),
        score=100,
        score_breakdown={},
        strategy_snapshot={},
        indicator_snapshot={},
    )
    async with SessionLocal() as session:
        session.add(signal)
        await session.commit()
        await session.refresh(signal)
    await PaperOrderManager().queue_signal(signal, trigger_candle=breaking)
    return signal


async def book(signal: PaperSignal):
    async with SessionLocal() as session:
        position = await session.scalar(select(PaperPosition).where(PaperPosition.paper_signal_id == signal.id))
        orders = (await session.scalars(select(PaperOrder).where(PaperOrder.paper_signal_id == signal.id))).all()
        return position, {order.order_role: order for order in orders}


async def test_it_fills_at_the_level_from_the_breaking_candle_and_runs_to_target():
    signal = await short_from(candle(0, 497.65, 497.8, 488, 490.4), "495.1")
    position, orders = await book(signal)
    assert orders["ENTRY"].order_type == "STOP" and orders["ENTRY"].status == "FILLED"
    assert position.open_quantity == 41
    assert position.average_entry_price == slipped_price(Decimal("495.1"), "SELL", 2)
    assert orders["STOP"].status == orders["TARGET"].status == "PENDING"

    await PaperOrderManager().process_completed_candle(candle(1, 490, 491, 467.8, 469))
    position, orders = await book(signal)
    assert position.status == "CLOSED" and orders["TARGET"].status == "FILLED" and position.total_pnl > 0


async def test_a_candle_that_opened_below_the_level_fills_at_its_open():
    signal = await short_from(candle(0, 492, 493, 488, 490), "492")
    position, _ = await book(signal)
    assert position.average_entry_price == slipped_price(Decimal("492"), "SELL", 2)


async def test_a_thin_minute_fills_part_and_the_rest_follows():
    signal = await short_from(candle(0, 497, 498, 494, 494.5, volume=100), "495.1")
    position, orders = await book(signal)
    assert position.open_quantity == 10 and orders["ENTRY"].status == "PARTIALLY_FILLED"
    await PaperOrderManager().process_completed_candle(candle(1, 494, 495, 492, 493))
    position, orders = await book(signal)
    assert position.open_quantity == 41 and orders["ENTRY"].status == "FILLED"
    assert orders["STOP"].quantity == orders["TARGET"].quantity == 41
