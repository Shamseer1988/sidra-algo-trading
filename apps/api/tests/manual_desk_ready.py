"""What the Manual Desk's gates need to have happened before a session: complete reads and a morning check."""

from __future__ import annotations

from datetime import date, datetime, time
from uuid import uuid4

from app.db.models import ManualBrief, ManualNews
from app.db.session import SessionLocal
from app.services.manual_desk import collect, nse
from app.services.market_calculations import MARKET_TIMEZONE


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MARKET_TIMEZONE)


async def reads(*moments: datetime, state: str = "OK", only: tuple[str, ...] = tuple(collect.SOURCES)) -> None:
    async with SessionLocal() as session:
        for moment in moments:
            for name in only:
                session.add(
                    ManualNews(
                        kind=nse.SOURCE_READ,
                        external_id=f"source:{uuid4().hex}",
                        day=moment.date(),
                        category=name,
                        headline=name,
                        detail={"state": state, "at": moment.isoformat(), "snapshot": None},
                    )
                )
        await session.commit()


async def morning(day: date, symbols: list[str], finished: datetime | None = None, **verdicts: str) -> None:
    finished = finished or at(day, 8, 45)
    said = [{"symbol": symbol, "verdict": verdicts.get(symbol, "KEEP"), "why": ""} for symbol in symbols]
    async with SessionLocal() as session:
        session.add(
            ManualBrief(
                kind="MORNING",
                session_date=day,
                attempt=int(uuid4().int % 30_000),
                status="DONE",
                started_at=finished,
                finished_at=finished,
                facts={},
                result={"verdicts": said},
            )
        )
        await session.commit()


async def session_ready(day: date, symbols: list[str]) -> None:
    """Reads before the open and after the close, and a morning check that keeps every share."""
    await reads(at(day, 8, 10), at(day, 18, 10))
    await morning(day, symbols)
