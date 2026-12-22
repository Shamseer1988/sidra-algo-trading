"""Tell the operator about a position the app did not open once, not once a minute.

The exit sweep runs every minute and reports each such position every time it
sees one. On 22 December 2026 a share bought by hand at the broker sent the same
Telegram message every minute of the morning, which buries the alerts that matter.

What has been told is kept in Redis for the day, so a restart does not repeat it.
A changed quantity, side or product is a different sentence and is told again,
and a position that has gone is forgotten, so buying it again is told again.
Every failure here errs towards sending: a repeated message is a nuisance, a
missing one is a position nobody was told about.

This only decides what is announced. It never touches an order or a position.
"""

import logging
from datetime import UTC, datetime

from redis.asyncio import Redis

from app.core.config import Settings
from app.services.trading_calendar import MARKET_TIMEZONE

logger = logging.getLogger(__name__)

STEP = "no_signal"
TTL_SECONDS = 60 * 60 * 24


def _key() -> str:
    return f"live:outside_positions:told:{datetime.now(UTC).astimezone(MARKET_TIMEZONE).date().isoformat()}"


def _entry(item) -> str:  # noqa: ANN001 - PositionExit
    return f"{item.symbol}|{item.detail}"


async def untold(settings: Settings, items: list) -> list:
    """``items`` without the outside positions already announced today. Never raises."""
    current = {_entry(item) for item in items if item.step == STEP}
    try:
        redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
        try:
            told = set(await redis.smembers(_key()))
            gone = told - current
            if gone:
                await redis.srem(_key(), *gone)
        finally:
            await redis.aclose()
    except Exception as exc:  # noqa: BLE001 - unknown is treated as not yet told
        logger.warning("outside_positions.read_failed error=%s", exc)
        return list(items)
    return [item for item in items if item.step != STEP or _entry(item) not in told]


async def remember(settings: Settings, items: list) -> None:
    """Record the outside positions in ``items`` as announced. Call only after the message was sent."""
    entries = [_entry(item) for item in items if item.step == STEP]
    if not entries:
        return
    try:
        redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
        try:
            await redis.sadd(_key(), *entries)
            await redis.expire(_key(), TTL_SECONDS)
        finally:
            await redis.aclose()
    except Exception as exc:  # noqa: BLE001 - it will be told again next minute
        logger.warning("outside_positions.write_failed error=%s", exc)
