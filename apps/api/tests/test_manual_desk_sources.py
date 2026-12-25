"""The Manual Desk's results dates and the age of its facts.

The claims that matter: a part answer is never taken for the whole; a date is
never rewritten or forgotten; silence about a date does not clear it; and
nothing is published while a critical source is old or incomplete.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import httpx
import pytest
from sqlalchemy import delete, select

from app.db.models import ApplicationSetting, CorporateEvent, ManualNews
from app.db.session import SessionLocal
from app.services.manual_desk import collect, nse, records, rules, universe
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.trading_calendar import TradingCalendar

TODAY = datetime.now(MARKET_TIMEZONE).date()
DUE = TODAY + timedelta(days=10)
TOKEN = "NSE_EQ|INE000MANSR1"
SHARE = universe.Share(TOKEN, "SOURCED", "Sourced", "Power")
# 25 Dec 2026 is a holiday; 28 Dec is a Monday.
CALENDAR = TradingCalendar(holiday_labels={date(2026, 12, 25): "Christmas"}, confirmed_years={2026})


@pytest.fixture
async def clean():
    async def clear() -> None:
        async with SessionLocal() as session:
            await session.execute(delete(ManualNews))
            await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == collect.SOURCES_KEY))
            await session.execute(delete(CorporateEvent).where(CorporateEvent.instrument_token == TOKEN))
            await session.commit()

    await clear()
    yield
    await clear()


def _board(day: date = DUE, symbol: str = "SOURCED", **changes) -> dict:
    return {
        "bm_symbol": symbol,
        "bm_date": f"{day:%d-%b-%Y}",
        "bm_purpose": "Financial Results",
        "bm_desc": "To consider the financial results",
        "sm_isin": "INE000MANSR1",
        "bm_timestamp": "20-Dec-2026 18:00:00",
    } | changes


def _event(day: date = DUE, symbol: str = "SOURCED", **changes) -> dict:
    return {"symbol": symbol, "purpose": "Financial Results", "bm_desc": "", "date": f"{day:%d-%b-%Y}"} | changes


def _meetings(*rows: dict, feed: str = nse.BOARD) -> list[nse.Meeting]:
    return nse.parse_meetings(list(rows), feed, TODAY, TODAY + timedelta(days=89))


def test_only_results_meetings_are_kept():
    rows = _meetings(
        _board(),
        _board(bm_purpose="Dividend", bm_desc="To declare a dividend"),
        _board(bm_purpose="Board Meeting Intimation", bm_desc="To approve the unaudited financial results"),
        _board(bm_purpose="Other", bm_desc="Results of the postal ballot"),
    )
    assert [row.purpose for row in rows] == ["Financial Results", "Board Meeting Intimation"]
    assert rows[0].token == TOKEN and not rows[0].cancelled and not rows[0].moved


@pytest.mark.parametrize(
    "body",
    [
        {"data": []},
        [{"renamed": 1}],
        [_board(bm_symbol="")],
        [_board(bm_purpose="")],
        [_board(sm_isin="")],
        [_board(bm_timestamp="yesterday")],
        [_board(bm_date="soon")],
        [_board(TODAY + timedelta(days=200))],
        [_board(), _board(bm_date="")],  # every row is read, not only the first
    ],
)
def test_a_meeting_that_cannot_be_read_fails_the_answer(body):
    with pytest.raises(nse.NseFormatError):
        nse.parse_meetings(body, nse.BOARD, TODAY, TODAY + timedelta(days=89))


def test_a_meeting_called_off_or_moved_is_told_from_an_agenda():
    off, moved, agenda = _meetings(
        _board(bm_desc="The board meeting has been cancelled"),
        _board(bm_desc="Meeting rescheduled to consider financial results"),
        _board(bm_desc="To consider financial results and cancellation of forfeited shares"),
    )
    assert (off.cancelled, moved.moved, agenda.cancelled, agenda.moved) == (True, True, False, False)


class Nse:
    """Both results feeds. ``limit`` is how many rows NSE gives for one question."""

    def __init__(self, board: list[dict], events: list[dict], limit: int | None = None, kind: str = "json") -> None:
        self.rows, self.limit, self.kind, self.asked = {nse.BOARD: board, nse.EVENTS: events}, limit, kind, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        feed = next((feed for feed, path in nse.FEED_PATHS.items() if path == request.url.path), None)
        if feed is None:
            return httpx.Response(200, json={})
        asked = request.url.params
        since, to = (datetime.strptime(asked[name], "%d-%m-%Y").date() for name in ("from_date", "to_date"))
        self.asked.append((feed, (to - since).days + 1))
        name = "bm_date" if feed == nse.BOARD else "date"
        rows = [row for row in self.rows[feed] if since <= datetime.strptime(row[name], "%d-%b-%Y").date() <= to]
        if self.kind != "json":
            return httpx.Response(200, text="<html>blocked</html>", headers={"content-type": "text/html"})
        return httpx.Response(200, json=rows[: self.limit])


async def _fetch(server: Nse, shares: tuple = ()) -> nse.Meetings:
    client = await nse.open_client(httpx.MockTransport(server))
    try:
        return await nse.fetch_meetings(client, TODAY, shares)
    finally:
        await client.aclose()


async def test_ninety_days_are_asked_whole_and_in_parts():
    server = Nse([_board()], [_event()])
    found = await _fetch(server)
    assert found.problem is None and {row.symbol for row in found.rows} == {"SOURCED"}
    assert sorted(length for feed, length in server.asked if feed == nse.BOARD) == [30, 30, 30, 90]


@pytest.mark.parametrize(
    ("server", "words"),
    [
        (
            Nse(
                [_board(), _board(DUE + timedelta(days=40), "B")], [_event(), _event(DUE + timedelta(days=40), "B")], 1
            ),
            "parts",
        ),
        (Nse([_board()], [_event(symbol="ELSE")]), "do not agree"),
    ],
)
async def test_an_answer_that_is_cut_short_or_disagrees_is_partial(server, words):
    found = await _fetch(server)
    assert words in found.problem and found.rows


OURS = (universe.Share("NSE_EQ|INE000MANSR1", "SOURCED", "Sourced Ltd.", "Unknown"),)


async def test_a_difference_about_another_company_does_not_freeze_the_desk():
    server = Nse([_board()], [_event(), _event(symbol="SMALLSME")])
    found = await _fetch(server, OURS)
    # Nothing is dropped: the other company's date is still kept.
    assert found.problem is None and {row.symbol for row in found.rows} == {"SOURCED", "SMALLSME"}


@pytest.mark.parametrize(
    "server",
    [
        Nse([_board()], [_event(symbol="ELSE")]),  # ours is on one list only
        Nse([_board(symbol="RENAMED")], [_event(symbol="ELSE")]),  # known by its ISIN, not its name
    ],
)
async def test_a_difference_about_a_share_of_ours_is_still_partial(server):
    assert "do not agree" in (await _fetch(server, OURS)).problem


async def test_a_cut_short_answer_is_partial_whoever_it_is_about():
    rows = [_board(), _board(DUE + timedelta(days=40), "B")]
    events = [_event(), _event(DUE + timedelta(days=40), "B")]
    assert "parts" in (await _fetch(Nse(rows, events, 1), OURS)).problem


def test_rows_shaped_as_nse_sends_them_are_read():
    """The field names seen on NSE's own pages on 25 Dec 2026."""
    board = (
        dict.fromkeys(
            [
                "attFileSize",
                "attachment",
                "diff",
                "intimationType",
                "ixbrl",
                "ixbrlFileSize",
                "meetingType",
                "oriiginalMeetingDate",
                "proposedMeetingDate",
                "sm_indusrty",
                "sm_name",
                "sysTime",
            ]
        )
        | _board()
    )
    event = _event(company="Sourced Limited")
    assert [row.symbol for row in _meetings(board)] == ["SOURCED"]
    assert [row.symbol for row in _meetings(event, feed=nse.EVENTS)] == ["SOURCED"]


def test_the_surveillance_lists_are_read_as_nse_sends_them():
    def row(symbol: str, isin: str, measure: str) -> dict:
        return {"companyName": symbol, "isin": isin, "srno": 1, "survCode": "X", "survDesc": measure, "symbol": symbol}

    asm = {name: {"data": [row(name.upper(), f"INE{name}", "ASM")]} for name in ("longterm", "shortterm")}
    gsm = [row("GSMCO", "INEGSM", "GSM stage 0") | {"gsmStage": "0", "gsmTime": ""}]
    esm = [row("ESMCO", "INEESM", "ESM - Stage I") | {"esmSurvIndicator": "I", "esmTime": ""}]
    found = nse.parse_surveillance(asm, gsm, TODAY, esm)
    assert {share["symbol"] for share in found.detail["shares"].values()} == {"LONGTERM", "SHORTTERM", "GSMCO", "ESMCO"}


@pytest.mark.parametrize("server", [Nse([], []), Nse([_board()], [_event()], kind="html")])
async def test_no_meetings_at_all_or_a_web_page_is_a_failure(server):
    with pytest.raises(nse.NseFormatError):
        await _fetch(server)


async def _save(*rows: dict, problem: str | None = None, events: list[dict] | None = None) -> dict:
    board = _meetings(*rows)
    calendar = _meetings(*(events or []), feed=nse.EVENTS) if events else []
    read = collect.Read([], meetings=nse.Meetings(board + calendar, problem))
    return await collect._save({"results": read}, {}, [SHARE], TODAY)


async def _statuses() -> list[tuple[str, date, str]]:
    async with SessionLocal() as session:
        return sorted((row["symbol"], row["day"], row["status"]) for row in await records.results_rows(session, TODAY))


async def _everything() -> list[tuple]:
    async with SessionLocal() as session:
        rows = await session.scalars(select(ManualNews).where(ManualNews.kind == nse.RESULTS_DATE))
        return sorted((row.external_id, row.day, row.headline, str(row.detail)) for row in rows.all())


OTHER = _board(DUE + timedelta(days=5), "OTHER", sm_isin="INE000MANSR2")


async def test_a_date_is_added_once_and_its_history_is_never_rewritten(clean):
    await _save(_board(), OTHER)
    first = await _everything()
    await _save(_board(), OTHER)
    assert await _everything() == first and len(first) == 2

    await _save(OTHER)  # NSE stops listing it, and says nothing
    assert ("SOURCED", DUE, "WITHDRAWN") in await _statuses()
    async with SessionLocal() as session:
        due = await records.results_dates(session, TODAY)
    assert due.next(TOKEN, "SOURCED") == DUE  # still keeps the share out
    await _save(_board(), OTHER)
    assert ("SOURCED", DUE, "REINSTATED") in await _statuses()
    assert set(first) <= set(await _everything())


async def test_a_cancelled_or_moved_meeting_frees_its_old_date(clean):
    await _save(_board(), OTHER)
    later = DUE + timedelta(days=7)
    moved = _board(later, bm_desc="Meeting postponed; financial results", bm_timestamp="24-Dec-2026 10:00:00")
    await _save(moved, OTHER)
    assert ("SOURCED", DUE, "SUPERSEDED") in await _statuses()
    await _save(_board(later, bm_desc="The board meeting is cancelled", bm_timestamp="25-Dec-2026 09:00:00"), OTHER)
    assert {status for symbol, day, status in await _statuses() if symbol == "SOURCED"} <= {"CANCELLED", "SUPERSEDED"}
    async with SessionLocal() as session:
        assert (await records.results_dates(session, TODAY)).next(TOKEN, "SOURCED") is None


async def test_a_part_answer_adds_but_takes_nothing_away(clean):
    await _save(_board(), OTHER)
    state = await _save(_board(DUE, "NEW", sm_isin="INE000MANSR3"), problem="NSE's two results lists do not agree")
    assert (state["results"]["ok"], state["results"]["state"]) == (False, "PARTIAL")
    assert [(symbol, status) for symbol, _, status in await _statuses()] == [
        ("NEW", "ACTIVE"),
        ("OTHER", "ACTIVE"),
        ("SOURCED", "ACTIVE"),
    ]


async def test_most_of_the_dates_going_at_once_is_a_broken_answer(clean):
    many = [_board(DUE, f"S{n}", sm_isin=f"INE000MANS{n:02d}") for n in range(12)]
    await _save(*many)
    state = await _save(*many[:3])
    assert state["results"]["state"] == "PARTIAL" and "gone at once" in state["results"]["detail"]
    assert {status for *_, status in await _statuses()} == {"ACTIVE"}


async def test_a_date_only_in_the_calendar_and_one_in_the_corporate_events_count(clean):
    await _save(OTHER, events=[_event()])
    async with SessionLocal() as session:
        assert (await records.results_dates(session, TODAY)).next(TOKEN, "SOURCED") == DUE
        early = DUE - timedelta(days=3)
        session.add(CorporateEvent(instrument_token=TOKEN, symbol="SOURCED", event_type="RESULTS", ex_date=early))
        await session.commit()
        assert (await records.results_dates(session, TODAY)).next(TOKEN, "SOURCED") == early


async def test_old_facts_are_pruned_but_dates_and_reads_are_kept(clean):
    old = TODAY - timedelta(days=collect.KEEP_DAYS + 30)
    async with SessionLocal() as session:
        for kind in (nse.FILING, nse.RESULTS_DATE, nse.SOURCE_READ):
            session.add(ManualNews(kind=kind, external_id=f"old-{kind}", day=old, headline="", detail={}))
        await session.commit()
    await collect._save({}, {}, [SHARE], TODAY)
    async with SessionLocal() as session:
        kinds = set((await session.scalars(select(ManualNews.kind))).all())
    assert kinds == {nse.RESULTS_DATE, nse.SOURCE_READ}


async def test_a_kept_record_cannot_be_refreshed(clean):
    item = nse.Item(kind=nse.RESULTS_DATE, external_id="x", day=TODAY, headline="")
    async with SessionLocal() as session:
        with pytest.raises(ValueError, match="cannot be refreshed"):
            await collect.store(session, [item])


async def test_a_surveillance_list_that_shrinks_by_half_is_refused(clean):
    def listed(count: int) -> collect.Read:
        shares = {f"NSE_EQ|INE{n:09d}": {"symbol": f"S{n}", "measure": "ASM"} for n in range(count)}
        item = nse.Item(
            kind=nse.SURVEILLANCE, external_id=f"list-{count}", day=TODAY, headline="", detail={"shares": shares}
        )
        return collect.Read([item])

    await collect._save({"surveillance": listed(10)}, {}, [SHARE], TODAY)
    state = await collect._save({"surveillance": listed(4)}, {}, [SHARE], TODAY)
    assert state["surveillance"]["state"] == "FAILED"
    async with SessionLocal() as session:
        assert len((await records.surveillance(session)).detail["shares"]) == 10
    await collect._save({"surveillance": listed(9)}, {}, [SHARE], TODAY)
    async with SessionLocal() as session:
        assert len((await records.surveillance(session)).detail["shares"]) == 9
        assert (await records.latest_reads(session))["surveillance"]["snapshot"] == "list-9"


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(date(2026, 12, day), time(hour, minute), tzinfo=MARKET_TIMEZONE)


def _reads(at: datetime, **changes: dict) -> dict:
    return {name: {"state": "OK", "at": at.astimezone(UTC).isoformat()} for name in rules.CRITICAL} | changes


@pytest.mark.parametrize(
    ("read", "now", "fresh"),
    [
        (_at(24, 18, 10), _at(24, 19), True),
        (_at(24, 8, 10), _at(24, 19), False),  # before the day's close
        (_at(24, 18, 10), _at(25, 10), True),  # a holiday: no new close
        (_at(24, 18, 10), _at(25, 22), False),  # over 26 hours old
        (_at(28, 8, 10), _at(28, 9), True),  # Monday morning, read since Thursday's close
        (_at(24, 21), _at(28, 9), False),
    ],
)
def test_a_critical_source_must_be_read_since_the_close_and_lately(read, now, fresh):
    assert (rules.stale_sources(_reads(read), CALENDAR, now) == []) is fresh


def test_what_is_missing_or_incomplete_is_named_and_never_read_as_nothing():
    now = _at(24, 19)
    found = rules.stale_sources(_reads(now, results={"state": "PARTIAL", "at": now.isoformat()}), CALENDAR, now)
    assert found == ["Unknown: the last read of results dates was not complete."]
    assert len(rules.stale_sources({}, CALENDAR, now)) == 3
    assert "holiday list" in rules.stale_sources(_reads(now), CALENDAR, _at(24, 19).replace(year=2030))[0]


def test_results_keep_a_share_out_for_the_first_session_and_two_more():
    assert rules.results_block_until(CALENDAR, date(2026, 12, 23)) == date(2026, 12, 29)
    assert rules.results_block_until(CALENDAR, date(2026, 12, 31)) == date(2027, 1, 15)
