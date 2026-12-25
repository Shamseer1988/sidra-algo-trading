"""O(1) in-memory rolling intraday indicator engine with exact parity to ``market_calculations``.

Replaces per-minute full-session SQL reloads and O(N) Python Decimal recomputations
with bounded per-instrument rolling state. Every derived field matches
``market_calculations.indicator_snapshot`` to the 4-decimal quantization grid.

Synthetic zero-volume bars (``candle.is_synthetic=True``) are handled safely:
- Never alter VWAP or VWAP bands (volume == 0)
- Never shrink Wilder ATR (true range smoothing skips synthetic bars)
- Never dilute the rolling bar-volume lookback window
- Still count elapsed quiet minutes in session / opening-15m relative volume
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from app.services.market_calculations import (
    FIRST_HOUR_MINUTES,
    MARKET_CLOSE,
    MARKET_OPEN,
    MARKET_TIMEZONE,
    CompletedCandle,
    _decimal,
    cpr_levels,
    daily_atr,
    is_regular_market_timestamp,
    prior_day_levels,
)
from app.services.trading_calendar import DEFAULT_TRADING_CALENDAR, TradingCalendar

MAX_SESSION_BARS = 400


@dataclass
class _RangeWindow:
    end_local: datetime
    high: Decimal | None = None
    low: Decimal | None = None
    has_bars: bool = False

    def observe(self, opened_local: datetime, start_local: datetime, high: Decimal, low: Decimal) -> None:
        if start_local <= opened_local < self.end_local:
            self.has_bars = True
            self.high = high if self.high is None else max(self.high, high)
            self.low = low if self.low is None else min(self.low, low)

    def snapshot(self, opened_local: datetime, closed_local: datetime) -> dict[str, float | bool | None]:
        if not self.has_bars or self.high is None or self.low is None:
            return {
                "high": None,
                "low": None,
                "complete": opened_local >= self.end_local,
            }
        return {
            "high": _decimal(self.high),
            "low": _decimal(self.low),
            "complete": closed_local >= self.end_local,
        }


@dataclass(frozen=True)
class _StaticDailyContext:
    prior_day: dict[str, float | None]
    prior_close: Decimal | None
    daily_atr_value: Decimal | None
    cpr: dict[str, object]
    tod_baseline: dict[str, float]


@dataclass
class _InstrumentSessionState:
    instrument_token: str
    session_date: date
    opening_range_minutes: int
    fast_ema_period: int
    slow_ema_period: int
    volume_lookback: int
    atr_period: int
    is_nifty: bool

    start_local: datetime = field(init=False)
    or_window: _RangeWindow = field(init=False)
    first_hour_window: _RangeWindow = field(init=False)
    or15_window: _RangeWindow = field(init=False)

    # Bounded session bar buffer for exact out-of-order / backfill rebuilds.
    candles: list[CompletedCandle] = field(default_factory=list)
    seen_opened_at: set[datetime] = field(default_factory=set)
    bars_by_open: dict[datetime, tuple[Decimal, Decimal]] = field(default_factory=dict)
    last_opened_at: datetime | None = None
    last_opened_local: datetime | None = None
    last_closed_local: datetime | None = None

    # Core O(1) rolling accumulators.
    real_bar_count: int = 0
    total_bar_count: int = 0
    session_open: Decimal | None = None
    session_high: Decimal | None = None
    last_close: Decimal | None = None

    # Exact weighted Welford VWAP & variance (Decimal, 28 digits precision).
    cum_vol: int = 0
    cum_pv: Decimal = Decimal("0")
    welford_mean: Decimal | None = None
    welford_m2: Decimal = Decimal("0")

    # EMAs (seeded on first real bar close, matching market_calculations.ema).
    ema_fast_val: Decimal | None = None
    ema_slow_val: Decimal | None = None
    ema_fast_mult: Decimal = field(init=False)
    ema_slow_mult: Decimal = field(init=False)

    # Wilder ATR (seeded with first `atr_period` gap-aware TRs, dropping bar 0).
    atr_prev_close: Decimal | None = None
    atr_seed_sum: Decimal = Decimal("0")
    atr_seed_count: int = 0
    atr_val: Decimal | None = None

    # Rolling bar-volume lookback (excludes current bar, matching volume_metrics).
    prior_volumes: deque[int] = field(init=False)
    prior_vol_sum: int = 0
    last_volume_metrics: dict[str, float | int | None] = field(
        default_factory=lambda: {"current_volume": None, "average_volume": None, "relative_volume": None}
    )

    # Session & opening-15m relative volume accumulators.
    rvol_traded: int = 0
    rvol_expected: float = 0.0
    open15_traded: int = 0
    open15_expected: float = 0.0
    # The first five minutes as one candle, with their volume against the baseline.
    open5: tuple[Decimal, Decimal, Decimal, Decimal] | None = None
    open5_traded: int = 0
    open5_expected: float = 0.0
    last_tod_rvol: float | None = None

    # NIFTY 5m close buckets (at most 75 entries/session) for session_trend.
    bucket_5m_closes: dict[datetime, Decimal] = field(default_factory=dict)

    # Last snapshot emitted (without mutating returned copies).
    last_snapshot: dict[str, object] | None = None

    def __post_init__(self) -> None:
        self.start_local = datetime.combine(self.session_date, MARKET_OPEN, tzinfo=MARKET_TIMEZONE)
        self.or_window = _RangeWindow(self.start_local + timedelta(minutes=self.opening_range_minutes))
        self.first_hour_window = _RangeWindow(self.start_local + timedelta(minutes=FIRST_HOUR_MINUTES))
        self.or15_window = _RangeWindow(self.start_local + timedelta(minutes=15))
        self.ema_fast_mult = Decimal("2") / Decimal(self.fast_ema_period + 1)
        self.ema_slow_mult = Decimal("2") / Decimal(self.slow_ema_period + 1)
        self.prior_volumes = deque(maxlen=max(self.volume_lookback, 1))

    def reset_accumulators(self) -> None:
        self.or_window = _RangeWindow(self.start_local + timedelta(minutes=self.opening_range_minutes))
        self.first_hour_window = _RangeWindow(self.start_local + timedelta(minutes=FIRST_HOUR_MINUTES))
        self.or15_window = _RangeWindow(self.start_local + timedelta(minutes=15))
        self.bars_by_open.clear()
        self.last_opened_at = None
        self.last_opened_local = None
        self.last_closed_local = None
        self.real_bar_count = 0
        self.total_bar_count = 0
        self.session_open = None
        self.session_high = None
        self.last_close = None
        self.cum_vol = 0
        self.cum_pv = Decimal("0")
        self.welford_mean = None
        self.welford_m2 = Decimal("0")
        self.ema_fast_val = None
        self.ema_slow_val = None
        self.atr_prev_close = None
        self.atr_seed_sum = Decimal("0")
        self.atr_seed_count = 0
        self.atr_val = None
        self.prior_volumes.clear()
        self.prior_vol_sum = 0
        self.last_volume_metrics = {"current_volume": None, "average_volume": None, "relative_volume": None}
        self.rvol_traded = 0
        self.rvol_expected = 0.0
        self.open15_traded = 0
        self.open15_expected = 0.0
        self.open5 = None
        self.open5_traded = 0
        self.open5_expected = 0.0
        self.last_tod_rvol = None
        self.bucket_5m_closes.clear()

    def apply_bar(self, candle: CompletedCandle, tod_baseline: dict[str, float]) -> None:
        opened_local = candle.opened_at.astimezone(MARKET_TIMEZONE)
        closed_local = candle.closed_at.astimezone(MARKET_TIMEZONE)
        self.last_opened_at = candle.opened_at
        self.last_opened_local = opened_local
        self.last_closed_local = closed_local
        self.total_bar_count += 1

        minute_key = opened_local.strftime("%H:%M")
        avg_min_vol = tod_baseline.get(minute_key) if tod_baseline else None
        if avg_min_vol and avg_min_vol > 0:
            self.rvol_traded += candle.volume
            self.rvol_expected += avg_min_vol
            if self.start_local <= opened_local < self.or15_window.end_local:
                self.open15_traded += candle.volume
                self.open15_expected += avg_min_vol
            self.last_tod_rvol = round(candle.volume / avg_min_vol, 4) if not candle.is_synthetic else 0.0
        else:
            self.last_tod_rvol = None

        if candle.is_synthetic:
            # Synthetic quiet-minute carry-forward: do not alter VWAP, ATR, EMA,
            # rolling bar volume, or session high/open.
            return

        if self.start_local <= opened_local < self.start_local + timedelta(minutes=5):
            first_open, high, low, _ = self.open5 or (candle.open, candle.high, candle.low, candle.close)
            self.open5 = (first_open, max(high, candle.high), min(low, candle.low), candle.close)
            if avg_min_vol and avg_min_vol > 0:
                self.open5_traded += candle.volume
                self.open5_expected += avg_min_vol

        self.real_bar_count += 1
        self.bars_by_open[candle.opened_at] = (candle.open, candle.close)
        if self.session_open is None:
            self.session_open = candle.open
        self.session_high = candle.high if self.session_high is None else max(self.session_high, candle.high)
        self.last_close = candle.close

        # Rolling bar volume metrics (prior `volume_lookback` bars strictly before current).
        if self.volume_lookback > 0 and self.prior_volumes:
            average = self.prior_vol_sum / len(self.prior_volumes)
            self.last_volume_metrics = {
                "current_volume": candle.volume,
                "average_volume": round(average, 4),
                "relative_volume": round(candle.volume / average, 4) if average else None,
            }
        else:
            self.last_volume_metrics = {
                "current_volume": candle.volume,
                "average_volume": None,
                "relative_volume": None,
            }
        if self.volume_lookback > 0:
            if len(self.prior_volumes) == self.volume_lookback:
                self.prior_vol_sum -= self.prior_volumes[0]
            self.prior_volumes.append(candle.volume)
            self.prior_vol_sum += candle.volume

        # Opening ranges (configured OR, 15m, 60m).
        self.or_window.observe(opened_local, self.start_local, candle.high, candle.low)
        self.first_hour_window.observe(opened_local, self.start_local, candle.high, candle.low)
        self.or15_window.observe(opened_local, self.start_local, candle.high, candle.low)

        # Session VWAP & Welford variance (zero-volume bars skipped).
        if candle.volume > 0:
            tp = (candle.high + candle.low + candle.close) / Decimal("3")
            w = Decimal(candle.volume)
            self.cum_vol += candle.volume
            self.cum_pv += tp * candle.volume
            old_mean = self.welford_mean
            self.welford_mean = self.cum_pv / Decimal(self.cum_vol)
            if old_mean is None:
                self.welford_m2 = Decimal("0")
            else:
                self.welford_m2 += w * (tp - old_mean) * (tp - self.welford_mean)

        # EMAs.
        if self.ema_fast_val is None:
            self.ema_fast_val = candle.close
            self.ema_slow_val = candle.close
        else:
            self.ema_fast_val = ((candle.close - self.ema_fast_val) * self.ema_fast_mult) + self.ema_fast_val
            assert self.ema_slow_val is not None
            self.ema_slow_val = ((candle.close - self.ema_slow_val) * self.ema_slow_mult) + self.ema_slow_val

        # Wilder ATR (drops seedless bar 0, seeds on next `atr_period` gap-aware TRs).
        if self.atr_prev_close is not None and self.atr_period >= 1:
            tr = max(
                candle.high - candle.low,
                abs(candle.high - self.atr_prev_close),
                abs(candle.low - self.atr_prev_close),
            )
            if self.atr_val is None:
                self.atr_seed_sum += tr
                self.atr_seed_count += 1
                if self.atr_seed_count == self.atr_period:
                    self.atr_val = self.atr_seed_sum / Decimal(self.atr_period)
            else:
                self.atr_val = (self.atr_val * Decimal(self.atr_period - 1) + tr) / Decimal(self.atr_period)
        self.atr_prev_close = candle.close

        # NIFTY 5m closes for Kaufman efficiency ratio.
        if self.is_nifty:
            opened = candle.opened_at
            b5 = opened.replace(minute=opened.minute - opened.minute % 5, second=0, microsecond=0)
            self.bucket_5m_closes[b5] = candle.close

    def current_vwap(self) -> Decimal | None:
        return (self.cum_pv / Decimal(self.cum_vol)) if self.cum_vol > 0 else None

    def current_vwap_bands(self) -> dict[str, float | None]:
        if self.cum_vol <= 0 or self.welford_mean is None:
            return {"vwap": None, "sigma": None, "upper_1": None, "lower_1": None, "upper_2": None, "lower_2": None}
        vwap = self.cum_pv / Decimal(self.cum_vol)
        variance = self.welford_m2 / Decimal(self.cum_vol)
        sigma = variance.sqrt() if variance > 0 else Decimal("0")
        return {
            "vwap": _decimal(vwap),
            "sigma": _decimal(sigma),
            "upper_1": _decimal(vwap + sigma),
            "lower_1": _decimal(vwap - sigma),
            "upper_2": _decimal(vwap + sigma * Decimal("2")),
            "lower_2": _decimal(vwap - sigma * Decimal("2")),
        }

    def current_ema_fast(self) -> Decimal | None:
        if self.fast_ema_period < 2 or self.real_bar_count < self.fast_ema_period:
            return None
        return self.ema_fast_val

    def current_ema_slow(self) -> Decimal | None:
        if self.slow_ema_period < 2 or self.real_bar_count < self.slow_ema_period:
            return None
        return self.ema_slow_val

    def current_nifty_regime(self) -> dict[str, float | str | None]:
        if self.fast_ema_period >= self.slow_ema_period:
            raise ValueError("EMA fast period must be less than EMA slow period")
        if self.real_bar_count < self.slow_ema_period or self.last_close is None or self.session_open is None:
            return {"regime": "INSUFFICIENT_DATA", "ema_fast": None, "ema_slow": None, "vwap": None, "anchor": None}
        fast = self.ema_fast_val
        slow = self.ema_slow_val
        vwap = self.current_vwap()
        assert fast is not None and slow is not None
        anchor = vwap if vwap is not None else self.session_open
        if self.last_close >= anchor and fast > slow:
            regime = "BULLISH"
        elif self.last_close <= anchor and fast < slow:
            regime = "BEARISH"
        else:
            regime = "NEUTRAL"
        return {
            "regime": regime,
            "ema_fast": _decimal(fast),
            "ema_slow": _decimal(slow),
            "vwap": _decimal(vwap) if vwap else None,
            "anchor": "VWAP" if vwap is not None else "SESSION_OPEN",
        }

    def current_session_trend(self) -> dict[str, float | None]:
        if self.session_open is None or self.last_close is None:
            return {"open": None, "move_percent": None, "efficiency": None}
        path = Decimal("0")
        previous = self.session_open
        for close in self.bucket_5m_closes.values():
            path += abs(close - previous)
            previous = close
        net = self.last_close - self.session_open
        return {
            "open": _decimal(self.session_open),
            "move_percent": _decimal(net / self.session_open * Decimal("100")) if self.session_open > 0 else None,
            "efficiency": _decimal(abs(net) / path) if path > 0 else 0.0,
        }


class RollingIndicatorEngine:
    """Bounded per-instrument rolling indicator state with O(1) updates and exact parity."""

    def __init__(
        self,
        *,
        opening_range_minutes: int,
        fast_ema_period: int,
        slow_ema_period: int,
        volume_lookback: int,
        atr_period: int = 14,
        benchmark_token: str = "NSE_INDEX|Nifty 50",
        calendar: TradingCalendar | None = None,
    ) -> None:
        self._opening_range_minutes = opening_range_minutes
        self._fast_ema_period = fast_ema_period
        self._slow_ema_period = slow_ema_period
        self._volume_lookback = volume_lookback
        self._atr_period = atr_period
        self._benchmark_token = benchmark_token
        self._calendar = calendar or DEFAULT_TRADING_CALENDAR

        self._states: dict[str, _InstrumentSessionState] = {}
        self._daily_ctx: dict[tuple[str, date], _StaticDailyContext] = {}

        # Performance telemetry.
        self._candles_processed = 0
        self._synthetic_updates = 0
        self._out_of_order_rebuilds = 0
        self._total_compute_us = 0.0
        self._max_compute_us = 0.0

    def has_daily_context(self, instrument_token: str, session_date: date) -> bool:
        return (instrument_token, session_date) in self._daily_ctx

    def has_bar(self, instrument_token: str, session_date: date, opened_at: datetime) -> bool:
        state = self._states.get(instrument_token)
        return state is not None and state.session_date == session_date and opened_at in state.seen_opened_at

    def is_quiet_bar(self, instrument_token: str, session_date: date, opened_at: datetime) -> bool:
        """Whether this minute is held only as a synthetic zero-volume carry-forward."""
        state = self._states.get(instrument_token)
        if state is None or state.session_date != session_date:
            return False
        return any(item.opened_at == opened_at and item.is_synthetic for item in state.candles)

    def set_daily_context(
        self,
        instrument_token: str,
        session_date: date,
        daily_candles: list[CompletedCandle] | None = None,
        time_of_day_volume_baseline: dict[str, float] | None = None,
    ) -> None:
        # Evict prior session entries for this instrument to keep RAM bounded.
        stale = [key for key in self._daily_ctx if key[0] == instrument_token and key[1] != session_date]
        for key in stale:
            self._daily_ctx.pop(key, None)

        daily = [c for c in (daily_candles or []) if c.session_date < session_date]
        prior = prior_day_levels(daily)
        prior_close = Decimal(str(prior["close"])) if prior["close"] is not None else None
        daily_atr_value = daily_atr(daily, self._atr_period)
        cpr = cpr_levels(daily, session_date)
        self._daily_ctx[(instrument_token, session_date)] = _StaticDailyContext(
            prior_day=prior,
            prior_close=prior_close,
            daily_atr_value=daily_atr_value,
            cpr=cpr,
            tod_baseline=dict(time_of_day_volume_baseline or {}),
        )

    def _state_for(self, instrument_token: str, session_date: date) -> _InstrumentSessionState:
        state = self._states.get(instrument_token)
        if state is None or state.session_date != session_date:
            state = _InstrumentSessionState(
                instrument_token=instrument_token,
                session_date=session_date,
                opening_range_minutes=self._opening_range_minutes,
                fast_ema_period=self._fast_ema_period,
                slow_ema_period=self._slow_ema_period,
                volume_lookback=self._volume_lookback,
                atr_period=self._atr_period,
                is_nifty=(instrument_token == self._benchmark_token),
            )
            self._states[instrument_token] = state
        return state

    def _valid_session_bar(self, candle: CompletedCandle) -> bool:
        return (
            is_regular_market_timestamp(candle.opened_at, self._calendar)
            and candle.closed_at.astimezone(MARKET_TIMEZONE).time() <= MARKET_CLOSE
        )

    @staticmethod
    def _opening_5m(state: _InstrumentSessionState) -> dict[str, object]:
        end = state.start_local + timedelta(minutes=5)
        if state.open5 is None or state.last_closed_local is None or state.last_closed_local < end:
            return {"open": None, "high": None, "low": None, "close": None, "rvol": None, "complete": False}
        first_open, high, low, close = state.open5
        rvol = round(state.open5_traded / state.open5_expected, 4) if state.open5_expected > 0 else None
        return {
            "open": _decimal(first_open),
            "high": _decimal(high),
            "low": _decimal(low),
            "close": _decimal(close),
            "rvol": rvol,
            "complete": True,
        }

    def _relative_strength(self, state: _InstrumentSessionState) -> dict[str, float | None]:
        if state.is_nifty:
            return {
                "stock_return_percent": 0.0,
                "nifty_return_percent": 0.0,
                "relative_strength_percent": 0.0,
            }
        bench = self._states.get(self._benchmark_token)
        if bench is None or bench.session_date != state.session_date or not bench.bars_by_open:
            return {
                "stock_return_percent": None,
                "nifty_return_percent": None,
                "relative_strength_percent": None,
            }
        # Find first and latest timestamp present in both stock and benchmark (at most ~375 bars, O(1) dict hits).
        first_open: tuple[Decimal, Decimal] | None = None
        latest_close: tuple[Decimal, Decimal] | None = None
        aligned_count = 0
        bench_bars = bench.bars_by_open
        for opened_at, (s_open, s_close) in state.bars_by_open.items():
            b = bench_bars.get(opened_at)
            if b is not None:
                aligned_count += 1
                if first_open is None:
                    first_open = (s_open, b[0])
                latest_close = (s_close, b[1])
        if aligned_count < 2 or first_open is None or latest_close is None:
            return {
                "stock_return_percent": None,
                "nifty_return_percent": None,
                "relative_strength_percent": None,
            }
        stock_return = ((latest_close[0] / first_open[0]) - Decimal("1")) * Decimal("100")
        benchmark_return = ((latest_close[1] / first_open[1]) - Decimal("1")) * Decimal("100")
        return {
            "stock_return_percent": _decimal(stock_return),
            "nifty_return_percent": _decimal(benchmark_return),
            "relative_strength_percent": _decimal(stock_return - benchmark_return),
        }

    def update(self, candle: CompletedCandle) -> dict[str, object]:
        """Ingest one closed candle in O(1) and return a fresh indicator snapshot dict."""
        t0 = time.perf_counter()
        session_date = candle.session_date
        state = self._state_for(candle.instrument_token, session_date)
        ctx = self._daily_ctx.get((candle.instrument_token, session_date))
        tod_baseline = ctx.tod_baseline if ctx is not None else {}

        if self._valid_session_bar(candle):
            if candle.is_synthetic:
                self._synthetic_updates += 1
            elif self.is_quiet_bar(candle.instrument_token, session_date, candle.opened_at):
                # The real candle arrived after its minute was written off as quiet.
                state.candles = [candle if item.opened_at == candle.opened_at else item for item in state.candles]
                state.reset_accumulators()
                for item in state.candles:
                    state.apply_bar(item, tod_baseline)
            if candle.opened_at not in state.seen_opened_at:
                state.seen_opened_at.add(candle.opened_at)
                if state.last_opened_at is not None and candle.opened_at < state.last_opened_at:
                    # Out-of-order (e.g., mid-session backfill seam): rebuild strictly chronologically.
                    self._out_of_order_rebuilds += 1
                    state.candles.append(candle)
                    state.candles.sort(key=lambda item: item.opened_at)
                    if len(state.candles) > MAX_SESSION_BARS:
                        state.candles = state.candles[-MAX_SESSION_BARS:]
                    state.reset_accumulators()
                    for item in state.candles:
                        state.apply_bar(item, tod_baseline)
                else:
                    state.candles.append(candle)
                    if len(state.candles) > MAX_SESSION_BARS:
                        state.candles = state.candles[-MAX_SESSION_BARS:]
                    state.apply_bar(candle, tod_baseline)

        snapshot = self._build_snapshot(state, ctx)
        state.last_snapshot = snapshot

        elapsed_us = (time.perf_counter() - t0) * 1_000_000.0
        self._candles_processed += 1
        self._total_compute_us += elapsed_us
        if elapsed_us > self._max_compute_us:
            self._max_compute_us = elapsed_us
        return dict(snapshot)

    def _build_snapshot(
        self,
        state: _InstrumentSessionState,
        ctx: _StaticDailyContext | None,
    ) -> dict[str, object]:
        vwap = state.current_vwap()
        fast = state.current_ema_fast()
        slow = state.current_ema_slow()
        atr_value = state.atr_val
        last_close = state.last_close
        bands = state.current_vwap_bands()

        if state.last_opened_local is not None and state.last_closed_local is not None:
            opening = state.or_window.snapshot(state.last_opened_local, state.last_closed_local)
            first_hour = state.first_hour_window.snapshot(state.last_opened_local, state.last_closed_local)
            opening_15 = state.or15_window.snapshot(state.last_opened_local, state.last_closed_local)
        else:
            opening = {"high": None, "low": None, "complete": False}
            first_hour = {"high": None, "low": None, "complete": False}
            opening_15 = {"high": None, "low": None, "complete": False}

        prior = ctx.prior_day if ctx is not None else {"close": None, "high": None, "low": None}
        prior_close = ctx.prior_close if ctx is not None else None
        daily_atr_value = ctx.daily_atr_value if ctx is not None else None
        cpr = ctx.cpr if (ctx is not None and state.real_bar_count > 0) else (
            {"today": None, "yesterday": None, "prior_day": None} if state.real_bar_count > 0 else None
        )

        def _distance_atr(level: object) -> float | None:
            if level is None or not atr_value or atr_value <= 0 or last_close is None:
                return None
            return round(float((Decimal(str(level)) - last_close) / atr_value), 4)

        session_rvol = round(state.rvol_traded / state.rvol_expected, 4) if state.rvol_expected > 0 else None
        opening_15m_rvol = (
            round(state.open15_traded / state.open15_expected, 4)
            if opening_15.get("complete") and state.open15_expected > 0
            else None
        )

        values: dict[str, object] = {
            "computed_at": datetime.now(UTC).isoformat(),
            "last_close": _decimal(last_close) if last_close is not None else None,
            "vwap": _decimal(vwap) if vwap else None,
            "ema_fast": _decimal(fast) if fast else None,
            "ema_slow": _decimal(slow) if slow else None,
            "opening_range": opening,
            "volume": dict(state.last_volume_metrics),
            "atr": _decimal(atr_value) if atr_value else None,
            "atr_percent": (
                _decimal(atr_value / last_close * Decimal("100"))
                if atr_value and last_close and last_close > 0
                else None
            ),
            "vwap_bands": bands,
            "opening_range_atr": (
                round(float((Decimal(str(opening["high"])) - Decimal(str(opening["low"]))) / atr_value), 4)
                if atr_value and atr_value > 0 and opening.get("high") is not None and opening.get("low") is not None
                else None
            ),
            "extension_atr": (
                round(float(abs(last_close - vwap) / atr_value), 4)
                if atr_value and atr_value > 0 and vwap is not None and last_close is not None
                else None
            ),
            "prior_day": dict(prior),
            "gap_percent": (
                _decimal((state.session_open - prior_close) / prior_close * Decimal("100"))
                if state.session_open is not None and prior_close and prior_close > 0
                else None
            ),
            "daily_atr": _decimal(daily_atr_value) if daily_atr_value else None,
            "daily_atr_percent": (
                _decimal(daily_atr_value / last_close * Decimal("100"))
                if daily_atr_value and last_close and last_close > 0
                else None
            ),
            "distance_to_prior_high_atr": _distance_atr(prior["high"]),
            "distance_to_prior_low_atr": _distance_atr(prior["low"]),
            "time_of_day_rvol": state.last_tod_rvol,
            "session_rvol": session_rvol,
            "cpr": cpr,
            "first_hour": first_hour,
            "opening_range_15": opening_15,
            "session_high": _decimal(state.session_high) if state.session_high is not None else None,
            "opening_15m_rvol": opening_15m_rvol,
            "opening_5m": self._opening_5m(state),
            "relative_strength": self._relative_strength(state),
            "nifty_regime": state.current_nifty_regime() if state.is_nifty else None,
            "session_trend": state.current_session_trend() if state.is_nifty else None,
        }
        return values

    def telemetry(self) -> dict[str, object]:
        avg_us = (self._total_compute_us / self._candles_processed) if self._candles_processed else 0.0
        return {
            "tracked_instruments": len(self._states),
            "candles_processed": self._candles_processed,
            "synthetic_updates": self._synthetic_updates,
            "out_of_order_rebuilds": self._out_of_order_rebuilds,
            "avg_compute_ms": round(avg_us / 1000.0, 4),
            "max_compute_ms": round(self._max_compute_us / 1000.0, 4),
        }
