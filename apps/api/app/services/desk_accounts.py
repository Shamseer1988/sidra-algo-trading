"""Whether a desk needs its broker today, so only the accounts that matter must log in.

Until 24 Dec 2026 every account a desk was routed to had to log in each morning,
used or not: with the swing desk on Account 2 and nothing live, Account 2's
missing auto-login produced two failure messages every trading day and the
morning open was refused for a book nobody was trading.

A desk needs its broker when it may send a real order, or when something real is
still there to look after. Anything that cannot be read counts as needed: the
cost of an unnecessary login is a message, the cost of a skipped one is a
position nobody can exit.
"""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApplicationSetting, LiveOrderSubmission
from app.services.desks import SWING_DESK, desk_allows_live, normalise_desk

logger = logging.getLogger(__name__)


async def _orders_to_look_after(session: AsyncSession, desk: str, now: datetime) -> bool:
    """A live order of this desk placed today, or one still without an outcome."""
    from app.services.trade_counter import LIVE_IN_FLIGHT_STATUSES, LIVE_PLACED_STATUSES, session_bounds_utc
    from app.services.trading_calendar import MARKET_TIMEZONE
    from app.services.upstox_accounts import LOOKBACK_DAYS

    start, _ = session_bounds_utc(now.astimezone(MARKET_TIMEZONE).date())
    rows = await session.scalars(
        select(LiveOrderSubmission.desk).where(
            or_(
                (LiveOrderSubmission.created_at >= start) & LiveOrderSubmission.status.in_(LIVE_PLACED_STATUSES),
                (LiveOrderSubmission.created_at >= now - timedelta(days=LOOKBACK_DAYS))
                & LiveOrderSubmission.status.in_(LIVE_IN_FLIGHT_STATUSES),
            )
        )
    )
    return any(normalise_desk(value) == desk for value in rows.all())


async def _swing_needs(session: AsyncSession, allowed: bool) -> bool:
    from app.services import portfolio_live, swing_live

    if allowed and (await swing_live.live_settings(session)).enabled:
        return True
    if swing_live.open_positions(await swing_live.book(session) or {}):
        return True
    # The monthly portfolio, when it sends its orders through this desk's broker.
    portfolio = await portfolio_live.live_settings(session)
    if portfolio.enabled and portfolio.mode != "MANUAL":
        return True
    plan = await portfolio_live.current_plan(session)
    return plan is not None and plan.get("status") in (*portfolio_live.ACTIVE, portfolio_live.CLOSING)


async def _intraday_position_open(session: AsyncSession, now: datetime) -> bool:
    from app.services.trading_calendar import MARKET_TIMEZONE
    from app.services.upstox_accounts import _open_live_trades

    return bool(await _open_live_trades(session, now.astimezone(MARKET_TIMEZONE).date()))


async def desk_needs_broker(session: AsyncSession, desk: str, now: datetime | None = None) -> bool:
    """Whether this desk may send a real order, or has a live order or holding to look after."""
    desk = normalise_desk(desk)
    now = now or datetime.now(UTC)
    try:
        row = await session.get(ApplicationSetting, "trading_controls")
        allowed = desk_allows_live(row.value if row and isinstance(row.value, dict) else {}, desk)
        if desk == SWING_DESK:
            if await _swing_needs(session, allowed):
                return True
        elif allowed or await _intraday_position_open(session, now):
            return True
        return await _orders_to_look_after(session, desk, now)
    except Exception:  # noqa: BLE001 - unknown is needed, never skipped
        logger.warning("desk_accounts.need_unreadable desk=%s", desk, exc_info=True)
        return True
