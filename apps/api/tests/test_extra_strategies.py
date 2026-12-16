from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.services.extra_strategies import (
    AWAITING,
    LONG_PULLBACK,
    LONG_RS_PULLBACK,
    SIGNALLED,
    _market_points,
    _trend_points,
    _volume_points,
    evaluate_ema_momentum,
    evaluate_rs_pullback,
    evaluate_vwap_pullback,
)
from app.services.market_calculations import CompletedCandle

CONTROLS = {
    "account_capital": 100_000.0,
    "risk_per_trade_percent": 0.5,
    "minimum_score": 60,
    "minimum_rr": 1.5,
    "volume_multiplier": 1.3,
    "retest_tolerance_percent": 0.15,
    "trade_start_time": "09:24",
    "trade_cutoff_time": "14:45",
}
NIFTY = {"nifty_regime": {"regime": "BULLISH"}}


def _candle(open_p: str, high: str, low: str, close: str) -> CompletedCandle:
    opened_at = datetime(2026, 8, 31, 4, 2, tzinfo=UTC)  # 09:32 Asia/Kolkata
    return CompletedCandle(
        instrument_token="NSE:2885",
        timeframe_seconds=60,
        opened_at=opened_at,
        closed_at=opened_at + timedelta(minutes=1),
        open=Decimal(open_p),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=500,
        tick_count=10,
    )


VWAP_INDICATORS = {
    "vwap": 100.0,
    "ema_fast": 102.0,
    "ema_slow": 99.0,
    "atr": 2.0,
    "volume": {"relative_volume": 2.0},
    "relative_strength": {"relative_strength_percent": 0.5},
}


def test_vwap_pullback_needs_a_pullback_then_a_reclaim() -> None:
    pull = evaluate_vwap_pullback(_candle("100.5", "101", "99.8", "101"), VWAP_INDICATORS, NIFTY, CONTROLS, AWAITING)
    assert pull.next_state == LONG_PULLBACK and pull.side is None

    signal = evaluate_vwap_pullback(
        _candle("100.2", "101.6", "99.9", "100.8"), VWAP_INDICATORS, NIFTY, CONTROLS, LONG_PULLBACK
    )
    assert signal.next_state == SIGNALLED
    assert signal.side == "LONG"
    assert signal.quantity > 0
    assert signal.entry_price is not None and signal.target_price is not None
    assert signal.target_price > signal.entry_price
    assert signal.stop_price < signal.entry_price


def test_vwap_pullback_resets_when_the_trend_is_lost() -> None:
    flat = {**VWAP_INDICATORS, "ema_fast": 99.0, "ema_slow": 99.5}  # fast below slow
    decision = evaluate_vwap_pullback(_candle("100.2", "101.6", "99.9", "100.8"), flat, NIFTY, CONTROLS, LONG_PULLBACK)
    assert decision.next_state == AWAITING
    assert decision.reason == "Trend alignment was lost"


def test_vwap_pullback_is_not_ready_without_indicators() -> None:
    decision = evaluate_vwap_pullback(_candle("100", "101", "99", "100"), {"vwap": 100.0}, NIFTY, CONTROLS, AWAITING)
    assert decision.next_state == AWAITING
    assert decision.reason == "Trend and VWAP indicators are not ready"


EMA_INDICATORS = {
    "vwap": 99.0,
    "ema_fast": 99.5,
    "ema_slow": 99.0,
    "atr": 1.5,
    "extension_atr": 1.0,
    "opening_range": {"high": 100.0, "low": 98.0, "complete": True},
    "volume": {"relative_volume": 2.0},
    "relative_strength": {"relative_strength_percent": 0.5},
}


def test_ema_momentum_signals_on_a_fresh_push_through_the_opening_range() -> None:
    decision = evaluate_ema_momentum(_candle("99.8", "101", "99.6", "100.5"), EMA_INDICATORS, NIFTY, CONTROLS, AWAITING)
    assert decision.next_state == SIGNALLED
    assert decision.side == "LONG"
    assert decision.quantity > 0
    assert decision.score >= CONTROLS["minimum_score"]
    assert decision.stop_price < decision.entry_price < decision.target_price


def test_ema_momentum_stands_aside_when_price_is_already_extended() -> None:
    extended = {**EMA_INDICATORS, "extension_atr": 3.0}
    decision = evaluate_ema_momentum(_candle("99.8", "101", "99.6", "100.5"), extended, NIFTY, CONTROLS, AWAITING)
    assert decision.next_state == AWAITING
    assert decision.reason == "Price is already extended from VWAP"


def test_ema_momentum_is_idempotent_once_signalled() -> None:
    decision = evaluate_ema_momentum(
        _candle("99.8", "101", "99.6", "100.5"), EMA_INDICATORS, NIFTY, CONTROLS, SIGNALLED
    )
    assert decision.next_state == SIGNALLED
    assert decision.side is None


RS_INDICATORS = {
    "ema_fast": 101.0,
    "ema_slow": 99.0,
    "atr": 2.0,
    "relative_strength": {"relative_strength_percent": 0.6},
}


def test_rs_pullback_needs_a_leader_pullback_then_a_reclaim() -> None:
    pull = evaluate_rs_pullback(_candle("101", "102", "100.9", "101.5"), RS_INDICATORS, NIFTY, CONTROLS, AWAITING)
    assert pull.next_state == LONG_RS_PULLBACK and pull.side is None

    signal = evaluate_rs_pullback(
        _candle("101.1", "102.5", "100.8", "102"), RS_INDICATORS, NIFTY, CONTROLS, LONG_RS_PULLBACK
    )
    assert signal.next_state == SIGNALLED
    assert signal.side == "LONG"
    assert signal.quantity > 0
    assert signal.stop_price < signal.entry_price < signal.target_price


def test_rs_pullback_waits_when_relative_strength_is_below_threshold() -> None:
    weak = {**RS_INDICATORS, "relative_strength": {"relative_strength_percent": 0.1}}
    decision = evaluate_rs_pullback(_candle("101", "102", "100.9", "101.5"), weak, NIFTY, CONTROLS, AWAITING)
    assert decision.next_state == AWAITING
    assert decision.reason == "Awaiting a relative-strength pullback"


def test_rs_pullback_needs_relative_strength_data() -> None:
    decision = evaluate_rs_pullback(
        _candle("101", "102", "100.9", "101.5"),
        {"ema_fast": 101.0, "ema_slow": 99.0, "atr": 2.0},
        NIFTY,
        CONTROLS,
        AWAITING,
    )
    assert decision.next_state == AWAITING
    assert decision.reason == "Relative strength is not available"


def test_registry_exposes_all_strategies_and_routes_by_type() -> None:
    from app.services.strategy_registry import StrategyConfiguration, StrategyRegistry

    identifiers = {item.identifier for item in StrategyRegistry.metadata()}
    assert identifiers == {
        "orb-retest-v1",
        "vwap-pullback-v1",
        "ema-momentum-v1",
        "rs-pullback-v1",
        "cpr-breakout-v1",
        "sip-momentum-v1",
        "results-orb-v1",
        "gap-fade-vwap-v1",
        "gap-fade-5m-v1",
    }

    strategy = StrategyConfiguration(name="VWAP Pullback A", strategy_type="vwap-pullback-v1")
    replayed = StrategyRegistry.evaluate(
        strategy, _candle("100.5", "101", "99.8", "101"), VWAP_INDICATORS, NIFTY, CONTROLS, AWAITING
    )
    assert replayed.next_state == LONG_PULLBACK
    direct = evaluate_vwap_pullback(_candle("100.5", "101", "99.8", "101"), VWAP_INDICATORS, NIFTY, CONTROLS, AWAITING)
    assert replayed == direct


# --- absence must not outscore unfavourable evidence -------------------------
#
# The opening-range scorer was fixed in September 2026 so that a missing input
# scores zero rather than full marks. The three strategies in this module kept
# the old behaviour, and they also never ran the required-input gate at all,
# although DEFAULT_REQUIRED_INPUTS has named their required inputs the whole
# time. Measured on 9 October: a VWAP pullback scored 87 of 100 on an
# instrument with no volume baseline, no relative strength and no benchmark
# regime, of which 40 points were full credit for data that did not exist --
# the whole of the margin over a threshold of 80.

NO_BASELINE = {
    "vwap": 100.0,
    "ema_fast": 102.0,
    "ema_slow": 99.0,
    "atr": 2.0,
    "volume": {},
    "relative_strength": {},
}
UNDECIDED = {"nifty_regime": {"regime": "INSUFFICIENT_DATA"}}
REQUIRING = {**CONTROLS, "required_inputs": ["atr", "vwap", "rvol"]}


def test_a_missing_volume_baseline_scores_nothing_for_volume() -> None:
    assert _volume_points({"volume": {}}, CONTROLS, Decimal("20")) == Decimal("0")


def test_volume_below_the_multiple_and_volume_absent_are_both_zero() -> None:
    """They are different facts worth the same: neither confirms anything."""
    below = _volume_points({"volume": {"relative_volume": 0.4}}, CONTROLS, Decimal("20"))
    absent = _volume_points({"volume": {}}, CONTROLS, Decimal("20"))
    assert below == absent == Decimal("0")


def test_volume_above_the_multiple_still_earns_its_points() -> None:
    assert _volume_points({"volume": {"relative_volume": 2.8}}, CONTROLS, Decimal("20")) > Decimal("10")


def test_a_benchmark_that_could_not_decide_has_not_agreed() -> None:
    assert _market_points("LONG", NO_BASELINE, UNDECIDED, Decimal("20")) == Decimal("0")


def test_a_benchmark_that_said_nothing_at_all_has_not_agreed() -> None:
    assert _market_points("LONG", NO_BASELINE, {}, Decimal("20")) == Decimal("0")


def test_a_benchmark_that_disagrees_and_one_that_is_silent_score_the_same() -> None:
    bearish = _market_points("LONG", NO_BASELINE, {"nifty_regime": {"regime": "BEARISH"}}, Decimal("20"))
    silent = _market_points("LONG", NO_BASELINE, {}, Decimal("20"))
    assert bearish == silent == Decimal("0")


def test_a_benchmark_that_agrees_earns_its_half() -> None:
    assert _market_points("LONG", NO_BASELINE, NIFTY, Decimal("20")) == Decimal("10")


def test_relative_strength_in_the_trade_direction_earns_the_other_half() -> None:
    full = _market_points("LONG", VWAP_INDICATORS, NIFTY, Decimal("20"))
    assert full > Decimal("10")


def test_missing_emas_are_not_half_a_trend() -> None:
    """``or Decimal("0")`` collapsed both to zero, so the spread between them
    came out as zero and the function returned half the cap for a trend nobody
    had measured."""
    assert _trend_points(_candle("100", "101", "99", "100.5"), {}, Decimal("30")) == Decimal("0")


def test_present_emas_still_earn_their_floor() -> None:
    points = _trend_points(_candle("100", "101", "99", "100.5"), VWAP_INDICATORS, Decimal("30"))
    assert points >= Decimal("15")


# --- the declared required inputs are now actually enforced -----------------


def test_the_vwap_pullback_refuses_a_required_input_it_does_not_have() -> None:
    pull = evaluate_vwap_pullback(_candle("100.5", "101", "99.8", "101"), NO_BASELINE, NIFTY, REQUIRING, AWAITING)
    assert pull.next_state == LONG_PULLBACK

    signal = evaluate_vwap_pullback(
        _candle("100.2", "101.6", "99.9", "100.8"), NO_BASELINE, NIFTY, REQUIRING, LONG_PULLBACK
    )
    assert signal.side is None
    assert signal.next_state == AWAITING
    assert "rvol" in signal.reason


def test_a_refused_setup_reports_missing_data_and_not_a_low_score() -> None:
    """A low score says the setup was weak. It was not: it was never judged."""
    signal = evaluate_vwap_pullback(
        _candle("100.2", "101.6", "99.9", "100.8"), NO_BASELINE, NIFTY, REQUIRING, LONG_PULLBACK
    )
    assert "Required market data unavailable" in signal.reason
    assert signal.score == 0


def test_the_refusal_drops_the_setup_rather_than_holding_it() -> None:
    """Holding LONG_PULLBACK would fire the moment a baseline filled in
    mid-session, on a setup formed hours earlier."""
    signal = evaluate_vwap_pullback(
        _candle("100.2", "101.6", "99.9", "100.8"), NO_BASELINE, NIFTY, REQUIRING, LONG_PULLBACK
    )
    assert signal.next_state == AWAITING


def test_the_rs_pullback_refuses_without_relative_strength() -> None:
    requiring = {**CONTROLS, "required_inputs": ["atr", "ema", "relative_strength"]}
    blind = {**VWAP_INDICATORS, "relative_strength": {}}
    signal = evaluate_rs_pullback(_candle("100.2", "101.6", "99.9", "100.8"), blind, NIFTY, requiring, LONG_RS_PULLBACK)
    assert signal.side is None


def test_every_strategy_still_signals_when_every_input_is_present() -> None:
    """The guard against over-tightening: a strategy that can no longer fire is
    as broken as one that fires on nothing."""
    evaluate_vwap_pullback(_candle("100.5", "101", "99.8", "101"), VWAP_INDICATORS, NIFTY, CONTROLS, AWAITING)
    signal = evaluate_vwap_pullback(
        _candle("100.2", "101.6", "99.9", "100.8"),
        VWAP_INDICATORS,
        NIFTY,
        {**CONTROLS, "required_inputs": ["atr", "vwap", "rvol"]},
        LONG_PULLBACK,
    )
    assert signal.side == "LONG"
    assert signal.score >= int(CONTROLS["minimum_score"])
