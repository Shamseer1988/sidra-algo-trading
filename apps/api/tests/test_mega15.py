"""MEGA-15 VWAP-stretch fade rules (app.services.mega15): pure functions, no database."""

import pytest

from app.services import mega15 as M


def bar(minute, o, h, lo, c, v=1000.0):
    return M.Bar(minute, o, h, lo, c, v)


def flat_day(sd, until, price=100.0, index=1000.0):
    for m in range(until):
        sd.on_bar(bar(m, price, price + 0.05, price - 0.05, price), index)


def test_universe_has_the_fifteen_plan_shares():
    assert len(M.UNIVERSE) == 15
    assert {"RELIANCE", "HDFCBANK", "TCS", "M&M", "TATASTEEL"} <= set(M.UNIVERSE)


def test_range_atr_needs_fourteen_sessions_and_ignores_gaps():
    days = [(102.0, 98.0, 100.0)] * 13
    assert M.range_atr_percent(days) is None
    assert M.range_atr_percent([*days, (51.0, 49.0, 50.0)]) == pytest.approx(4.0)


def test_stretch_above_vwap_arms_a_short_then_a_reversal_bar_triggers_it():
    sd = M.ShareDay(atr_percent=2.0, k=0.5)
    flat_day(sd, 30)
    sd.on_bar(bar(30, 100.0, 101.6, 100.0, 101.5, 20000), 1000.0)  # far above VWAP, market flat
    assert sd.armed == -1
    assert sd.on_bar(bar(31, 101.5, 101.8, 101.4, 101.7, 1000), 1000.0) is None  # still rising: no trigger
    sig = sd.on_bar(bar(32, 101.7, 101.7, 101.2, 101.3, 1000), 1000.0)  # closes below the previous low
    assert sig is not None and sig.side == -1
    assert sig.stop == pytest.approx(101.8 * (1 + M.STOP_BUFFER))


def test_the_same_move_with_the_market_is_not_a_stretch():
    sd = M.ShareDay(atr_percent=2.0, k=0.5)
    flat_day(sd, 30)
    sd.on_bar(bar(30, 100.0, 101.6, 100.0, 101.5, 20000), 1010.8)  # NIFTY up about as much: no relative stretch
    assert sd.armed == 0


def test_nothing_arms_before_9_45_or_after_2_pm():
    sd = M.ShareDay(atr_percent=2.0, k=0.5)
    flat_day(sd, 10)
    sd.on_bar(bar(10, 100.0, 103.0, 100.0, 103.0, 20000), 1000.0)
    assert sd.armed == 0
    late = M.ShareDay(atr_percent=2.0, k=0.5)
    flat_day(late, 290)
    late.on_bar(bar(290, 100.0, 103.0, 100.0, 103.0, 20000), 1000.0)
    assert late.armed == 0


def test_stretch_fading_away_disarms():
    sd = M.ShareDay(atr_percent=2.0, k=0.5)
    flat_day(sd, 30)
    sd.on_bar(bar(30, 100.0, 101.6, 100.0, 101.5, 20000), 1000.0)
    assert sd.armed == -1
    # back near VWAP; closes above the previous bar's low (100.0), so it is not a trigger
    assert sd.on_bar(bar(31, 101.5, 101.5, 100.1, 100.4, 200000), 1000.0) is None
    assert sd.armed == 0


def test_a_traded_share_never_signals_again_that_day():
    sd = M.ShareDay(atr_percent=2.0, k=0.5)
    flat_day(sd, 30)
    sd.mark_traded()
    sd.on_bar(bar(30, 100.0, 101.6, 100.0, 101.5, 20000), 1000.0)
    assert sd.armed == 0
    assert sd.on_bar(bar(31, 101.5, 101.5, 101.0, 101.1), 1000.0) is None


def test_target_is_two_r_and_the_stop_must_be_within_bounds():
    assert M.target_for(-1, 100.0, 100.5) == pytest.approx(99.0)
    assert M.target_for(1, 100.0, 99.5) == pytest.approx(101.0)
    assert M.target_for(-1, 100.0, 99.9) is None  # entry already past the stop
    assert M.target_for(-1, 100.0, 100.1) is None  # 0.1% < 0.2%
    assert M.target_for(-1, 100.0, 102.0) is None  # 2% > 1.5%


def test_quantity_is_risk_bound_and_exposure_capped():
    assert M.quantity(375, 100.0, 100.5, 250_000) == 750
    assert M.quantity(375, 100.0, 100.5, 50_000) == 500
    assert M.quantity(375, 100.0, 100.0, 250_000) == 0


def test_exit_takes_the_stop_first_and_fills_gaps_at_the_open():
    assert M.exit_on_bar(-1, 101.0, 98.0, bar(40, 100.0, 101.2, 97.0, 99.0)) == (101.0, "stop")
    assert M.exit_on_bar(-1, 101.0, 98.0, bar(40, 101.5, 101.6, 101.1, 101.2)) == (101.5, "stop")
    assert M.exit_on_bar(-1, 101.0, 98.0, bar(40, 99.0, 99.5, 97.5, 98.2)) == (98.0, "target")
    assert M.exit_on_bar(1, 99.0, 102.0, bar(40, 102.5, 103.0, 102.4, 102.8)) == (102.5, "target")
    assert M.exit_on_bar(1, 99.0, 102.0, bar(40, 100.0, 100.5, 99.5, 100.2)) is None


def test_day_book_three_trades_three_open_and_two_losses():
    book = M.DayBook()
    for _ in range(3):
        assert book.can_open()
        book.opened()
    assert not book.can_open()
    book.closed(-10.0)
    assert not book.can_open()  # three trades used
    book = M.DayBook()
    book.opened()
    book.closed(-1.0)
    book.opened()
    book.closed(-1.0)
    assert not book.can_open()  # two losses
    book = M.DayBook()
    book.opened()
    book.cancelled()
    assert book.trades == 0 and book.can_open()


def test_charges_match_the_upstox_schedule():
    # 100 shares, buy 1000 sell 1010: brokerage capped at 20 each side
    c = M.charges(1, 1000.0, 1010.0, 100)
    bv, sv = 100_000.0, 101_000.0
    expected = 40 + 0.00025 * sv + 0.0000307 * (bv + sv) + 0.000001 * (bv + sv)
    expected += 0.18 * (40 + 0.0000307 * (bv + sv) + 0.000001 * (bv + sv)) + 0.00003 * bv
    assert c == pytest.approx(expected)
    assert M.charges(-1, 1010.0, 1000.0, 100) == pytest.approx(expected)  # same legs, short side
