"""Rewrite stored 1-minute candles for the watchlist with the official ones.

    python scripts/official_candles.py 2026-11-16 2026-12-17

Changes market data only. Run after market hours.
"""

import asyncio
import sys
from datetime import date

from app.core.config import get_settings
from app.services.official_candles import replace_with_official
from app.services.watchlist_store import effective, env_instruments


async def main(from_date: date, to_date: date) -> None:
    settings = await effective(get_settings())
    keys = list(dict.fromkeys([settings.upstox_nifty_benchmark_key, *env_instruments(settings)]))
    report = await replace_with_official(keys, from_date, to_date)
    print(f"shares {report.instruments}  candles {report.candles}  failed {len(report.failed)}")


if __name__ == "__main__":
    asyncio.run(main(date.fromisoformat(sys.argv[1]), date.fromisoformat(sys.argv[2])))
