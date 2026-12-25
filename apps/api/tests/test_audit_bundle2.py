"""Live-safety fixes from the 25 December 2026 audit."""

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TradingControls
from app.core.config import get_settings
from app.db.models import LiveOrderSubmission
from app.db.session import SessionLocal
from app.services import live_close_all, live_exit_manager, safety, swing_live
from app.services.broker_adapter import BrokerOrderRecord, BrokerPositionRecord
from app.services.cost_gate import position_risk
from app.services.live_activation import LiveActivationError, activate_live_trading
from app.services.live_reconciliation import _plausible_range

# --- swing: an order recovery found, and a halted desk ---------------------------


@pytest.mark.parametrize(
    ("status", "broker_status", "working"),
    [
        ("RESOLVED_PLACED", None, True),
        ("RESOLVED_PLACED", "COMPLETE", False),
        ("NEEDS_REVIEW", None, True),
        ("RESOLVED_NOT_PLACED", None, False),
        ("ACCEPTED", "CANCELLED", False),
    ],
)
def test_which_swing_orders_can_still_trade(status, broker_status, working) -> None:
    assert swing_live._working(SimpleNamespace(status=status, broker_status=broker_status)) is working


async def test_a_halted_desk_places_no_stop_for_a_share_the_broker_does_not_list() -> None:
    run = swing_live.Tick(None, None, None, datetime(2026, 12, 29, 9, 30, tzinfo=UTC))
    held = {
        "id": "p1",
        "token": "NSE_EQ|X",
        "symbol": "X",
        "entry_date": date(2026, 12, 24).isoformat(),
        "remaining": 10,
        "stop": "90",
        "orders": [],
        "status": "OPEN",
    }
    book = {"positions": [held]}
    await run.protect(book, {}, {}, None, {})
    await run.protect(book, {}, {}, None, {})
    assert held["orders"] == []
    assert len(run.notes) == 1 and "none held" in run.notes[0]


async def test_an_unconfirmed_swing_stop_is_reported_not_doubled() -> None:
    run = swing_live.Tick(None, None, None, datetime(2026, 12, 29, 9, 30, tzinfo=UTC))
    held = {
        "id": "p1",
        "token": "NSE_EQ|X",
        "symbol": "X",
        "entry_date": date(2026, 12, 24).isoformat(),
        "remaining": 10,
        "stop": "90",
        "orders": [{"kind": swing_live.K_STOP, "id": "s1", "day": "2026-12-29", "at": "", "applied": 0}],
        "status": "OPEN",
    }
    subs = {"s1": SimpleNamespace(status="NEEDS_REVIEW", broker_status=None)}
    await run.protect({"positions": [held]}, subs, {}, None, None)
    assert len(held["orders"]) == 1 and "protected_on" not in held
    assert "not confirmed" in run.notes[0]


# --- the exit product ------------------------------------------------------------


def test_with_no_order_record_the_exit_takes_the_brokers_product() -> None:
    signal = SimpleNamespace(desk="INTRADAY")
    held = BrokerPositionRecord(symbol="X", net_quantity=Decimal("5"), product="DELIVERY").canonical_product
    assert live_exit_manager._exit_product(signal, [], held) == ("DELIVERY", None)
    unknown = BrokerPositionRecord(symbol="X", net_quantity=Decimal("5"), product="??").canonical_product
    assert live_exit_manager._exit_product(signal, [], unknown) == ("INTRADAY", None)


# --- close all -------------------------------------------------------------------


def _row(order_type: str, product: str, side: str, desk: str) -> LiveOrderSubmission:
    name = uuid4().hex[:20]
    return LiveOrderSubmission(
        client_order_id=name,
        broker="UPSTOX",
        exchange="NSE_EQ",
        trading_symbol="X",
        product="D",
        price_type=order_type,
        transaction_type=side,
        quantity=1,
        status="ACCEPTED",
        desk=desk,
        broker_order_numbers=[f"n-{name}"],
        request_snapshot={
            "canonical": {"product": product, "orderType": order_type, "side": side, "instrumentToken": "NSE_EQ|X"}
        },
    )


async def test_orders_guarding_delivery_shares_are_not_cancelled() -> None:
    stop = _row("SL-M", "DELIVERY", "SELL", "INTRADAY")
    swing_exit = _row("LIMIT", "DELIVERY", "SELL", "SWING")
    entry = _row("LIMIT", "DELIVERY", "BUY", "SWING")
    intraday_stop = _row("SL-M", "INTRADAY", "SELL", "INTRADAY")
    rows = [stop, swing_exit, entry, intraday_stop]
    async with SessionLocal() as session:
        session.add_all(rows)
        await session.commit()
        try:
            ids, numbers = await live_close_all._delivery_protection_today(session)
            assert {stop.client_order_id, swing_exit.client_order_id} <= ids
            assert not {entry.client_order_id, intraday_stop.client_order_id} & ids
            book = [
                BrokerOrderRecord(
                    broker_order_id=row.broker_order_numbers[0],
                    client_order_id=row.client_order_id,
                    status="OPEN",
                    symbol="X",
                )
                for row in rows
            ]
            open_intraday = [BrokerPositionRecord(symbol="X", net_quantity=Decimal("1"), product="INTRADAY")]
            ours = {row.client_order_id for row in rows}
            cancelled = live_close_all._orders_to_cancel(book, open_intraday, ours, (ids, numbers))
            assert cancelled == sorted([entry.broker_order_numbers[0], intraday_stop.broker_order_numbers[0]])
        finally:
            await session.execute(delete(LiveOrderSubmission).where(LiveOrderSubmission.id.in_([r.id for r in rows])))
            await session.commit()


# --- the cost check's risk -------------------------------------------------------


def test_a_capped_position_is_charged_against_what_it_can_lose() -> None:
    assert position_risk(Decimal("750"), 100, Decimal("1000"), Decimal("1003")) == Decimal("300")
    assert position_risk(Decimal("750"), 1000, Decimal("1000"), Decimal("1003")) == Decimal("750")
    assert position_risk(Decimal("750"), 100, Decimal("1000"), None) == Decimal("750")


# --- reconciliation --------------------------------------------------------------


def test_a_resting_stop_does_not_explain_a_reversed_position() -> None:
    held = BrokerPositionRecord(symbol="X", net_quantity=Decimal("-10"), instrument_token="NSE_EQ|X")
    entry = _row("LIMIT", "INTRADAY", "BUY", "INTRADAY")
    stop = _row("SL-M", "INTRADAY", "SELL", "INTRADAY")
    entry.quantity = stop.quantity = 10
    entry.filled_quantity, entry.broker_status = 10, "COMPLETE"
    stop.filled_quantity, stop.broker_status = 0, "OPEN"
    assert _plausible_range([entry, stop], held) == (Decimal("10"), Decimal("0"))
    stop.filled_quantity = None  # the book has not been read: count all of it
    assert _plausible_range([entry, stop], held) == (Decimal("10"), Decimal("10"))


# --- arming and the entry type ---------------------------------------------------


async def test_live_trading_cannot_be_armed_under_an_emergency_stop() -> None:
    from redis.asyncio import Redis

    settings = SimpleNamespace(live_activation_ttl_minutes=10, redis_url=get_settings().redis_url)
    report = SimpleNamespace(ready_for_activation=True, blocking_activation=[], snapshot=lambda: {})
    redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
    try:
        await redis.hset(safety.EMERGENCY_STOP_KEY, mapping={"active": "true"})
        async with SessionLocal() as session:
            with pytest.raises(LiveActivationError, match="emergency stop"):
                await activate_live_trading(session, settings, report, SimpleNamespace(id=None), reason="x")
    finally:
        await redis.delete(safety.EMERGENCY_STOP_KEY)
        await redis.aclose()


def test_a_saved_market_entry_type_is_read_as_limit() -> None:
    saved = {**DEFAULT_TRADING_CONTROLS, "live_entry_order_type": "MARKET"}
    assert TradingControls.model_validate(saved).live_entry_order_type == "LIMIT"
