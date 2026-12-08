"""The advisory day type: what it calls a day, why, and that it can never stop a candle."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.services import day_type as day_type_module
from app.services.candle_aggregation import MarketCalculationPersistenceService
from app.services.day_type import (
    DAY_TYPE_KEY,
    RANGE,
    TREND_DOWN,
    TREND_UP,
    UNDECIDED,
    VOLATILE,
    classify_day,
    compute_and_store_day_type,
    read_day_type,
)
from app.services.market_calculations import CompletedCandle, session_trend

IST = ZoneInfo("Asia/Kolkata")
SESSION = date(2026, 11, 30)


def candle(index: int, open_: str, close: str) -> CompletedCandle:
    opened_at = datetime(2026, 11, 30, 9, 15, tzinfo=IST).astimezone(UTC) + timedelta(minutes=index)
    o, c = Decimal(open_), Decimal(close)
    return CompletedCandle(
        instrument_token="NSE_INDEX|Nifty 50",
        timeframe_seconds=60,
        opened_at=opened_at,
        closed_at=opened_at + timedelta(minutes=1),
        open=o,
        high=max(o, c) + Decimal("1"),
        low=min(o, c) - Decimal("1"),
        close=c,
        volume=0,
        tick_count=5,
    )


def values(
    *,
    last: float,
    or_high: float = 100.0,
    or_low: float = 98.0,
    complete: bool = True,
    efficiency: float = 0.4,
    move: float = 0.5,
    daily_atr: float = 10.0,
    gap: float = 0.1,
) -> dict:
    return {
        "last_close": last,
        "opening_range": {"high": or_high, "low": or_low, "complete": complete},
        "session_trend": {"open": 99.0, "move_percent": move, "efficiency": efficiency},
        "daily_atr": daily_atr,
        "gap_percent": gap,
    }


# --- session_trend ------------------------------------------------------------


def test_a_straight_line_is_fully_efficient_and_a_round_trip_is_not() -> None:
    straight = [candle(i, str(100 + i), str(101 + i)) for i in range(10)]
    trend = session_trend(straight)
    assert trend["efficiency"] == 1.0
    assert trend["move_percent"] == 10.0

    round_trip = [candle(i, "100", c) for i, c in enumerate(["105", "100", "105", "100"])]
    assert session_trend(round_trip)["efficiency"] == 0.0


def test_no_candles_is_no_trend_rather_than_an_error() -> None:
    assert session_trend([]) == {"open": None, "move_percent": None, "efficiency": None}


# --- classify_day ---------------------------------------------------------------


def test_nothing_is_decided_before_the_opening_range_completes() -> None:
    result = classify_day(values(last=101, complete=False))
    assert result["day_type"] == UNDECIDED
    assert result["allowed_sides"] == []


def test_a_straight_move_above_the_opening_range_is_a_trend_up_day() -> None:
    result = classify_day(values(last=101, efficiency=0.4, move=0.6))
    assert result["day_type"] == TREND_UP
    assert result["allowed_sides"] == ["LONG"]
    assert "NIFTY is above its opening range" in result["reasons"]


def test_a_straight_move_below_the_opening_range_is_a_trend_down_day() -> None:
    result = classify_day(values(last=97, efficiency=0.4, move=-0.6))
    assert result["day_type"] == TREND_DOWN
    assert result["allowed_sides"] == ["SHORT"]


def test_a_choppy_break_is_not_called_a_trend() -> None:
    result = classify_day(values(last=101, efficiency=0.1, move=0.2))
    assert result["day_type"] == RANGE
    assert result["allowed_sides"] == ["LONG", "SHORT"]


def test_inside_the_opening_range_is_a_range_day() -> None:
    assert classify_day(values(last=99))["day_type"] == RANGE


def test_breadth_that_disagrees_keeps_a_break_from_being_a_trend() -> None:
    weak = classify_day(values(last=101, move=0.6), breadth={"ratio": 0.3})
    assert weak["day_type"] == RANGE
    assert "Breadth does not confirm the move up" in weak["reasons"]
    strong = classify_day(values(last=101, move=0.6), breadth={"ratio": 0.7})
    assert strong["day_type"] == TREND_UP


def test_an_opening_range_that_spent_the_day_is_volatile() -> None:
    result = classify_day(values(last=101, or_high=110, or_low=100, daily_atr=10))
    assert result["day_type"] == VOLATILE
    assert result["allowed_sides"] == []


def test_extreme_vix_stands_aside_whatever_the_index_did() -> None:
    result = classify_day(values(last=101), vix_state={"state": "EXTREME", "level": 30.0})
    assert result["day_type"] == VOLATILE


def test_missing_inputs_do_not_raise() -> None:
    assert classify_day({})["day_type"] == UNDECIDED


# --- storage --------------------------------------------------------------------


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, **_: object) -> bool:
        self.values[key] = value
        return True

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hset(self, key: str, field: str, value: str) -> int:
        self.hashes.setdefault(key, {})[field] = value
        return 1

    async def rpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    async def lrange(self, key: str, start: int, end: int) -> list[str]:
        return list(self.lists.get(key, []))

    async def expire(self, *_: object) -> bool:
        return True


SETTINGS = SimpleNamespace(
    upstox_india_vix_key="NSE_INDEX|India VIX",
    india_vix_calm_below=13.0,
    india_vix_stressed_above=18.0,
    india_vix_extreme_above=25.0,
    market_regime_enabled=False,
    nifty_benchmark_token="NSE_INDEX|Nifty 50",
)


async def test_the_verdict_is_stored_and_each_change_is_logged_once(monkeypatch) -> None:
    monkeypatch.setattr(day_type_module, "_today", lambda: SESSION)
    redis = FakeRedis()
    await compute_and_store_day_type(redis, SETTINGS, SESSION, values(last=99))
    await compute_and_store_day_type(redis, SETTINGS, SESSION, values(last=99))
    await compute_and_store_day_type(redis, SETTINGS, SESSION, values(last=101, move=0.6))

    stored, changes = await read_day_type(redis)
    assert stored["day_type"] == TREND_UP
    assert stored["version"] == "day-type-v1"
    assert [(c["from"], c["to"]) for c in changes] == [(None, RANGE), (RANGE, TREND_UP)]


async def test_a_backfilled_past_session_never_overwrites_today(monkeypatch) -> None:
    monkeypatch.setattr(day_type_module, "_today", lambda: SESSION)
    redis = FakeRedis()
    assert await compute_and_store_day_type(redis, SETTINGS, date(2026, 11, 27), values(last=101)) is None
    assert DAY_TYPE_KEY not in redis.values


async def test_yesterdays_verdict_is_not_shown_as_todays(monkeypatch) -> None:
    redis = FakeRedis()
    redis.values[DAY_TYPE_KEY] = json.dumps({"session_date": "2026-11-27", "day_type": TREND_UP})
    monkeypatch.setattr(day_type_module, "_today", lambda: SESSION)
    assert await read_day_type(redis) == (None, [])


async def test_breadth_feeds_the_verdict(monkeypatch) -> None:
    monkeypatch.setattr(day_type_module, "_today", lambda: SESSION)
    redis = FakeRedis()
    redis.hashes[f"market:breadth:{SESSION.isoformat()}"] = {"a": "0", "b": "0", "c": "0", "d": "1"}
    result = await compute_and_store_day_type(redis, SETTINGS, SESSION, values(last=101, move=0.6))
    assert result["day_type"] == RANGE
    assert result["metrics"]["breadth_ratio"] == 0.25


# --- it can never stop a candle ---------------------------------------------------


async def test_a_failure_in_the_day_type_is_swallowed(monkeypatch) -> None:
    async def explode(*_: object, **__: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("app.services.candle_aggregation.compute_and_store_day_type", explode)
    service = MarketCalculationPersistenceService(SETTINGS, FakeRedis())
    benchmark = candle(0, "100", "101")
    await service._update_day_type(benchmark, values(last=101))  # must not raise


async def test_breadth_is_recorded_when_the_regime_switch_is_off() -> None:
    redis = FakeRedis()
    service = MarketCalculationPersistenceService(SETTINGS, redis)
    share = replace(candle(0, "100", "101"), instrument_token="NSE_EQ|INE002A01018")
    await service._update_day_type(share, {"vwap": 100.0, "last_close": 101.0})
    assert redis.hashes[f"market:breadth:{share.session_date.isoformat()}"] == {"NSE_EQ|INE002A01018": "1"}


def test_one_minute_noise_inside_a_five_minute_bar_does_not_count_as_movement() -> None:
    # Two 5-minute bars that each close 5 higher, with a zigzag inside each.
    zigzag = ["104", "98", "104", "98", "105", "109", "103", "109", "103", "110"]
    trend = session_trend([candle(i, "100", c) for i, c in enumerate(zigzag)])
    assert trend["efficiency"] == 1.0
