"""Replace stored 1-minute candles with the provider's official ones.

The live scanner builds candles while the market runs; this rewrites them
afterwards from the historical endpoint, so volume baselines, charts and
research read the same figures as everyone else. Data only: nothing here can
signal or place an order. The endpoints are public, so no token is sent.
"""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import quote

import httpx
import structlog
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.config import get_settings
from app.db.models import MarketCandle
from app.db.session import SessionLocal
from app.services.market_calculations import MARKET_TIMEZONE, is_regular_market_timestamp
from app.services.trading_calendar import DEFAULT_TRADING_CALENDAR, TradingCalendar, runtime_calendar

logger = structlog.get_logger("official_candles")

INTRADAY_URL = "https://api.upstox.com/v2/historical-candle/intraday/{key}/1minute"
RANGE_URL = "https://api.upstox.com/v2/historical-candle/{key}/1minute/{to_date}/{from_date}"
WINDOW_DAYS = 25
PAUSE_SECONDS = 0.25
ATTEMPTS = 5


@dataclass
class OfficialReport:
    instruments: int = 0
    candles: int = 0
    failed: list[str] = field(default_factory=list)


def _rows(
    token: str, data: list, from_date: date, to_date: date, calendar: TradingCalendar | None = None
) -> list[dict]:
    rows = []
    for item in data:
        if len(item) < 6:
            continue
        try:
            opened_at = datetime.fromisoformat(item[0])
        except (TypeError, ValueError):
            continue
        session = opened_at.astimezone(MARKET_TIMEZONE).date()
        if not from_date <= session <= to_date:
            continue
        if not is_regular_market_timestamp(opened_at, calendar):
            continue
        rows.append(
            {
                "instrument_token": token,
                "timeframe_seconds": 60,
                "session_date": session,
                "opened_at": opened_at,
                "closed_at": opened_at + timedelta(seconds=60),
                "open": Decimal(str(item[1])),
                "high": Decimal(str(item[2])),
                "low": Decimal(str(item[3])),
                "close": Decimal(str(item[4])),
                "volume": int(item[5] or 0),
                "tick_count": 1,
            }
        )
    return rows


async def _upsert(rows: list[dict]) -> None:
    async with SessionLocal() as session:
        for start in range(0, len(rows), 1000):
            statement = pg_insert(MarketCandle).values(rows[start : start + 1000])
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=["instrument_token", "timeframe_seconds", "opened_at"],
                    set_={
                        name: getattr(statement.excluded, name)
                        for name in ("open", "high", "low", "close", "volume")
                    },
                )
            )
        await session.commit()


async def _fetch(client: httpx.AsyncClient, url: str, pause: float) -> list | None:
    for attempt in range(ATTEMPTS):
        try:
            response = await client.get(url)
        except httpx.HTTPError:
            response = None
        if response is not None and response.status_code == 200:
            return (response.json().get("data") or {}).get("candles") or []
        if response is not None and response.status_code != 429:
            return None
        await asyncio.sleep(pause * 8 * (attempt + 1))  # rate limited: wait longer each time
    return None


def _urls(token: str, from_date: date, to_date: date, today: date) -> list[str]:
    key = quote(token, safe="|")
    urls = []
    start, last_past = from_date, min(to_date, today - timedelta(days=1))
    while start <= last_past:
        end = min(start + timedelta(days=WINDOW_DAYS - 1), last_past)
        urls.append(RANGE_URL.format(key=key, to_date=end.isoformat(), from_date=start.isoformat()))
        start = end + timedelta(days=1)
    if from_date <= today <= to_date:
        urls.append(INTRADAY_URL.format(key=key))
    return urls


async def replace_with_official(
    tokens: Iterable[str],
    from_date: date,
    to_date: date,
    *,
    client: httpx.AsyncClient | None = None,
    pause_seconds: float = PAUSE_SECONDS,
    today: date | None = None,
    calendar: TradingCalendar | None = None,
) -> OfficialReport:
    """Upsert official 1-minute candles for ``tokens`` over the range. Idempotent."""
    today = today or datetime.now(MARKET_TIMEZONE).date()
    # The years confirmed on the Calendar screen, not only the built-in 2026.
    calendar = calendar or await runtime_calendar(get_settings(), DEFAULT_TRADING_CALENDAR)
    report = OfficialReport()
    own_client = client is None
    http = client or httpx.AsyncClient(timeout=30.0, headers={"Accept": "application/json"})
    try:
        for token in tokens:
            rows: list[dict] = []
            failed = False
            for url in _urls(token, from_date, to_date, today):
                data = await _fetch(http, url, pause_seconds)
                if data is None:
                    failed = True
                else:
                    rows.extend(_rows(token, data, from_date, to_date, calendar))
                if pause_seconds:
                    await asyncio.sleep(pause_seconds)
            if rows:
                await _upsert(rows)
                report.instruments += 1
                report.candles += len(rows)
            if failed:
                report.failed.append(token)
    finally:
        if own_client:
            await http.aclose()
    logger.info(
        "official_candles.replaced",
        instruments=report.instruments,
        candles=report.candles,
        failed=len(report.failed),
    )
    return report
