"""The 25 December 2026 audit, bundle 4: research and data accuracy."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from app.services import backtesting, upstox_backfill
from app.services import portfolio_gold_runner as pgr
from app.services.rolling_indicators import RollingIndicatorEngine
from app.services.strategy_registry import StrategyConfiguration, StrategyDecision, StrategyRegistry
from app.services.trading_calendar import DEFAULT_TRADING_CALENDAR
from tests.test_backtest_correctness import _bar
from tests.test_backtest_sweep import _EXECUTION, _controls, _history, _settings, _strategy
from tests.test_portfolio_gold import _lot


def test_a_low_break_entry_can_be_stopped_inside_its_own_candle(monkeypatch) -> None:
    by_instrument, benchmark = _history()
    signalled: list = []

    def evaluate(strategy, candle, *args):  # noqa: ANN001
        if signalled:
            return StrategyDecision(next_state=args[-1], reason="done")
        signalled.append(candle)
        return StrategyDecision(
            next_state=backtesting.SIGNALLED,
            side="SHORT",
            entry_price=candle.low,
            stop_price=candle.high,  # this very candle trades there
            target_price=candle.low / 2,
            quantity=1,
            risk_amount=Decimal("1"),
            reason="test",
        )

    monkeypatch.setattr(StrategyRegistry, "evaluate", evaluate)
    monkeypatch.setattr(StrategyConfiguration, "enters_on_break", property(lambda self: True))
    one_share = dict(list(by_instrument.items())[:1])
    result = backtesting.run_completed_candle_backtest(
        one_share, benchmark, [_strategy()], _controls(), _EXECUTION, _settings()
    )
    (trade,) = result.trades
    assert trade.exit_reason == "STOP" and trade.exited_at == signalled[0].closed_at


def test_the_minute_in_progress_is_not_stored() -> None:
    def row(opened: datetime) -> list:
        return [opened.isoformat(), "100", "101", "99", "100", 10, 0]

    calendar = DEFAULT_TRADING_CALENDAR
    past = datetime(2026, 3, 4, 10, 0, tzinfo=upstox_backfill.MARKET_TIMEZONE)
    assert upstox_backfill._parse_candle(row(past), "T", 60, calendar) is not None
    assert upstox_backfill._still_forming(datetime.now(UTC) - timedelta(seconds=30), 60)
    assert not upstox_backfill._still_forming(datetime.now(UTC) - timedelta(seconds=61), 60)


def test_a_late_real_candle_replaces_the_quiet_one() -> None:
    engine = RollingIndicatorEngine(
        opening_range_minutes=15, fast_ema_period=9, slow_ema_period=21, volume_lookback=20
    )
    first = _bar("09:15", "100", "101", "99", "100")
    quiet = replace(_bar("09:16", "100", "100", "100", "100"), volume=0, tick_count=0, is_synthetic=True)
    real = _bar("09:16", "100", "105", "98", "104")
    day, token = first.session_date, first.instrument_token
    engine.update(first)
    engine.update(quiet)
    assert engine.is_quiet_bar(token, day, real.opened_at)
    values = engine.update(real)
    assert not engine.is_quiet_bar(token, day, real.opened_at)
    fresh = RollingIndicatorEngine(
        opening_range_minutes=15, fast_ema_period=9, slow_ema_period=21, volume_lookback=20
    )
    fresh.update(first)
    expected = fresh.update(real)
    for key in ("close", "vwap", "ema_fast", "session_high"):
        assert values.get(key) == expected.get(key)


def test_a_lot_sold_for_tax_is_not_sold_again() -> None:
    sold, kept = _lot(10, date(2031, 1, 2)), _lot(10, date(2031, 2, 2))
    sold.status = "CLOSED"
    takes = pgr.lot_takes([sold, kept], 15, [], date(2031, 4, 3))
    assert [(t[0], t[2]) for t in takes] == [(kept, 10)]
