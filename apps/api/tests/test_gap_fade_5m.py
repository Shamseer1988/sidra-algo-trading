"""gap-fade-5m-v1: the first 5-minute candle arms it, a 1-minute close below its low shorts."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from app.services import extra_strategies as extra
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle, opening_5m_candle
from app.services.paper_strategy import AWAITING, SIGNALLED

CONTROLS = {
    "account_capital": 100_000,
    "risk_per_trade_percent": 0.75,
    "minimum_rr": 2.0,
    "maximum_open_exposure_percent": 100,
    "stop_atr_multiple": 2.1,
    "min_stop_distance_percent": 0.8,
    "exit_rules": {"target_rr": 2.0, "min_stop_distance_percent": 0.0, "stop_atr_multiple": 0.1},
}


def candle(minute: int, o: float, h: float, low: float, c: float, v: int = 1000) -> CompletedCandle:
    opened = datetime(2026, 12, 16, 9, 15, tzinfo=MARKET_TIMEZONE) + timedelta(minutes=minute)
    return CompletedCandle(
        instrument_token="NSE_EQ|TEST",
        timeframe_seconds=60,
        opened_at=opened,
        closed_at=opened + timedelta(minutes=1),
        open=Decimal(str(o)),
        high=Decimal(str(h)),
        low=Decimal(str(low)),
        close=Decimal(str(c)),
        volume=v,
        session_date=opened.date(),
    )


def indicators(**first):
    values = {"open": 393.6, "high": 398.0, "low": 386.25, "close": 388.85, "rvol": 6.0, "complete": True}
    return {"opening_5m": {**values, **first}, "prior_day": {"close": 380.6}, "atr": None}


def run(candle_, ind, state):
    return extra.evaluate_gap_fade_5m(candle_, ind, {}, CONTROLS, state)


def test_it_arms_at_920_and_shorts_on_the_close_below_the_low():
    armed = run(candle(4, 389, 390, 388, 388.85), indicators(), AWAITING)
    assert armed.next_state == extra.GF5_ARMED
    waiting = run(candle(5, 388.8, 389, 386.0, 386.5), indicators(), armed.next_state)
    assert waiting.next_state == extra.GF5_ARMED and waiting.side is None
    signal = run(candle(6, 386.5, 386.6, 385.0, 385.5), indicators(), waiting.next_state)
    assert signal.next_state == SIGNALLED and signal.side == "SHORT"
    assert signal.stop_price == Decimal("398.0")
    assert signal.target_price == Decimal("385.5") - 2 * (Decimal("398.0") - Decimal("385.5"))
    assert signal.quantity == 60


@pytest.mark.parametrize(
    "first",
    [
        {"open": 382.0, "close": 381.0, "high": 383.0, "low": 380.5},
        {"close": 395.0},
        {"rvol": 4.9},
        {"rvol": None},
        {"high": 399.9},
        {"complete": False},
    ],
)
def test_what_it_refuses(first):
    decision = run(candle(4, 389, 390, 388, 388.85), indicators(**first), AWAITING)
    assert decision.next_state == extra.GF5_DONE


def test_a_restart_after_920_and_a_late_break_stand_aside():
    assert run(candle(30, 385, 385, 384, 384), indicators(), AWAITING).next_state == extra.GF5_DONE
    assert run(candle(181, 385, 385, 384, 384), indicators(), extra.GF5_ARMED).next_state == extra.GF5_DONE


def test_the_first_five_minutes_are_built_from_one_minute_candles():
    candles = [candle(i, 100 + i, 102 + i, 99 + i, 101 + i, 500) for i in range(6)]
    baseline = {f"09:{15 + i}": 100.0 for i in range(6)}
    assert opening_5m_candle(candles[:4], baseline)["complete"] is False
    first = opening_5m_candle(candles, baseline)
    assert (first["open"], first["high"], first["low"], first["close"], first["rvol"]) == (100, 106, 99, 105, 5.0)

