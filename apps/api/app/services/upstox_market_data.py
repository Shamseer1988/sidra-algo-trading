"""Upstox V3 market-data adapter for PAPER scanning only.

It uses Upstox's official Python SDK to decode its Protobuf WebSocket feed.  This
module intentionally exposes no trading, portfolio, or order operation.
"""

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import structlog
from redis.asyncio import Redis

from app.core.config import Settings
from app.services.candle_aggregation import MarketTick, normalize_market_timestamp
from app.services.firstock.market_data import CONNECTION_STATE_KEY, LAST_TICK_KEY
from app.services.orderbook_liquidity import DEPTH_TTL_SECONDS, MARKET_DEPTH_PREFIX, extract_orderbook


def configured_subscriptions(settings: Settings) -> list[str]:
    return [value.strip() for value in settings.upstox_subscriptions.split(",") if value.strip()]


def feed_subscriptions(settings: Settings) -> list[str]:
    """Live-feed instrument keys, always including the NIFTY benchmark.

    Relative strength and NIFTY regime scoring silently degrade to zero when the
    benchmark index is not streamed, so it is force-included whenever there is at
    least one configured equity subscription.
    """
    subscriptions = configured_subscriptions(settings)
    if not subscriptions:
        return subscriptions
    forced = [settings.upstox_nifty_benchmark_key]
    if settings.market_regime_enabled and settings.upstox_india_vix_key:
        forced.append(settings.upstox_india_vix_key)
    prefix = [key for key in forced if key and key not in subscriptions]
    return [*prefix, *subscriptions]


def _number(value: object) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _volume(feed: dict[str, Any]) -> int | None:
    details = feed.get("eFeedDetails") if isinstance(feed.get("eFeedDetails"), dict) else {}
    value = details.get("vtt") or feed.get("vtt")
    try:
        parsed = int(value)
        return parsed if parsed >= 0 else None
    except (TypeError, ValueError):
        return None


def _minute_candle(market: dict[str, Any]) -> tuple[datetime, Decimal, Decimal, Decimal, Decimal, int] | None:
    """The feed's own 1-minute candle (marketOHLC, interval I1), if it sent one."""
    block = market.get("marketOHLC")
    for item in (block.get("ohlc") or []) if isinstance(block, dict) else []:
        if not isinstance(item, dict) or item.get("interval") != "I1":
            continue
        values = [_number(item.get(name)) for name in ("open", "high", "low", "close")]
        try:
            opened_at = datetime.fromtimestamp(int(item["ts"]) / 1000, tz=UTC)
            volume = int(item.get("vol") or 0)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            return None
        if any(value is None for value in values):
            return None
        return (opened_at, *values, volume)
    return None


def _ltpc(feed: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    if isinstance(feed.get("ltpc"), dict):
        return feed["ltpc"], feed
    full = (
        feed.get("fullFeed")
        if isinstance(feed.get("fullFeed"), dict)
        else feed.get("ff")
        if isinstance(feed.get("ff"), dict)
        else {}
    )
    market = (
        full.get("marketFF")
        if isinstance(full.get("marketFF"), dict)
        else full.get("indexFF")
        if isinstance(full.get("indexFF"), dict)
        else full
    )
    return market.get("ltpc", {}) if isinstance(market.get("ltpc"), dict) else {}, market


class UpstoxMarketDataService:
    """Official-SDK Upstox V3 feed, normalized into the shared candle pipeline."""

    def __init__(
        self,
        settings: Settings,
        redis: Redis,
        on_tick: Callable[[MarketTick], Awaitable[None]],
        access_token: str | None = None,
        on_candle: Callable[..., None] | None = None,
    ) -> None:
        self._settings = settings
        self._redis = redis
        self._on_tick = on_tick
        self._on_candle = on_candle
        self._access_token = access_token or settings.upstox_access_token
        self._logger = structlog.get_logger("upstox.market_data")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._streamer: Any | None = None
        self._queue: asyncio.Queue[dict[str, Any]] | None = None
        self._dropped_messages: int = 0
        self._retired = False

    async def _state(self, status: str, detail: str) -> None:
        await self._redis.hset(
            CONNECTION_STATE_KEY,
            mapping={
                "status": status,
                "detail": detail,
                "updated_at": datetime.now(UTC).isoformat(),
                "provider": "UPSTOX",
            },
        )

    async def _handle_message(self, payload: dict[str, Any]) -> None:
        feeds = payload.get("feeds")
        if not isinstance(feeds, dict):
            return
        received_at = datetime.now(UTC)
        normalized_ticks: list[MarketTick] = []
        pipe = self._redis.pipeline()
        for instrument_key, raw_feed in feeds.items():
            if not isinstance(instrument_key, str) or not isinstance(raw_feed, dict):
                continue
            ltpc, full_feed = _ltpc(raw_feed)
            price = _number(ltpc.get("ltp"))
            if price is None:
                continue
            volume = _volume(full_feed)
            exchange_timestamp = normalize_market_timestamp(ltpc.get("ltt") or payload.get("currentTs"), received_at)
            depth = extract_orderbook(instrument_key, full_feed, price, received_at)
            if depth is not None:
                pipe.set(f"{MARKET_DEPTH_PREFIX}{instrument_key}", json.dumps(depth.as_dict()), ex=DEPTH_TTL_SECONDS)
            pipe.set(
                f"market:tick:{instrument_key}",
                json.dumps(
                    {
                        "instrument_token": instrument_key,
                        "price": str(price),
                        "volume": volume,
                        "exchange_timestamp": exchange_timestamp.isoformat(),
                        "received_timestamp": received_at.isoformat(),
                        "latency_ms": max(int((received_at - exchange_timestamp).total_seconds() * 1000), 0),
                        "provider": "UPSTOX",
                    }
                ),
                ex=90,
            )
            normalized_ticks.append(
                MarketTick(
                    instrument_token=instrument_key,
                    price=price,
                    cumulative_volume=volume,
                    exchange_timestamp=exchange_timestamp,
                    received_timestamp=received_at,
                )
            )
        if normalized_ticks:
            pipe.set(LAST_TICK_KEY, received_at.isoformat(), ex=90)
            await pipe.execute()
            for tick in normalized_ticks:
                await self._on_tick(tick)

    def _observe_minutes(self, payload: dict[str, Any]) -> None:
        """Hand over the feed's own minute candles the moment a message arrives.

        Not when its turn in the queue comes. Storing a minute's candles keeps the
        queue waiting for many seconds, and the sweep meanwhile closed busy shares
        from sampled prices while their official candle sat in that queue.
        """
        feeds = payload.get("feeds")
        if self._on_candle is None or not isinstance(feeds, dict):
            return
        for instrument_key, raw_feed in feeds.items():
            if not isinstance(instrument_key, str) or not isinstance(raw_feed, dict):
                continue
            minute = _minute_candle(_ltpc(raw_feed)[1])
            if minute is not None:
                self._on_candle(instrument_key, *minute)

    def _enqueue(self, payload: dict[str, Any]) -> None:
        if self._queue is None:
            return
        try:
            self._observe_minutes(payload)
        except Exception:  # noqa: BLE001 - a malformed candle must not cost the prices with it
            self._logger.exception("upstox.minute_candle_failed")
        try:
            self._queue.put_nowait(payload)
        except asyncio.QueueFull:
            self._dropped_messages += 1
            if self._dropped_messages == 1 or self._dropped_messages % 100 == 0:
                self._logger.warning("upstox.message_queue_full", dropped=self._dropped_messages)

    def _on_message(self, payload: dict[str, Any]) -> None:
        if self._retired:
            return  # A newer service has the feed; two of them would share out the candles.
        if self._loop and not self._loop.is_closed():
            if self._queue is not None:
                self._loop.call_soon_threadsafe(self._enqueue, payload)
            else:
                asyncio.run_coroutine_threadsafe(self._handle_message(payload), self._loop)

    async def _drain_messages(self, stop_event: asyncio.Event) -> None:
        assert self._queue is not None
        while not stop_event.is_set() or not self._queue.empty():
            try:
                payload = await asyncio.wait_for(self._queue.get(), timeout=0.5)
            except TimeoutError:
                continue
            try:
                await self._handle_message(payload)
            except Exception:  # noqa: BLE001 - keep feed consumer alive on malformed payload
                self._logger.exception("upstox.handle_message_failed")
            finally:
                self._queue.task_done()

    def _on_open(self) -> None:
        if self._retired:
            return
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(
                self._state("LIVE", f"Receiving Upstox data for {len(feed_subscriptions(self._settings))} instruments"),
                self._loop,
            )

    async def run_forever(self) -> None:
        if not self._access_token or not feed_subscriptions(self._settings):
            await self._state("NOT_CONFIGURED", "Set Upstox access token and confirmed instrument keys")
            return
        try:
            import upstox_client
        except ImportError:
            await self._state("DEGRADED", "Upstox SDK is unavailable in this build")
            return
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=2048)
        self._dropped_messages = 0
        stop_event = asyncio.Event()
        consumer = asyncio.create_task(self._drain_messages(stop_event), name="upstox-tick-consumer")

        def _on_close(*args: Any) -> None:
            if self._loop and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(stop_event.set)

        def _on_error(error: Any) -> None:
            self._logger.warning("upstox.streamer_error", error=str(error))
            if "401" in str(error) and self._loop and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(stop_event.set)

        configuration = upstox_client.Configuration()
        configuration.access_token = self._access_token
        self._streamer = upstox_client.MarketDataStreamerV3(
            upstox_client.ApiClient(configuration), feed_subscriptions(self._settings), "full"
        )
        # The worker replaces this service whenever the connection drops. The SDK's own
        # reconnect starts in another thread at the same moment, and disconnect() below
        # does nothing to a socket still being opened, so the old feed came back beside
        # the new one. Its candles were checked against a data-quality record that
        # nobody fills for quiet minutes, and shares were refused for the rest of the
        # day (22 December 2026, from 10:29 AM). Set before the listeners are attached,
        # because it announces itself as "autoReconnectStopped".
        self._streamer.auto_reconnect(False)
        self._streamer.on("open", self._on_open)
        self._streamer.on("message", self._on_message)
        self._streamer.on("close", _on_close)
        self._streamer.on("error", _on_error)
        self._streamer.on("autoReconnectStopped", _on_close)
        await self._state("CONNECTING", "Opening Upstox Market Data Feed V3")
        try:
            self._streamer.connect()
            await stop_event.wait()
        except asyncio.CancelledError:
            raise
        except Exception:
            self._logger.warning("upstox.connection_ended")
            await self._state("DEGRADED", "Upstox market-data connection ended")
        finally:
            self._retired = True
            stop_event.set()
            consumer.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await consumer
            if self._streamer:
                with contextlib.suppress(Exception):
                    self._streamer.disconnect()
            self._streamer = None
            self._queue = None
