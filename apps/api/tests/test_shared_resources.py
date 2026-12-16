"""Fewer connections, fewer queries and bounded memory, with the same answers as before."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, event, select

from app.core import request_redis as pool_module
from app.core.config import get_settings
from app.core.request_redis import close_request_redis, request_redis
from app.db.models import MarketCandle, MarketIndicatorSnapshot
from app.db.session import SessionLocal, engine
from app.services import evaluation_retention, swing_data
from app.services.candle_aggregation import MarketCalculationPersistenceService
from app.services.trading_calendar import MARKET_TIMEZONE
from app.services.upstox_portfolio_streamer import state_expiry

TOKENS = [f"NSE_EQ|BATCH{n:03d}" for n in range(30)]
DAYS = [date(2026, 11, 2) + timedelta(days=n) for n in range(3)]


# --- Redis ---------------------------------------------------------------------------------


async def test_requests_share_one_connection_and_closing_a_client_keeps_it():
    url = get_settings().redis_url
    try:
        first = request_redis(url)
        await first.ping()
        await first.aclose()
        second = request_redis(url)
        assert second.connection_pool is first.connection_pool
        await second.ping()
        assert len(second.connection_pool._available_connections) == 1
    finally:
        await close_request_redis()


async def test_a_connection_redis_has_closed_is_replaced_not_handed_out():
    """Redis restarting between two requests must not fail the second one."""
    url = get_settings().redis_url
    admin = Redis.from_url(str(url), decode_responses=True)
    try:
        redis = request_redis(url)
        await redis.ping()
        dropped = redis.connection_pool._available_connections[0]
        dropped_id = await redis.client_id()
        await admin.client_kill_filter(_id=str(dropped_id))
        assert await redis.ping() is True
        assert dropped in redis.connection_pool._available_connections
    finally:
        await admin.aclose()
        await close_request_redis()
    assert not pool_module._pools


# --- candles -------------------------------------------------------------------------------


@pytest.fixture
async def stored_candles():
    async def clear() -> None:
        async with SessionLocal() as session:
            await session.execute(delete(MarketCandle).where(MarketCandle.instrument_token.in_(TOKENS)))
            await session.commit()

    await clear()
    async with SessionLocal() as session:
        for n, token in enumerate(TOKENS[:-1]):  # the last one has no candles
            for k, day in enumerate(DAYS):
                at = datetime(day.year, day.month, day.day, 3, 45, tzinfo=UTC)
                price = Decimal(100 + n + k)
                session.add(
                    MarketCandle(
                        instrument_token=token,
                        timeframe_seconds=swing_data.DAILY_TIMEFRAME_SECONDS,
                        session_date=day,
                        opened_at=at,
                        closed_at=at + timedelta(hours=6),
                        open=price,
                        high=price + 1,
                        low=price - 1,
                        close=price,
                        volume=1000 + n,
                        tick_count=1,
                    )
                )
        await session.commit()
    yield
    await clear()


async def test_many_shares_load_the_same_candles_in_two_queries(stored_candles):
    statements = []

    def record(_conn, _cursor, statement, *_rest):  # noqa: ANN001, ANN002
        if "market_candles" in statement:
            statements.append(statement)

    async with SessionLocal() as session:
        one_by_one = {t: await swing_data.load_daily(session, t, from_date=DAYS[1]) for t in TOKENS}
        event.listen(engine.sync_engine, "before_cursor_execute", record)
        try:
            together = await swing_data.load_daily_many(session, TOKENS, from_date=DAYS[1])
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", record)
    assert together == one_by_one
    assert len(statements) == 2 and together[TOKENS[-1]] == []


# --- memory --------------------------------------------------------------------------------


def test_a_new_session_drops_the_finished_ones():
    settings = SimpleNamespace(nifty_benchmark_token="NIFTY")
    service = MarketCalculationPersistenceService(settings, None)
    monday, tuesday = date(2026, 12, 7), date(2026, 12, 8)
    service._forget_earlier_sessions(monday)
    service._daily_cache[("A", monday)] = []
    service._tod_baseline[("A", monday)] = {}
    service._session_loaded.add(("A", monday))
    service._forget_earlier_sessions(monday)
    assert service._session_loaded == {("A", monday)}
    service._forget_earlier_sessions(tuesday)
    assert (service._daily_cache, service._tod_baseline, service._session_loaded) == ({}, {}, set())
    # A late candle for an earlier day must not clear the running session.
    service._session_loaded.add(("A", tuesday))
    service._forget_earlier_sessions(monday)
    assert service._session_loaded == {("A", tuesday)}


def test_the_stream_state_never_expires_during_a_session():
    expiry = state_expiry(datetime(2026, 12, 10, 14, 0, tzinfo=MARKET_TIMEZONE))
    assert expiry == datetime(2026, 12, 17, 6, 0, tzinfo=MARKET_TIMEZONE)


# --- disk ----------------------------------------------------------------------------------


async def test_only_old_snapshots_go():
    token = "NSE_EQ|SNAPPRUNE"
    today = datetime.now(UTC).date()
    old, recent = today - timedelta(days=60), today - timedelta(days=5)
    async with SessionLocal() as session:
        for day in (old, recent):
            session.add(
                MarketIndicatorSnapshot(
                    instrument_token=token,
                    timeframe_seconds=60,
                    session_date=day,
                    candle_opened_at=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
                    values={},
                )
            )
        await session.commit()
    try:
        assert await evaluation_retention.prune_old_snapshots() >= 1
        async with SessionLocal() as session:
            query = select(MarketIndicatorSnapshot.session_date).where(
                MarketIndicatorSnapshot.instrument_token == token
            )
            assert list((await session.scalars(query)).all()) == [recent]
    finally:
        async with SessionLocal() as session:
            await session.execute(
                delete(MarketIndicatorSnapshot).where(MarketIndicatorSnapshot.instrument_token == token)
            )
            await session.commit()
