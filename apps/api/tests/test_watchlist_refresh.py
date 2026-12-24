"""The paper watchlist follows NSE's top 500, and never touches what the owner or a live strategy relies on."""

import io
import zipfile
from datetime import date, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.db.models import ApplicationSetting, AuditLog, MarketCandle, User, UserRole
from app.db.session import SessionLocal
from app.services import user_admin, watchlist_store
from app.services import watchlist_refresh as wr
from app.services.trading_calendar import MARKET_TIMEZONE, TradingCalendar
from app.services.watchlist_store import SavedWatchlist

DAY = date(2026, 12, 24)
NIFTY = "NSE_INDEX|Nifty 50"
CALENDAR = TradingCalendar.from_settings(get_settings())


def key(n: int) -> str:
    return f"NSE_EQ|INE{n:09d}"


def ranking(*keys: str) -> wr.Ranking:
    return wr.Ranking(DAY, keys)


def bhavcopy(*rows: tuple[str, str, str, float, float]) -> bytes:
    lines = ["TckrSymb,ISIN,SctySrs,ClsPric,TtlTrfVal", *(",".join(map(str, row)) for row in rows)]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("day.csv", "\n".join(lines))
    return buffer.getvalue()


# --- the ranking ---------------------------------------------------------------------


def test_only_equity_companies_are_read():
    day = wr.read_bhavcopy(
        bhavcopy(
            ("AAA", "INE000000001", "EQ", 100, 5),
            ("BOND", "INE000000002", "N1", 100, 9),
            ("GOLDBEES", "INF000000003", "EQ", 100, 9),
        )
    )
    assert day == {"AAA": ("INE000000001", 100.0, 5.0)}
    with pytest.raises(wr.RefreshError):
        wr.read_bhavcopy(b"<html>blocked</html>")


def test_ranked_by_mean_value_over_every_session_with_the_newest_isin():
    newest = {
        "A": ("INE_A", 100.0, 10.0),
        "B": ("INE_B_NEW", 100.0, 50.0),
        "CHEAP": ("INE_C", 49.0, 999.0),
        "IPO": ("INE_I", 100.0, 999.0),
    }
    older = {"A": ("INE_A", 100.0, 80.0), "B": ("INE_B_OLD", 100.0, 20.0), "CHEAP": ("INE_C", 60.0, 999.0)}
    assert wr.rank([newest, older]) == ("NSE_EQ|INE_A", "NSE_EQ|INE_B_NEW")


def test_todays_file_counts_only_once_nse_has_published_it():
    before = wr.sessions_wanted(CALENDAR, datetime(2026, 12, 24, 12, 0, tzinfo=MARKET_TIMEZONE))
    after = wr.sessions_wanted(CALENDAR, datetime(2026, 12, 24, 18, 45, tzinfo=MARKET_TIMEZONE))
    assert before[0] == date(2026, 12, 23) and after[0] == DAY
    assert len(after) == wr.RANK_SESSIONS and all(day.weekday() < 5 or CALENDAR.session_for(day) for day in after)


# --- what may change --------------------------------------------------------------------


def test_only_shares_an_earlier_ranking_brought_in_leave():
    ranked, dropped, live, held, by_hand, new = (key(n) for n in range(1, 7))
    saved = SavedWatchlist(instruments=[ranked, dropped, live, held, by_hand], benchmark=NIFTY, live_instruments=[live])
    change = wr.make_plan(saved, [ranked, dropped, live, held], ranking(new, ranked), {new, ranked}, {held})
    assert change.removed == [dropped]
    assert change.added == [new]
    assert change.instruments == [ranked, live, held, by_hand, new]
    assert change.live == [live]  # the new share is for paper only
    # The held share can leave next time, once its position is closed.
    assert held in change.members and by_hand not in change.members


def test_a_share_taken_out_by_hand_is_not_brought_back_and_an_unknown_one_is_left_out():
    kept, taken_out, unknown = key(1), key(2), key(3)
    saved = SavedWatchlist(instruments=[kept], benchmark=NIFTY, live_instruments=[])
    change = wr.make_plan(saved, [kept, taken_out], ranking(kept, taken_out, unknown), {kept, taken_out}, set())
    assert change.added == [] and change.removed == []
    assert unknown not in change.members  # so it comes in once Upstox lists it


def test_with_no_live_list_todays_shares_become_the_live_list():
    saved = SavedWatchlist(instruments=[key(1)], benchmark=NIFTY)
    assert wr.make_plan(saved, [key(1)], ranking(key(2)), {key(2)}, set()).live == [key(1)]


def test_with_every_share_live_new_ones_are_live_and_dropped_ones_still_leave():
    ranked, dropped, held, by_hand, new = (key(n) for n in range(1, 6))
    saved = SavedWatchlist(instruments=[ranked, dropped, held, by_hand], benchmark=NIFTY, live_all=True)
    change = wr.make_plan(saved, [ranked, dropped, held], ranking(new, ranked), {new, ranked}, {held})
    assert change.live_all and change.live is None
    assert change.removed == [dropped]
    assert change.instruments == [ranked, held, by_hand, new]


def test_the_list_never_grows_past_its_limit(monkeypatch):
    monkeypatch.setattr(watchlist_store, "MAX_SHARES", 2)
    saved = SavedWatchlist(instruments=[key(1)], benchmark=NIFTY, live_instruments=[])
    change = wr.make_plan(saved, [], ranking(key(2), key(3)), {key(2), key(3)}, set())
    assert change.instruments == [key(1), key(2)] and key(3) not in change.members


# --- saving and the scheduled run ----------------------------------------------------------


@pytest.fixture
async def stored(monkeypatch):
    """A saved list of one ranked, one dropped and one live share. Puts back what was there."""
    keys = [m.instrument_token for m in watchlist_store.nifty200()[:4]]

    async def master(force=False):
        return {}, {NIFTY: "Nifty 50"}

    async def newest(calendar, now=None):
        return ranking(keys[0], keys[3])

    async def history(settings, calendar, now=None):
        return wr.History()

    monkeypatch.setattr(watchlist_store, "_upstox_master", master)
    monkeypatch.setattr(wr, "latest_ranking", newest)
    monkeypatch.setattr(wr, "fill_history", history)
    names = (watchlist_store.WATCHLIST_KEY, wr.REFRESH_KEY)
    async with SessionLocal() as session:
        before = {n: row.value for n in names if (row := await session.get(ApplicationSetting, n)) is not None}
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key.in_(names)))
        saved = SavedWatchlist(instruments=keys[:3], benchmark=NIFTY, live_instruments=[keys[2]])
        session.add(ApplicationSetting(key=names[0], value=saved.model_dump()))
        session.add(ApplicationSetting(key=names[1], value={"as_of": "2026-12-16", "members": keys[:3]}))
        await session.commit()
    yield keys
    async with SessionLocal() as session:
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key.in_(names)))
        await session.execute(delete(AuditLog).where(AuditLog.event_type == "watchlist.refreshed"))
        for name, value in before.items():
            session.add(ApplicationSetting(key=name, value=value))
        await session.commit()


async def _saved():
    async with SessionLocal() as session:
        return await watchlist_store.load(session), await wr.status(session)


EVENING = datetime(2026, 12, 24, 18, 45, tzinfo=MARKET_TIMEZONE)


async def test_the_scheduled_run_saves_once_and_says_what_changed(stored):
    message = await wr.run_scheduled(get_settings(), EVENING)
    saved, state = await _saved()
    assert saved.instruments == [stored[0], stored[2], stored[3]]
    assert saved.live_instruments == [stored[2]]
    assert state["as_of"] == "2026-12-24"
    assert "In (paper only)" in message and "3 shares" in message
    async with SessionLocal() as session:
        entry = await session.scalar(select(AuditLog).where(AuditLog.event_type == "watchlist.refreshed"))
    assert entry.metadata_json["removed"] == [stored[1]] and entry.metadata_json["added"] == [stored[3]]
    assert await wr.run_scheduled(get_settings(), EVENING) is None  # the later tries do nothing


async def test_switched_off_it_leaves_the_list_alone(stored):
    async with SessionLocal() as session:
        user = await user_admin.create_user(
            session, f"wr-{uuid4().hex[:10]}@test.invalid", "correct horse battery", UserRole.ADMIN
        )
        await session.commit()
        await wr.set_automatic(session, False, user)
        user_id = user.id
    assert await wr.run_scheduled(get_settings(), EVENING) is None
    saved, state = await _saved()
    assert saved.instruments == stored[:3] and state["automatic"] is False
    async with SessionLocal() as session:
        await session.execute(delete(AuditLog).where(AuditLog.user_id == user_id))
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == wr.REFRESH_KEY))
        await session.execute(delete(User).where(User.id == user_id))
        await session.commit()


async def test_a_suspicious_number_of_changes_is_not_saved_by_itself(stored, monkeypatch):
    monkeypatch.setattr(wr, "MAX_AUTOMATIC_CHANGES", 1)
    with pytest.raises(wr.RefreshError, match="too many"):
        await wr.run_scheduled(get_settings(), EVENING)
    assert (await _saved())[0].instruments == stored[:3]


async def test_a_plan_made_before_another_save_is_refused(stored):
    async with SessionLocal() as session:
        change = await wr.plan(session, CALENDAR, EVENING)
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, watchlist_store.WATCHLIST_KEY)
        row.value = {**row.value, "instruments": stored[1:3]}
        await session.commit()
    async with SessionLocal() as session:
        with pytest.raises(wr.RefreshError, match="changed meanwhile"):
            await wr.apply_plan(session, change, user=None, reason="x")


async def _set_live(**live):
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, watchlist_store.WATCHLIST_KEY)
        row.value = {**row.value, **live}
        await session.commit()


async def test_the_scheduled_run_keeps_every_share_live(stored):
    await _set_live(live_instruments=None, live_all=True)
    message = await wr.run_scheduled(get_settings(), EVENING)
    saved, _ = await _saved()
    assert saved.live_all and saved.live_instruments is None and stored[3] in saved.instruments
    assert "In (paper and live)" in message


async def test_the_message_names_a_new_share_with_no_sector_group(stored, monkeypatch):
    monkeypatch.setattr(watchlist_store, "sector_of", lambda symbol: f"UNMAPPED:{symbol}")
    message = await wr.run_scheduled(get_settings(), EVENING)
    newcomer = next(m.symbol for m in watchlist_store.nifty200() if m.instrument_token == stored[3])
    assert message.splitlines()[-1].endswith(f"counts each alone: {newcomer}")


async def test_a_live_choice_made_after_the_plan_is_not_overwritten(stored):
    await _set_live(live_instruments=None, live_all=True)
    async with SessionLocal() as session:
        change = await wr.plan(session, CALENDAR, EVENING)
    await _set_live(live_instruments=[stored[2]], live_all=False)
    async with SessionLocal() as session:
        with pytest.raises(wr.RefreshError, match="changed meanwhile"):
            await wr.apply_plan(session, change, user=None, reason="x")
    assert (await _saved())[0].live_instruments == [stored[2]]


# --- the candles a new share needs -------------------------------------------------------------


async def test_history_is_loaded_only_for_shares_short_of_it_and_never_in_a_session(monkeypatch):
    full, short = f"NSE_EQ|WR{uuid4().hex[:8]}", f"NSE_EQ|WR{uuid4().hex[:8]}"
    settings = get_settings().model_copy(update={"upstox_subscriptions": f"{full},{short}"})
    asked: list[list[str]] = []

    async def effective(_settings):
        return settings

    async def token(_settings):
        return "t"

    async def backfill(_settings, *, instruments, **_):
        asked.append(instruments)

    monkeypatch.setattr(watchlist_store, "effective", effective)
    monkeypatch.setattr(wr, "load_access_token", token)
    monkeypatch.setattr(wr, "backfill_intraday_range", backfill)
    async with SessionLocal() as session:
        kept = (await session.get(ApplicationSetting, wr.REFRESH_KEY)) is not None
        for day in wr.sessions_wanted(CALENDAR, EVENING)[: wr.HISTORY_SESSIONS]:
            opened = datetime(day.year, day.month, day.day, 9, 15, tzinfo=MARKET_TIMEZONE)
            session.add(
                MarketCandle(
                    instrument_token=full,
                    timeframe_seconds=60,
                    session_date=day,
                    opened_at=opened,
                    closed_at=opened.replace(minute=16),
                    open=1,
                    high=1,
                    low=1,
                    close=1,
                    volume=1,
                )
            )
        await session.commit()
    try:
        during = datetime(2026, 12, 24, 11, 0, tzinfo=MARKET_TIMEZONE)
        assert (await wr.fill_history(settings, CALENDAR, during)).short == []
        assert asked == []
        assert (await wr.fill_history(settings, CALENDAR, EVENING)).short == [short]
        assert asked == [[short]]
    finally:
        async with SessionLocal() as session:
            await session.execute(delete(MarketCandle).where(MarketCandle.instrument_token == full))
            if not kept:
                await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == wr.REFRESH_KEY))
            await session.commit()
