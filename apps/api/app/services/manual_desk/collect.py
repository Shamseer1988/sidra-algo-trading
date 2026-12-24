"""Run the NSE readers and keep what they return in ``manual_news``.

Each source succeeds or fails on its own, and the screen says which. A failed
source keeps its last good time, so old facts are never passed off as today's.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

import httpx
import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import ApplicationSetting, ManualNews
from app.db.session import SessionLocal
from app.services.manual_desk import config, nse, universe
from app.services.market_calculations import MARKET_TIMEZONE

logger = structlog.get_logger("manual_desk.collect")

SOURCES_KEY = "manual_desk_sources"
SOURCES = {
    "filings": "Company filings",
    "fii_dii": "FII / DII",
    "deals": "Bulk and block deals",
    "surveillance": "ASM / GSM lists",
}
LOOKBACK_DAYS = 7
KEEP_DAYS = 400
STORE_BATCH = 500
_running = asyncio.Lock()


async def store(session: AsyncSession, items: list[nse.Item]) -> None:
    """Insert, or refresh a record already held. The caller commits."""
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
        today = datetime.now(MARKET_TIMEZONE).date()
        try:
            client = await nse.open_client()
        except httpx.HTTPError as exc:
            results: dict[str, list[nse.Item] | Exception] = dict.fromkeys(SOURCES, exc)
        else:
            try:
                results = {}
                for name, read in (
                    ("filings", lambda: nse.fetch_filings(client, shares, _since(state, today), today)),
                    ("fii_dii", lambda: nse.fetch_fii_dii(client)),
                    ("deals", lambda: nse.fetch_deals(client, shares)),
                    ("surveillance", lambda: nse.fetch_surveillance(client, today)),
                ):
                    try:
                        results[name] = await read()
                    except (httpx.HTTPError, ValueError) as exc:  # a bad JSON body is a ValueError too
                        results[name] = exc
            finally:
                await client.aclose()
        return await _save(results, state)


async def _save(results: dict[str, list[nse.Item] | Exception], state: dict[str, dict]) -> dict[str, dict]:
    now = datetime.now(UTC).isoformat(timespec="seconds")
    async with SessionLocal() as session:
        for name, result in results.items():
            before = state.get(name) or {}
            if isinstance(result, Exception):
                detail = str(result) if isinstance(result, nse.NseFormatError) else type(result).__name__
                state[name] = {**before, "ok": False, "checked_at": now, "detail": detail[:200]}
                logger.warning("manual_desk.source_failed", source=name, error=detail[:200])
                continue
            await store(session, result)
            state[name] = {"ok": True, "checked_at": now, "last_ok": now, "count": len(result), "detail": None}
        cutoff = datetime.now(MARKET_TIMEZONE).date() - timedelta(days=KEEP_DAYS)
        await session.execute(delete(ManualNews).where(ManualNews.day < cutoff))
        row = await session.get(ApplicationSetting, SOURCES_KEY)
        if row is None:
            session.add(ApplicationSetting(key=SOURCES_KEY, value=dict(state)))
        else:
            row.value = dict(state)
        await session.commit()
    logger.info("manual_desk.collected", ok=[name for name in results if state[name]["ok"]])
    return state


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
    listed = await _latest(session, (nse.SURVEILLANCE,), 1)
    under_watch: list[dict] = []
    if listed:
        measures = listed[0].detail.get("shares", {})
        under_watch = [
            {"symbol": share.symbol, "measure": measures[share.instrument_token]["measure"]}
            for share in await universe.shares(session, settings, desk)
            if share.instrument_token in measures
        ]
    newest_filing = await session.scalar(select(func.max(ManualNews.day)).where(ManualNews.kind == nse.FILING))
    return {
        "enabled": desk.enabled,
        "sources": [{"id": name, "label": label, **(state.get(name) or {})} for name, label in SOURCES.items()],
        "flows": [_view(row) for row in await _latest(session, (nse.FII_DII,), 10)],
        "filings_day": newest_filing,
        "filings": [_view(row) for row in await _latest(session, (nse.FILING,), 60)],
        "deals": [_view(row) for row in await _latest(session, (nse.BULK, nse.BLOCK), 40)],
        "surveillance": {"day": listed[0].day if listed else None, "shares": under_watch},
    }
