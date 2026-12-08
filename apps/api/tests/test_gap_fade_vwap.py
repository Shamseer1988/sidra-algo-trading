"""Tests for gap-fade-vwap-v1 (V1_GAP_FADE_VWAP) and its supporting indicators."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest

from app.services.extra_strategies import (
    GAP_FADE_VWAP_VERSION,
    GFV_ARMED,
    GFV_DONE,
    evaluate_gap_fade_vwap,
)
from app.services.market_calculations import (
    MARKET_TIMEZONE,
    CompletedCandle,
    indicator_snapshot,
    opening_15m_relative_volume,
)
from app.services.paper_strategy import AWAITING, SIGNALLED
from app.services.strategy_detail import GENERIC_PROFILE, profile_for
from app.services.strategy_registry import StrategyConfiguration, StrategyRegistry

DAY = date(2026, 12, 4)
CONTROLS = {
    "account_capital": 50_000,
    "risk_per_trade_percent": 0.5,
    "maximum_open_exposure_percent": 500,
    "minimum_rr": 1.5,
    "stop_atr_multiple": 0.1,
    "min_stop_distance_percent": 1.5,
    "minimum_score": 0,
    "required_inputs": ["atr", "vwap"],
    "exit_rules": {
        "target_rr": 1.5,
        "square_off_time": "15:00",
        "min_stop_distance_percent": 1.5,
        "stop_atr_multiple": 0.1,
    },
    "intraday_leverage_enabled": True,
    "intraday_leverage_multiplier": 5,
}


def _candle(
    hhmm: str, close: float, *, high: float | None = None, low: float | None = None, volume: int = 1000
) -> CompletedCandle:
    h, m = map(int, hhmm.split(":"))
    opened = datetime.combine(DAY, time(h, m), tzinfo=MARKET_TIMEZONE)
    c = Decimal(str(close))
    return CompletedCandle(
        instrument_token="NSE_EQ|TEST",
        timeframe_seconds=60,
        opened_at=opened,
        closed_at=opened + timedelta(minutes=1),
        open=c,
        high=Decimal(str(high)) if high is not None else c,
        low=Decimal(str(low)) if low is not None else c,
        close=c,
        volume=volume,
        tick_count=5,
    )


def _ind(
    *,
    gap: float | None = 3.2,
    rvol15: float | None = 2.4,
    vwap: float = 102.0,
    session_high: float = 105.0,
    complete: bool = True,
) -> dict:
    return {
        "atr": 0.2,
        "vwap": vwap,
        "session_high": session_high,
        "gap_percent": gap,
        "opening_15m_rvol": rvol15,
        "opening_range_15": {"high": session_high, "low": 101.0, "complete": complete},
    }


def test_waits_before_0930_and_arms_at_0930_close() -> None:
    early = evaluate_gap_fade_vwap(_candle("09:28", 103.5), _ind(complete=False), {}, CONTROLS, AWAITING)
    assert early.next_state == AWAITING

    armed = evaluate_gap_fade_vwap(_candle("09:29", 103.5), _ind(complete=True), {}, CONTROLS, AWAITING)
    assert armed.next_state == GFV_ARMED


@pytest.mark.parametrize(
    ("gap", "rvol15"),
    [(1.9, 2.5), (9.6, 2.5), (3.0, 1.49), (None, 2.5), (3.0, None)],
)
def test_disqualifies_at_0930_when_prefilter_fails_or_missing(gap: float | None, rvol15: float | None) -> None:
    d = evaluate_gap_fade_vwap(_candle("09:29", 103.0), _ind(gap=gap, rvol15=rvol15), {}, CONTROLS, AWAITING)
    assert d.next_state == GFV_DONE


def test_armed_waits_above_vwap_then_shorts_on_close_below_vwap() -> None:
    wait = evaluate_gap_fade_vwap(
        _candle("09:40", 102.5), _ind(vwap=102.0, session_high=105.0), {}, CONTROLS, GFV_ARMED
    )
    assert wait.next_state == GFV_ARMED

    sig = evaluate_gap_fade_vwap(_candle("09:41", 101.5), _ind(vwap=102.0, session_high=105.0), {}, CONTROLS, GFV_ARMED)
    assert sig.next_state == SIGNALLED
    assert sig.side == "SHORT"
    assert sig.entry_price == Decimal("101.5")
    # session_high * 1.001 = 105.105 (~3.55% above 101.5, wider than 1.5% floor)
    assert sig.stop_price == pytest.approx(Decimal("105.105"))
    # 1.5R target
    risk = sig.stop_price - sig.entry_price
    assert sig.target_price == pytest.approx(sig.entry_price - risk * Decimal("1.5"))
    assert sig.details is not None and sig.details["rank"] > 0


def test_applies_1_5_percent_stop_floor_when_session_high_is_close() -> None:
    sig = evaluate_gap_fade_vwap(_candle("09:35", 100.0), _ind(vwap=100.2, session_high=100.4), {}, CONTROLS, GFV_ARMED)
    assert sig.next_state == SIGNALLED
    assert sig.stop_price == pytest.approx(Decimal("101.5"))  # 1.5% floor above 100.0


def test_rejects_when_stop_exceeds_5_percent() -> None:
    d = evaluate_gap_fade_vwap(_candle("09:45", 100.0), _ind(vwap=101.0, session_high=106.0), {}, CONTROLS, GFV_ARMED)
    assert d.next_state == GFV_DONE
    assert "more than 5%" in (d.reason or "")


def test_stops_evaluating_after_1100_cutoff() -> None:
    d = evaluate_gap_fade_vwap(_candle("11:00", 101.0), _ind(), {}, CONTROLS, GFV_ARMED)
    assert d.next_state == GFV_DONE


def test_registry_and_profile_wire_gap_fade_vwap() -> None:
    cfg = StrategyConfiguration(
        name="GFV Paper",
        strategy_type=GAP_FADE_VWAP_VERSION,
        allowed_sides=["SHORT"],
        live_orders=False,
    )
    d = StrategyRegistry.evaluate(
        cfg,
        _candle("09:41", 101.5),
        _ind(vwap=102.0, session_high=105.0),
        {},
        CONTROLS,
        GFV_ARMED,
    )
    assert d.next_state == SIGNALLED and d.side == "SHORT"
    assert profile_for(GAP_FADE_VWAP_VERSION) != GENERIC_PROFILE


def test_opening_15m_rvol_and_session_high_in_indicator_snapshot() -> None:
    # 09:15..09:28 (14 bars) -> opening_range_15 incomplete -> opening_15m_rvol is None
    bars = [
        _candle(f"09:{m:02d}", 100.0 + (m - 15) * 0.1, high=101.0 + (m - 15) * 0.1, volume=200) for m in range(15, 29)
    ]
    baseline = {f"09:{m:02d}": 100.0 for m in range(15, 30)}
    assert opening_15m_relative_volume(bars, baseline) is None

    # Add 09:29 bar (closes 09:30) and 09:30 bar (closes 09:31)
    bars.append(_candle("09:29", 102.0, high=104.5, volume=200))
    bars.append(_candle("09:30", 101.0, high=102.0, volume=500))
    snap = indicator_snapshot(
        bars,
        bars,
        opening_range_minutes=15,
        fast_ema_period=9,
        slow_ema_period=21,
        volume_lookback=20,
        is_nifty=False,
        time_of_day_volume_baseline=baseline,
    )
    # Only the 15 bars 09:15..09:29 (total vol 3000 / expected 1500 = 2.0) count toward opening_15m_rvol
    assert snap["opening_15m_rvol"] == 2.0
    assert snap["session_high"] == 104.5
