"""Tick aggregation and completed-candle persistence for market calculations."""

import contextlib
import json
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import structlog
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.db.models import MarketCandle, MarketIndicatorSnapshot
from app.db.session import SessionLocal
from app.services.data_quality import MarketDataQualityService
from app.services.day_type import compute_and_store_day_type
from app.services.market_calculations import (
    MARKET_TIMEZONE,
    CompletedCandle,
    is_regular_market_timestamp,
)
from app.services.market_regime import compute_and_store_regime, update_breadth_marker
from app.services.paper_execution import PaperOrderManager
from app.services.paper_journal import update_outcomes
from app.services.rolling_indicators import RollingIndicatorEngine
from app.services.trading_calendar import DEFAULT_TRADING_CALENDAR, TradingCalendar

DAILY_TIMEFRAME_SECONDS = 86_400
# Shares per query when the scanner loads its volume baselines at startup.
WARMUP_TOKENS_PER_QUERY = 25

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


# Redis hash the scanner publishes: how many live candles were official, how many built.
CANDLE_SOURCE_KEY = "scanner:candle_source"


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


# Official candles held per share while the price queue catches up with them.
OFFICIAL_MINUTES_KEPT = 15

# A minute is closed by the share's own first tick of the next one when it trades,
# which also carries the feed's official candle for it. The sweep waits this long
# past the minute before closing the quiet ones itself.
FLUSH_GRACE_SECONDS = 2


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
        # Last known valid close per instrument/session for quiet-minute carry-forward.
        self._last_close: dict[str, tuple[date, Decimal]] = {}
        # The provider's own 1-minute candle for the latest minutes, from the feed.
        self._official: dict[str, dict[datetime, tuple[Decimal, Decimal, Decimal, Decimal, int]]] = {}
        self.official_count = 0
        self.built_count = 0

    def observe_official(
        self,
        instrument_token: str,
        opened_at: datetime,
        open_: Decimal,
        high: Decimal,
        low: Decimal,
        close: Decimal,
        volume: int,
    ) -> None:
        """Remember the feed's candle for a minute; a later one for it replaces this."""
        if self._timeframe_seconds != 60 or low <= 0 or high < low:
            return
        minutes = self._official.setdefault(instrument_token, {})
        minutes[_bucket_start(opened_at, 60)] = (open_, high, low, close, volume)
        # Candles arrive ahead of the queued prices, so keep more than the queue can lag.
        while len(minutes) > OFFICIAL_MINUTES_KEPT:
            del minutes[min(minutes)]

    def _completed(self, candle: _OpenCandle) -> CompletedCandle:
        """The minute as the provider states it, else as built from price updates.

        The feed sends a price now and then rather than every trade, so a built
        candle misses the opening auction and the extremes between updates.
        """
        built = candle.complete()
        official = self._official.get(built.instrument_token, {}).pop(built.opened_at, None)
        if official is None:
            self.built_count += 1
            return built
        self.official_count += 1
        open_, high, low, close, volume = official
        # The feed's 09:15 candle opens at the auction price but leaves that price out
        # of its high and low; the exchange's own candle includes it.
        return replace(
            built,
            open=open_,
            high=max(high, open_, close, built.high),
            low=min(low, open_, close, built.low),
            close=close,
            volume=volume,
        )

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
            completed = self._completed(current)
            self._last_close[completed.instrument_token] = (completed.session_date, completed.close)
            await self._on_completed(completed)
            return
        current.update(tick, volume_delta)

    async def flush_expired(self, now: datetime | None = None) -> None:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        due = timedelta(seconds=self._timeframe_seconds + FLUSH_GRACE_SECONDS)
        expired = [token for token, candle in self._open.items() if candle.opened_at + due <= current_time]
        for token in expired:
            # Looked up again, because the list above was taken before the awaits
            # below. Storing a candle takes a moment, five hundred of them most of a
            # minute, and the feed keeps running meanwhile: a share's first tick of
            # the new minute replaces its candle here. Popping by token alone then
            # closed that new candle seconds after it opened, with a tick or two,
            # and the real one was refused as a duplicate. On 18 December 2026 that
            # was three quarters of the day's minutes, most of their volume lost.
            candle = self._open.get(token)
            if candle is None or candle.opened_at + due > current_time:
                continue
            del self._open[token]
            completed = self._completed(candle)
            self._last_close[completed.instrument_token] = (completed.session_date, completed.close)
            await self._on_completed(completed)

        # Synthetic zero-volume carry-forward for quiet minutes ONLY when global feed health is confirmed.
        if self._data_quality is None or not self._last_close:
            return
        if not await self._data_quality.refresh_global_feed_health(current_time):
            return
        prev_bucket = _bucket_start(current_time, self._timeframe_seconds) - timedelta(seconds=self._timeframe_seconds)
        if not is_regular_market_timestamp(prev_bucket, self._calendar):
            return
        if not self._data_quality.is_bucket_feed_active(prev_bucket, current_time):
            return
        prev_session = prev_bucket.astimezone(MARKET_TIMEZONE).date()
        closed_at = prev_bucket + timedelta(seconds=self._timeframe_seconds)
        for token, (last_session, last_close) in list(self._last_close.items()):
            if last_session != prev_session:
                continue
            # Skip only while the quiet minute itself is still being built. A candle
            # already open for the *next* minute means the share traded early in it,
            # before this flush ran; skipping then (as until 9 Dec 2026) left the
            # quiet minute missing for good, and the data-quality gate, which allows
            # no missing minute, refused the share for the rest of the session.
            open_candle = self._open.get(token)
            if open_candle is not None and open_candle.opened_at <= prev_bucket:
                continue
            if self._data_quality.has_bucket(token, prev_session, prev_bucket):
                continue
            await self._on_completed(
                CompletedCandle(
                    instrument_token=token,
                    timeframe_seconds=self._timeframe_seconds,
                    opened_at=prev_bucket,
                    closed_at=closed_at,
                    open=last_close,
                    high=last_close,
                    low=last_close,
                    close=last_close,
                    volume=0,
                    tick_count=0,
                    is_synthetic=True,
                )
            )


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
        calendar: TradingCalendar | None = None,
    ) -> None:
        self._settings = settings
        self._redis = redis
        self._on_snapshot = on_snapshot
        self._benchmark_token = benchmark_token or settings.nifty_benchmark_token
        self._data_quality = data_quality
        self._calendar = (
            calendar
            if calendar is not None
            else (
                TradingCalendar.from_settings(settings)
                if hasattr(settings, "calendar_confirmed_years")
                else DEFAULT_TRADING_CALENDAR
            )
        )
        # {(instrument_token, session_date): {"HH:MM": average_volume}} - one query per instrument/session.
        self._tod_baseline: dict[tuple[str, date], dict[str, float]] = {}
        # {(instrument_token, session_date): list[CompletedCandle]} - daily candles are constant all session.
        self._daily_cache: dict[tuple[str, date], list[CompletedCandle]] = {}
        self._session_loaded: set[tuple[str, date]] = set()
        self._newest_session: date | None = None
        self._rolling = RollingIndicatorEngine(
            opening_range_minutes=getattr(settings, "opening_range_minutes", 15),
            fast_ema_period=getattr(settings, "ema_fast_period", 9),
            slow_ema_period=getattr(settings, "ema_slow_period", 21),
            volume_lookback=getattr(settings, "volume_lookback_candles", 20),
            atr_period=getattr(settings, "atr_period", 14),
            benchmark_token=self._benchmark_token,
            calendar=self._calendar,
        )
        self._last_telemetry_publish: float = 0.0

    @property
    def rolling_engine(self) -> RollingIndicatorEngine:
        return self._rolling

    def _forget_earlier_sessions(self, session_date: date) -> None:
        """Drop the finished days' caches when a newer session starts; the worker runs for weeks."""
        if self._newest_session is not None and session_date <= self._newest_session:
            return
        self._newest_session = session_date
        self._tod_baseline = {key: value for key, value in self._tod_baseline.items() if key[1] >= session_date}
        self._daily_cache = {key: value for key, value in self._daily_cache.items() if key[1] >= session_date}
        self._session_loaded = {key for key in self._session_loaded if key[1] >= session_date}

    async def warmup_session(self, session_date: date, instrument_tokens: list[str]) -> dict[str, int]:
        """Batch-load today's bars, prior daily bars, and RVOL baselines once at startup."""
        self._forget_earlier_sessions(session_date)
        tokens = list(dict.fromkeys([self._benchmark_token, *instrument_tokens]))
        if not tokens:
            return {"instruments": 0, "intraday_bars": 0, "daily_bars": 0}
        async with SessionLocal() as session:
            # 1. Batch-load prior daily candles for all instruments.
            daily_rows = list(
                (
                    await session.scalars(
                        select(MarketCandle)
                        .where(
                            MarketCandle.instrument_token.in_(tokens),
                            MarketCandle.timeframe_seconds == DAILY_TIMEFRAME_SECONDS,
                            MarketCandle.session_date < session_date,
                        )
                        .order_by(MarketCandle.instrument_token, MarketCandle.opened_at.desc())
                    )
                ).all()
            )
            daily_by_token: dict[str, list[CompletedCandle]] = {}
            limit_days = self._settings.daily_history_sessions
            for row in daily_rows:
                bucket = daily_by_token.setdefault(row.instrument_token, [])
                if len(bucket) < limit_days:
                    bucket.append(_as_completed(row))

            # 2. Recent intraday volumes for the RVOL time-of-day baselines. A few
            # shares at a time and only the columns used: the whole list at once is
            # millions of rows, and 500 shares ran the worker out of memory.
            lookback_start = session_date - timedelta(days=max(self._settings.rvol_baseline_sessions * 2 + 7, 25))
            max_sessions = self._settings.rvol_baseline_sessions
            # {token: {"HH:MM": [total volume, sessions counted]}}
            tod_by_token: dict[str, dict[str, list[int]]] = {}
            for start in range(0, len(tokens), WARMUP_TOKENS_PER_QUERY):
                hist_rows = await session.execute(
                    select(
                        MarketCandle.instrument_token,
                        MarketCandle.session_date,
                        MarketCandle.opened_at,
                        MarketCandle.volume,
                    )
                    .where(
                        MarketCandle.instrument_token.in_(tokens[start : start + WARMUP_TOKENS_PER_QUERY]),
                        MarketCandle.timeframe_seconds == self._settings.candle_timeframe_seconds,
                        MarketCandle.session_date < session_date,
                        MarketCandle.session_date >= lookback_start,
                    )
                    .order_by(
                        MarketCandle.instrument_token,
                        MarketCandle.session_date.desc(),
                        MarketCandle.opened_at.asc(),
                    )
                )
                seen: dict[str, list[date]] = {}
                for token, day, opened_at, volume in hist_rows:
                    seen_days = seen.setdefault(token, [])
                    if day not in seen_days:
                        if len(seen_days) >= max_sessions:
                            continue
                        seen_days.append(day)
                    minute_key = opened_at.astimezone(MARKET_TIMEZONE).strftime("%H:%M")
                    entry = tod_by_token.setdefault(token, {}).setdefault(minute_key, [0, 0])
                    entry[0] += volume
                    entry[1] += 1

            # 3. Batch-load today's already-stored candles (benchmark first for RS alignment).
            today_rows = list(
                (
                    await session.scalars(
                        select(MarketCandle)
                        .where(
                            MarketCandle.instrument_token.in_(tokens),
                            MarketCandle.timeframe_seconds == self._settings.candle_timeframe_seconds,
                            MarketCandle.session_date == session_date,
                        )
                        .order_by(MarketCandle.opened_at.asc())
                    )
                ).all()
            )

        for token in tokens:
            daily_list = daily_by_token.get(token, [])
            raw_tod = tod_by_token.get(token, {})
            baseline = {k: round(total / count, 4) for k, (total, count) in raw_tod.items() if count}
            self._daily_cache[(token, session_date)] = daily_list
            self._tod_baseline[(token, session_date)] = baseline
            self._rolling.set_daily_context(token, session_date, daily_list, baseline)
            self._session_loaded.add((token, session_date))

        # Feed benchmark bars first, then equities, into the rolling engine and data-quality tracker.
        bench_today = [_as_completed(r) for r in today_rows if r.instrument_token == self._benchmark_token]
        other_today = [_as_completed(r) for r in today_rows if r.instrument_token != self._benchmark_token]
        for bar in (*bench_today, *other_today):
            self._rolling.update(bar)
            if self._data_quality is not None:
                self._data_quality.seed_completed_bucket(bar.instrument_token, bar.session_date, bar.opened_at)

        logger.info(
            "scanner.rolling_warmup_complete",
            session_date=session_date.isoformat(),
            instruments=len(tokens),
            intraday_bars=len(today_rows),
            daily_bars=len(daily_rows),
        )
        return {"instruments": len(tokens), "intraday_bars": len(today_rows), "daily_bars": len(daily_rows)}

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
        cache_key = (instrument_token, session_date)
        cached = self._daily_cache.get(cache_key)
        if cached is not None:
            return cached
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
        result = [_as_completed(row) for row in rows.all()]
        self._daily_cache[cache_key] = result
        return result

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

    async def _ensure_rolling_seeded(self, session, instrument_token: str, timeframe_seconds: int, session_date: date) -> None:
        """Seed one cold instrument (and benchmark) from DB once per session if not warmed up."""
        self._forget_earlier_sessions(session_date)
        for token in (self._benchmark_token, instrument_token):
            key = (token, session_date)
            if not self._rolling.has_daily_context(token, session_date):
                daily_candles = await self._daily_candles(session, token, session_date)
                tod_baseline = await self._time_of_day_baseline(session, token, session_date)
                self._rolling.set_daily_context(token, session_date, daily_candles, tod_baseline)
            if key not in self._session_loaded:
                self._session_loaded.add(key)
                prior_rows = list(
                    (
                        await session.scalars(
                            select(MarketCandle)
                            .where(
                                MarketCandle.instrument_token == token,
                                MarketCandle.timeframe_seconds == timeframe_seconds,
                                MarketCandle.session_date == session_date,
                            )
                            .order_by(MarketCandle.opened_at)
                        )
                    ).all()
                )
                for item in prior_rows:
                    bar = _as_completed(item)
                    if not self._rolling.has_bar(bar.instrument_token, bar.session_date, bar.opened_at):
                        self._rolling.update(bar)

    async def persist_completed(self, candle: CompletedCandle, *, notify_snapshot: bool = True) -> None:
        if candle.is_synthetic:
            # Quiet zero-volume carry-forward: update data quality and rolling RVOL
            # in memory/Redis only. Never write fake candles to Postgres, never fill
            # paper orders, and never trigger strategy signals on synthetic bars.
            quality_snapshot = await self._data_quality.observe_synthetic(candle) if self._data_quality else None
            values = self._rolling.update(candle)
            values["is_synthetic"] = True
            if quality_snapshot is not None:
                values["data_quality"] = quality_snapshot.as_dict()
            await self._redis.set(
                f"market:indicator:{candle.instrument_token}",
                json.dumps(values),
                ex=60 * 60 * 18,
            )
            return

        # A real candle for a minute already written off as quiet is stored and
        # counted, but too late to act on.
        late = self._rolling.is_quiet_bar(candle.instrument_token, candle.session_date, candle.opened_at)
        if not late and self._rolling.has_bar(candle.instrument_token, candle.session_date, candle.opened_at):
            return

        quality_snapshot = await self._data_quality.observe_completed(candle) if self._data_quality else None
        async with SessionLocal() as session:
            # Ensure cold instruments (or tests without warmup_session) load today's prior bars once.
            await self._ensure_rolling_seeded(
                session, candle.instrument_token, candle.timeframe_seconds, candle.session_date
            )
            insert_stmt = (
                pg_insert(MarketCandle)
                .values(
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
                .on_conflict_do_nothing(
                    index_elements=["instrument_token", "timeframe_seconds", "opened_at"]
                )
                .returning(MarketCandle.id)
            )
            inserted_id = await session.scalar(insert_stmt)
            if inserted_id is None:
                # Duplicate bar already persisted (e.g., backfill vs live race); update memory and exit.
                self._rolling.update(candle)
                await session.rollback()
                return

            values = self._rolling.update(candle)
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
                await session.rollback()
                return
        await self._redis.set(
            f"market:indicator:{candle.instrument_token}",
            json.dumps(values),
            ex=60 * 60 * 18,
        )
        now_mono = time.monotonic()
        if now_mono - self._last_telemetry_publish >= 15.0:
            self._last_telemetry_publish = now_mono
            with contextlib.suppress(Exception):
                await self._redis.set(
                    "scanner:telemetry",
                    json.dumps({**self._rolling.telemetry(), "updated_at": datetime.now(UTC).isoformat()}),
                    ex=60 * 60 * 18,
                )
        if late:
            return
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
