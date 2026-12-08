"""Say so when order-book depth stops arriving. Audit finding F-11.

With ``max_entry_spread_bps`` or ``min_orderbook_depth_multiple`` on, every
live entry needs a top-5 depth snapshot for its share in Redis
(``market:depth:<token>``, 90-second expiry, written by the scanner's feed). If
the feed stops publishing depth -- a subscription mode change, a feed
reconnect without depth, a scanner restart -- every live entry is refused with
"depth snapshot unavailable", correctly, and the day goes by with no trades
and no word about why.

Not a readiness gate: depth exists only while the exchange is open, so a gate
would refuse the 08:45 open every morning. A check during the session instead,
alerting at most every ``REPEAT_SECONDS``. It reads Redis and settings only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from redis.asyncio import Redis

from app.services.orderbook_liquidity import MARKET_DEPTH_PREFIX

logger = structlog.get_logger("depth_watch")

ALERT_KEY = "live:depth_watch:alerted"
REPEAT_SECONDS = 1800


@dataclass(frozen=True)
class DepthCheck:
    ok: bool
    detail: str
    snapshots: int = 0


async def count_depth_snapshots(redis: Redis, limit: int = 1000) -> int:
    count = 0
    async for _key in redis.scan_iter(match=f"{MARKET_DEPTH_PREFIX}*", count=200):
        count += 1
        if count >= limit:
            break
    return count


def depth_required(controls) -> bool:  # noqa: ANN001
    spread = float(getattr(controls, "max_entry_spread_bps", 0) or 0)
    depth = float(getattr(controls, "min_orderbook_depth_multiple", 0) or 0)
    return spread > 0 or depth > 0


def judge(*, live: bool, required: bool, snapshots: int) -> DepthCheck:
    if not live:
        return DepthCheck(True, "Runtime is not live.", snapshots)
    if not required:
        return DepthCheck(True, "Spread and depth gates are off; depth is not needed.", snapshots)
    if snapshots > 0:
        return DepthCheck(True, f"{snapshots} shares have a fresh depth snapshot.", snapshots)
    return DepthCheck(
        False,
        "No share has an order-book depth snapshot from the last 90 seconds. With the spread/depth gates on, "
        "every live entry is refused until depth arrives. Check the scanner on VM 161 and its market feed.",
        0,
    )


async def check_and_alert(settings, session, redis: Redis) -> DepthCheck:  # noqa: ANN001
    """One check; Telegram on failure, throttled. Never raises."""
    try:
        from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls
        from app.db.models import ApplicationSetting

        row = await session.get(ApplicationSetting, TRADING_KEY)
        controls = TradingControls.model_validate(row.value if row else DEFAULT_TRADING_CONTROLS)
        live = settings.application_mode == "LIVE" and bool(settings.live_trading_enabled)
        verdict = judge(live=live, required=depth_required(controls), snapshots=await count_depth_snapshots(redis))
        if verdict.ok:
            return verdict
        if await redis.set(ALERT_KEY, datetime.now(UTC).isoformat(), ex=REPEAT_SECONDS, nx=True):
            from app.services.telegram import TelegramNotificationService
            from app.services.telegram_config import configured_settings

            effective = await configured_settings(settings)
            if effective.telegram_is_configured:
                await TelegramNotificationService(effective).send_message(
                    f"\U0001f6a8 <b>NO ORDER-BOOK DEPTH</b>\n\n\U0001f4dd {verdict.detail}", parse_mode="HTML"
                )
        logger.warning("depth_watch.no_depth")
        return verdict
    except Exception as exc:  # noqa: BLE001
        logger.warning("depth_watch.failed", error=f"{type(exc).__name__}: {exc}")
        return DepthCheck(True, f"Depth check could not run: {type(exc).__name__}")
