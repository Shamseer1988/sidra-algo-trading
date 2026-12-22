"""The stored and live candles must be the exchange's, not a sample of its prices.

On 2026-12-17 the live candles of 507 shares were compared with the official
ones for 09:15-09:20: volume was off by a median 37% and 74 candles had the
opposite colour. A short stop sat 2.55 rupees under the real high.
"""

import asyncio
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.services import official_candles
from app.services.candle_aggregation import CandleAggregationService, MarketTick
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.upstox_market_data import UpstoxMarketDataService, _minute_candle

TOKEN = "NSE_EQ|INE619A01035"


def at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 12, 17, hour, minute, second, tzinfo=MARKET_TIMEZONE)


def tick(price: str, when: datetime, volume: int) -> MarketTick:
    return MarketTick(TOKEN, Decimal(price), volume, when)


async def _aggregate(official: bool):
    done = []

    async def on_completed(candle):
        done.append(candle)

    service = CandleAggregationService(60, on_completed)
    await service.consume(tick("336.2", at(9, 15, 2), 1000))
    if official:
        service.observe_official(
            TOKEN, at(9, 15), Decimal("339.9"), Decimal("339.9"), Decimal("325.65"), Decimal("327.2"), 9000
        )
    await service.consume(tick("327.2", at(9, 15, 50), 2000))
    await service.consume(tick("327.15", at(9, 16, 1), 2100))
    return service, done[0]


async def test_the_official_minute_replaces_the_built_one():
    service, candle = await _aggregate(official=True)
    assert (candle.open, candle.high, candle.low, candle.close, candle.volume) == (
        Decimal("339.9"),
        Decimal("339.9"),
        Decimal("325.65"),
        Decimal("327.2"),
        9000,
    )
    assert (service.official_count, service.built_count) == (1, 0)


async def test_without_an_official_minute_the_built_one_stands():
    service, candle = await _aggregate(official=False)
    assert candle.open == Decimal("336.2")
    assert (service.official_count, service.built_count) == (0, 1)


def test_the_feed_message_gives_the_one_minute_candle():
    market = {
        "marketOHLC": {
            "ohlc": [
                {"interval": "1d", "open": 339.9, "high": 339.9, "low": 299.2, "close": 313.0, "ts": "1797445800000"},
                {
                    "interval": "I1",
                    "open": 313.9,
                    "high": 313.95,
                    "low": 312.75,
                    "close": 313.0,
                    "vol": "148495",
                    "ts": "1797501540000",
                },
            ]
        }
    }
    opened_at, open_, high, low, close, volume = _minute_candle(market)
    assert opened_at.astimezone(MARKET_TIMEZONE) == at(15, 29)
    assert (open_, high, low, close, volume) == (
        Decimal("313.9"),
        Decimal("313.95"),
        Decimal("312.75"),
        Decimal("313.0"),
        148495,
    )
    assert _minute_candle({}) is None
    assert _minute_candle({"marketOHLC": {"ohlc": [{"interval": "I1", "open": 1}]}}) is None


class _Response:
    def __init__(self, status: int, candles: list | None = None) -> None:
        self.status_code = status
        self._candles = candles or []

    def json(self):
        return {"data": {"candles": self._candles}}


class _Client:
    def __init__(self, responses: list) -> None:
        self.responses = responses
        self.urls: list[str] = []

    async def get(self, url: str):
        self.urls.append(url)
        return self.responses.pop(0)


async def test_stored_candles_are_rewritten_and_a_rate_limit_is_retried(monkeypatch):
    stored = []

    async def upsert(rows):
        stored.extend(rows)

    monkeypatch.setattr(official_candles, "_upsert", upsert)
    row = ["2026-12-17T09:15:00+05:30", 339.9, 339.9, 325.65, 327.2, 9000, 0]
    client = _Client([_Response(429), _Response(200, [row])])
    report = await official_candles.replace_with_official(
        [TOKEN], date(2026, 12, 17), date(2026, 12, 17), client=client, pause_seconds=0, today=date(2026, 12, 17)
    )
    assert (report.instruments, report.candles, report.failed) == (1, 1, [])
    assert stored[0]["open"] == Decimal("339.9")
    assert len(client.urls) == 2 and "intraday" in client.urls[0]


def test_a_range_ending_today_uses_history_then_the_intraday_endpoint():
    urls = official_candles._urls(TOKEN, date(2026, 11, 16), date(2026, 12, 17), date(2026, 12, 17))
    assert len(urls) == 3
    assert urls[0].endswith("2026-12-10/2026-11-16")
    assert urls[1].endswith("2026-12-16/2026-12-11")
    assert "intraday" in urls[2]


async def test_the_opening_auction_price_is_inside_the_first_candle():
    # 22 December 2026, INE180C01042: opened at 235.1, the feed's high said 233.17.
    done = []

    async def on_completed(candle):
        done.append(candle)

    service = CandleAggregationService(60, on_completed)
    await service.consume(tick("232", at(9, 15, 2), 1000))
    service.observe_official(
        TOKEN, at(9, 15), Decimal("235.1"), Decimal("233.17"), Decimal("230"), Decimal("231"), 9000
    )
    await service.consume(tick("231", at(9, 16, 1), 2100))
    assert (done[0].open, done[0].high, done[0].low) == (Decimal("235.1"), Decimal("235.1"), Decimal("230"))


async def test_the_sweep_uses_an_official_candle_still_waiting_in_the_queue():
    """22 December 2026: three first 5-minute candles had the wrong colour at 9:20."""
    done = []

    async def on_completed(candle):
        done.append(candle)

    service = CandleAggregationService(60, on_completed)
    feed = UpstoxMarketDataService(
        SimpleNamespace(upstox_access_token="t"), AsyncMock(), service.consume, "t", service.observe_official
    )
    feed._queue = asyncio.Queue()
    await service.consume(tick("433.85", at(9, 19, 40), 1000))
    # The share trades on at 09:20:00, but the consumer is busy storing other candles.
    candle = {"interval": "I1", "open": 434.5, "high": 434.75, "low": 433.85, "close": 434.15, "vol": "20192"}
    candle["ts"] = str(int(at(9, 19).timestamp() * 1000))
    feed._enqueue({"feeds": {TOKEN: {"fullFeed": {"marketFF": {"marketOHLC": {"ohlc": [candle]}}}}}})
    assert feed._queue.qsize() == 1

    await service.flush_expired(at(9, 20, 2))
    assert [(item.close, item.volume) for item in done] == [(Decimal("434.15"), 20192)]


async def test_a_malformed_candle_does_not_cost_the_message():
    def refuse(*_):
        raise ValueError("bad candle")

    feed = UpstoxMarketDataService(SimpleNamespace(upstox_access_token="t"), AsyncMock(), AsyncMock(), "t", refuse)
    feed._queue = asyncio.Queue()
    candle = {"interval": "I1", "open": 1, "high": 1, "low": 1, "close": 1, "vol": "1", "ts": "1797501540000"}
    feed._enqueue({"feeds": {TOKEN: {"fullFeed": {"marketFF": {"marketOHLC": {"ohlc": [candle]}}}}}})
    assert feed._queue.qsize() == 1


async def test_an_official_candle_survives_a_queue_minutes_behind():
    done = []

    async def on_completed(candle):
        done.append(candle)

    service = CandleAggregationService(60, on_completed)
    await service.consume(tick("100", at(9, 15, 5), 1000))
    for minute in range(15, 21):
        price = Decimal(100 + minute)
        service.observe_official(TOKEN, at(9, minute), price, price, price, price, minute)
    await service.consume(tick("100", at(9, 16, 1), 1100))
    assert (done[0].open, done[0].volume) == (Decimal("115"), 15)
