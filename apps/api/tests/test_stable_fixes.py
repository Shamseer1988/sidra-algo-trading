"""A broker that gave up waiting has not refused the order."""

import pytest

from app.services.upstox_orders import UpstoxOrderClient, UpstoxTransportUnknown


@pytest.mark.parametrize("status_code", [408, 500, 504])
def test_an_unanswered_order_is_unknown_not_refused(status_code: int) -> None:
    client = UpstoxOrderClient.__new__(UpstoxOrderClient)
    client._access_token = None
    client._redact = lambda text: text
    with pytest.raises(UpstoxTransportUnknown):
        client._raise_for_error("POST", "/v3/order/place", status_code, {})


# --- the minute sweep and the entry path -------------------------------------

import asyncio  # noqa: E402
from dataclasses import replace  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402
from decimal import Decimal  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from uuid import uuid4  # noqa: E402

from app.services import live_exit_manager as exits  # noqa: E402
from app.services.scanner_orchestration import PaperScannerOrchestrator  # noqa: E402
from tests.test_live_exit_manager import (  # noqa: E402
    FakeAdapter,
    book_order,
    position,
    stop_row,
    sweep,
    wiring,  # noqa: F401 - the fixture
)


def _old(row, *, order_type: str = "SL-M"):
    row.paper_signal_id = uuid4()
    row.created_at = datetime.now(UTC) - timedelta(minutes=5)
    row.request_snapshot = {"canonical": {**row.request_snapshot["canonical"], "orderType": order_type}}
    return row


def _held(net):
    return replace(position(net), product="INTRADAY")


async def _tidy(rows, adapter, positions):
    async def scalars(_statement):
        return SimpleNamespace(all=lambda: rows)

    async def commit():
        return None

    session = SimpleNamespace(scalars=scalars, commit=commit, scalar=_nothing)
    now = datetime.now(UTC)
    return await exits._tidy_book(
        session, adapter, positions, await adapter.normalised_orders(), now - timedelta(days=1), now, now
    )


async def _nothing(*_args, **_kwargs):
    return None


async def test_a_resting_entry_is_withdrawn() -> None:
    row = _old(stop_row(numbers=("entry-1",)), order_type="LIMIT")
    adapter = FakeAdapter([], orders=[book_order("entry-1", trigger=None)])

    done = await _tidy([row], adapter, [])

    assert adapter.cancelled == ["entry-1"]
    assert done[0].step == "resting_entry_withdrawn"


async def test_a_stop_on_a_flat_share_is_cancelled() -> None:
    adapter = FakeAdapter([_held(Decimal("0"))])

    done = await _tidy([_old(stop_row())], adapter, [_held(Decimal("0"))])

    assert adapter.cancelled == ["stop-1"]
    assert done[0].step == "stray_stop_cancelled"


async def test_a_stop_behind_a_held_share_is_left_alone() -> None:
    adapter = FakeAdapter([_held(Decimal("-143"))])

    assert await _tidy([_old(stop_row())], adapter, [_held(Decimal("-143"))]) == []
    assert adapter.cancelled == []


async def test_a_price_past_the_stop_closes_at_market(wiring) -> None:  # noqa: F811
    wiring.adapter = FakeAdapter([replace(position(Decimal("-143")), last_price=Decimal("2975"))])

    await sweep(wiring)

    assert wiring.adapter.cancelled == ["stop-1"]
    assert wiring.adapter.submitted[0].order_type == "MARKET"


async def test_a_filled_stop_is_waited_for_once(wiring) -> None:  # noqa: F811
    exits._FILLED_STOPS_SEEN.clear()
    filled = replace(book_order(), status="COMPLETE", filled_quantity=143)
    wiring.adapter = FakeAdapter([position(Decimal("-143"))], orders=[filled])

    result = await sweep(wiring)

    assert result.exits[0].step == "stop_filled_waiting"
    assert wiring.adapter.submitted == []


async def test_a_cancelled_caller_does_not_cancel_the_entry() -> None:
    started, release, sent = asyncio.Event(), asyncio.Event(), []

    async def send(_signal) -> None:
        started.set()
        await release.wait()
        sent.append(True)

    scanner = SimpleNamespace(
        _settings=SimpleNamespace(application_mode="LIVE", live_trading_enabled=True), _send_live_entry=send
    )
    caller = asyncio.create_task(PaperScannerOrchestrator._offer_live_entry(scanner, None))
    await started.wait()
    caller.cancel()
    for _ in range(3):
        await asyncio.sleep(0)
    assert not caller.done()  # still holding the entry gate
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await caller

    assert sent == [True]
