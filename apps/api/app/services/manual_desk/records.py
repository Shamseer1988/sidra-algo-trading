"""What the Manual Desk knows from ``manual_news``: how each source was read, results dates, ASM/GSM.

Read only. Results dates and read attempts are never edited: a change is a new
row, so what was known on any day can still be seen.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CorporateEvent, ManualIdea, ManualNews
from app.services.manual_desk import nse

# A date withdrawn by NSE without a word still keeps the share out until it has passed.
BLOCKING = ("ACTIVE", "WITHDRAWN", "REINSTATED")
DESK_LOCK = 0x51D7A002  # pg advisory lock: one change to the paper book, its ideas and its DROPs at a time


async def lock(session: AsyncSession) -> None:
    await session.execute(select(func.pg_advisory_xact_lock(DESK_LOCK)))


def event(before: str | None, after: str, by: str, note: str, at: datetime) -> dict:
    return {"at": at.isoformat(), "from": before, "to": after, "by": by, "note": note}


def move(idea: ManualIdea, status: str, by: str, note: str, at: datetime) -> None:
    """Change an idea's status and keep the change. Earlier lines are never edited."""
    detail = dict(idea.detail or {})
    detail["history"] = [*detail.get("history", []), event(idea.status, status, by, note, at)]
    idea.status, idea.detail = status, detail


def known_at(row: ManualNews) -> datetime:
    """When the app learned this."""
    stamped = row.detail.get("at") or row.detail.get("fetched_at")
    return datetime.fromisoformat(stamped) if stamped else row.created_at


async def latest_reads(session: AsyncSession, before: datetime | None = None) -> dict[str, dict]:
    """The newest attempt at each source, or the newest one made before a moment."""
    query = select(ManualNews).where(ManualNews.kind == nse.SOURCE_READ)
    if before:
        query = query.where(ManualNews.day <= before.date())
    rows = await session.scalars(query.order_by(ManualNews.created_at.desc(), ManualNews.id).limit(200))
    found: dict[str, dict] = {}
    for row in rows.all():
        if before and datetime.fromisoformat(row.detail["at"]) >= before:
            continue
        held = found.get(row.category)
        if held is None or row.detail["at"] > held["at"]:
            found[row.category] = row.detail
    return found


async def results_rows(session: AsyncSession, since: date, before: datetime | None = None) -> list[dict]:
    """Every results meeting NSE has listed on or after ``since``, each with its status now."""
    query = select(ManualNews).where(ManualNews.kind == nse.RESULTS_DATE, ManualNews.day >= since)
    rows = (await session.scalars(query.order_by(ManualNews.created_at, ManualNews.id))).all()
    if before:
        rows = [row for row in rows if known_at(row) < before]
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


async def results_dates(session: AsyncSession, since: date, before: datetime | None = None) -> ResultsDates:
    """NSE's board meetings, and any results date recorded in the corporate events."""
    listed = [
        (row["token"], row["symbol"], row["day"])
        for row in await results_rows(session, since, before)
        if row["status"] in BLOCKING
    ]
    events = await session.execute(
        select(CorporateEvent.instrument_token, CorporateEvent.ex_date).where(
            CorporateEvent.event_type == "RESULTS", CorporateEvent.ex_date >= since
        )
    )
    return ResultsDates(listed + [(token, None, day) for token, day in events.all()])


async def surveillance(session: AsyncSession, before: datetime | None = None) -> ManualNews | None:
    """The ASM/GSM list the newest complete read saw, else the newest one held."""
    read = await session.scalars(
        select(ManualNews)
        .where(ManualNews.kind == nse.SOURCE_READ, ManualNews.category == "surveillance")
        .order_by(ManualNews.created_at.desc(), ManualNews.id)
        .limit(50)
    )
    named = next(
        (
            row.detail["snapshot"]
            for row in read.all()
            if row.detail.get("snapshot") and (before is None or datetime.fromisoformat(row.detail["at"]) < before)
        ),
        None,
    )
    query = select(ManualNews).where(ManualNews.kind == nse.SURVEILLANCE)
    if named:
        row = await session.scalar(query.where(ManualNews.external_id == named))
        if row is not None:
            return row
    return await session.scalar(query.order_by(ManualNews.day.desc(), ManualNews.created_at.desc()).limit(1))


async def drops(session: AsyncSession, before: datetime | None = None) -> list[dict]:
    """Every morning DROP, newest first, with its resolution if a person gave one."""
    query = select(ManualNews).where(ManualNews.kind.in_((nse.DESK_DROP, nse.DROP_CLEARED)))
    rows = (await session.scalars(query.order_by(ManualNews.created_at.desc(), ManualNews.id))).all()
    if before:
        rows = [row for row in rows if known_at(row) < before]
    cleared = {row.external_id: row.detail for row in rows if row.kind == nse.DROP_CLEARED}
    found = [
        {
            "id": str(row.id),
            "symbol": row.symbol,
            "token": row.instrument_token,
            "day": row.day,
            "why": row.headline,
            "brief_id": row.detail["brief_id"],
            "idea_ids": row.detail["idea_ids"],
            "at": known_at(row),
            "resolution": cleared.get(str(row.id)),
        }
        for row in rows
        if row.kind == nse.DESK_DROP
    ]
    return sorted(found, key=lambda row: row["at"], reverse=True)


async def unresolved_drops(session: AsyncSession, before: datetime | None = None) -> dict[str, dict]:
    """By share: its newest DROP, where nobody has resolved that one. An older resolution does not count."""
    newest: dict[str, dict] = {}
    for row in await drops(session, before):
        newest.setdefault(row["token"], row)
    return {token: row for token, row in newest.items() if row["resolution"] is None}
