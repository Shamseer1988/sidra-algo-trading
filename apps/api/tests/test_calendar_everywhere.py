"""A year confirmed on the Calendar screen counts in every process, not only where trading reads it.

The screen stores the year in the database. The live swing job, the swing
worker's evening, the research worker and the research screens built their
calendar from .env alone, so on 1 January 2027 they would still have seen an
unconfirmed year: no next session for the swing desk, and market hours treated
as a holiday by the research worker.
"""

from datetime import date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete

from app.db.models import ApplicationSetting
from app.db.session import SessionLocal
from app.services import research_jobs
from app.services.trading_calendar import (
    CALENDAR_OVERRIDES_KEY,
    MARKET_TIMEZONE,
    TradingCalendar,
    runtime_calendar,
)

SETTINGS = SimpleNamespace(nse_holiday_overrides="", nse_special_sessions="", calendar_confirmed_years={2026})
REPUBLIC_DAY = date(2027, 1, 26)


async def _clear() -> None:
    async with SessionLocal() as session:
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == CALENDAR_OVERRIDES_KEY))
        await session.commit()


@pytest.fixture
async def confirmed_2027():
    await _clear()
    async with SessionLocal() as session:
        value = {"confirmed_years": [2027], "holidays": [{"date": REPUBLIC_DAY.isoformat(), "label": "Republic Day"}]}
        session.add(ApplicationSetting(key=CALENDAR_OVERRIDES_KEY, value=value))
        await session.commit()
    yield
    await _clear()


def _at(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=MARKET_TIMEZONE)


async def test_the_runtime_calendar_reads_the_confirmed_year(confirmed_2027):
    assert TradingCalendar.from_settings(SETTINGS).session_for(date(2027, 1, 4)) is None
    calendar = await runtime_calendar(SETTINGS)
    assert calendar.session_for(date(2027, 1, 4)) is not None
    assert calendar.session_for(REPUBLIC_DAY) is None


async def test_an_unreadable_database_gives_the_fallback(monkeypatch):
    def broken():
        raise ConnectionError("database down")

    monkeypatch.setattr("app.db.session.SessionLocal", broken)
    last_good = TradingCalendar(confirmed_years={2030})
    assert await runtime_calendar(SETTINGS, last_good) is last_good
    assert (await runtime_calendar(SETTINGS)).year_is_usable(2026)


def test_research_keeps_out_of_market_hours_in_an_unconfirmed_year():
    """Every 2027 day reads as 'no session' until confirmed; a weekday is still not a holiday."""
    calendar = TradingCalendar()
    monday, saturday = date(2027, 1, 4), date(2027, 1, 2)
    assert research_jobs.research_allowed(_at(monday, 11), calendar).open is False
    assert research_jobs.research_allowed(_at(monday, 16), calendar).open is True
    assert research_jobs.research_allowed(_at(saturday, 11), calendar).open is True


async def test_research_runs_all_day_on_a_holiday_confirmed_in_the_screen(confirmed_2027):
    calendar = await runtime_calendar(SETTINGS)
    assert research_jobs.research_allowed(_at(REPUBLIC_DAY, 11), calendar).open is True
    assert research_jobs.research_allowed(_at(date(2027, 1, 4), 11), calendar).open is False


async def test_the_live_swing_job_ticks_with_the_confirmed_year(confirmed_2027, monkeypatch):
    from app.services import scheduler, swing_live

    seen = []

    async def tick(_settings, calendar):  # noqa: ANN001
        seen.append(calendar)
        return "idle"

    monkeypatch.setattr(swing_live, "tick", tick)
    await scheduler._make_swing_live_job(SETTINGS, TradingCalendar.from_settings(SETTINGS))()
    assert seen[0].session_for(date(2027, 1, 4)) is not None


async def test_the_swing_evening_finds_the_next_session_in_the_confirmed_year(confirmed_2027, monkeypatch):
    import structlog

    from app import swing_worker
    from app.services import swing_live

    planned = {}

    async def active():
        return True

    async def run_evening(_session, _day, *, next_session, **_rest):  # noqa: ANN001
        planned["next"] = next_session
        raise RuntimeError("far enough")

    monkeypatch.setattr(swing_worker, "live_active", active)
    monkeypatch.setattr(swing_live, "run_evening", run_evening)
    friday = date(2027, 1, 1)
    await swing_worker.live_evening(
        SETTINGS,
        _at(friday, 19),
        friday,
        seen={},
        index=[],
        sectors={},
        symbols={},
        events=[],
        rules=SimpleNamespace(),
        report=SimpleNamespace(regime_ok=True),
        logger=structlog.get_logger("test"),
    )
    assert planned["next"] == date(2027, 1, 4)


# --- candles of a confirmed year are kept -----------------------------------------------
# The official-candle job, the backfills and stored-candle backtests once read the
# built-in 2026 calendar, and from 4 January 2027 would have dropped every candle.

FIRST_2027_SESSION = date(2027, 1, 4)
MINUTE_2027 = "2027-01-04T10:00:00+05:30"


class _Candles:
    """An Upstox history client that answers every request with one minute of 4 January 2027."""

    def __init__(self, **_: object) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def get(self, _url: str, **_kwargs: object):
        payload = {"data": {"candles": [[MINUTE_2027, 100, 101, 99, 100, 500, 0]]}}
        return SimpleNamespace(status_code=200, json=lambda: payload, headers={})


async def test_official_candles_of_a_confirmed_year_are_stored(confirmed_2027, monkeypatch):
    from app.services import official_candles

    stored: list[dict] = []

    async def upsert(rows):  # noqa: ANN001
        stored.extend(rows)

    monkeypatch.setattr(official_candles, "_upsert", upsert)
    report = await official_candles.replace_with_official(
        ["NSE_EQ|X"],
        FIRST_2027_SESSION,
        FIRST_2027_SESSION,
        client=_Candles(),
        pause_seconds=0,
        today=date(2027, 1, 5),
    )
    assert report.candles == 1
    assert [row["session_date"] for row in stored] == [FIRST_2027_SESSION]


async def test_a_range_backfill_keeps_a_confirmed_year(confirmed_2027, monkeypatch):
    from app.core.config import get_settings
    from app.services import upstox_backfill

    stored: list[dict] = []

    async def store(rows):  # noqa: ANN001
        stored.extend(rows)
        return len(rows)

    monkeypatch.setattr(upstox_backfill.httpx, "AsyncClient", _Candles)
    monkeypatch.setattr(upstox_backfill, "_store_batch", store)
    await upstox_backfill.backfill_intraday_range(
        get_settings(),
        from_date=FIRST_2027_SESSION,
        to_date=FIRST_2027_SESSION,
        access_token="test-token",
        instruments=["NSE_EQ|X"],
        pause_seconds=0,
    )
    assert [candle.session_date for candle in stored] == [FIRST_2027_SESSION]


def _candle_2027():
    from decimal import Decimal

    from app.services.market_calculations import CompletedCandle

    opened = datetime.fromisoformat(MINUTE_2027)
    price = Decimal("100")
    return CompletedCandle("NSE_EQ|X", 60, opened, opened.replace(minute=1), price, price, price, price, 500, 1)


async def test_a_stored_candle_backtest_reads_a_confirmed_year(confirmed_2027):
    from app.services import research_runs
    from app.services.market_calculations import session_candles

    assert session_candles([_candle_2027()]) == []
    with await research_runs._calendar_for({"source": "database"}, SETTINGS):
        assert len(session_candles([_candle_2027()])) == 1
    assert session_candles([_candle_2027()]) == []


async def test_the_live_candle_builder_completes_a_minute_of_a_confirmed_year(confirmed_2027):
    from decimal import Decimal

    from app.services.candle_aggregation import CandleAggregationService, MarketTick

    done = []

    async def on_completed(candle):  # noqa: ANN001
        done.append(candle)

    service = CandleAggregationService(60, on_completed, calendar=await runtime_calendar(SETTINGS))
    opened = datetime.fromisoformat(MINUTE_2027)
    await service.consume(MarketTick("NSE_EQ|X", Decimal("100"), 1000, opened.replace(second=5)))
    await service.consume(MarketTick("NSE_EQ|X", Decimal("101"), 1100, opened.replace(minute=1, second=1)))
    assert [candle.session_date for candle in done] == [FIRST_2027_SESSION]
