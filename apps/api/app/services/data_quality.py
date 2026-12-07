"""Per-instrument market-data quality metrics and signal safety gates."""

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from redis.asyncio import Redis

from app.core.config import Settings
from app.services.market_calculations import CompletedCandle
from app.services.trading_calendar import MARKET_TIMEZONE, MarketPhase, TradingCalendar

DATA_QUALITY_PREFIX = "market:data_quality:"
DATA_QUALITY_TTL_SECONDS = 60 * 60 * 18
# Same Redis keys written by UpstoxMarketDataService and FirstockMarketDataService
# (defined as literals here to avoid importing firstock.market_data -> candle_aggregation).
CONNECTION_STATE_KEY = "firstock:connection_state"
LAST_TICK_KEY = "firstock:last_tick_at"


class DataQualityState(StrEnum):
    GOOD = "GOOD"
    DEGRADED = "DEGRADED"
    STALE = "STALE"
    INVALID = "INVALID"


class MarketTickLike(Protocol):
    instrument_token: str
    price: Decimal
    cumulative_volume: int | None
    exchange_timestamp: datetime
    received_timestamp: datetime | None


@dataclass
class _InstrumentMetrics:
    session_date: date
    received_ticks: int = 0
    duplicate_ticks: int = 0
    out_of_order_ticks: int = 0
    invalid_ticks: int = 0
    invalid_candles: int = 0
    synthetic_candles: int = 0
    stale_feed_minutes: int = 0
    total_latency_ms: int = 0
    max_latency_ms: int = 0
    last_exchange_timestamp: datetime | None = None
    last_received_timestamp: datetime | None = None
    last_fingerprint: tuple[str, str, int | None] | None = None
    received_bar_buckets: set[datetime] = field(default_factory=set)
    no_trade_buckets: set[datetime] = field(default_factory=set)
    stale_minute_buckets: set[datetime] = field(default_factory=set)
    last_published_at: datetime | None = None
    last_snapshot: "DataQualitySnapshot | None" = None


@dataclass(frozen=True)
class DataQualitySnapshot:
    instrument_token: str
    state: DataQualityState
    reason: str
    session_date: date
    expected_bars: int
    received_bars: int
    missing_buckets: tuple[str, ...]
    received_ticks: int
    duplicate_ticks: int
    out_of_order_ticks: int
    invalid_ticks: int
    average_latency_ms: int
    max_latency_ms: int
    last_exchange_timestamp: datetime | None
    last_received_timestamp: datetime | None
    observed_at: datetime
    no_trade_minutes: int = 0
    missing_data_minutes: int = 0
    synthetic_candles: int = 0
    stale_feed_minutes: int = 0
    invalid_candles: int = 0

    @property
    def allows_signals(self) -> bool:
        return self.state not in {DataQualityState.INVALID, DataQualityState.STALE}

    def as_dict(self) -> dict[str, object]:
        return {
            "instrument_token": self.instrument_token,
            "state": self.state.value,
            "reason": self.reason,
            "session_date": self.session_date.isoformat(),
            "expected_bars": self.expected_bars,
            "received_bars": self.received_bars,
            "missing_buckets": list(self.missing_buckets),
            "received_ticks": self.received_ticks,
            "duplicate_ticks": self.duplicate_ticks,
            "out_of_order_ticks": self.out_of_order_ticks,
            "invalid_ticks": self.invalid_ticks,
            "invalid_candles": self.invalid_candles,
            "no_trade_minutes": self.no_trade_minutes,
            "missing_data_minutes": self.missing_data_minutes,
            "synthetic_candles": self.synthetic_candles,
            "stale_feed_minutes": self.stale_feed_minutes,
            "average_latency_ms": self.average_latency_ms,
            "max_latency_ms": self.max_latency_ms,
            "last_exchange_timestamp": (
                self.last_exchange_timestamp.isoformat() if self.last_exchange_timestamp else None
            ),
            "last_received_timestamp": (
                self.last_received_timestamp.isoformat() if self.last_received_timestamp else None
            ),
            "observed_at": self.observed_at.isoformat(),
            "allows_signals": self.allows_signals,
        }


def data_quality_key(instrument_token: str) -> str:
    return f"{DATA_QUALITY_PREFIX}{instrument_token}"


def _bucket_for(timestamp: datetime, timeframe_seconds: int) -> datetime:
    utc = timestamp.astimezone(UTC)
    epoch = int(utc.timestamp())
    return datetime.fromtimestamp(epoch - (epoch % timeframe_seconds), tz=UTC)


class MarketDataQualityService:
    """Tracks ticks/bars, distinguishes quiet minutes from dead feeds, and publishes bounded snapshots."""

    def __init__(self, settings: Settings, redis: Redis, calendar: TradingCalendar) -> None:
        self._settings = settings
        self._redis = redis
        self._calendar = calendar
        self._metrics: dict[str, _InstrumentMetrics] = {}
        # Precomputed expected 1-minute bucket sets shared across all instruments for the same minute.
        self._expected_cache: dict[tuple[date, int], frozenset[datetime]] = {}
        # Global feed liveness tracking across all subscribed instruments.
        self._feed_active_buckets: dict[date, set[datetime]] = {}
        self._feed_active_tokens: dict[tuple[date, datetime], set[str]] = {}
        self._last_global_tick_at: datetime | None = None
        self._last_global_tick_token: str | None = None
        # Cached Redis global feed health (CONNECTION_STATE_KEY + LAST_TICK_KEY).
        self._redis_health_checked_at: datetime | None = None
        self._redis_feed_live: bool = False
        self._redis_last_tick_at: datetime | None = None

    def _for_session(self, instrument_token: str, session_date: date) -> _InstrumentMetrics:
        metrics = self._metrics.get(instrument_token)
        if metrics is None or metrics.session_date != session_date:
            metrics = _InstrumentMetrics(session_date=session_date)
            self._metrics[instrument_token] = metrics
        return metrics

    def _expected_buckets(self, session_date: date, bucket_count: int, session_open: datetime) -> frozenset[datetime]:
        key = (session_date, bucket_count)
        cached = self._expected_cache.get(key)
        if cached is not None:
            return cached
        if len(self._expected_cache) >= 4:
            self._expected_cache.clear()
        tf = self._settings.candle_timeframe_seconds
        buckets = frozenset((session_open + timedelta(seconds=index * tf)).astimezone(UTC) for index in range(bucket_count))
        self._expected_cache[key] = buckets
        return buckets

    def _record_global_activity(self, instrument_token: str, exchange_ts: datetime, received_ts: datetime) -> None:
        session_date = exchange_ts.astimezone(MARKET_TIMEZONE).date()
        bucket = _bucket_for(exchange_ts, self._settings.candle_timeframe_seconds)
        if session_date not in self._feed_active_buckets:
            # Keep only current session to bound RAM.
            self._feed_active_buckets = {session_date: set()}
            self._feed_active_tokens.clear()
        self._feed_active_buckets[session_date].add(bucket)
        tokens = self._feed_active_tokens.setdefault((session_date, bucket), set())
        if len(tokens) < 4:  # Only need to know if >=2 distinct instruments ticked in this bucket.
            tokens.add(instrument_token)
        if self._last_global_tick_at is None or received_ts >= self._last_global_tick_at:
            self._last_global_tick_at = received_ts
            self._last_global_tick_token = instrument_token

    async def refresh_global_feed_health(self, as_of: datetime | None = None) -> bool:
        """Read global feed connection state and LAST_TICK_KEY from Redis (throttled to 2s)."""
        now = (as_of or datetime.now(UTC)).astimezone(UTC)
        if self._redis_health_checked_at is not None and (now - self._redis_health_checked_at) < timedelta(seconds=2):
            return self.is_feed_globally_healthy(now)
        self._redis_health_checked_at = now
        try:
            conn_state = await self._redis.hgetall(CONNECTION_STATE_KEY)
            last_tick_raw = await self._redis.get(LAST_TICK_KEY)
        except Exception:
            self._redis_feed_live = False
            self._redis_last_tick_at = None
            return False

        status = ""
        if isinstance(conn_state, dict):
            raw_status = conn_state.get("status") or conn_state.get(b"status") or ""
            status = raw_status.decode() if isinstance(raw_status, bytes) else str(raw_status)
        self._redis_feed_live = status.upper() in {"LIVE", "CONNECTED"}

        parsed_tick: datetime | None = None
        if last_tick_raw:
            raw_text = last_tick_raw.decode() if isinstance(last_tick_raw, bytes) else str(last_tick_raw)
            try:
                parsed = datetime.fromisoformat(raw_text.replace("Z", "+00:00"))
                parsed_tick = parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
            except ValueError:
                parsed_tick = None
        self._redis_last_tick_at = parsed_tick
        return self.is_feed_globally_healthy(now)

    def is_feed_globally_healthy(self, as_of: datetime, *, excluding_token: str | None = None) -> bool:
        """True only when global feed telemetry proves ticks are actively arriving."""
        stale_delta = timedelta(seconds=self._settings.data_quality_stale_after_seconds)
        other_token_ok = excluding_token is None or self._last_global_tick_token != excluding_token
        if (
            self._redis_feed_live
            and self._redis_last_tick_at is not None
            and (as_of - self._redis_last_tick_at) <= stale_delta
            and other_token_ok
        ):
            return True
        return bool(
            self._last_global_tick_at is not None
            and (as_of - self._last_global_tick_at) <= stale_delta
            and other_token_ok
        )

    def is_bucket_feed_active(self, bucket: datetime, as_of: datetime) -> bool:
        """True when the feed was provably live during ``bucket`` and is still healthy at ``as_of``."""
        session_date = bucket.astimezone(MARKET_TIMEZONE).date()
        active_buckets = self._feed_active_buckets.get(session_date)
        if not active_buckets or bucket not in active_buckets:
            return False
        return self.is_feed_globally_healthy(as_of)

    def has_bucket(self, instrument_token: str, session_date: date, bucket: datetime) -> bool:
        metrics = self._metrics.get(instrument_token)
        if metrics is None or metrics.session_date != session_date:
            return False
        return bucket in metrics.received_bar_buckets or bucket in metrics.no_trade_buckets

    def seed_completed_bucket(self, instrument_token: str, session_date: date, opened_at: datetime) -> None:
        """Warm-up helper for startup DB preload without publishing to Redis per historical bar."""
        metrics = self._for_session(instrument_token, session_date)
        metrics.received_bar_buckets.add(opened_at)

    async def observe_tick(self, tick: MarketTickLike) -> DataQualitySnapshot:
        exchange_timestamp = tick.exchange_timestamp
        received_timestamp = tick.received_timestamp or exchange_timestamp
        instrument_token = str(tick.instrument_token)
        metrics = self._for_session(instrument_token, exchange_timestamp.astimezone(MARKET_TIMEZONE).date())
        metrics.received_ticks += 1
        price = tick.price
        cumulative_volume = tick.cumulative_volume
        fingerprint = (exchange_timestamp.isoformat(), str(price), cumulative_volume)
        if metrics.last_fingerprint == fingerprint:
            metrics.duplicate_ticks += 1
        if metrics.last_exchange_timestamp and exchange_timestamp < metrics.last_exchange_timestamp:
            metrics.out_of_order_ticks += 1
        if not instrument_token or price <= 0 or exchange_timestamp > received_timestamp + timedelta(seconds=2):
            metrics.invalid_ticks += 1
        else:
            self._record_global_activity(instrument_token, exchange_timestamp, received_timestamp)
        metrics.last_fingerprint = fingerprint
        metrics.last_exchange_timestamp = max(
            exchange_timestamp,
            metrics.last_exchange_timestamp or exchange_timestamp,
        )
        metrics.last_received_timestamp = max(
            received_timestamp,
            metrics.last_received_timestamp or received_timestamp,
        )
        latency_ms = max(int((received_timestamp - exchange_timestamp).total_seconds() * 1000), 0)
        metrics.total_latency_ms += latency_ms
        metrics.max_latency_ms = max(metrics.max_latency_ms, latency_ms)

        # Hot-path fix: only recompute & publish the full snapshot at most once per second per instrument.
        if (
            metrics.last_snapshot is None
            or metrics.last_published_at is None
            or received_timestamp - metrics.last_published_at >= timedelta(seconds=1)
        ):
            snapshot = self.snapshot(instrument_token, received_timestamp)
            await self._publish(snapshot)
            metrics.last_published_at = received_timestamp
            metrics.last_snapshot = snapshot
            return snapshot
        return metrics.last_snapshot

    async def observe_completed(self, candle: CompletedCandle) -> DataQualitySnapshot:
        metrics = self._for_session(candle.instrument_token, candle.session_date)
        if candle.high < candle.low or candle.close <= 0 or candle.open <= 0:
            metrics.invalid_candles += 1
        metrics.received_bar_buckets.add(candle.opened_at)
        metrics.no_trade_buckets.discard(candle.opened_at)
        as_of = metrics.last_received_timestamp or candle.closed_at
        snapshot = self.snapshot(candle.instrument_token, as_of)
        await self._publish(snapshot)
        metrics.last_published_at = as_of
        metrics.last_snapshot = snapshot
        return snapshot

    async def observe_synthetic(self, candle: CompletedCandle) -> DataQualitySnapshot:
        """Record a legitimate quiet zero-volume minute while the global feed is healthy."""
        metrics = self._for_session(candle.instrument_token, candle.session_date)
        if candle.opened_at not in metrics.received_bar_buckets:
            metrics.no_trade_buckets.add(candle.opened_at)
            metrics.synthetic_candles += 1
        as_of = candle.closed_at
        snapshot = self.snapshot(candle.instrument_token, as_of)
        await self._publish(snapshot)
        metrics.last_published_at = as_of
        metrics.last_snapshot = snapshot
        return snapshot

    def snapshot(self, instrument_token: str, as_of: datetime | None = None) -> DataQualitySnapshot:
        observed_at = (as_of or datetime.now(UTC)).astimezone(UTC)
        local_date = observed_at.astimezone(MARKET_TIMEZONE).date()
        metrics = self._for_session(instrument_token, local_date)
        calendar_status = self._calendar.status_at(observed_at)
        session = self._calendar.session_for(metrics.session_date)
        expected: frozenset[datetime] = frozenset()
        if session is not None:
            local_as_of = observed_at.astimezone(MARKET_TIMEZONE)
            session_open = datetime.combine(metrics.session_date, session.regular_open, tzinfo=MARKET_TIMEZONE)
            session_close = datetime.combine(metrics.session_date, session.regular_close, tzinfo=MARKET_TIMEZONE)
            effective_end = min(local_as_of, session_close)
            bucket_count = max(
                int((effective_end - session_open).total_seconds()) // self._settings.candle_timeframe_seconds,
                0,
            )
            expected = self._expected_buckets(metrics.session_date, bucket_count, session_open)

        covered = metrics.received_bar_buckets | metrics.no_trade_buckets
        missing = tuple(sorted(item.isoformat() for item in expected - covered))
        no_trade_count = len(metrics.no_trade_buckets & expected)
        average_latency = int(metrics.total_latency_ms / metrics.received_ticks) if metrics.received_ticks else 0
        duplicate_percent = (metrics.duplicate_ticks / metrics.received_ticks) * 100 if metrics.received_ticks else 0

        stale_threshold = timedelta(seconds=self._settings.data_quality_stale_after_seconds)
        instrument_tick_stale = (
            metrics.last_received_timestamp is None
            or observed_at - metrics.last_received_timestamp > stale_threshold
        )
        # Quiet stock distinction: if this stock already traded today and the global feed
        # is actively delivering fresh ticks on other instruments, silence on this stock
        # is a quiet interval, not a dead feed. If feed health is uncertain, fail closed.
        feed_is_stale = calendar_status.phase == MarketPhase.OPEN and instrument_tick_stale and not (
            metrics.received_ticks > 0
            and self.is_feed_globally_healthy(observed_at, excluding_token=instrument_token)
        )

        if session is None:
            state = DataQualityState.INVALID
            reason = self._calendar.closed_reason(metrics.session_date)
        elif metrics.invalid_ticks or metrics.invalid_candles:
            state = DataQualityState.INVALID
            reason = "Invalid tick or candle values/timestamps detected"
        elif len(missing) > self._settings.data_quality_max_missing_bars:
            state = DataQualityState.INVALID
            reason = f"{len(missing)} expected completed candle bucket(s) are missing"
        elif feed_is_stale:
            state = DataQualityState.STALE
            reason = "No fresh market tick within the configured stale threshold"
            stale_bucket = _bucket_for(observed_at, self._settings.candle_timeframe_seconds)
            if stale_bucket not in metrics.stale_minute_buckets:
                metrics.stale_minute_buckets.add(stale_bucket)
                metrics.stale_feed_minutes = len(metrics.stale_minute_buckets)
        elif (
            metrics.max_latency_ms > self._settings.data_quality_max_tick_latency_ms
            or duplicate_percent > self._settings.data_quality_max_duplicate_percent
            or metrics.out_of_order_ticks > 0
        ):
            state = DataQualityState.DEGRADED
            reason = "Feed latency, duplicates, or out-of-order ticks exceed the preferred quality level"
        else:
            state = DataQualityState.GOOD
            reason = (
                f"Expected bars and tick freshness are within configured limits ({no_trade_count} quiet minute(s))"
                if no_trade_count
                else "Expected bars and tick freshness are within configured limits"
            )

        return DataQualitySnapshot(
            instrument_token=instrument_token,
            state=state,
            reason=reason,
            session_date=metrics.session_date,
            expected_bars=len(expected),
            received_bars=len(metrics.received_bar_buckets & expected),
            missing_buckets=missing,
            received_ticks=metrics.received_ticks,
            duplicate_ticks=metrics.duplicate_ticks,
            out_of_order_ticks=metrics.out_of_order_ticks,
            invalid_ticks=metrics.invalid_ticks,
            average_latency_ms=average_latency,
            max_latency_ms=metrics.max_latency_ms,
            last_exchange_timestamp=metrics.last_exchange_timestamp,
            last_received_timestamp=metrics.last_received_timestamp,
            observed_at=observed_at,
            no_trade_minutes=no_trade_count,
            missing_data_minutes=len(missing),
            synthetic_candles=metrics.synthetic_candles,
            stale_feed_minutes=metrics.stale_feed_minutes,
            invalid_candles=metrics.invalid_candles,
        )

    async def _publish(self, snapshot: DataQualitySnapshot) -> None:
        await self._redis.set(
            data_quality_key(snapshot.instrument_token),
            json.dumps(snapshot.as_dict()),
            ex=DATA_QUALITY_TTL_SECONDS,
        )
