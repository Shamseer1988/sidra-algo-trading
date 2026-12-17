"""The stored and live candles must be the exchange's, not a sample of its prices.

On 2026-12-17 the live candles of 507 shares were compared with the official
ones for 09:15-09:20: volume was off by a median 37% and 74 candles had the
opposite colour. A short stop sat 2.55 rupees under the real high.
"""

from datetime import date, datetime
from decimal import Decimal

from app.services import official_candles
from app.services.candle_aggregation import CandleAggregationService, MarketTick
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.upstox_market_data import _minute_candle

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
