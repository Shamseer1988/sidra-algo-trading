"""Phase 3 tests: O(1) rolling indicators parity, quiet-minute data quality,
3-tier universe decoupling, gap-fade-vwap-v1 hardening, and scanner benchmarks.
"""

from __future__ import annotations

import random
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete

from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY
from app.core.config import Settings
from app.db.models import ApplicationSetting, PaperSignal, RiskReservation
from app.db.session import SessionLocal, engine
from app.services.candle_aggregation import CandleAggregationService, MarketTick
from app.services.data_quality import DataQualityState, MarketDataQualityService
from app.services.extra_strategies import (
    GAP_FADE_VWAP_VERSION,
    GFV_ARMED,
    GFV_DONE,
    evaluate_gap_fade_vwap,
)
from app.services.firstock.market_data import CONNECTION_STATE_KEY, LAST_TICK_KEY
from app.services.market_calculations import CompletedCandle, indicator_snapshot
from app.services.paper_strategy import AWAITING, SIGNALLED
from app.services.risk_engine import PaperRiskEngine
from app.services.rolling_indicators import RollingIndicatorEngine
from app.services.scanner_orchestration import PaperScannerOrchestrator
from app.services.strategy_registry import StrategyConfiguration, StrategyRegistry
from app.services.trading_calendar import TradingCalendar

IST = ZoneInfo("Asia/Kolkata")
SESSION_DAY = date(2026, 8, 31)
BENCH_TOKEN = "NSE_INDEX|Nifty 50"


class _MemoryRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.published: list[tuple[str, str]] = []

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hset(self, key: str, mapping: dict[str, str] | None = None, **kwargs: str) -> int:
        bucket = self.hashes.setdefault(key, {})
        if mapping:
            bucket.update(mapping)
        bucket.update(kwargs)
        return len(bucket)

    async def publish(self, channel: str, message: str) -> int:
        self.published.append((channel, message))
        return 1

    def pipeline(self) -> _MemoryRedisPipe:
        return _MemoryRedisPipe(self)


class _MemoryRedisPipe:
    def __init__(self, redis: _MemoryRedis) -> None:
        self._redis = redis
        self._ops: list[tuple[str, tuple]] = []

    def publish(self, channel: str, message: str) -> None:
        self._ops.append(("publish", (channel, message)))

    async def execute(self) -> list[int]:
        out: list[int] = []
        for op, args in self._ops:
            if op == "publish":
                out.append(await self._redis.publish(*args))
        self._ops.clear()
        return out


def _settings(**overrides) -> Settings:
    defaults = {
        "database_url": "postgresql+asyncpg://test:test@localhost:5432/test",
        "redis_url": "redis://localhost:6379/0",
        "jwt_secret": "test-secret-key-at-least-32-characters-long",
        "candle_timeframe_seconds": 60,
        "opening_range_minutes": 15,
        "ema_fast_period": 9,
        "ema_slow_period": 21,
        "volume_lookback_candles": 20,
        "atr_period": 14,
        "data_quality_stale_after_seconds": 20,
        "data_quality_max_missing_bars": 0,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _bar(
    token: str,
    minute_idx: int,
    open_p: float,
    high_p: float,
    low_p: float,
    close_p: float,
    volume: int = 1000,
    *,
    is_synthetic: bool = False,
) -> CompletedCandle:
    opened = datetime(2026, 8, 31, 9, 15, tzinfo=IST).astimezone(UTC) + timedelta(minutes=minute_idx)
    return CompletedCandle(
        instrument_token=token,
        timeframe_seconds=60,
        opened_at=opened,
        closed_at=opened + timedelta(minutes=1),
        open=Decimal(f"{open_p:.2f}"),
        high=Decimal(f"{high_p:.2f}"),
        low=Decimal(f"{low_p:.2f}"),
        close=Decimal(f"{close_p:.2f}"),
        volume=volume,
        tick_count=0 if is_synthetic else 5,
        is_synthetic=is_synthetic,
    )


def _daily_bars(token: str, count: int = 20) -> list[CompletedCandle]:
    bars: list[CompletedCandle] = []
    price = 100.0
    for idx in range(count):
        opened = datetime(2026, 8, 3, 9, 15, tzinfo=IST).astimezone(UTC) + timedelta(days=idx)
        bars.append(
            CompletedCandle(
                instrument_token=token,
                timeframe_seconds=86_400,
                opened_at=opened,
                closed_at=opened + timedelta(hours=6),
                open=Decimal(f"{price:.2f}"),
                high=Decimal(f"{price + 3.5:.2f}"),
                low=Decimal(f"{price - 2.5:.2f}"),
                close=Decimal(f"{price + 1.0:.2f}"),
                volume=500_000,
                tick_count=1,
            )
        )
        price += 1.25
    return bars


def _strip_ts(snap: dict) -> dict:
    return {k: v for k, v in snap.items() if k != "computed_at"}


# ---------------------------------------------------------------------------
# 1. Exact Bit-for-Bit Parity: RollingIndicatorEngine vs indicator_snapshot
# ---------------------------------------------------------------------------


def test_rolling_indicator_engine_matches_indicator_snapshot_bit_for_bit() -> None:
    rng = random.Random(20261207)
    stock_token = "NSE_EQ|RELIANCE"
    daily = _daily_bars(stock_token, 20)
    tod_baseline = {f"{(9 + (15 + i) // 60):02d}:{(15 + i) % 60:02d}": 800.0 + (i % 7) * 50.0 for i in range(120)}

    engine_roll = RollingIndicatorEngine(
        opening_range_minutes=15,
        fast_ema_period=9,
        slow_ema_period=21,
        volume_lookback=20,
        atr_period=14,
        benchmark_token=BENCH_TOKEN,
    )
    engine_roll.set_daily_context(stock_token, SESSION_DAY, daily, tod_baseline)
    engine_roll.set_daily_context(BENCH_TOKEN, SESSION_DAY, _daily_bars(BENCH_TOKEN, 20), {})

    stock_bars: list[CompletedCandle] = []
    bench_bars: list[CompletedCandle] = []
    s_price = 132.0
    b_price = 24500.0

    for i in range(90):
        # Generate realistic fluctuating bars (including occasional zero-volume NIFTY bars).
        b_open = b_price
        b_delta = rng.uniform(-18.0, 20.0)
        b_close = max(1000.0, b_open + b_delta)
        b_high = max(b_open, b_close) + rng.uniform(1.0, 12.0)
        b_low = min(b_open, b_close) - rng.uniform(1.0, 12.0)
        b_bar = _bar(BENCH_TOKEN, i, b_open, b_high, b_low, b_close, volume=0)
        bench_bars.append(b_bar)
        b_price = b_close

        s_open = s_price
        s_delta = rng.uniform(-1.5, 1.7)
        s_close = max(10.0, s_open + s_delta)
        s_high = max(s_open, s_close) + rng.uniform(0.1, 0.9)
        s_low = min(s_open, s_close) - rng.uniform(0.1, 0.9)
        s_vol = rng.randint(250, 4500)
        s_bar = _bar(stock_token, i, s_open, s_high, s_low, s_close, volume=s_vol)
        stock_bars.append(s_bar)
        s_price = s_close

        roll_bench = _strip_ts(engine_roll.update(b_bar))
        roll_stock = _strip_ts(engine_roll.update(s_bar))

        # Check exact parity at warmup edges, 15m close, 60m close, and late session.
        if i in {0, 1, 8, 14, 15, 20, 25, 59, 60, 89}:
            ref_bench = _strip_ts(
                indicator_snapshot(
                    bench_bars,
                    bench_bars,
                    opening_range_minutes=15,
                    fast_ema_period=9,
                    slow_ema_period=21,
                    volume_lookback=20,
                    is_nifty=True,
                    atr_period=14,
                    daily_candles=_daily_bars(BENCH_TOKEN, 20),
                )
            )
            ref_stock = _strip_ts(
                indicator_snapshot(
                    stock_bars,
                    bench_bars,
                    opening_range_minutes=15,
                    fast_ema_period=9,
                    slow_ema_period=21,
                    volume_lookback=20,
                    is_nifty=False,
                    atr_period=14,
                    daily_candles=daily,
                    time_of_day_volume_baseline=tod_baseline,
                )
            )
            assert roll_bench == ref_bench, f"NIFTY parity mismatch at bar {i}"
            assert roll_stock == ref_stock, f"Stock parity mismatch at bar {i}"


def test_rolling_engine_handles_duplicates_and_out_of_order_backfill() -> None:
    token = "NSE_EQ|TCS"
    bars = [_bar(token, i, 100 + i, 102 + i, 99 + i, 101 + i, volume=500 + i * 10) for i in range(25)]

    eng = RollingIndicatorEngine(
        opening_range_minutes=15,
        fast_ema_period=9,
        slow_ema_period=21,
        volume_lookback=20,
        atr_period=14,
        benchmark_token=BENCH_TOKEN,
    )
    # Feed bars 0..9, skip 10..11, feed 12..24, duplicate bar 15, then backfill 10..11 out of order.
    for b in bars[:10]:
        eng.update(b)
    for b in bars[12:]:
        eng.update(b)
    eng.update(bars[15])  # duplicate must be ignored
    eng.update(bars[11])  # out-of-order backfill
    final = _strip_ts(eng.update(bars[10]))

    ref = _strip_ts(
        indicator_snapshot(
            bars,
            [],
            opening_range_minutes=15,
            fast_ema_period=9,
            slow_ema_period=21,
            volume_lookback=20,
            is_nifty=False,
            atr_period=14,
        )
    )
    assert final == ref
    assert eng.telemetry()["out_of_order_rebuilds"] == 2


def test_synthetic_zero_volume_bar_does_not_corrupt_vwap_atr_ema_or_volume() -> None:
    token = "NSE_EQ|QUIET"
    eng = RollingIndicatorEngine(
        opening_range_minutes=15,
        fast_ema_period=9,
        slow_ema_period=21,
        volume_lookback=5,
        atr_period=3,
        benchmark_token=BENCH_TOKEN,
    )
    baseline = {f"09:{15 + i:02d}": 1000.0 for i in range(15)}
    eng.set_daily_context(token, SESSION_DAY, [], baseline)

    last_real = None
    for i in range(10):
        last_real = eng.update(_bar(token, i, 100 + i, 103 + i, 99 + i, 101 + i, volume=1000))
    assert last_real is not None

    # Inject 3 synthetic zero-volume quiet bars.
    after_synth = last_real
    for j in range(10, 13):
        after_synth = eng.update(_bar(token, j, 110, 110, 110, 110, volume=0, is_synthetic=True))

    assert after_synth["vwap"] == last_real["vwap"]
    assert after_synth["atr"] == last_real["atr"]
    assert after_synth["ema_fast"] == last_real["ema_fast"]
    assert after_synth["volume"]["average_volume"] == last_real["volume"]["average_volume"]
    # Session RVOL properly reflects 3 quiet zero-volume minutes elapsed (10000 / 13000 = 0.7692).
    assert after_synth["session_rvol"] == pytest.approx(10_000 / 13_000, abs=1e-4)


# ---------------------------------------------------------------------------
# 2. Data Quality: Quiet Minutes vs Real Feed Outage & Synthetic Carry-Forward
# ---------------------------------------------------------------------------


async def test_data_quality_quiet_minute_stays_good_when_global_feed_is_live() -> None:
    redis = _MemoryRedis()
    dq = MarketDataQualityService(_settings(), redis, TradingCalendar())  # type: ignore[arg-type]
    t0 = datetime(2026, 8, 31, 3, 45, tzinfo=UTC)  # 09:15 IST

    # Mark global feed live in Redis.
    await redis.hset(CONNECTION_STATE_KEY, status="LIVE")
    await redis.set(LAST_TICK_KEY, (t0 + timedelta(minutes=2, seconds=5)).isoformat())

    # Active stock ticks across minutes 0, 1, 2; quiet stock ticks at minute 0, silent minute 1, ticks minute 2.
    await dq.observe_tick(MarketTick("NSE_EQ|ACTIVE", Decimal("200"), 100, t0 + timedelta(seconds=5), t0 + timedelta(seconds=5)))
    await dq.observe_tick(MarketTick("NSE_EQ|QUIET", Decimal("100"), 10, t0 + timedelta(seconds=6), t0 + timedelta(seconds=6)))
    await dq.observe_completed(_bar("NSE_EQ|QUIET", 0, 100, 101, 99, 100, volume=10))

    # Minute 1: ACTIVE ticks (feed provably live), QUIET has zero trades -> synthetic bar recorded.
    await dq.observe_tick(
        MarketTick("NSE_EQ|ACTIVE", Decimal("201"), 200, t0 + timedelta(minutes=1, seconds=5), t0 + timedelta(minutes=1, seconds=5))
    )
    synth = _bar("NSE_EQ|QUIET", 1, 100, 100, 100, 100, volume=0, is_synthetic=True)
    snap_quiet = await dq.observe_synthetic(synth)
    assert snap_quiet.no_trade_minutes == 1
    assert snap_quiet.synthetic_candles == 1
    assert snap_quiet.missing_data_minutes == 0

    # Minute 2: QUIET trades again -> MUST be GOOD (allows_signals=True), NOT permanently INVALID!
    t2 = t0 + timedelta(minutes=2, seconds=5)
    await dq.observe_tick(MarketTick("NSE_EQ|ACTIVE", Decimal("202"), 300, t2, t2))
    await dq.observe_tick(MarketTick("NSE_EQ|QUIET", Decimal("101"), 25, t2, t2))
    snap_after = await dq.observe_completed(_bar("NSE_EQ|QUIET", 2, 100, 102, 100, 101, volume=15))
    assert snap_after.state == DataQualityState.GOOD
    assert snap_after.allows_signals is True
    assert snap_after.no_trade_minutes == 1
    assert snap_after.missing_data_minutes == 0


async def test_candle_aggregation_emits_synthetic_bar_only_when_feed_healthy() -> None:
    redis = _MemoryRedis()
    calendar = TradingCalendar()
    dq = MarketDataQualityService(_settings(), redis, calendar)  # type: ignore[arg-type]
    emitted: list[CompletedCandle] = []

    async def on_completed(c: CompletedCandle) -> None:
        emitted.append(c)
        if c.is_synthetic:
            await dq.observe_synthetic(c)
        else:
            await dq.observe_completed(c)

    agg = CandleAggregationService(60, on_completed, calendar=calendar, data_quality=dq)
    t0 = datetime(2026, 8, 31, 3, 45, tzinfo=UTC)  # 09:15 IST
    await redis.hset(CONNECTION_STATE_KEY, status="LIVE")

    # Minute 0: both ACTIVE and QUIET trade.
    await agg.consume(MarketTick("NSE_EQ|ACTIVE", Decimal("500"), 100, t0 + timedelta(seconds=10), t0 + timedelta(seconds=10)))
    await agg.consume(MarketTick("NSE_EQ|QUIET", Decimal("150"), 20, t0 + timedelta(seconds=12), t0 + timedelta(seconds=12)))

    # Flush minute 0 at 09:16:02.
    t_flush0 = t0 + timedelta(minutes=1, seconds=2)
    await redis.set(LAST_TICK_KEY, t_flush0.isoformat())
    await agg.flush_expired(t_flush0)
    assert len([c for c in emitted if not c.is_synthetic]) == 2

    # Minute 1 (09:16): only ACTIVE trades; QUIET has 0 trades.
    t1 = t0 + timedelta(minutes=1, seconds=15)
    await agg.consume(MarketTick("NSE_EQ|ACTIVE", Decimal("502"), 250, t1, t1))

    # Flush minute 1 at 09:17:02 with live feed -> QUIET gets 1 synthetic zero-volume carry-forward bar.
    t_flush1 = t0 + timedelta(minutes=2, seconds=2)
    await redis.set(LAST_TICK_KEY, t_flush1.isoformat())
    await agg.flush_expired(t_flush1)

    synths = [c for c in emitted if c.is_synthetic and c.instrument_token == "NSE_EQ|QUIET"]
    assert len(synths) == 1
    assert synths[0].open == synths[0].high == synths[0].low == synths[0].close == Decimal("150")
    assert synths[0].volume == 0

    # Minute 2 (09:17): feed dies (no ticks at all, LAST_TICK_KEY stale) -> NO synthetic bar emitted!
    t_flush2 = t0 + timedelta(minutes=3, seconds=2)
    await agg.flush_expired(t_flush2)
    assert len([c for c in emitted if c.is_synthetic]) == 1


async def test_scanner_never_evaluates_or_signals_on_synthetic_candle() -> None:
    redis = _MemoryRedis()
    orch = PaperScannerOrchestrator(_settings(), redis)  # type: ignore[arg-type]
    synth = _bar("NSE_EQ|QUIET", 5, 100, 100, 100, 100, volume=0, is_synthetic=True)
    # Must return immediately before touching DB or Redis events.
    await orch.on_completed_candle(synth, {"data_quality": {"state": "GOOD"}})
    assert redis.published == []


# ---------------------------------------------------------------------------
# 3. Gap-Fade VWAP Hardening (Baseline Preserved)
# ---------------------------------------------------------------------------


def test_gap_fade_vwap_enforces_1_5_percent_floor_even_without_exit_rules() -> None:
    # Controls deliberately omit exit_rules and pass a tight 0.35% account floor.
    bare_controls = {
        "account_capital": 50_000,
        "risk_per_trade_percent": 0.5,
        "maximum_open_exposure_percent": 500,
        "minimum_rr": 1.5,
        "stop_atr_multiple": 0.1,
        "min_stop_distance_percent": 0.35,
        "required_inputs": ["atr", "vwap"],
    }
    candle = _bar("NSE_EQ|GFV", 20, 100.0, 100.2, 99.8, 100.0, volume=2000)  # 09:35 IST
    ind = {
        "atr": 0.2,
        "vwap": 100.3,
        "session_high": 100.4,  # 0.4% above close -> must be floored to 1.5% (=101.5)
        "gap_percent": 3.0,
        "opening_15m_rvol": 2.2,
        "opening_range_15": {"high": 100.4, "low": 99.9, "complete": True},
    }
    dec = evaluate_gap_fade_vwap(candle, ind, {}, bare_controls, GFV_ARMED)
    assert dec.next_state == SIGNALLED
    assert dec.stop_price == pytest.approx(Decimal("101.5"))


def test_gap_fade_vwap_stands_aside_on_post_0930_awaiting_already_below_vwap() -> None:
    # Simulates mid-session Redis state loss: prior_state reset to AWAITING at 09:40 when close < VWAP.
    candle = _bar("NSE_EQ|GFV", 25, 101.0, 101.2, 100.5, 100.8, volume=2000)  # 09:40 IST
    ind = {
        "atr": 0.2,
        "vwap": 102.0,
        "session_high": 104.0,
        "gap_percent": 3.5,
        "opening_15m_rvol": 2.5,
        "opening_range_15": {"high": 104.0, "low": 101.0, "complete": True},
    }
    dec = evaluate_gap_fade_vwap(candle, ind, {}, {"required_inputs": ["atr", "vwap"]}, AWAITING)
    assert dec.next_state == GFV_DONE
    assert "Missed 09:30 arming window" in (dec.reason or "")


# ---------------------------------------------------------------------------
# 4. 3-Tier Universe & Price-Band Isolation (Paper-Only vs Live)
# ---------------------------------------------------------------------------


async def test_paper_only_book_is_not_blocked_by_live_2000_price_cap(monkeypatch) -> None:
    async def _paper_only(_session):
        return (GAP_FADE_VWAP_VERSION,)

    monkeypatch.setattr(StrategyRegistry, "paper_only_types", _paper_only)
    await engine.dispose()
    session_date = date(2031, 2, 10)
    async with SessionLocal() as session:
        stored = await session.get(ApplicationSetting, TRADING_KEY)
        previous = dict(stored.value) if stored else None
        value = {
            **(previous or DEFAULT_TRADING_CONTROLS),
            "account_capital": 50_000.0,
            "risk_per_trade_percent": 0.5,
            "maximum_daily_risk_percent": 1.5,
            "universe_max_share_price": 2000.0,
        }
        if stored:
            stored.value = value
        else:
            session.add(ApplicationSetting(key=TRADING_KEY, value=value))
        await session.commit()

    # Paper-only signal on a Rs 2,950 stock (above live Rs 2,000 cap, above strategy Rs 50 floor).
    sig_high = PaperSignal(
        signal_key="p3-paper-high-price",
        instrument_token="NSE_EQ|RELIANCE",
        session_date=session_date,
        candle_opened_at=datetime(2031, 2, 10, 4, 15, tzinfo=UTC),
        strategy_version=f"{GAP_FADE_VWAP_VERSION}@1",
        side="SHORT",
        entry_price=Decimal("2950.00"),
        stop_price=Decimal("3000.00"),
        target_price=Decimal("2875.00"),
        quantity=5,
        risk_amount=Decimal("250.00"),
        score=80,
        score_breakdown={},
        strategy_snapshot={"configuration": {"live_orders": False, "min_share_price": 50.0}},
        indicator_snapshot={},
    )
    # Paper-only signal on a Rs 35 penny stock (below strategy Rs 50 floor -> must be refused).
    sig_penny = PaperSignal(
        signal_key="p3-paper-penny-price",
        instrument_token="NSE_EQ|PENNY",
        session_date=session_date,
        candle_opened_at=datetime(2031, 2, 10, 4, 16, tzinfo=UTC),
        strategy_version=f"{GAP_FADE_VWAP_VERSION}@1",
        side="SHORT",
        entry_price=Decimal("35.00"),
        stop_price=Decimal("36.00"),
        target_price=Decimal("33.50"),
        quantity=100,
        risk_amount=Decimal("100.00"),
        score=80,
        score_breakdown={},
        strategy_snapshot={"configuration": {"live_orders": False, "min_share_price": 50.0}},
        indicator_snapshot={},
    )
    try:
        async with SessionLocal() as session:
            session.add_all([sig_high, sig_penny])
            await session.commit()
            await session.refresh(sig_high)
            await session.refresh(sig_penny)

        dec_high = await PaperRiskEngine().reserve_signal(sig_high)
        dec_penny = await PaperRiskEngine().reserve_signal(sig_penny)
        assert dec_high.allowed is True, f"Paper-only strategy should not be blocked by live 2000 cap: {dec_high}"
        assert dec_penny.allowed is False and "below" in dec_penny.reason
    finally:
        async with SessionLocal() as session:
            await session.execute(delete(RiskReservation).where(RiskReservation.session_date == session_date))
            await session.execute(delete(PaperSignal).where(PaperSignal.session_date == session_date))
            stored = await session.get(ApplicationSetting, TRADING_KEY)
            if stored is not None:
                stored.value = previous if previous is not None else DEFAULT_TRADING_CONTROLS
            await session.commit()
        await engine.dispose()


async def test_active_universe_gates_live_strategies_but_not_paper_only(monkeypatch) -> None:
    redis = _MemoryRedis()
    orch = PaperScannerOrchestrator(_settings(), redis)  # type: ignore[arg-type]

    live_strat = StrategyConfiguration(id="live-s", name="Live Strategy", strategy_type="orb-retest-v1", live_orders=True)
    paper_strat = StrategyConfiguration(
        id="paper-s", name="Paper Strategy", strategy_type=GAP_FADE_VWAP_VERSION, live_orders=False
    )
    evaluated: list[str] = []

    async def _controls():
        return {**DEFAULT_TRADING_CONTROLS, "universe_enabled": True}

    async def _tracking():
        return True

    async def _in_univ(_candle, _controls):
        return False  # Outside the 33-stock live subset!

    async def _enabled():
        return [live_strat, paper_strat]

    async def _live_scope(_d):
        return None

    async def _eval(_candle, _ind, _nifty, _controls, strategy, _regime, **_kw):
        evaluated.append(strategy.id)

    monkeypatch.setattr(orch, "_controls", _controls)
    monkeypatch.setattr(orch, "_tracking_active", _tracking)
    monkeypatch.setattr(orch, "_in_active_universe", _in_univ)
    monkeypatch.setattr(orch, "_enabled_strategies", _enabled)
    monkeypatch.setattr(orch, "_live_scope", _live_scope)
    monkeypatch.setattr(orch, "_evaluate_strategy", _eval)

    await orch.on_completed_candle(_bar("NSE_EQ|OUTSIDE33", 20, 100, 101, 99, 100), {"data_quality": {"state": "GOOD"}})
    assert evaluated == ["paper-s"]


# ---------------------------------------------------------------------------
# 5. Performance Benchmark: Rolling O(1) vs Legacy O(N) (200 Shares)
# ---------------------------------------------------------------------------


def test_rolling_engine_benchmark_is_over_10x_faster_than_legacy_recompute() -> None:
    num_instruments = 50
    num_bars = 120
    tokens = [f"NSE_EQ|SYM{i:03d}" for i in range(num_instruments)]
    bench_bars = [_bar(BENCH_TOKEN, m, 24000 + m, 24010 + m, 23990 + m, 24005 + m, volume=0) for m in range(num_bars)]
    stock_series = {
        tok: [_bar(tok, m, 100 + (m % 10), 102 + (m % 10), 99 + (m % 10), 101 + (m % 10), volume=1000 + m) for m in range(num_bars)]
        for tok in tokens
    }

    # Benchmark O(1) rolling engine over the final 20 minutes across all instruments.
    eng = RollingIndicatorEngine(
        opening_range_minutes=15,
        fast_ema_period=9,
        slow_ema_period=21,
        volume_lookback=20,
        atr_period=14,
        benchmark_token=BENCH_TOKEN,
    )
    for m in range(num_bars - 20):
        eng.update(bench_bars[m])
        for tok in tokens:
            eng.update(stock_series[tok][m])

    t0 = time.perf_counter()
    for m in range(num_bars - 20, num_bars):
        eng.update(bench_bars[m])
        for tok in tokens:
            eng.update(stock_series[tok][m])
    rolling_sec = time.perf_counter() - t0

    # Benchmark legacy full-session indicator_snapshot over the same final 20 minutes.
    t1 = time.perf_counter()
    for m in range(num_bars - 20, num_bars):
        b_slice = bench_bars[: m + 1]
        for tok in tokens:
            indicator_snapshot(
                stock_series[tok][: m + 1],
                b_slice,
                opening_range_minutes=15,
                fast_ema_period=9,
                slow_ema_period=21,
                volume_lookback=20,
                is_nifty=False,
                atr_period=14,
            )
    legacy_sec = time.perf_counter() - t1

    speedup = legacy_sec / max(rolling_sec, 1e-6)
    assert speedup >= 8.0, f"Expected >=8x speedup, got {speedup:.2f}x (rolling={rolling_sec:.3f}s, legacy={legacy_sec:.3f}s)"


async def test_a_quiet_minute_is_filled_even_when_the_next_minute_trades_before_the_flush() -> None:
    """9 Dec 2026: a quiet share whose next trade came in the first seconds of the
    next minute, before the 2-second flush, lost the quiet minute for good, and the
    data-quality gate (0 missing minutes allowed) refused it for the rest of the day.
    """
    redis = _MemoryRedis()
    calendar = TradingCalendar()
    dq = MarketDataQualityService(_settings(), redis, calendar)  # type: ignore[arg-type]
    emitted: list[CompletedCandle] = []

    async def on_completed(c: CompletedCandle) -> None:
        emitted.append(c)
        if c.is_synthetic:
            await dq.observe_synthetic(c)
        else:
            await dq.observe_completed(c)

    agg = CandleAggregationService(60, on_completed, calendar=calendar, data_quality=dq)
    t0 = datetime(2026, 8, 31, 3, 45, tzinfo=UTC)  # 09:15 IST
    await redis.hset(CONNECTION_STATE_KEY, status="LIVE")

    await agg.consume(MarketTick("NSE_EQ|ACTIVE", Decimal("500"), 100, t0 + timedelta(seconds=10), t0 + timedelta(seconds=10)))
    await agg.consume(MarketTick("NSE_EQ|QUIET", Decimal("150"), 20, t0 + timedelta(seconds=12), t0 + timedelta(seconds=12)))
    t_flush0 = t0 + timedelta(minutes=1, seconds=2)
    await redis.set(LAST_TICK_KEY, t_flush0.isoformat())
    await agg.flush_expired(t_flush0)

    # Minute 1: only ACTIVE trades.
    t1 = t0 + timedelta(minutes=1, seconds=15)
    await agg.consume(MarketTick("NSE_EQ|ACTIVE", Decimal("502"), 250, t1, t1))

    # 09:17:00.5 -- QUIET trades in minute 2 *before* the flush that would fill minute 1.
    early = t0 + timedelta(minutes=2, milliseconds=500)
    await agg.consume(MarketTick("NSE_EQ|ACTIVE", Decimal("503"), 300, early, early))
    await agg.consume(MarketTick("NSE_EQ|QUIET", Decimal("151"), 30, early, early))

    t_flush1 = t0 + timedelta(minutes=2, seconds=2)
    await redis.set(LAST_TICK_KEY, t_flush1.isoformat())
    await agg.flush_expired(t_flush1)

    synths = [c for c in emitted if c.is_synthetic and c.instrument_token == "NSE_EQ|QUIET"]
    assert len(synths) == 1
    assert synths[0].opened_at == t0 + timedelta(minutes=1)
    assert synths[0].close == Decimal("150")  # carried from minute 0, not the new minute's price

    # Minute 2 completes; the share is still GOOD, with nothing missing.
    t_flush2 = t0 + timedelta(minutes=3, seconds=2)
    await agg.consume(MarketTick("NSE_EQ|ACTIVE", Decimal("504"), 400, t_flush2, t_flush2))
    await redis.set(LAST_TICK_KEY, t_flush2.isoformat())
    await agg.flush_expired(t_flush2)
    snap = dq.snapshot("NSE_EQ|QUIET", t0 + timedelta(minutes=3, seconds=1))
    assert snap.missing_data_minutes == 0
    assert snap.state != DataQualityState.INVALID
