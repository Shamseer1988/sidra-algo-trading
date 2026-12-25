"""Close everything the intraday desk has open, now. Audit finding F-04.

The emergency stop blocks new entries, stops the scanner and revokes arming. It
does not touch what is already at the broker: a resting entry can still fill,
and an open position waits for its stop, its target or the 15:00 square-off.
In a fault -- a runaway strategy, a broker outage clearing, a bad fill -- the
operator needs one action that ends the exposure, and until now that action
was the broker's own app.

``close_all`` does, in this order, and never raises:

1. Engage the emergency stop (no new entries, scanner stopped, arming revoked),
   so nothing re-opens what is about to be closed.
2. Cancel every working order that is ours today, and every working order on
   the symbol of an open intraday position, whoever placed it. A stop left
   resting beside a market exit fills too and reverses the position. The one
   exception: our stops and swing sells on DELIVERY shares stay, because this
   button does not close those shares.
3. Read the positions again, because an entry can fill and a stop can fill
   while they are being cancelled. For each INTRADAY position still open, send
   a MARKET order the other way for what is left -- but only once that symbol's
   orders are confirmed off the book. A position whose orders would not clear is
   reported, not closed: two exits racing is how a position ends up reversed.

Delivery positions and holdings are never touched (swing desk, the SIP
account): the button is the intraday desk's, and selling delivery shares as
intraday either fails or opens a short.

Every exit is written down before it is sent, through the same path the exit
sweep uses, so a crash mid-way leaves no order the system has no record of.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select

from app.core.config import Settings
from app.db.models import LiveOrderSubmission
from app.db.session import SessionLocal
from app.services.broker_adapter import (
    BUY,
    DELIVERY,
    INTRADAY,
    OPEN_STATUSES,
    SELL,
    STOP_LIMIT,
    STOP_MARKET,
)
from app.services.desks import SWING_DESK
from app.services.live_exit_manager import _cancel_orders, _left_to_close, _market_exit
from app.services.trade_counter import session_bounds_utc
from app.services.trading_calendar import MARKET_TIMEZONE

logger = logging.getLogger(__name__)


@dataclass
class CloseAllLine:
    symbol: str
    action: str  # CLOSED / SENT_UNKNOWN / NOT_CLOSED / SKIPPED
    detail: str


@dataclass
class CloseAllOutcome:
    ran: bool
    detail: str
    cancelled: int = 0
    cancel_problems: list[str] = field(default_factory=list)
    lines: list[CloseAllLine] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return (
            self.ran and not self.cancel_problems and all(line.action in {"CLOSED", "SKIPPED"} for line in self.lines)
        )


async def _our_client_ids_today(session) -> set[str]:  # noqa: ANN001
    start, end = session_bounds_utc(datetime.now(UTC).astimezone(MARKET_TIMEZONE).date())
    rows = await session.scalars(
        select(LiveOrderSubmission.client_order_id).where(
            LiveOrderSubmission.created_at >= start, LiveOrderSubmission.created_at < end
        )
    )
    return {str(value) for value in rows if value}


async def _delivery_protection_today(session) -> tuple[set[str], set[str]]:  # noqa: ANN001
    """Our orders that guard or sell delivery shares: (client ids, broker numbers).

    A stop on any delivery position, and every swing-desk sell. Cancelling one
    leaves shares that this button does not close with nothing behind them.
    """
    start, end = session_bounds_utc(datetime.now(UTC).astimezone(MARKET_TIMEZONE).date())
    rows = await session.scalars(
        select(LiveOrderSubmission).where(LiveOrderSubmission.created_at >= start, LiveOrderSubmission.created_at < end)
    )
    kept = [
        row
        for row in rows
        if row.canonical_product == DELIVERY
        and (
            row.canonical_order_type in {STOP_MARKET, STOP_LIMIT}
            or (row.desk == SWING_DESK and row.canonical_side == SELL)
        )
    ]
    ids = {str(row.client_order_id) for row in kept if row.client_order_id}
    numbers = {str(number) for row in kept for number in (row.broker_order_numbers or []) if number}
    return ids, numbers


def _orders_to_cancel(
    book: list, positions: list, ours: set[str], keep: tuple[set[str], set[str]] = (frozenset(), frozenset())
) -> list[str]:
    """Working orders that are ours, or that rest on an open intraday position.

    ``keep`` is what guards delivery shares, and is never cancelled.
    """
    numbers: set[str] = set()
    for order in book:
        if order.status not in OPEN_STATUSES or not order.broker_order_id:
            continue
        if str(order.client_order_id or "") in keep[0] or str(order.broker_order_id) in keep[1]:
            continue
        if order.client_order_id and str(order.client_order_id) in ours:
            numbers.add(str(order.broker_order_id))
            continue
        if any(position.identifies(None, order.symbol) for position in positions):
            numbers.add(str(order.broker_order_id))
    return sorted(numbers)


async def _close_all(settings: Settings, *, reason: str, source: str) -> CloseAllOutcome:
    """Stop, cancel, flatten. Never raises; every step is reported."""
    from redis.asyncio import Redis

    from app.services.live_execution_gateway import live_order_adapter
    from app.services.safety import emergency_stop

    try:
        async with SessionLocal() as session:
            redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
            try:
                await emergency_stop(redis, f"Close all: {reason}"[:250], source, session=session)
                await session.commit()
            finally:
                await redis.aclose()

            if settings.application_mode != "LIVE" or not settings.live_trading_enabled:
                return CloseAllOutcome(
                    True,
                    f"Emergency stop engaged. Runtime is {settings.application_mode}: no broker positions to close.",
                )

            adapter = await live_order_adapter(settings, session)
            positions = await adapter.normalised_positions()
            book = await adapter.normalised_orders()

            open_intraday = [p for p in positions if p.net_quantity and p.is_intraday]
            outcome = CloseAllOutcome(True, "")
            for position in positions:
                if position.net_quantity is None:
                    outcome.lines.append(
                        CloseAllLine(
                            position.symbol, "NOT_CLOSED", "Net quantity unreadable; close it in the broker app."
                        )
                    )
                elif position.net_quantity and not position.is_intraday:
                    outcome.lines.append(
                        CloseAllLine(position.symbol, "SKIPPED", "Not an intraday product; left alone.")
                    )

            keep = await _delivery_protection_today(session)
            numbers = _orders_to_cancel(book, open_intraday, await _our_client_ids_today(session), keep)
            stuck: set[str] = set()
            for number in numbers:
                cleared, problem = await _cancel_orders(adapter, [number])
                if cleared:
                    outcome.cancelled += 1
                else:
                    outcome.cancel_problems.append(problem)
                    stuck.add(number)
            stuck_symbols = {
                order.symbol for order in book if order.broker_order_id and str(order.broker_order_id) in stuck
            }

            # Read again: an entry cancelled above may have filled first, and a
            # position not on the first list would be left open with no stop.
            before = {(p.instrument_token, p.symbol): p for p in open_intraday}
            open_intraday = [p for p in await adapter.normalised_positions() if p.net_quantity and p.is_intraday]
            seen = {(p.instrument_token, p.symbol) for p in open_intraday}
            for key, position in before.items():
                if key not in seen:
                    outcome.lines.append(
                        CloseAllLine(position.symbol, "SKIPPED", "Already closed at the broker; no exit was needed.")
                    )

            for position in open_intraday:
                if any(position.identifies(None, symbol) for symbol in stuck_symbols):
                    outcome.lines.append(
                        CloseAllLine(
                            position.symbol,
                            "NOT_CLOSED",
                            "An order on it would not cancel; no exit sent beside it. Close it in the broker app.",
                        )
                    )
                    continue
                if not position.instrument_token:
                    outcome.lines.append(
                        CloseAllLine(position.symbol, "NOT_CLOSED", "No instrument token; close it in the broker app.")
                    )
                    continue
                first = before.get((position.instrument_token, position.symbol), position)
                net, unsettled = await _left_to_close(adapter, first, first.net_quantity, numbers, book)
                if net is None:
                    outcome.lines.append(
                        CloseAllLine(
                            position.symbol, "NOT_CLOSED", f"No exit sent: {unsettled}. Close it in the broker app."
                        )
                    )
                    continue
                if net == 0:
                    outcome.lines.append(
                        CloseAllLine(position.symbol, "SKIPPED", "Already closed at the broker; no exit was needed.")
                    )
                    continue
                status, detail = await _market_exit(
                    session,
                    adapter,
                    instrument_token=position.instrument_token,
                    side=SELL if net > 0 else BUY,
                    quantity=int(abs(net)),
                    product=INTRADAY,
                    paper_signal_id=None,
                )
                action = {"ACCEPTED": "CLOSED", "UNKNOWN": "SENT_UNKNOWN"}.get(status, "NOT_CLOSED")
                outcome.lines.append(CloseAllLine(position.symbol, action, f"{status}: {detail}"[:300]))

            closed = sum(1 for line in outcome.lines if line.action == "CLOSED")
            outcome.detail = (
                f"Emergency stop engaged. {outcome.cancelled} order(s) cancelled, "
                f"{closed} of {len(open_intraday)} intraday position(s) sent a market exit."
            )
            return outcome
    except Exception as exc:  # noqa: BLE001 - reported to the operator, never raised
        logger.exception("live_close_all.failed")
        return CloseAllOutcome(False, f"Close all stopped part-way: {type(exc).__name__}: {exc}. Check the broker app.")


async def close_all(settings: Settings, *, reason: str, source: str) -> CloseAllOutcome:
    """Stop, cancel, flatten, with the exit sweep held off meanwhile. Never raises."""
    from redis.asyncio import Redis

    from app.services.live_exit_manager import CLOSE_ALL_KEY

    redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
    try:
        try:
            # Expires on its own: a crash here must not stop the sweep for good.
            await redis.set(CLOSE_ALL_KEY, datetime.now(UTC).isoformat(), ex=120)
        except Exception:  # noqa: BLE001 - closing matters more than the flag
            logger.warning("live_close_all.flag_unwritable")
        return await _close_all(settings, reason=reason, source=source)
    finally:
        with contextlib.suppress(Exception):
            await redis.delete(CLOSE_ALL_KEY)
        await redis.aclose()


def alert_text(outcome: CloseAllOutcome) -> str:
    head = "✅ <b>CLOSE ALL done</b>" if outcome.complete else "\U0001f6a8 <b>CLOSE ALL needs attention</b>"
    lines = "".join(f"\n  • {line.symbol}: {line.action} — {line.detail}" for line in outcome.lines[:15])
    problems = "".join(f"\n  • cancel failed {item}" for item in outcome.cancel_problems[:10])
    return f"{head}\n\n\U0001f4dd {outcome.detail}{lines}{problems}"
