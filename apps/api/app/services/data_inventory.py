"""What data the app holds, for the Data Hub screen. Reads only.

The database part is counted here. The research files live on the research VM,
which this service cannot read, so they come from ``app/data/data_inventory.json``
with the date they were measured.
"""

import json
import time
from functools import lru_cache
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import MarketCandle

SNAPSHOT_FILE = Path(__file__).resolve().parents[1] / "data" / "data_inventory.json"
# Counting millions of candles is not something to repeat on every visit.
CACHE_SECONDS = 600
_cache: dict[str, object] = {"at": 0.0, "value": None}


@lru_cache(maxsize=1)
def snapshot() -> dict:
    return json.loads(SNAPSHOT_FILE.read_text(encoding="utf-8"))


async def database_summary(session: AsyncSession) -> dict:
    if _cache["value"] is not None and time.monotonic() - float(_cache["at"]) < CACHE_SECONDS:
        return _cache["value"]
    candles = await session.execute(
        select(
            MarketCandle.timeframe_seconds,
            func.count(func.distinct(MarketCandle.instrument_token)),
            func.count(),
            func.min(MarketCandle.session_date),
            func.max(MarketCandle.session_date),
        )
        .group_by(MarketCandle.timeframe_seconds)
        .order_by(MarketCandle.timeframe_seconds)
    )
    size = await session.scalar(text("select pg_size_pretty(pg_database_size(current_database()))"))
    tables = await session.execute(
        text(
            "select relname, pg_size_pretty(pg_total_relation_size(relid)), n_live_tup from pg_stat_user_tables "
            "order by pg_total_relation_size(relid) desc limit 6"
        )
    )
    value = {
        "size": size,
        "candles": [
            {"timeframe_seconds": t, "shares": shares, "rows": rows, "first": str(first), "last": str(last)}
            for t, shares, rows, first, last in candles.all()
        ],
        "tables": [{"name": name, "size": pretty, "rows": rows} for name, pretty, rows in tables.all()],
    }
    _cache.update(at=time.monotonic(), value=value)
    return value
