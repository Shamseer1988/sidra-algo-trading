"""execution_parity had no tests (audit F-13). It pairs filled live entries with
their paper position and reports slippage in basis points; a sign error here
would make live fills look better than paper and hide real costs.
"""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.db.models import LiveOrderSubmission, PaperPosition, PaperSignal
from app.db.session import SessionLocal
from app.services import execution_parity as module


def _submission(signal_id, order_type: str, side: str, fill: str) -> LiveOrderSubmission:
    return LiveOrderSubmission(
        client_order_id=f"parity-{uuid4().hex[:16]}",
        paper_signal_id=signal_id,
        exchange="NSE",
        trading_symbol="PARITY",
        product="I",
        price_type=order_type,
        transaction_type=side,
        quantity=10,
        filled_quantity=10,
        average_fill_price=Decimal(fill),
        price=Decimal("0"),
        trigger_price=Decimal("0"),
        request_snapshot={"canonical": {"orderType": order_type}},
    )


@pytest.fixture
def quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    async def nothing(*_args, **_kwargs):  # noqa: ANN002, ANN003
        return {}

    monkeypatch.setattr(module, "read_portfolio_stream_status", nothing)
    monkeypatch.setattr(module, "summarise_live_spreads", nothing)
    monkeypatch.setattr(module, "resolve_script_names", nothing)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("side", "entry_side", "exit_side", "live", "paper", "live_bps", "paper_bps"),
    [
        # A long filled higher than the signal paid up: positive (adverse).
        ("LONG", "BUY", "SELL", "100.10", "100.05", 10.0, 5.0),
        # A short filled lower than the signal also paid up: positive (adverse).
        ("SHORT", "SELL", "BUY", "99.90", "99.95", 10.0, 5.0),
    ],
)
async def test_shortfall_is_adverse_positive_and_exits_are_ignored(
    quiet, side, entry_side, exit_side, live, paper, live_bps, paper_bps
) -> None:  # noqa: ANN001
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        signal = PaperSignal(
            signal_key=f"parity-{uuid4().hex}",
            instrument_token="NSE_EQ|PARITY",
            session_date=now.date(),
            candle_opened_at=now,
            strategy_version="parity@1",
            side=side,
            entry_price=Decimal("100"),
            stop_price=Decimal("101") if side == "SHORT" else Decimal("99"),
            target_price=Decimal("98") if side == "SHORT" else Decimal("102"),
            quantity=10,
            risk_amount=Decimal("10"),
            score=1,
            score_breakdown={},
            strategy_snapshot={},
            indicator_snapshot={},
        )
        session.add(signal)
        await session.commit()
        session.add_all(
            [
                _submission(signal.id, "LIMIT", entry_side, live),
                _submission(signal.id, "SL-M", exit_side, "97"),
                PaperPosition(
                    paper_signal_id=signal.id,
                    instrument_token="NSE_EQ|PARITY",
                    session_date=now.date(),
                    strategy_version="parity@1",
                    side=side,
                    initial_quantity=10,
                    average_entry_price=Decimal(paper),
                    stop_price=signal.stop_price,
                    target_price=signal.target_price,
                ),
            ]
        )
        await session.commit()
        try:
            report = await module.build_execution_parity_report(
                session, None, SimpleNamespace(live_trading_enabled=True, application_mode="LIVE")
            )
            rows = [row for row in report["recent_matched"] if row["signal_id"] == str(signal.id)]
            assert len(rows) == 1, "one row per signal, from the entry; the SL-M exit is not an entry"
            (row,) = rows
            assert row["live_shortfall_bps"] == live_bps
            assert row["paper_shortfall_bps"] == paper_bps
            assert row["live_minus_paper_bps"] == pytest.approx(live_bps - paper_bps)
            assert row["live_entry_price"] == float(Decimal(live))
        finally:
            await session.execute(delete(PaperPosition).where(PaperPosition.paper_signal_id == signal.id))
            await session.execute(delete(LiveOrderSubmission).where(LiveOrderSubmission.paper_signal_id == signal.id))
            await session.execute(delete(PaperSignal).where(PaperSignal.id == signal.id))
            await session.commit()
