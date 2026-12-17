"""The scanner's heartbeat, written by its own task.

The main loop used to write it, so a market-data start (daily candles, warm-up
and today's backfill for the whole watchlist, several minutes) looked like a
dead worker: 503 on the outside monitor every morning after the 8:30 login.

A task of its own must not beat for a loop that is stuck, so it beats only
while the loop has moved recently: within STEP_LIMIT_SECONDS normally, or
within LONG_STEP_LIMIT_SECONDS inside a step that is known to be slow.
"""

import asyncio
import contextlib
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime

HEARTBEAT_KEY = "scanner:heartbeat"
HEARTBEAT_SECONDS = 30
HEARTBEAT_TTL_SECONDS = 90
STEP_LIMIT_SECONDS = 90
LONG_STEP_LIMIT_SECONDS = 15 * 60


class Liveness:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._moved_at = clock()
        self._limit = STEP_LIMIT_SECONDS

    def progressed(self) -> None:
        self._moved_at = self._clock()

    @contextlib.contextmanager
    def long_step(self) -> Iterator[None]:
        self.progressed()
        previous, self._limit = self._limit, LONG_STEP_LIMIT_SECONDS
        try:
            yield
        finally:
            self._limit = previous
            self.progressed()

    def alive(self) -> bool:
        return self._clock() - self._moved_at <= self._limit


async def beat_once(redis, liveness: Liveness, logger) -> None:  # noqa: ANN001 - redis client, structlog logger
    if not liveness.alive():
        return
    try:
        await redis.set(HEARTBEAT_KEY, datetime.now(UTC).isoformat(), ex=HEARTBEAT_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001 - a missed beat is what the monitor is for
        logger.warning("scanner.heartbeat_failed", error=type(exc).__name__)


async def keep_beating(redis, liveness: Liveness, logger) -> None:  # noqa: ANN001
    while True:
        await beat_once(redis, liveness, logger)
        await asyncio.sleep(HEARTBEAT_SECONDS)
