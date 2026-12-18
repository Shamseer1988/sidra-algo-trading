"""18 December 2026: the sweep closed candles that had opened seconds before."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.services.candle_aggregation import FLUSH_GRACE_SECONDS, CandleAggregationService, MarketTick

MINUTE = datetime(2026, 12, 18, 5, 50, tzinfo=UTC)  # 11:20 AM IST


def tick(token: str, seconds: float, cumulative: int) -> MarketTick:
    at = MINUTE + timedelta(seconds=seconds)
    return MarketTick(token, Decimal("100"), cumulative, at, at)


async def test_a_candle_opened_while_the_sweep_runs_is_not_closed_by_it():
    done: list = []
    service: CandleAggregationService

    async def store(candle, **_):
        done.append((candle.instrument_token, candle.opened_at, candle.tick_count))
        if candle.instrument_token == "A" and candle.opened_at == MINUTE:
            # While A's candle is being stored, B trades in the new minute.
            await service.consume(tick("B", 61, 300))

    service = CandleAggregationService(60, store)
    for token in ("A", "B"):
        await service.consume(tick(token, 1, 100))
        await service.consume(tick(token, 30, 200))
    await service.flush_expired(MINUTE + timedelta(seconds=60 + FLUSH_GRACE_SECONDS))
    assert done == [("A", MINUTE, 2), ("B", MINUTE, 2)]
    # B's new minute is still open and gathers the rest of its ticks.
    await service.consume(tick("B", 100, 900))
    await service.consume(tick("B", 121, 950))
    assert done[-1] == ("B", MINUTE + timedelta(minutes=1), 2)


async def test_the_next_tick_closes_a_trading_share_before_the_sweep_does():
    done: list = []

    async def store(candle, **_):
        done.append(candle.opened_at)

    service = CandleAggregationService(60, store)
    await service.consume(tick("A", 1, 100))
    await service.flush_expired(MINUTE + timedelta(seconds=60 + FLUSH_GRACE_SECONDS - 1))
    assert done == []
    await service.consume(tick("A", 60.5, 150))
    assert done == [MINUTE]
