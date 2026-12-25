"""Per-order operator approval over Telegram, for live submission.

The operator asked for this to be the first live mode, and it is the right one:
a human sees every order before it exists. But a human in the loop is only a
safeguard if the loop is built correctly, and there are three ways to build it
wrongly.

**An approval is not permission to submit later.** Between the alert and the
reply the price moves, margin changes, and an earlier order may have filled. So
the answer is revalidated against the full live gate set at the moment it
arrives — not at the moment it was asked for, and not against a snapshot taken
then. An approval that cannot be revalidated is refused, and the operator is
told why rather than left to assume it went through.

**An approval must not be usable twice.** A double tap on Telegram, a retried
webhook delivery, or two devices answering the same message must produce one
order. The approval row is locked and its terminal status checked inside the
same transaction that acts on it, so the second attempt finds the first already
decided and does nothing.

**An approval must expire.** An unanswered alert is not a pending decision an
hour later; it is a stale one. Expiry is short by default because the price the
approval was requested at stops being the price.

This module is deliberately separate from ``assisted_trading``, which is
paper-only and revalidates through the paper risk engine. Sharing them would
mean a change made for paper approvals could alter what reaches a broker.
"""

import logging
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import LiveOrderApproval, LiveOrderSubmission, PaperSignal
from app.services.broker_adapter import BrokerAdapter, BrokerOrderDescription
from app.services.cost_gate import position_risk
from app.services.desks import normalise_desk
from app.services.entry_gate import entry_gate
from app.services.live_execution import submit_live_order
from app.services.live_orders import LiveOrderRequest
from app.services.live_protection import protect_after_fill
from app.services.price_ticks import TICK
from app.services.telegram import TelegramError, TelegramNotificationService
from app.services.telegram_config import configured_settings
from app.services.trade_counter import current_session_date
from app.services.trading_symbols import instrument_tick_size

logger = logging.getLogger(__name__)

PENDING = "PENDING"
APPROVED = "APPROVED"
REJECTED = "REJECTED"
EXPIRED = "EXPIRED"
BLOCKED = "BLOCKED"
SUBMITTED = "SUBMITTED"

TERMINAL_STATUSES = frozenset({APPROVED, REJECTED, EXPIRED, BLOCKED, SUBMITTED})

# Distinct from the paper flow's "sentinel:" prefix. A live approval reaching the
# paper handler, or the reverse, must be impossible rather than unlikely.
CALLBACK_PREFIX = "live"
APPROVE_ACTION = "approve"
REJECT_ACTION = "reject"


@dataclass(frozen=True)
class ApprovalDecisionResult:
    status: str
    detail: str
    submission: LiveOrderSubmission | None = None


def new_reference_id() -> str:
    """Short enough for Telegram callback data, unique without coordination."""
    return f"la-{uuid.uuid4().hex[:16]}"


def approval_message(approval: LiveOrderApproval, display_symbol: str | None = None) -> str:
    """What the operator reads before deciding.

    States the instrument, the side, the size and the money at stake, because an
    approval button with only a symbol on it trains people to tap yes.

    ``display_symbol`` exists because ``trading_symbol`` is not always a name a
    person can read. It holds what the broker was asked for, and at Upstox that
    is the instrument token: this message said "SELL 67 × NSE_EQ|INE081A01020"
    while the paper alert for the very same trade said "TATASTEEL". The message
    carrying real money was the harder one to read, which is backwards. The
    token is kept on the line below rather than dropped, so the value that
    reconciliation and the order record use is still visible here.

    Falls back to ``trading_symbol`` when no name was resolved, because an
    approval that cannot be asked is worse than one with an ugly label.
    """
    notional = Decimal(approval.quantity) * approval.price
    name = display_symbol or approval.trading_symbol
    token_line = (
        f"<code>{approval.instrument_token}</code>\n"
        if approval.instrument_token and approval.instrument_token != name
        else ""
    )
    return (
        "<b>LIVE ORDER — approval required</b>\n"
        f"{approval.transaction_type} <b>{approval.quantity}</b> × "
        f"<b>{name}</b> ({approval.exchange})\n"
        f"{token_line}"
        f"Broker <b>{approval.broker or 'unset'}</b>\n"
        f"Limit {approval.price} · notional ≈ {notional}\n"
        f"Product {approval.product} · type {approval.price_type}\n"
        f"Expires {approval.expires_at.strftime('%H:%M:%S')} UTC\n"
        "\nApproving sends a real order with real money."
    )


def approval_keyboard(reference_id: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {
                    "text": "✅ Approve LIVE order",
                    "callback_data": f"{CALLBACK_PREFIX}:{APPROVE_ACTION}:{reference_id}",
                },
                {"text": "❌ Reject", "callback_data": f"{CALLBACK_PREFIX}:{REJECT_ACTION}:{reference_id}"},
            ],
            [{"text": "🛑 EMERGENCY STOP", "callback_data": "sentinel:emergency_stop"}],
        ]
    }


async def request_live_approval(
    session: AsyncSession,
    settings: Settings,
    *,
    request: LiveOrderRequest,
    description: BrokerOrderDescription,
    broker: str,
    paper_signal_id=None,  # noqa: ANN001
) -> LiveOrderApproval:
    """Record the pending decision, then ask. In that order.

    The row is committed before the message goes out so that a reply cannot
    arrive referencing an approval this system has not yet stored — the same
    write-ahead reasoning that governs submission, for the same reason.

    Two vocabularies again, for two audiences: the operator reads the broker's
    own symbol, because that is what their contract note and the broker's app
    will show them, while the order is rebuilt from the canonical fields.
    """
    approval = LiveOrderApproval(
        reference_id=new_reference_id(),
        paper_signal_id=paper_signal_id,
        instrument_token=request.instrument_token,
        broker=broker,
        trading_symbol=description.symbol or request.instrument_token,
        exchange=description.exchange,
        product=request.product,
        price_type=request.order_type,
        transaction_type=request.side,
        quantity=request.quantity,
        price=request.price,
        status=PENDING,
        expires_at=datetime.now(UTC) + timedelta(seconds=settings.live_approval_expiry_seconds),
    )
    session.add(approval)
    await session.commit()
    await session.refresh(approval)

    # Resolved after the row is committed, so a lookup for a readable label
    # cannot sit inside the write-ahead transaction, and never raises: the
    # helper falls back to the token rather than failing the ask.
    from app.services.trading_symbols import display_symbol

    name = await display_symbol(session, approval.instrument_token, approval.trading_symbol)

    try:
        effective = await configured_settings(settings)
        await TelegramNotificationService(effective).send_message(
            approval_message(approval, name), approval_keyboard(approval.reference_id), parse_mode="HTML"
        )
    except TelegramError as exc:
        # An approval nobody was asked for must not sit pending until it expires
        # and look like an operator who ignored it.
        approval.status = BLOCKED
        approval.block_reason = f"Telegram alert failed: {exc}"[:500]
        approval.decided_at = datetime.now(UTC)
        await session.commit()
        logger.warning("Live approval request could not be delivered: %s", exc)
    return approval


def _request_from(approval: LiveOrderApproval, desk: str | None = None, tick: Decimal = TICK) -> LiveOrderRequest:
    """Rebuild the order from the approval, in the terms it was recorded in.

    Rebuilt rather than carried in memory because the operator's answer may
    arrive in a different process, minutes later. The row is the only thing both
    sides of that gap agree on.

    The desk is not on the approval row; the caller reads it from the signal.
    Without it an approved swing entry would be recorded as intraday, and the
    intraday exits would then treat a delivery holding as theirs to close.
    """
    return LiveOrderRequest(
        instrument_token=approval.instrument_token,
        side=approval.transaction_type,
        quantity=approval.quantity,
        order_type=approval.price_type,
        product=approval.product,
        price=approval.price,
        tick=tick,
        desk=normalise_desk(desk),
    )


@asynccontextmanager
async def _maybe_entry_gate(redis: Redis):  # noqa: ANN202
    if hasattr(redis, "set") and hasattr(redis, "eval"):
        async with entry_gate(redis, current_session_date()) as gate:
            yield gate
    else:
        yield type("_Gate", (), {"held": True, "block_reason": None})()


async def _strategy_refusal(session: AsyncSession, paper_signal_id) -> str | None:  # noqa: ANN001
    """Why the signal's strategy may no longer trade live, or None if it still may."""
    from app.services.strategy_registry import StrategyRegistry

    snapshot = await session.scalar(select(PaperSignal.strategy_snapshot).where(PaperSignal.id == paper_signal_id))
    configuration = (snapshot or {}).get("configuration") if isinstance(snapshot, dict) else None
    configuration_id = configuration.get("id") if isinstance(configuration, dict) else None
    return await StrategyRegistry.withdrawn_from_live(session, configuration_id)


async def decide_live_approval(
    session: AsyncSession,
    settings: Settings,
    adapter: BrokerAdapter,
    redis: Redis,
    *,
    reference_id: str,
    action: str,
    decided_by: str | None,
    approval_mode: str,
) -> ApprovalDecisionResult:
    """Act on an operator's answer, once.

    The row is locked for update and its status checked inside the same
    transaction, so a repeated webhook delivery or a double tap resolves to one
    order rather than two.
    """
    approval = await session.scalar(
        select(LiveOrderApproval).where(LiveOrderApproval.reference_id == reference_id).with_for_update()
    )
    if approval is None:
        return ApprovalDecisionResult(BLOCKED, "No such approval request.")
    if approval.status in TERMINAL_STATUSES:
        return ApprovalDecisionResult(approval.status, f"Already {approval.status.lower()}; nothing was sent.")

    now = datetime.now(UTC)
    expires_at = approval.expires_at if approval.expires_at.tzinfo else approval.expires_at.replace(tzinfo=UTC)
    if expires_at <= now:
        approval.status, approval.decided_at = EXPIRED, now
        approval.block_reason = "The approval expired before it was answered."
        await session.commit()
        return ApprovalDecisionResult(EXPIRED, "This approval expired; nothing was sent.")

    approval.decided_by = decided_by
    approval.decided_at = now

    if action == REJECT_ACTION:
        approval.decision, approval.status = "REJECT", REJECTED
        await session.commit()
        return ApprovalDecisionResult(REJECTED, "Rejected. Nothing was sent.")

    if action != APPROVE_ACTION:
        approval.status = BLOCKED
        approval.block_reason = f"Unrecognised decision {action!r}."
        await session.commit()
        return ApprovalDecisionResult(BLOCKED, "Unrecognised decision; nothing was sent.")

    # The broker may have been changed in settings between the question and the
    # answer. An approval is for an order at a particular broker, so sending it
    # somewhere else is not the thing that was approved — even though the symbol,
    # side, size and price are all still what the operator read.
    if approval.broker and approval.broker != adapter.name:
        approval.status = BLOCKED
        approval.block_reason = (
            f"Approved for {approval.broker} but the selected broker is now {adapter.name}; nothing was sent."
        )
        await session.commit()
        return ApprovalDecisionResult(BLOCKED, approval.block_reason)

    # Likewise the strategy: switched to paper or off between the question and
    # the tap, it must not reach the broker through an answer already in flight.
    if approval.paper_signal_id is not None:
        refusal = await _strategy_refusal(session, approval.paper_signal_id)
        if refusal is not None:
            approval.status = BLOCKED
            approval.block_reason = refusal[:500]
            await session.commit()
            return ApprovalDecisionResult(BLOCKED, f"{refusal} Nothing was sent.")

    approval.decision = "APPROVE"
    # Mark it used before submitting. If the submission raises, the approval is
    # still spent: a retry must go through a fresh approval rather than reuse
    # one whose outcome nobody knows.
    approval.status = APPROVED
    await session.commit()

    # The planned risk of the order being approved, read now rather than stored
    # with the question: the approval row holds the order, not the budget it was
    # sized from. An approval with no signal behind it has no planned risk to
    # declare, and passing None charges the day's allocation nothing for it --
    # the allocation check then bounds it by what is already spent, which is the
    # only honest reading when the order's own risk is unknown.
    candidate_risk: Decimal | None = None
    cost_risk: Decimal | None = None
    desk: str | None = None
    if approval.paper_signal_id is not None:
        row = (
            await session.execute(
                select(
                    PaperSignal.risk_amount, PaperSignal.desk, PaperSignal.entry_price, PaperSignal.stop_price
                ).where(PaperSignal.id == approval.paper_signal_id)
            )
        ).first()
        if row is not None:
            candidate_risk, desk, entry_price, stop_price = row
        if candidate_risk is not None:
            candidate_risk = Decimal(str(candidate_risk))
            cost_risk = position_risk(candidate_risk, approval.quantity, entry_price, stop_price)

    tick = await instrument_tick_size(session, approval.instrument_token) or TICK
    async with _maybe_entry_gate(redis) as gate:
        if not gate.held:
            approval.status = BLOCKED
            approval.block_reason = (gate.block_reason or "Another entry is currently in flight.")[:500]
            await session.commit()
            return ApprovalDecisionResult(BLOCKED, approval.block_reason)

        decision, submission = await submit_live_order(
            session,
            settings,
            adapter,
            redis,
            approval_mode=approval_mode,
            request=_request_from(approval, desk, tick),
            operator_approved=True,
            paper_signal_id=approval.paper_signal_id,
            approval_reference=approval.reference_id,
            candidate_risk=candidate_risk,
            cost_risk=cost_risk,
        )

    approval = await session.scalar(select(LiveOrderApproval).where(LiveOrderApproval.reference_id == reference_id))
    if approval is None:  # pragma: no cover - the row was just written
        return ApprovalDecisionResult(BLOCKED, "Approval record disappeared during submission.")

    approval.revalidation_snapshot = decision.snapshot()
    if not decision.authorized:
        approval.status = BLOCKED
        approval.block_reason = decision.reason[:500]
        await session.commit()
        return ApprovalDecisionResult(BLOCKED, f"Approved, but blocked on revalidation: {decision.reason}")

    approval.status = SUBMITTED
    await session.commit()
    if submission is not None and submission.status in {"REJECTED", "FAILED"}:
        reason = submission.failure_message or submission.status
        return ApprovalDecisionResult(REJECTED, f"Broker refused ({submission.status}): {reason}", submission)
    if submission is not None and submission.status == "UNKNOWN":
        reason = submission.failure_message or "No confirmation from broker"
        return ApprovalDecisionResult(
            BLOCKED,
            f"Submission outcome UNKNOWN — check order book before retrying: {reason}",
            submission,
        )
    detail = (
        f"Sent. Broker order {', '.join(submission.broker_order_numbers)}"
        if submission and submission.broker_order_numbers
        else f"Sent; outcome {submission.status if submission else 'unknown'}."
    )

    # The same stop an automatic entry gets. An order approved by hand is not a
    # safer order -- it is the same order with a different authoriser -- and the
    # position it opens is exposed in exactly the same way.
    if submission is not None:
        protection = await protect_after_fill(session, settings, adapter, submission)
        detail = (
            f"{detail} {protection.detail}" if protection.protected else f"{detail} NOT PROTECTED: {protection.detail}"
        )
    return ApprovalDecisionResult(SUBMITTED, detail, submission)


async def expire_stale_approvals(session: AsyncSession) -> int:
    """Close out approvals nobody answered.

    Without this a pending row stays pending forever and the record stops
    distinguishing "not yet answered" from "never answered".
    """
    now = datetime.now(UTC)
    rows = list(
        (
            await session.scalars(
                select(LiveOrderApproval).where(
                    LiveOrderApproval.status == PENDING, LiveOrderApproval.expires_at <= now
                )
            )
        ).all()
    )
    for approval in rows:
        approval.status = EXPIRED
        approval.decided_at = now
        approval.block_reason = "Expired without an answer."
    if rows:
        await session.flush()
    return len(rows)
