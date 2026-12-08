from datetime import UTC, datetime

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

EMERGENCY_STOP_KEY = "safety:emergency_stop"
PAPER_TRACKING_KEY = "safety:paper_tracking_enabled"
SCANNER_CONTROL_KEY = "scanner:control_state"


async def emergency_stop(
    redis: Redis,
    reason: str,
    source: str,
    *,
    session: AsyncSession | None = None,
) -> None:
    await redis.hset(
        EMERGENCY_STOP_KEY,
        mapping={"active": "true", "reason": reason, "source": source, "at": datetime.now(UTC).isoformat()},
    )
    await redis.set(SCANNER_CONTROL_KEY, "STOPPED")
    if session is not None:
        # Persist the halt durably in PostgreSQL too so a Redis restart never clears live disarmament.
        from app.services.live_activation import revoke_live_activation

        await revoke_live_activation(session, reason=f"Emergency stop ({source}): {reason}"[:250])


async def clear_emergency_stop(redis: Redis) -> None:
    await redis.delete(EMERGENCY_STOP_KEY)


async def emergency_stop_state(redis: Redis) -> dict[str, str]:
    return await redis.hgetall(EMERGENCY_STOP_KEY)


async def paper_tracking_enabled(redis: Redis) -> bool:
    value = await redis.get(PAPER_TRACKING_KEY)
    return value != "false"
