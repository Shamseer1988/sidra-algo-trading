"""Run the NSE readers and keep what they return in ``manual_news``.

Each source succeeds or fails on its own, and the screen says which. A failed
source keeps its last good time, so old facts are never passed off as today's.
Every attempt is also written down (``SOURCE_READ``), and results dates are only
ever added to: a date NSE drops or cancels gets a new row saying so.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import httpx
import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import ApplicationSetting, ManualNews, ManualOrder, ManualPosition
from app.db.session import SessionLocal
from app.services.manual_desk import config, notify, nse, records, rules, universe
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.trading_calendar import runtime_calendar

logger = structlog.get_logger("manual_desk.collect")

SOURCES_KEY = "manual_desk_sources"
SOURCES = {
    "filings": "Company filings",
    "fii_dii": "FII / DII",
    "deals": "Bulk and block deals",
    "surveillance": "ASM / GSM lists",
    "results": "Results dates",
}
OK, PARTIAL, FAILED = "OK", "PARTIAL", "FAILED"
# Losing this many of the dates already listed is a broken answer, not that many cancellations.
MOST_VANISHED = 0.5
VANISH_CHECK_FROM = 10
LOOKBACK_DAYS = 7
KEEP_DAYS = 400
STORE_BATCH = 500
_running = asyncio.Lock()


@dataclass(frozen=True)
class Read:
    """What one source gave this time."""

    items: list[nse.Item]
    problem: str | None = None  # the answer was read, but cannot be called complete
    meetings: nse.Meetings | None = None


async def record(session: AsyncSession, items: list[nse.Item]) -> None:
    """Add records that are never changed afterwards. One already held is left alone."""
    rows = [vars(item) for item in items]
    for start in range(0, len(rows), STORE_BATCH):
        statement = pg_insert(ManualNews).values(rows[start : start + STORE_BATCH])
        await session.execute(statement.on_conflict_do_nothing(constraint="uq_manual_news_kind_external_id"))


async def store(session: AsyncSession, items: list[nse.Item]) -> None:
    """Insert, or refresh a record already held. The caller commits."""
    if any(item.kind in nse.PRESERVED for item in items):
        raise ValueError("A record that is kept as it was cannot be refreshed.")
    rows = [vars(item) for item in items]
    for start in range(0, len(rows), STORE_BATCH):
        statement = pg_insert(ManualNews).values(rows[start : start + STORE_BATCH])
        await session.execute(
            statement.on_conflict_do_update(
                constraint="uq_manual_news_kind_external_id",
                set_={
                    name: getattr(statement.excluded, name)
                    for name in (
                        "day",
                        "published_at",
                        "instrument_token",
                        "symbol",
                        "category",
                        "headline",
                        "url",
                        "detail",
                    )
                },
            )
        )


async def source_state(session: AsyncSession) -> dict[str, dict]:
    row = await session.get(ApplicationSetting, SOURCES_KEY)
    return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


def _since(state: dict[str, dict], today: date) -> date:
    """From the day of the last good read, so a missed evening is caught up; at most a week back."""
    last = (state.get("filings") or {}).get("last_ok")
    start = datetime.fromisoformat(last).astimezone(MARKET_TIMEZONE).date() if last else date.min
    return min(max(start, today - timedelta(days=LOOKBACK_DAYS)), today)


async def _filings(client: httpx.AsyncClient, shares: list, state: dict, today: date) -> Read:
    since = _since(state, today)
    body = await nse.fetch_filings_body(client, since, today)
    items = nse.parse_filings(body, shares)
    last = (state.get("filings") or {}).get("last_ok")
    if not body:
        return Read(items, "NSE listed no filings for the whole market")
    if last and datetime.fromisoformat(last).astimezone(MARKET_TIMEZONE).date() < since:
        return Read(items, f"Filings before {since:%d %b} were not read")
    return Read(items)


async def _in_use(session: AsyncSession) -> list[tuple[str, str]]:
    """The share of every open holding and waiting order."""
    found = []
    for model, status in ((ManualPosition, "OPEN"), (ManualOrder, "PENDING")):
        query = select(model.instrument_token, model.symbol).where(model.status == status)
        found += [tuple(row) for row in (await session.execute(query)).all()]
    return found


async def run(settings: Settings, *, only_if_enabled: bool = True) -> dict[str, dict] | None:
    """Read every source once. None when the desk is off or a read is already going."""
    if _running.locked():
        return None
    async with _running:
        async with SessionLocal() as session:
            desk = await config.load(session)
            if only_if_enabled and not desk.enabled:
                return None
            shares = await universe.shares(session, settings, desk)
            state = await source_state(session)
            # A share still held or ordered matters even after it has left the list.
            kept = dict(await _in_use(session))
        followed = [*shares, *(universe.describe(token, symbol) for token, symbol in kept.items())]
        today = datetime.now(MARKET_TIMEZONE).date()
        try:
            client = await nse.open_client()
        except httpx.HTTPError as exc:
            results: dict[str, Read | Exception] = dict.fromkeys(SOURCES, exc)
        else:

            async def plain(read):
                return Read(await read)

            async def meetings():
                return Read([], meetings=await nse.fetch_meetings(client, today, followed))

            try:
                results = {}
                for name, read in (
                    ("filings", lambda: _filings(client, shares, state, today)),
                    ("fii_dii", lambda: plain(nse.fetch_fii_dii(client))),
                    ("deals", lambda: plain(nse.fetch_deals(client, shares))),
                    ("surveillance", lambda: plain(nse.fetch_surveillance(client, today))),
                    ("results", meetings),
                ):
                    try:
                        results[name] = await read()
                    except (httpx.HTTPError, ValueError) as exc:  # a bad JSON body is a ValueError too
                        results[name] = exc
            finally:
                await client.aclose()
        return await _save(results, state, shares, today)


def _key(*parts: object) -> str:
    return hashlib.sha256("|".join(str(part) for part in parts).encode()).hexdigest()[:40]


async def _save_meetings(
    session: AsyncSession, found: nse.Meetings, shares: list, today: date, read_id: str
) -> tuple[int, str | None]:
    """Add what is new, and a status row for what NSE dropped, cancelled or brought back.

    Returns how many meetings are now listed and why the read is not complete.
    """
    held = await records.results_rows(session, today)
    until = today + timedelta(days=nse.RESULTS_DAYS - 1)
    tokens = {share.symbol: share.instrument_token for share in shares}
    tokens.update({row.symbol: row.token for row in found.rows if row.token})
    now = datetime.now(UTC).isoformat(timespec="seconds")

    def item(meeting: nse.Meeting, key: str, status: str) -> nse.Item:
        return nse.Item(
            kind=nse.RESULTS_DATE,
            external_id=key,
            day=meeting.day,
            headline=meeting.purpose,
            published_at=meeting.intimated_at,
            instrument_token=meeting.token or tokens.get(meeting.symbol),
            symbol=meeting.symbol,
            detail={"type": "announcement", "status": status, "feed": meeting.feed, "fetched_at": now},
        )

    board = [row for row in found.rows if row.feed == nse.BOARD]
    covered = {(row.symbol, row.day) for row in board}
    listed = board + [row for row in found.rows if row.feed == nse.EVENTS and (row.symbol, row.day) not in covered]
    off = {(row.symbol, row.day) for row in listed if row.cancelled}
    new = [
        item(
            row,
            "A:" + _key(row.isin or row.symbol, row.day, row.intimated_at or "calendar", row.purpose.lower()),
            "CANCELLED" if (row.symbol, row.day) in off else "ACTIVE",
        )
        for row in listed
    ]

    present = {(row.symbol, row.day) for row in found.rows}
    moved = {row.symbol for row in found.rows if row.moved}
    previous = {
        (row["symbol"], row["day"]) for row in held if row["status"] in ("ACTIVE", "REINSTATED") and row["day"] <= until
    }
    problem = found.problem
    vanished = previous - present
    if problem is None and len(previous) >= VANISH_CHECK_FROM and len(vanished) > MOST_VANISHED * len(previous):
        problem = f"{len(vanished)} of {len(previous)} listed results dates are gone at once"

    changes = []
    for row in held:
        pair = (row["symbol"], row["day"])
        if row["day"] > until:
            continue
        wanted = None
        if pair in off and row["status"] != "CANCELLED":
            wanted = "CANCELLED"
        elif pair in present and pair not in off and row["status"] != "ACTIVE" and row["status"] != "REINSTATED":
            wanted = "REINSTATED"
        elif pair not in present and problem is None and row["status"] in ("ACTIVE", "REINSTATED"):
            # NSE saying the meeting moved ends the old date; silence does not.
            wanted = "SUPERSEDED" if row["symbol"] in moved else "WITHDRAWN"
        if wanted:
            changes.append(
                nse.Item(
                    kind=nse.RESULTS_DATE,
                    external_id="T:" + _key(row["id"], wanted, read_id),
                    day=row["day"],
                    headline=row["purpose"],
                    instrument_token=row["token"],
                    symbol=row["symbol"],
                    detail={"type": "status", "of": row["id"], "status": wanted, "read": read_id, "at": now},
                )
            )
    await record(session, new + changes)
    return len(present), problem


async def _save(
    results: dict[str, Read | Exception], state: dict[str, dict], shares: list, today: date
) -> dict[str, dict]:
    now = datetime.now(UTC).isoformat(timespec="seconds")
    async with SessionLocal() as session:
        for name, result in results.items():
            before = state.get(name) or {}
            read_id = f"source:{uuid4().hex}"
            count, snapshot, problem = 0, None, None
            if not isinstance(result, Exception):
                problem = result.problem
                if name == "results":
                    count, problem = await _save_meetings(session, result.meetings, shares, today, read_id)
                else:
                    count = len(result.items)
                if name == "surveillance":
                    listed = result.items[0]
                    count = len(listed.detail["shares"])
                    last = await records.surveillance(session)
                    if last is not None and count < len(last.detail.get("shares", {})) / 2:
                        result = nse.NseFormatError("the ASM/GSM list is under half of the last one")
                    else:
                        snapshot = listed.external_id
                        await record(session, [listed])
                elif result.items:
                    await store(session, result.items)
            if isinstance(result, Exception):
                detail = str(result) if isinstance(result, nse.NseFormatError) else type(result).__name__
                status, detail = FAILED, detail[:200]
                state[name] = {**before, "ok": False, "state": status, "checked_at": now, "detail": detail}
            else:
                status, detail = (PARTIAL, problem) if problem else (OK, None)
                state[name] = {
                    "ok": status == OK,
                    "state": status,
                    "checked_at": now,
                    "last_ok": now if status == OK else before.get("last_ok"),
                    "count": count,
                    "detail": detail,
                }
                # A gap in the filings is reported once; the next read starts from here.
                if name == "filings" and status == PARTIAL and result.items:
                    state[name]["last_ok"] = now
            if status != OK:
                logger.warning("manual_desk.source_failed", source=name, state=status, error=detail)
            await record(
                session,
                [
                    nse.Item(
                        kind=nse.SOURCE_READ,
                        external_id=read_id,
                        day=today,
                        headline=f"{SOURCES[name]}: {status}",
                        category=name,
                        detail={"state": status, "at": now, "count": count, "error": detail, "snapshot": snapshot},
                    )
                ],
            )
        cutoff = datetime.now(MARKET_TIMEZONE).date() - timedelta(days=KEEP_DAYS)
        await session.execute(delete(ManualNews).where(ManualNews.day < cutoff, ManualNews.kind.not_in(nse.PRESERVED)))
        row = await session.get(ApplicationSetting, SOURCES_KEY)
        if row is None:
            session.add(ApplicationSetting(key=SOURCES_KEY, value=dict(state)))
        else:
            row.value = dict(state)
        await session.commit()
    logger.info("manual_desk.collected", ok=[name for name in results if state[name]["ok"]])
    return state


TOLD_KEY = "manual_desk_told"


async def tell_failures(settings: Settings) -> bool:
    """One Telegram message a day for each critical source whose newest read failed."""
    today = datetime.now(MARKET_TIMEZONE).date().isoformat()
    async with SessionLocal() as session:
        if not (await config.load(session)).enabled:
            return False
        reads = await records.latest_reads(session)
        row = await session.get(ApplicationSetting, TOLD_KEY)
        told = row.value.get("sources", []) if row is not None and row.value.get("day") == today else []
        new = sorted(name for name in rules.CRITICAL if reads.get(name, {}).get("state") != "OK" and name not in told)
        if not new:
            return False
        value = {"day": today, "sources": [*told, *new]}
        if row is None:
            session.add(ApplicationSetting(key=TOLD_KEY, value=value))
        else:
            row.value = value
        await session.commit()
    lines = [f"{SOURCES[name]}: {reads.get(name, {}).get('error') or 'the read was not complete.'}" for name in new]
    return await notify.send(
        settings,
        "\n".join(["Manual Desk: NSE could not be read fully. Nothing new is approved or filled until it is.", *lines]),
    )


async def stale(session: AsyncSession, settings: Settings, now: datetime) -> list[str]:
    """Why nothing new may be published now; empty when every critical source is current."""
    calendar = await runtime_calendar(settings)
    return rules.stale_sources(await records.latest_reads(session), calendar, now)


async def _latest(session: AsyncSession, kinds: tuple[str, ...], limit: int) -> list[ManualNews]:
    query = select(ManualNews).where(ManualNews.kind.in_(kinds))
    return list((await session.scalars(query.order_by(*_NEWEST).limit(limit))).all())


_NEWEST = (ManualNews.day.desc(), ManualNews.published_at.desc().nulls_last(), ManualNews.symbol, ManualNews.id)


def _view(row: ManualNews) -> dict:
    return {
        "id": str(row.id),
        "kind": row.kind,
        "day": row.day,
        "published_at": row.published_at,
        "symbol": row.symbol,
        "category": row.category,
        "headline": row.headline,
        "url": row.url,
        "detail": row.detail,
    }


async def market_view(session: AsyncSession, settings: Settings) -> dict:
    """What the Today screen shows: stored facts only, each source with its age."""
    desk = await config.load(session)
    state = await source_state(session)
    listed = await records.surveillance(session)
    under_watch: list[dict] = []
    if listed:
        measures = listed.detail.get("shares", {})
        under_watch = [
            {"symbol": share.symbol, "measure": measures[share.instrument_token]["measure"]}
            for share in await universe.shares(session, settings, desk)
            if share.instrument_token in measures
        ]
    newest_filing = await session.scalar(select(func.max(ManualNews.day)).where(ManualNews.kind == nse.FILING))
    today = datetime.now(MARKET_TIMEZONE).date()
    mine = {share.symbol for share in await universe.shares(session, settings, desk)}
    due = sorted(
        {
            (row["day"], row["symbol"], row["status"])
            for row in await records.results_rows(session, today)
            if row["symbol"] in mine and row["status"] in records.BLOCKING
        }
    )
    return {
        "stale": await stale(session, settings, datetime.now(UTC)),
        "results": [{"day": day, "symbol": symbol, "status": status} for day, symbol, status in due[:60]],
        "enabled": desk.enabled,
        "sources": [{"id": name, "label": label, **(state.get(name) or {})} for name, label in SOURCES.items()],
        "flows": [_view(row) for row in await _latest(session, (nse.FII_DII,), 10)],
        "filings_day": newest_filing,
        "filings": [_view(row) for row in await _latest(session, (nse.FILING,), 60)],
        "deals": [_view(row) for row in await _latest(session, (nse.BULK, nse.BLOCK), 40)],
        "surveillance": {"day": listed.day if listed else None, "shares": under_watch},
    }
