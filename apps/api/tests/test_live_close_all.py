"""Close all: stop, cancel, flatten -- and never an exit beside an order that would not cancel.

Audit finding F-04: the emergency stop blocked new entries but left every
resting order and open position at the broker.
"""

from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services import live_close_all as module
from app.services.broker_adapter import BrokerOrderRecord, BrokerPositionRecord


def position(
    symbol: str, net: str | None, product: str = "INTRADAY", token: str | None = "tok"
) -> BrokerPositionRecord:
    return BrokerPositionRecord(
        symbol=symbol,
        net_quantity=None if net is None else Decimal(net),
        instrument_token=f"NSE_EQ|{symbol}" if token else None,
        product=product,
    )


def order(number: str, symbol: str, *, status: str = "OPEN", client: str | None = None) -> BrokerOrderRecord:
    return BrokerOrderRecord(broker_order_id=number, client_order_id=client, status=status, symbol=symbol)


class FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def commit(self):
        return None


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch):
    import app.services.live_execution_gateway as gateway
    import app.services.safety as safety

    state = SimpleNamespace(
        positions=[], book=[], ours=set(), stuck=set(), stopped=[], cancelled=[], exits=[], exit_status="ACCEPTED",
        on_cancel=None, guards=(set(), set()),
    )

    async def stop(_redis, reason, source, *, session=None):  # noqa: ANN001
        state.stopped.append(reason)

    class Adapter:
        async def normalised_positions(self):
            return state.positions

        async def normalised_orders(self):
            return state.book

    async def adapter(_settings, _session):  # noqa: ANN001
        return Adapter()

    async def cancel(_adapter, numbers):  # noqa: ANN001
        (number,) = numbers
        if number in state.stuck:
            return False, f"{number}: broker refused"
        state.cancelled.append(number)
        state.book = [replace(o, status="CANCELLED") if o.broker_order_id == number else o for o in state.book]
        if state.on_cancel is not None:
            state.on_cancel()
        return True, ""

    async def market_exit(_session, _adapter, **kwargs):  # noqa: ANN001
        state.exits.append(kwargs)
        return state.exit_status, "sent"

    async def ours(_session):  # noqa: ANN001
        return state.ours

    class FakeRedis:
        async def aclose(self):
            return None

    monkeypatch.setattr(safety, "emergency_stop", stop)
    monkeypatch.setattr(gateway, "live_order_adapter", adapter)
    monkeypatch.setattr(module, "SessionLocal", FakeSession)
    monkeypatch.setattr(module, "_cancel_orders", cancel)
    monkeypatch.setattr(module, "_market_exit", market_exit)
    monkeypatch.setattr(module, "_our_client_ids_today", ours)

    async def delivery_guards(_session):  # noqa: ANN001
        return state.guards

    monkeypatch.setattr(module, "_delivery_protection_today", delivery_guards)
    import redis.asyncio

    monkeypatch.setattr(redis.asyncio.Redis, "from_url", staticmethod(lambda *a, **k: FakeRedis()))
    return state


LIVE = SimpleNamespace(application_mode="LIVE", live_trading_enabled=True, redis_url="redis://x")


async def test_it_stops_cancels_and_flattens_both_directions(world) -> None:
    world.positions = [position("SBIN", "-40"), position("TCS", "10"), position("ITC", "0")]
    world.book = [order("1", "SBIN"), order("2", "TCS"), order("3", "INFY", client="ours-entry"), order("4", "HDFC")]
    world.ours = {"ours-entry"}
    outcome = await module._close_all(LIVE, reason="test", source="web")
    assert world.stopped and outcome.complete
    # Stops on both positions and our pending entry; not someone else's HDFC order.
    assert sorted(world.cancelled) == ["1", "2", "3"]
    sides = {item["instrument_token"]: (item["side"], item["quantity"]) for item in world.exits}
    assert sides == {"NSE_EQ|SBIN": ("BUY", 40), "NSE_EQ|TCS": ("SELL", 10)}
    assert all(item["product"] == "INTRADAY" for item in world.exits)


async def test_no_exit_beside_an_order_that_would_not_cancel(world) -> None:
    world.positions = [position("SBIN", "-40"), position("TCS", "10")]
    world.book = [order("1", "SBIN"), order("2", "TCS")]
    world.stuck = {"1"}
    outcome = await module._close_all(LIVE, reason="test", source="web")
    assert [item["instrument_token"] for item in world.exits] == ["NSE_EQ|TCS"]
    assert not outcome.complete
    assert any(line.symbol == "SBIN" and line.action == "NOT_CLOSED" for line in outcome.lines)


async def test_delivery_is_never_touched(world) -> None:
    world.positions = [position("ITC", "100", product="DELIVERY")]
    world.book = [order("9", "ITC")]
    outcome = await module._close_all(LIVE, reason="test", source="web")
    assert world.exits == [] and world.cancelled == []
    assert outcome.lines[0].action == "SKIPPED"


async def test_unreadable_quantity_is_reported_not_guessed(world) -> None:
    world.positions = [position("SBIN", None)]
    outcome = await module._close_all(LIVE, reason="test", source="web")
    assert world.exits == []
    assert outcome.lines[0].action == "NOT_CLOSED" and not outcome.complete


async def test_an_unknown_send_is_not_called_closed(world) -> None:
    world.positions = [position("SBIN", "5")]
    world.exit_status = "UNKNOWN"
    outcome = await module._close_all(LIVE, reason="test", source="web")
    assert outcome.lines[0].action == "SENT_UNKNOWN" and not outcome.complete


async def test_paper_runtime_only_stops(world) -> None:
    paper = SimpleNamespace(application_mode="PAPER", live_trading_enabled=False, redis_url="redis://x")
    world.positions = [position("SBIN", "5")]
    outcome = await module._close_all(paper, reason="test", source="web")
    assert world.stopped and world.exits == []
    assert "PAPER" in outcome.detail


async def test_a_broker_failure_is_reported_not_raised(world, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.live_execution_gateway as gateway

    async def broken(_settings, _session):  # noqa: ANN001
        raise ConnectionError("broker down")

    monkeypatch.setattr(gateway, "live_order_adapter", broken)
    outcome = await module._close_all(LIVE, reason="test", source="web")
    assert outcome.ran is False and "broker app" in outcome.detail


async def test_the_exit_sweep_stands_aside_while_it_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import live_exit_manager

    async def running(_settings):  # noqa: ANN001
        return True

    async def never(*_args):  # noqa: ANN002
        raise AssertionError("the sweep must not run during close all")

    monkeypatch.setattr(live_exit_manager, "_close_all_running", running)
    monkeypatch.setattr(live_exit_manager, "_sweep", never)
    outcome = await live_exit_manager.sweep_live_exits(LIVE, SimpleNamespace())
    assert outcome.ran is False and outcome.step == "close_all"


async def test_a_stop_that_fills_while_it_is_cancelled_gets_no_exit_beside_it(world) -> None:
    world.positions = [position("SBIN", "-40"), position("TCS", "10")]
    world.book = [order("1", "SBIN"), order("2", "TCS")]
    world.on_cancel = lambda: setattr(world, "positions", [position("SBIN", "0"), position("TCS", "10")])
    outcome = await module._close_all(LIVE, reason="test", source="web")
    assert [item["instrument_token"] for item in world.exits] == ["NSE_EQ|TCS"]
    assert outcome.complete
    assert any(line.symbol == "SBIN" and line.action == "SKIPPED" for line in outcome.lines)


async def test_an_entry_that_fills_while_it_is_cancelled_is_closed_too(world) -> None:
    world.book = [order("3", "INFY", client="ours-entry")]
    world.ours = {"ours-entry"}
    world.on_cancel = lambda: setattr(world, "positions", [position("INFY", "7")])
    await module._close_all(LIVE, reason="test", source="web")
    assert [(item["side"], item["quantity"]) for item in world.exits] == [("SELL", 7)]
