"""Tick aggregation and completed-candle persistence for market calculations."""

import json
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import structlog
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.db.models import MarketCandle, MarketIndicatorSnapshot
from app.db.session import SessionLocal
from app.services.data_quality import MarketDataQualityService
from app.services.day_type import compute_and_store_day_type
from app.services.market_calculations import (
    MARKET_TIMEZONE,
    CompletedCandle,
    indicator_snapshot,
    is_regular_market_timestamp,
)
from app.services.market_regime import compute_and_store_regime, update_breadth_marker
from app.services.paper_execution import PaperOrderManager
from app.services.paper_journal import update_outcomes
from app.services.trading_calendar import DEFAULT_TRADING_CALENDAR, TradingCalendar

DAILY_TIMEFRAME_SECONDS = 86_400

logger = structlog.get_logger("candle_aggregation")


def normalize_market_timestamp(value: object, fallback: datetime) -> datetime:
    """Normalize broker timestamps (ISO, seconds, milliseconds, or microseconds)."""
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        stripped = value.strip()
        try:
            parsed = datetime.fromisoformat(stripped.replace("Z", "+00:00"))
            return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            value = stripped
    try:
        epoch = Decimal(str(value))
        if epoch > Decimal("100000000000000"):
            epoch /= Decimal("1000000")
        elif epoch > Decimal("100000000000"):
            epoch /= Decimal("1000")
        return datetime.fromtimestamp(float(epoch), tz=UTC)
    except (ArithmeticError, ValueError, TypeError, OSError, OverflowError):
        return fallback


@dataclass(frozen=True)
class MarketTick:
    instrument_token: str
    price: Decimal
    cumulative_volume: int | None
    exchange_timestamp: datetime
    received_timestamp: datetime | None = None

    def __post_init__(self) -> None:
        if self.received_timestamp is None:
            object.__setattr__(self, "received_timestamp", self.exchange_timestamp)

    @property
    def latency_ms(self) -> int:
        """Transport latency without affecting deterministic candle assignment."""
        assert self.received_timestamp is not None
        return max(int((self.received_timestamp - self.exchange_timestamp).total_seconds() * 1000), 0)


@dataclass
class _OpenCandle:
    instrument_token: str
    opened_at: datetime
    timeframe_seconds: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0
    tick_count: int = 0

    def update(self, tick: MarketTick, volume_delta: int) -> None:
        self.high = max(self.high, tick.price)
        self.low = min(self.low, tick.price)
        self.close = tick.price
        self.volume += max(volume_delta, 0)
        self.tick_count += 1

    def complete(self) -> CompletedCandle:
        return CompletedCandle(
            instrument_token=self.instrument_token,
            timeframe_seconds=self.timeframe_seconds,
            opened_at=self.opened_at,
            closed_at=self.opened_at + timedelta(seconds=self.timeframe_seconds),
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=self.volume,
            tick_count=self.tick_count,
        )


def _bucket_start(timestamp: datetime, timeframe_seconds: int) -> datetime:
    value = timestamp.astimezone(UTC)
    epoch = int(value.timestamp())
    return datetime.fromtimestamp(epoch - (epoch % timeframe_seconds), tz=UTC)


def fold_to_timeframe(candles: Iterable[CompletedCandle], timeframe_seconds: int) -> list[CompletedCandle]:
    """Combine finer candles into whole candles of ``timeframe_seconds``.

    One candle of a coarser timeframe is the finer ones inside it: the first
    one's open, the last one's close, the highest high, the lowest low, and the
    volumes added -- added because a CompletedCandle's volume is already its
    own, ``_volume_delta`` having turned the feed's running total into a
    per-candle figure before any of this.

    Buckets come from ``_bucket_start``, the same function the live aggregator
    buckets ticks with, so folded candles land on the grid the scanner will
    produce rather than on one that merely looks like it.

    A bucket short of its finer candles -- a feed gap, or a session's last
    minutes -- is still a candle of this timeframe, so it is kept and its
    ``closed_at`` stays the nominal end. Shrinking that to the last candle
    present would describe a timeframe nothing is replaying at.
    """
    buckets: dict[tuple[str, datetime], list[CompletedCandle]] = {}
    for candle in candles:
        key = (candle.instrument_token, _bucket_start(candle.opened_at, timeframe_seconds))
        buckets.setdefault(key, []).append(candle)
    folded: list[CompletedCandle] = []
    for instrument_token, opened_at in sorted(buckets):
        ordered = sorted(buckets[(instrument_token, opened_at)], key=lambda item: item.opened_at)
        folded.append(
            CompletedCandle(
                instrument_token=instrument_token,
                timeframe_seconds=timeframe_seconds,
                opened_at=opened_at,
                closed_at=opened_at + timedelta(seconds=timeframe_seconds),
                open=ordered[0].open,
                high=max(item.high for item in ordered),
                low=min(item.low for item in ordered),
                close=ordered[-1].close,
                volume=sum(item.volume for item in ordered),
                tick_count=sum(item.tick_count for item in ordered),
            )
        )
    return folded


class CandleAggregationService:
    """Produces only closed candles and tolerates feed reconnects/volume resets."""

    def __init__(
        self,
        timeframe_seconds: int,
        on_completed: Callable[[CompletedCandle], Awaitable[None]],
        *,
        calendar: TradingCalendar | None = None,
        data_quality: MarketDataQualityService | None = None,
    ) -> None:
        self._timeframe_seconds = timeframe_seconds
        self._on_completed = on_completed
        self._calendar = calendar or DEFAULT_TRADING_CALENDAR
        self._data_quality = data_quality
        self._open: dict[str, _OpenCandle] = {}
        # The highest cumulative volume seen per instrument, and the session it
        # belongs to.
        self._last_cumulative_volume: dict[str, tuple[date, int]] = {}

    def _volume_delta(self, tick: MarketTick) -> int:
        """Shares traded since the last tick, from the feed's cumulative day volume.

        A lower cumulative figure within the same session used to be read as a
        reset, and the whole day's volume so far was booked to that one tick.
        But inside a session the figure only ever rises; a lower one is an older
        snapshot that arrived late. Each websocket message is handled as its own
        coroutine, and they interleave, so that happens all day. The next
        in-order tick then added the gap a second time. Live candles carried 20
        to 100 times the exchange's volume (RELIANCE on 26 November: 2.05
        billion against the provider's 20.0 million), which corrupted session
        RVOL, the time-of-day baselines and VWAP weights.

        Now a decrease inside a session contributes nothing and leaves the high
        mark alone. Only a new session resets, and its first tick counts the
        session's volume so far, as the reset always intended.
        """
        if tick.cumulative_volume is None:
            return 0
        session = tick.exchange_timestamp.astimezone(MARKET_TIMEZONE).date()
        previous = self._last_cumulative_volume.get(tick.instrument_token)
        if previous is None:
            self._last_cumulative_volume[tick.instrument_token] = (session, tick.cumulative_volume)
            return 0
        previous_session, previous_volume = previous
        if session != previous_session:
            self._last_cumulative_volume[tick.instrument_token] = (session, tick.cumulative_volume)
            return tick.cumulative_volume
        if tick.cumulative_volume <= previous_volume:
            return 0
        self._last_cumulative_volume[tick.instrument_token] = (session, tick.cumulative_volume)
        return tick.cumulative_volume - previous_volume

    async def consume(self, tick: MarketTick) -> None:
        if not is_regular_market_timestamp(tick.exchange_timestamp, self._calendar):
            return
        if self._data_quality is not None:
            await self._data_quality.observe_tick(tick)
        bucket = _bucket_start(tick.exchange_timestamp, self._timeframe_seconds)
        current = self._open.get(tick.instrument_token)
        if current is not None and bucket < current.opened_at:
            return  # Late tick: never mutate a closed candle or introduce look-ahead data.
        volume_delta = self._volume_delta(tick)
        if current is None:
            self._open[tick.instrument_token] = _OpenCandle(
                instrument_token=tick.instrument_token,
                opened_at=bucket,
                timeframe_seconds=self._timeframe_seconds,
                open=tick.price,
                high=tick.price,
                low=tick.price,
                close=tick.price,
                volume=volume_delta,
                tick_count=1,
            )
            return
        if bucket > current.opened_at:
            # Replace the open candle before awaiting so a concurrent flush_expired()
            # cannot pop and complete this same candle during the await.
            self._open[tick.instrument_token] = _OpenCandle(
                instrument_token=tick.instrument_token,
                opened_at=bucket,
                timeframe_seconds=self._timeframe_seconds,
                open=tick.price,
                high=tick.price,
                low=tick.price,
                close=tick.price,
                volume=volume_delta,
                tick_count=1,
            )
            await self._on_completed(current.complete())
            return
        current.update(tick, volume_delta)

    async def flush_expired(self, now: datetime | None = None) -> None:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        expired = [
            token
            for token, candle in self._open.items()
            if candle.opened_at + timedelta(seconds=self._timeframe_seconds) <= current_time
        ]
        for token in expired:
            candle = self._open.pop(token)
            await self._on_completed(candle.complete())


def _as_completed(row: MarketCandle) -> CompletedCandle:
    return CompletedCandle(
        instrument_token=row.instrument_token,
        timeframe_seconds=row.timeframe_seconds,
        opened_at=row.opened_at,
        closed_at=row.closed_at,
        open=row.open,
        high=row.high,
        low=row.low,
        close=row.close,
        volume=row.volume,
        tick_count=row.tick_count,
    )


class MarketCalculationPersistenceService:
    """Stores a candle once, derives values, and exposes the latest snapshot in Redis."""

    def __init__(
        self,
        settings: Settings,
        redis: Redis,
        on_snapshot: Callable[[CompletedCandle, dict], Awaitable[None]] | None = None,
        benchmark_token: str | None = None,
        data_quality: MarketDataQualityService | None = None,
    ) -> None:
        self._settings = settings
        self._redis = redis
        self._on_snapshot = on_snapshot
        self._benchmark_token = benchmark_token or settings.nifty_benchmark_token
        self._data_quality = data_quality
        # {(instrument_token, session_date): {"HH:MM": average_volume}} - one query per instrument/session.
        self._tod_baseline: dict[tuple[str, date], dict[str, float]] = {}

    async def persist_daily_candle(self, candle: CompletedCandle) -> bool:
        """Idempotently store a daily candle. It never triggers intraday recomputation."""
        async with SessionLocal() as session:
            existing = await session.scalar(
                select(MarketCandle).where(
                    MarketCandle.instrument_token == candle.instrument_token,
                    MarketCandle.timeframe_seconds == candle.timeframe_seconds,
                    MarketCandle.opened_at == candle.opened_at,
                )
            )
            if existing is not None:
                return False
            session.add(
                MarketCandle(
                    instrument_token=candle.instrument_token,
                    timeframe_seconds=candle.timeframe_seconds,
                    session_date=candle.session_date,
                    opened_at=candle.opened_at,
                    closed_at=candle.closed_at,
                    open=candle.open,
                    high=candle.high,
                    low=candle.low,
                    close=candle.close,
                    volume=candle.volume,
                    tick_count=candle.tick_count,
                )
            )
            try:
                await session.commit()
            except Exception:
                await session.rollback()
                return False
        return True

    async def _daily_candles(self, session, instrument_token: str, session_date: date) -> list[CompletedCandle]:
        # Strictly before the session: a daily row for today -- a backfill run
        # mid-session, or Upstox's in-progress daily candle -- would put today's
        # high, low and close into yesterday's levels and today's daily ATR.
        rows = await session.scalars(
            select(MarketCandle)
            .where(
                MarketCandle.instrument_token == instrument_token,
                MarketCandle.timeframe_seconds == DAILY_TIMEFRAME_SECONDS,
                MarketCandle.session_date < session_date,
            )
            .order_by(MarketCandle.opened_at.desc())
            .limit(self._settings.daily_history_sessions)
        )
        return [_as_completed(row) for row in rows.all()]

    async def _time_of_day_baseline(self, session, instrument_token: str, session_date: date) -> dict[str, float]:
        cache_key = (instrument_token, session_date)
        cached = self._tod_baseline.get(cache_key)
        if cached is not None:
            return cached
        rows = list(
            (
                await session.scalars(
                    select(MarketCandle)
                    .where(
                        MarketCandle.instrument_token == instrument_token,
                        # The scanning timeframe, not the literal 60: these
                        # rows are bucketed by time of day to give each candle
                        # a volume to be relative to, and on any other setting
                        # the literal matched nothing -- leaving every RVOL
                        # baseline empty and the volume gate comparing against
                        # a number that was never there.
                        MarketCandle.timeframe_seconds == self._settings.candle_timeframe_seconds,
                        MarketCandle.session_date < session_date,
                    )
                    .order_by(MarketCandle.session_date.desc(), MarketCandle.opened_at.asc())
                    .limit(self._settings.rvol_baseline_sessions * 500)
                )
            ).all()
        )
        buckets: dict[str, list[int]] = {}
        distinct_sessions: list[date] = []
        for row in rows:
            if row.session_date not in distinct_sessions:
                if len(distinct_sessions) >= self._settings.rvol_baseline_sessions:
                    break
                distinct_sessions.append(row.session_date)
            minute_key = row.opened_at.astimezone(MARKET_TIMEZONE).strftime("%H:%M")
            buckets.setdefault(minute_key, []).append(row.volume)
        baseline = {key: round(sum(values) / len(values), 4) for key, values in buckets.items() if values}
        self._tod_baseline[cache_key] = baseline
        return baseline

    async def persist_completed(self, candle: CompletedCandle, *, notify_snapshot: bool = True) -> None:
        quality_snapshot = await self._data_quality.observe_completed(candle) if self._data_quality else None
        async with SessionLocal() as session:
            existing = await session.scalar(
                select(MarketCandle).where(
                    MarketCandle.instrument_token == candle.instrument_token,
                    MarketCandle.timeframe_seconds == candle.timeframe_seconds,
                    MarketCandle.opened_at == candle.opened_at,
                )
            )
            if existing is not None:
                return
            row = MarketCandle(
                instrument_token=candle.instrument_token,
                timeframe_seconds=candle.timeframe_seconds,
                session_date=candle.session_date,
                opened_at=candle.opened_at,
                closed_at=candle.closed_at,
                open=candle.open,
                high=candle.high,
                low=candle.low,
                close=candle.close,
                volume=candle.volume,
                tick_count=candle.tick_count,
            )
            session.add(row)
            try:
                await session.flush()
            except Exception:
                await session.rollback()
            current_rows = list(
                (
                    await session.scalars(
                        select(MarketCandle)
                        .where(
                            MarketCandle.instrument_token == candle.instrument_token,
                            MarketCandle.timeframe_seconds == candle.timeframe_seconds,
                            MarketCandle.session_date == candle.session_date,
                        )
                        .order_by(MarketCandle.opened_at)
                    )
                ).all()
            )
            benchmark_rows = current_rows
            if candle.instrument_token != self._benchmark_token:
                benchmark_rows = list(
                    (
                        await session.scalars(
                            select(MarketCandle)
                            .where(
                                MarketCandle.instrument_token == self._benchmark_token,
                                MarketCandle.timeframe_seconds == candle.timeframe_seconds,
                                MarketCandle.session_date == candle.session_date,
                            )
                            .order_by(MarketCandle.opened_at)
                        )
                    ).all()
                )
            daily_candles = await self._daily_candles(session, candle.instrument_token, candle.session_date)
            time_of_day_baseline = await self._time_of_day_baseline(
                session, candle.instrument_token, candle.session_date
            )
            values = indicator_snapshot(
                [_as_completed(item) for item in current_rows],
                [_as_completed(item) for item in benchmark_rows],
                opening_range_minutes=self._settings.opening_range_minutes,
                fast_ema_period=self._settings.ema_fast_period,
                slow_ema_period=self._settings.ema_slow_period,
                volume_lookback=self._settings.volume_lookback_candles,
                is_nifty=candle.instrument_token == self._benchmark_token,
                atr_period=self._settings.atr_period,
                daily_candles=daily_candles,
                time_of_day_volume_baseline=time_of_day_baseline,
            )
            if quality_snapshot is not None:
                values["data_quality"] = quality_snapshot.as_dict()
            session.add(
                MarketIndicatorSnapshot(
                    instrument_token=candle.instrument_token,
                    timeframe_seconds=candle.timeframe_seconds,
                    session_date=candle.session_date,
                    candle_opened_at=candle.opened_at,
                    values=values,
                )
            )
            try:
                await session.commit()
            except IntegrityError:
                # Another completion of this same candle bucket (a late tick racing
                # flush_expired, or backfill racing the live feed) already persisted
                # the snapshot. That path handles Redis/outcomes/notification.
                await session.rollback()
                return
        await self._redis.set(
            f"market:indicator:{candle.instrument_token}",
            json.dumps(values),
            ex=60 * 60 * 18,
        )
        if self._settings.market_regime_enabled:
            await self._update_market_regime(candle, values)
        await self._update_day_type(candle, values)
        await update_outcomes(candle)
        await PaperOrderManager().process_completed_candle(candle)
        if self._on_snapshot and notify_snapshot:
            await self._on_snapshot(candle, values)

    async def _update_day_type(self, candle: CompletedCandle, values: dict) -> None:
        """Advisory day type for the Market page. Never allowed to stop a candle.

        Nothing that decides a signal or an order reads it, so a failure here
        is logged and swallowed: the paper engine and the outcomes below must
        run whatever this does. Breadth is recorded here as well when the
        regime switch is off, because the regime path is then the only other
        writer of it and does not run.
        """
        try:
            if candle.instrument_token != self._benchmark_token:
                if not self._settings.market_regime_enabled:
                    vwap = values.get("vwap")
                    last_close = values.get("last_close")
                    if isinstance(vwap, int | float) and isinstance(last_close, int | float):
                        await update_breadth_marker(
                            self._redis, candle.session_date, candle.instrument_token, last_close > vwap
                        )
                return
            await compute_and_store_day_type(self._redis, self._settings, candle.session_date, values)
        except Exception:  # noqa: BLE001 - advisory only; see the docstring
            logger.warning("day_type.update_failed", instrument_token=candle.instrument_token, exc_info=True)

    async def _update_market_regime(self, candle: CompletedCandle, values: dict) -> None:
        if candle.instrument_token != self._benchmark_token:
            vwap = values.get("vwap")
            last_close = values.get("last_close")
            if isinstance(vwap, int | float) and isinstance(last_close, int | float):
                await update_breadth_marker(
                    self._redis, candle.session_date, candle.instrument_token, last_close > vwap
                )
            return
        vix_prior_close: float | None = None
        async with SessionLocal() as session:
            row = await session.scalar(
                select(MarketCandle)
                .where(
                    MarketCandle.instrument_token == self._settings.upstox_india_vix_key,
                    MarketCandle.timeframe_seconds == DAILY_TIMEFRAME_SECONDS,
                )
                .order_by(MarketCandle.opened_at.desc())
                .limit(1)
            )
            if row is not None:
                vix_prior_close = float(row.close)
        await compute_and_store_regime(self._redis, self._settings, candle.session_date, values, vix_prior_close)
