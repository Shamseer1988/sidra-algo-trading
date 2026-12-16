"""Yesterday's daily candle for every watchlist share, before the open.

The scanner reads the previous close from stored daily candles. The swing worker
keeps those current for the NIFTY 200 only, so a watchlist share outside it
would otherwise have no previous close, or worse an old one. Data only: nothing
here can signal or place an order.
"""

from datetime import datetime, timedelta

from app.core.config import Settings
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.swing_data import backfill_daily_range
from app.services.upstox_oauth import load_access_token
from app.services.watchlist_store import effective, env_instruments, is_index

# Long enough to cross a run of holidays and a few missed mornings.
LOOKBACK_DAYS = 12


async def refresh_watchlist_daily(settings: Settings, now: datetime | None = None):
    today = (now or datetime.now(MARKET_TIMEZONE)).astimezone(MARKET_TIMEZONE).date()
    current = await effective(settings)
    keys = [key for key in env_instruments(current) if not is_index(key)]
    return await backfill_daily_range(
        keys,
        today - timedelta(days=LOOKBACK_DAYS),
        today - timedelta(days=1),
        access_token=await load_access_token(current),
    )
