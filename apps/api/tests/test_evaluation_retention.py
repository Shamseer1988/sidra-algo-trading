"""Scheduled pruning keeps every ACCEPTED evaluation and anything recent (F-14)."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.db.models import ScannerEvaluation
from app.db.session import SessionLocal
from app.services import evaluation_retention as module


def test_the_cutoff_and_its_floor() -> None:
    assert module.cutoff_for(date(2026, 12, 9)) == date(2026, 11, 9)
    with pytest.raises(ValueError):
        module.cutoff_for(date(2026, 12, 9), keep_days=1)


def _evaluation(session_date: date, status: str, tag: str) -> ScannerEvaluation:
    opened = datetime.combine(session_date, datetime.min.time(), tzinfo=UTC)
    return ScannerEvaluation(
        evaluation_key=f"{tag}:{uuid4().hex}",
        instrument_token="NSE_EQ|PRUNETEST",
        session_date=session_date,
        candle_opened_at=opened,
        strategy_id=tag,
        strategy_name="prune test",
        strategy_version=1,
        status=status,
        decision_state="X",
        reason="test",
        failed_conditions=[],
        data_quality_state="OK",
        candle_close=Decimal("1"),
        candle_volume=1,
        strategy_snapshot={},
        indicator_snapshot={},
    )


@pytest.mark.asyncio
async def test_only_old_rejected_rows_go() -> None:
    tag = f"prune-{uuid4().hex[:8]}"
    today = datetime.now(UTC).date()
    old, recent = today - timedelta(days=60), today - timedelta(days=2)
    async with SessionLocal() as session:
        session.add_all(
            [
                _evaluation(old, "REJECTED", tag),
                _evaluation(old, "ACCEPTED", tag),
                _evaluation(recent, "REJECTED", tag),
            ]
        )
        await session.commit()
    try:
        await module.prune_old_evaluations()
        async with SessionLocal() as session:
            left = (
                await session.execute(
                    select(ScannerEvaluation.session_date, ScannerEvaluation.status).where(
                        ScannerEvaluation.strategy_id == tag
                    )
                )
            ).all()
        assert sorted((row[0], row[1]) for row in left) == sorted([(old, "ACCEPTED"), (recent, "REJECTED")])
    finally:
        async with SessionLocal() as session:
            await session.execute(delete(ScannerEvaluation).where(ScannerEvaluation.strategy_id == tag))
            await session.commit()
