"""The morning job asks for every watchlist share, up to yesterday, and leaves the index out."""

from datetime import date, datetime

from app.services import watchlist_daily
from app.services.market_calculations import MARKET_TIMEZONE


async def test_it_asks_for_the_shares_up_to_yesterday(monkeypatch):
    asked = {}

    class Settings:
        upstox_subscriptions = "NSE_INDEX|Nifty 50,NSE_EQ|INE000000001,NSE_EQ|INE000000002"
        upstox_nifty_benchmark_key = "NSE_INDEX|Nifty 50"

    async def effective(settings):
        return settings

    async def token(_settings):
        return "t"

    async def backfill(tokens, from_date, to_date, *, access_token):
        asked.update(tokens=list(tokens), from_date=from_date, to_date=to_date, token=access_token)

    monkeypatch.setattr(watchlist_daily, "effective", effective)
    monkeypatch.setattr(watchlist_daily, "load_access_token", token)
    monkeypatch.setattr(watchlist_daily, "backfill_daily_range", backfill)
    await watchlist_daily.refresh_watchlist_daily(Settings(), datetime(2026, 12, 17, 8, 40, tzinfo=MARKET_TIMEZONE))
    assert asked == {
        "tokens": ["NSE_EQ|INE000000001", "NSE_EQ|INE000000002"],
        "from_date": date(2026, 12, 5),
        "to_date": date(2026, 12, 16),
        "token": "t",
    }
