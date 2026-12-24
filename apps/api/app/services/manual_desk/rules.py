"""The Manual Desk's deterministic rules. Pure: no database, no network, no clock of its own.

One place, so that what may be published, approved or filled is decided the same
way everywhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta

from app.services.market_calculations import MARKET_TIMEZONE
from app.services.trading_calendar import TradingCalendar

# A read of one of these must be complete and recent, or nothing new is published.
CRITICAL = {"surveillance": "the ASM/GSM list", "results": "results dates", "filings": "company filings"}
MAX_READ_AGE = timedelta(hours=26)
RESULTS_SESSIONS_AFTER = 2  # the first possible buying session and this many after it
_LOOK = 15  # days: longer than any NSE closure


def latest_close(calendar: TradingCalendar, now: datetime) -> datetime | None:
    """When the newest finished session closed; None when the calendar cannot say."""
    local = now.astimezone(MARKET_TIMEZONE)
    for back in range(_LOOK):
        session = calendar.session_for(local.date() - timedelta(days=back))
        if session is not None:
            closed = datetime.combine(session.trading_date, session.regular_close, tzinfo=MARKET_TIMEZONE)
            if closed <= local:
                return closed
    return None


def stale_sources(reads: Mapping[str, Mapping], calendar: TradingCalendar, now: datetime) -> list[str]:
    """Why new ideas and orders must wait, one line a source; empty when all is in order.

    ``reads`` holds the newest attempt at each source, as ``{"state", "at"}``.
    """
    closed = latest_close(calendar, now)
    if closed is None:
        return ["The NSE holiday list does not cover these days, so the age of NSE's facts cannot be judged."]
    found = []
    for source, name in CRITICAL.items():
        read = reads.get(source) or {}
        at = datetime.fromisoformat(read["at"]) if read.get("at") else None
        if at is None:
            found.append(f"Unknown: {name} have never been read completely.")
        elif read.get("state") != "OK":
            found.append(f"Unknown: the last read of {name} was not complete.")
        elif at < closed or now - at > MAX_READ_AGE:
            found.append(f"Out of date: {name} were last read on {at.astimezone(MARKET_TIMEZONE):%d %b, %I:%M %p}.")
    return found


def results_block_until(calendar: TradingCalendar, after: date) -> date:
    """The last day on which due results still keep a share from being bought after ``after``."""
    day, left = after, 1 + RESULTS_SESSIONS_AFTER
    for _ in range(_LOOK * 2):
        day += timedelta(days=1)
        if calendar.session_for(day) is not None and not (left := left - 1):
            return day
    # A calendar that knows no sessions cannot narrow the window, so it is left wide.
    return after + timedelta(days=_LOOK)
