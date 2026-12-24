"""What the Manual Desk knows from ``manual_news``: how each source was read, results dates, ASM/GSM.

Read only. Results dates and read attempts are never edited: a change is a new
row, so what was known on any day can still be seen.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CorporateEvent, ManualNews
from app.services.manual_desk import nse

# A date withdrawn by NSE without a word still keeps the share out until it has passed.
BLOCKING = ("ACTIVE", "WITHDRAWN", "REINSTATED")


async def latest_reads(session: AsyncSession) -> dict[str, dict]:
    """The newest attempt at each source."""
    query = select(ManualNews).where(ManualNews.kind == nse.SOURCE_READ)
    rows = await session.scalars(query.order_by(ManualNews.created_at.desc(), ManualNews.id).limit(200))
    found: dict[str, dict] = {}
    for row in rows.all():
        held = found.get(row.category)
        if held is None or row.detail["at"] > held["at"]:
            found[row.category] = row.detail
    return found


async def results_rows(session: AsyncSession, since: date) -> list[dict]:
    """Every results meeting NSE has listed on or after ``since``, each with its status now."""
    query = select(ManualNews).where(ManualNews.kind == nse.RESULTS_DATE, ManualNews.day >= since)
    rows = (await session.scalars(query.order_by(ManualNews.created_at, ManualNews.id))).all()
    changed: dict[str, str] = {}
    for row in rows:
        if row.detail.get("type") == "status":
            changed[row.detail["of"]] = row.detail["status"]
    return [
        {
            "id": row.external_id,
            "symbol": row.symbol,
            "token": row.instrument_token,
            "day": row.day,
            "purpose": row.headline,
            "status": changed.get(row.external_id, row.detail.get("status", "ACTIVE")),
        }
        for row in rows
        if row.detail.get("type") == "announcement"
    ]


class ResultsDates:
    """The next day each share's results keep it out, looked up by token or by symbol."""

    def __init__(self, rows: list[tuple[str | None, str | None, date]]) -> None:
        self._found: dict[str, set[date]] = defaultdict(set)
        for token, symbol, day in rows:
            for key in (token, symbol):
                if key:
                    self._found[key].add(day)

    def next(self, token: str, symbol: str) -> date | None:
        days = self._found.get(token, set()) | self._found.get(symbol, set())
        return min(days) if days else None


async def results_dates(session: AsyncSession, since: date) -> ResultsDates:
    """NSE's board meetings, and any results date recorded in the corporate events."""
    listed = [
        (row["token"], row["symbol"], row["day"])
        for row in await results_rows(session, since)
        if row["status"] in BLOCKING
    ]
    events = await session.execute(
        select(CorporateEvent.instrument_token, CorporateEvent.ex_date).where(
            CorporateEvent.event_type == "RESULTS", CorporateEvent.ex_date >= since
        )
    )
    return ResultsDates(listed + [(token, None, day) for token, day in events.all()])


async def surveillance(session: AsyncSession) -> ManualNews | None:
    """The ASM/GSM list the newest complete read saw, else the newest one held."""
    read = await session.scalars(
        select(ManualNews)
        .where(ManualNews.kind == nse.SOURCE_READ, ManualNews.category == "surveillance")
        .order_by(ManualNews.created_at.desc(), ManualNews.id)
        .limit(50)
    )
    named = next((row.detail["snapshot"] for row in read.all() if row.detail.get("snapshot")), None)
    query = select(ManualNews).where(ManualNews.kind == nse.SURVEILLANCE)
    if named:
        row = await session.scalar(query.where(ManualNews.external_id == named))
        if row is not None:
            return row
    return await session.scalar(query.order_by(ManualNews.day.desc(), ManualNews.created_at.desc()).limit(1))
