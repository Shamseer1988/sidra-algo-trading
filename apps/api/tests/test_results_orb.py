"""Results-day breakout (results-orb-v1) and its results calendar.

The claims: the strategy is E1 as backtested (9:15-9:30 range, first five-minute
close beyond it from 9:35 to 11:30, stop at the other side, more than 4% away
means no trade); the calendar turns NSE's CSVs into event days exactly as the
backtest did; and with no calendar entry the strategy sees no share at all.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete

from app.db.models import ApplicationSetting
from app.db.session import SessionLocal
from app.services import results_calendar as rc
from app.services.extra_strategies import RORB_DONE, evaluate_results_orb
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle, opening_range
from app.services.paper_strategy import AWAITING, SIGNALLED
from app.services.swing_universe import nifty200

DAY = date(2027, 1, 15)
CONTROLS = {
    "account_capital": 50_000,
    "risk_per_trade_percent": 0.5,
    "maximum_open_exposure_percent": 500,
    "minimum_rr": 2,
    "stop_atr_multiple": 0.1,
    "min_stop_distance_percent": 0.8,
    "minimum_score": 0,
    "required_inputs": [],
    "exit_rules": {
        "target_rr": 10,
        "square_off_time": "15:00",
        "min_stop_distance_percent": 0.8,
        "stop_atr_multiple": 0.1,
    },
    "intraday_leverage_enabled": True,
    "intraday_leverage_multiplier": 5,
}


def candle(hhmm: str, close: float, *, minutes: int = 1) -> CompletedCandle:
    h, m = map(int, hhmm.split(":"))
    opened = datetime.combine(DAY, time(h, m), tzinfo=MARKET_TIMEZONE)
    c = Decimal(str(close))
    return CompletedCandle(
        instrument_token="NSE_EQ|X",
        timeframe_seconds=60 * minutes,
        opened_at=opened,
        closed_at=opened + timedelta(minutes=minutes),
        open=c,
        high=c,
        low=c,
        close=c,
        volume=1000,
        tick_count=1,
    )


def indicators(high=101.0, low=99.0, complete=True) -> dict:
    return {"opening_range_15": {"high": high, "low": low, "complete": complete}, "atr": 0.1}


def test_waits_until_the_first_five_minute_close():
    assert evaluate_results_orb(candle("09:33", 105), indicators(), {}, CONTROLS).next_state == AWAITING
    assert evaluate_results_orb(candle("09:35", 105), indicators(), {}, CONTROLS).next_state == AWAITING  # closes 09:36


def test_long_breakout_with_the_stop_at_the_range_low():
    d = evaluate_results_orb(candle("09:34", 101.5), indicators(), {}, CONTROLS)  # closes 09:35
    assert d.next_state == SIGNALLED and d.side == "LONG"
    assert d.entry_price == Decimal("101.5")
    assert d.stop_price == Decimal("99")  # 2.46% away: the structural stop, wider than 0.8%


def test_short_breakout_and_the_point_eight_percent_floor():
    d = evaluate_results_orb(candle("10:04", 99.9), indicators(high=100.2, low=100.0), {}, CONTROLS)
    assert d.side == "SHORT"
    assert d.stop_price == pytest.approx(Decimal("99.9") * Decimal("1.008"), rel=Decimal("1e-6"))


def test_a_stop_more_than_four_percent_away_is_no_trade_for_the_day():
    d = evaluate_results_orb(candle("09:39", 106), indicators(high=105, low=100), {}, CONTROLS)
    assert d.next_state == RORB_DONE and "more than 4%" in d.reason


def test_inside_the_range_keeps_waiting_and_after_11_30_it_is_done():
    assert evaluate_results_orb(candle("10:59", 100.5), indicators(), {}, CONTROLS).next_state == AWAITING
    assert evaluate_results_orb(candle("11:30", 105), indicators(), {}, CONTROLS).next_state == RORB_DONE


def test_without_the_range_it_stands_aside():
    d = evaluate_results_orb(candle("09:34", 105), indicators(complete=False), {}, CONTROLS)
    assert d.next_state == RORB_DONE


def test_the_15_minute_range_is_9_15_to_9_30():
    bars = [candle(f"09:{m:02d}", 100 + (1 if m == 20 else 0) - (1 if m == 29 else 0)) for m in range(15, 31)]
    rng = opening_range(bars[:-1], 15)
    assert rng["high"] == 101 and rng["low"] == 99
    bars[-1] = candle("09:30", 150)  # the 9:30 candle is outside the range
    assert opening_range(bars, 15)["high"] == 101


# --- the calendar -------------------------------------------------------------------


def weekdays(d: date) -> bool:
    return d.weekday() < 5


def test_event_day_rules():
    assert rc.event_day(datetime(2027, 1, 15, 8, 30), weekdays) == date(2027, 1, 15)
    assert rc.event_day(datetime(2027, 1, 15, 11, 0), weekdays) is None  # during market hours
    assert rc.event_day(datetime(2027, 1, 15, 17, 0), weekdays) == date(2027, 1, 18)  # Friday evening -> Monday
    assert rc.event_day(datetime(2027, 1, 16, 10, 0), weekdays) == date(2027, 1, 18)  # Saturday


def test_both_nse_csv_kinds_and_the_late_filing_rule():
    member = nifty200()[0]
    fr = (
        '"COMPANY NAME","PERIOD ENDED","Exchange Dissemination Time"\n'
        f'"{member.name}","31-Dec-2026","14-Jan-2027 18:05:00"\n'
        f'"{member.name}","31-Dec-2026","15-Jan-2027 08:00:00"\n'
        f'"{member.name}","30-Jun-2026","14-Jan-2027 19:00:00"\n'  # 198 days late: not news
        '"Not A Member Ltd","31-Dec-2026","14-Jan-2027 18:00:00"\n'
    )
    filings, meta = rc.parse_filings(fr)
    assert meta["kind"] == "financial results" and meta["other"] == 1
    days = rc.event_days(filings, weekdays)
    assert days == {date(2027, 1, 15): {member.symbol}}  # earliest filing; the late one dropped

    integrated = (
        '"SYMBOL \n","QUARTER END DATE \n","TYPE OF SUBMISSION \n","EXCHANGE DISSEMINATION TIME \n"\n'
        f'"{member.symbol}","31-DEC-2026","Revision","13-Jan-2027 08:00:00"\n'
        f'"{member.symbol}","31-DEC-2026","Original","15-Jan-2027 07:30:00"\n'
    )
    filings, meta = rc.parse_filings(integrated)
    assert meta["kind"] == "integrated"
    assert rc.event_days(filings, weekdays) == {date(2027, 1, 15): {member.symbol}}


def test_not_a_results_csv():
    assert rc.parse_filings("a,b\n1,2\n")[1]["kind"] is None


@pytest.fixture
async def calendar_row():
    async def wipe():
        async with SessionLocal() as session:
            await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == rc.RESULTS_CALENDAR_KEY))
            await session.commit()

    await wipe()
    yield
    await wipe()


async def test_stored_days_and_no_entry_means_no_share(calendar_row):
    member = nifty200()[0]
    async with SessionLocal() as session:
        assert await rc.symbols_on(session, DAY) is None
        await rc.merge(session, {DAY: {member.symbol}}, "upload:test", DAY)
        await rc.merge(session, {DAY: {member.symbol}, date(2026, 10, 1): {"OLD"}}, "upload:again", DAY)
        await session.commit()
    async with SessionLocal() as session:
        assert await rc.symbols_on(session, DAY) == frozenset({member.symbol})
        stored = await rc.load(session)
    assert "2026-10-01" not in stored["days"]  # older than the kept window
    assert stored["days"][DAY.isoformat()]["sources"] == ["upload:again", "upload:test"]
    assert rc.tokens_for(frozenset({member.symbol})) == frozenset({member.instrument_token})
    assert rc.tokens_for(None) == frozenset()


def test_nse_records_are_read_by_meaning_not_exact_key():
    member = nifty200()[0]
    records = [
        {
            "symbol": member.symbol,
            "qe_Date": "31-Dec-2026",
            "exchDissTime": "15-Jan-2027 07:45:00",
            "type_of_submission": "Original",
        },
        {
            "SYMBOL": member.symbol,
            "QUARTER_END_DATE": "31-DEC-2026",
            "DISSEMINATION": "14-Jan-2027 08:00:00",
            "TypeOfSubmission": "Revision",
        },
        {"symbol": "NOTAMEMBER", "qe_Date": "31-Dec-2026", "exchDissTime": "15-Jan-2027 07:45:00"},
        "not a record",
    ]
    filings, meta = rc.records_to_filings(records)
    assert filings == [(member.symbol, datetime(2027, 1, 15, 7, 45), date(2026, 12, 31))]
    assert meta["records"] == 4 and "exchDissTime" in meta["keys"]


async def test_a_failed_nse_read_changes_nothing(calendar_row, monkeypatch):
    async def boom(client=None):
        raise RuntimeError("blocked")

    monkeypatch.setattr(rc, "fetch_nse", boom)
    logged = []
    logger = type("L", (), {"warning": lambda self, *a, **k: logged.append(a), "info": lambda self, *a, **k: None})()
    result = await rc.refresh_from_nse(SessionLocal, None, DAY, logger)
    assert result == {"ok": False} and logged
    async with SessionLocal() as session:
        assert await rc.symbols_on(session, DAY) is None
