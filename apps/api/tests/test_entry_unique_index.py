"""The database refuses a second live entry or approval for one signal (F-08).

Exits share the entry's signal id and must still be accepted: a stop, a
re-placed stop and a market exit for the same signal are normal.
"""

from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

from app.db.models import LiveOrderSubmission, PaperSignal
from app.db.session import SessionLocal


def _row(signal_id, price_type: str, side: str = "SELL") -> LiveOrderSubmission:
    return LiveOrderSubmission(
        client_order_id=f"t-{uuid4().hex[:16]}",
        paper_signal_id=signal_id,
        exchange="NSE",
        trading_symbol="TEST",
        product="I",
        price_type=price_type,
        transaction_type=side,
        quantity=1,
        price=Decimal("0"),
        trigger_price=Decimal("0"),
    )


async def _signal(session) -> PaperSignal:  # noqa: ANN001
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    signal = PaperSignal(
        signal_key=f"uq-test-{uuid4().hex}",
        instrument_token="NSE_EQ|UQTEST",
        side="SHORT",
        strategy_version="test@1",
        session_date=now.date(),
        candle_opened_at=now,
        entry_price=Decimal("100"),
        stop_price=Decimal("101"),
        target_price=Decimal("98"),
        quantity=1,
        risk_amount=Decimal("1"),
        score=1,
        score_breakdown={},
        strategy_snapshot={},
        indicator_snapshot={},
    )
    session.add(signal)
    await session.commit()
    return signal


@pytest.mark.asyncio
async def test_a_second_limit_entry_for_one_signal_is_refused() -> None:
    async with SessionLocal() as session:
        signal_id = (await _signal(session)).id
        try:
            session.add(_row(signal_id, "LIMIT"))
            await session.commit()
            session.add(_row(signal_id, "LIMIT"))
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()
        finally:
            await session.execute(delete(LiveOrderSubmission).where(LiveOrderSubmission.paper_signal_id == signal_id))
            await session.execute(delete(PaperSignal).where(PaperSignal.id == signal_id))
            await session.commit()


@pytest.mark.asyncio
async def test_exits_for_the_same_signal_are_still_accepted() -> None:
    async with SessionLocal() as session:
        signal_id = (await _signal(session)).id
        try:
            session.add_all(
                [
                    _row(signal_id, "LIMIT"),
                    _row(signal_id, "SL-M", "BUY"),
                    _row(signal_id, "SL-M", "BUY"),
                    _row(signal_id, "MARKET", "BUY"),
                    _row(signal_id, "MARKET", "SELL"),
                ]
            )
            await session.commit()
        finally:
            await session.execute(delete(LiveOrderSubmission).where(LiveOrderSubmission.paper_signal_id == signal_id))
            await session.execute(delete(PaperSignal).where(PaperSignal.id == signal_id))
            await session.commit()
