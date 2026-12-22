"""22 December 2026: a dropped feed came back beside its replacement and shares were refused all day."""

import asyncio
import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from upstox_client.feeder import market_data_streamer_v3

from app import worker
from app.services import upstox_market_data
from app.services.upstox_market_data import UpstoxMarketDataService


class SlowSocket:
    """The SDK's feeder, except the network: opens after a moment, and a close before that does nothing."""

    made: list["SlowSocket"] = []

    def __init__(self, *, on_open, on_message, on_error, on_close, **_):  # noqa: ANN001, ANN003
        self.on_open, self.on_close = on_open, on_close
        self.is_open = False
        SlowSocket.made.append(self)

    def connect(self) -> None:
        def opening() -> None:
            time.sleep(0.05)
            self.is_open = True
            self.on_open(self)

        threading.Thread(target=opening, daemon=True).start()

    def subscribe(self, keys, mode=None) -> None:  # noqa: ANN001
        pass

    def disconnect(self) -> None:
        if self.is_open:
            self.is_open = False
            self.on_close(self, 1000, "")

    def drop(self) -> None:
        self.is_open = False
        threading.Thread(target=self.on_close, args=(self, 1006, "network"), daemon=True).start()


def message(price: float) -> dict:
    now = int(datetime.now(UTC).timestamp() * 1000)
    return {"feeds": {"NSE_EQ|A": {"ltpc": {"ltp": price, "ltt": str(now)}}}}


@pytest.fixture
def feed(monkeypatch):
    SlowSocket.made = []
    monkeypatch.setattr(market_data_streamer_v3, "MarketDataFeederV3", SlowSocket)
    monkeypatch.setattr(upstox_market_data, "feed_subscriptions", lambda _settings: ["NSE_EQ|A"])
    redis = AsyncMock()
    redis.pipeline = MagicMock(return_value=MagicMock(execute=AsyncMock()))
    ticks: list = []

    async def on_tick(tick) -> None:  # noqa: ANN001
        ticks.append(tick.price)

    service = UpstoxMarketDataService(SimpleNamespace(upstox_access_token="t"), redis, on_tick, "t")
    return service, ticks


async def test_a_dropped_feed_does_not_reconnect_beside_its_replacement(feed):
    service, ticks = feed
    running = asyncio.create_task(service.run_forever())
    await asyncio.sleep(0.2)
    streamer = service._streamer
    service._on_message(message(100))
    await asyncio.sleep(0.05)
    assert len(ticks) == 1

    SlowSocket.made[0].drop()
    await asyncio.wait_for(running, 2)  # The worker sees this and starts a new service.
    await asyncio.sleep(0.2)
    assert [socket for socket in SlowSocket.made if socket.is_open] == []

    streamer.emit("message", message(101))
    await asyncio.sleep(0.05)
    assert len(ticks) == 1


async def test_the_catch_up_fetch_never_raises_into_the_worker(monkeypatch):
    monkeypatch.setattr(worker, "backfill_today_candles", AsyncMock(side_effect=RuntimeError("503")))
    await worker._catch_up_today(object(), object(), access_token="t")


async def test_a_replaced_feeds_catch_up_is_stopped():
    task = asyncio.create_task(asyncio.sleep(60))
    await worker._cancel(task)
    assert task.cancelled()
    await worker._cancel(None)
