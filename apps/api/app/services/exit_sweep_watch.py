"""Notice, from another machine, when nothing is managing live positions.

Every exit this system makes -- the target, the 15:00 square-off, a stop put
back after the broker dropped it -- runs in one scheduler job inside the API
process on the NAS. If that process dies, runs out of memory or hangs, the
positions keep only their resting stops, and nothing on that machine can say
so, because the thing that would say so is the thing that stopped.

So the sweep writes a heartbeat to Redis every minute, and the scanner worker
on VM 161 -- a different process on a different machine -- reads it. A live
runtime, inside market hours, with a heartbeat older than ``STALE_SECONDS``
sends one Telegram alert, then at most one more every ``REPEAT_SECONDS``.

It watches; it does not act. Restarting the API or closing positions from the
scanner host would be a second exit path, and two exit paths are how a
position gets closed twice.
"""

from __future__ import annotations

from datetime import UTC, datetime, time

import structlog
from redis.asyncio import Redis

HEARTBEAT_KEY = "live:exit_sweep:heartbeat"
ALERT_KEY = "live:exit_sweep:stale_alerted"
HEARTBEAT_TTL_SECONDS = 900
STALE_SECONDS = 180
REPEAT_SECONDS = 900
# The sweep runs 09:00-15:59 IST each minute. Allow its first runs to land, and
# stop watching after the 15:00 square-off has had time to finish.
WATCH_FROM = time(9, 5)
WATCH_UNTIL = time(15, 30)

logger = structlog.get_logger("exit_sweep_watch")


async def beat(redis: Redis, now: datetime | None = None) -> None:
    """Called by the sweep job on every run, whatever the sweep then decides."""
    stamp = (now or datetime.now(UTC)).isoformat()
    await redis.set(HEARTBEAT_KEY, stamp, ex=HEARTBEAT_TTL_SECONDS)


def staleness(raw: str | None, now: datetime) -> float | None:
    """Seconds since the last sweep, or None when there is no heartbeat at all."""
    if not raw:
        return None
    try:
        then = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return (now - then).total_seconds()


def should_watch(*, live: bool, trading_day: bool, local_time: time) -> bool:
    return live and trading_day and WATCH_FROM <= local_time <= WATCH_UNTIL


def stale_message(age: float | None) -> str | None:
    """The alert text if the sweep is overdue, else None."""
    if age is not None and age <= STALE_SECONDS:
        return None
    since = "has never reported today" if age is None else f"last ran {int(age // 60)} min {int(age % 60)} s ago"
    return (
        "\U0001f6a8 <b>LIVE EXITS NOT RUNNING</b>\n\n"
        f"\U0001f4dd The exit sweep on the NAS {since}. Targets, the 3:00 PM square-off and stop "
        "repair are not being managed. Positions keep only the stops already resting at the broker.\n\n"
        "<i>Check the api container on the NAS now, and the open positions in the broker app.</i>"
    )


async def watch(redis: Redis, settings, calendar, *, now: datetime | None = None) -> str | None:  # noqa: ANN001
    """Check once; send an alert if overdue. Returns the message sent, if any. Never raises."""
    try:
        from app.services.trading_calendar import MARKET_TIMEZONE

        now = now or datetime.now(UTC)
        live = settings.application_mode == "LIVE" and bool(settings.live_trading_enabled)
        trading_day = bool(calendar.status_at(now).trading_day)
        if not should_watch(live=live, trading_day=trading_day, local_time=now.astimezone(MARKET_TIMEZONE).time()):
            return None
        text = stale_message(staleness(await redis.get(HEARTBEAT_KEY), now))
        if text is None:
            return None
        if not await redis.set(ALERT_KEY, "1", ex=REPEAT_SECONDS, nx=True):
            return None
        await _send(settings, text)
        logger.warning("exit_sweep_watch.stale")
        return text
    except Exception as exc:  # noqa: BLE001 - a watcher must never take the scanner down
        logger.warning("exit_sweep_watch.failed", error=f"{type(exc).__name__}: {exc}")
        return None


async def _send(settings, text: str) -> None:  # noqa: ANN001
    from app.services.telegram import TelegramNotificationService
    from app.services.telegram_config import configured_settings

    effective = await configured_settings(settings)
    if effective.telegram_is_configured:
        await TelegramNotificationService(effective).send_message(text, parse_mode="HTML")
