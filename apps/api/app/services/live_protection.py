"""Put a stop at the broker behind every live position, or close the position.

On the first live day this system opened a real short and had no way to close
it. There was no stop order, no target, no square-off, and the reconciliation
gate — correctly — then refused every further order, including any that would
have exited. The account was protected only by the operator noticing.

Two rules follow from that, and they are why this module exists separately from
``live_execution``.

**An exit is never gated by the rules that govern an entry.** ``submit_live_order``
runs the full gate chain: daily loss limit, reconciliation freshness,
activation, approval mode. Every one of those is a reason not to *open* a
position and none of them is a reason to leave one unprotected. A stop routed
through that chain would be refused exactly when it is needed most — the day the
loss limit trips, or the moment reconciliation blocks. So this module uses the
write-ahead primitives underneath (``prepare_submission`` → commit → send) and
skips the gates deliberately.

**An unprotected position is worse than no position.** If the stop cannot be
placed, the answer is not to leave the position and hope: it is to close it. A
transient API error crystallising a small loss is a far better outcome than an
open position with nothing behind it, which is the state that prompted all of
this. That choice is stated here rather than buried, because it is the one an
operator might reasonably want to overrule.

**Quantity comes from the broker, not from the order.** An entry can partially
fill. Sizing the stop from the order would leave the excess to open a *new*
position in the opposite direction when it triggered, turning a protective order
into an entry nobody asked for. So the position book is read back, and if the
broker's net quantity cannot be parsed no stop is guessed — that is escalated
instead, because a stop for the wrong size is worse than an alert.
"""

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import LiveOrderSubmission, PaperSignal
from app.services.broker_adapter import (
    BUY,
    OPEN_STATUSES,
    SELL,
    STATUS_COMPLETE,
    TERMINAL_STATUSES,
    BrokerAdapter,
)
from app.services.desks import ExitProductUnknownError, exit_product, normalise_desk
from app.services.live_order_recovery import IN_FLIGHT_SECONDS, NEEDS_REVIEW
from app.services.live_orders import (
    ACCEPTED,
    PREPARED,
    UNKNOWN,
    LiveOrderRequest,
    SubmissionOutcome,
    apply_outcome,
    new_client_order_id,
    prepare_submission,
    send_prepared_order,
)
from app.services.price_ticks import TICK, round_to_tick
from app.services.trade_counter import LIVE_PLACED_STATUSES, session_bounds_utc
from app.services.trading_calendar import MARKET_TIMEZONE
from app.services.trading_symbols import instrument_tick_size

logger = logging.getLogger(__name__)

MARKET = "MARKET"
STOP_MARKET = "SL-M"

# A market entry fills in well under a second, but "well under" is not "before
# the next line runs". Polled rather than assumed, and briefly: a stop that
# arrives ten seconds late is still a stop, one that is never placed is not.
FILL_POLL_ATTEMPTS = 6
FILL_POLL_SECONDS = 1.5

# Retried once. A second failure is treated as a real inability to protect
# rather than bad luck, because the cost of being wrong in that direction is an
# open position with nothing behind it.
STOP_PLACE_ATTEMPTS = 2


@dataclass
class ProtectionOutcome:
    """What now stands behind the position, in terms the alert can state."""

    protected: bool
    step: str
    detail: str
    quantity: int = 0
    stop_order_ids: list[str] | None = None
    flattened: bool = False


def _exit_side(position_is_long: bool) -> str:
    """You close a long by selling and a short by buying."""
    return SELL if position_is_long else BUY


# A stop whose placement was never confirmed may still be resting. These rows
# are looked for in the broker's book, by the tag we chose, like any other.
UNCONFIRMED_STATUSES = (UNKNOWN, PREPARED, NEEDS_REVIEW)
STOP_STATUSES = (*LIVE_PLACED_STATUSES, *UNCONFIRMED_STATUSES)


def is_same_order(submission: LiveOrderSubmission, order: Any) -> bool:
    """Is this broker order the one this submission sent? By its number, else by our own tag."""
    numbers = {str(number) for number in (submission.broker_order_numbers or []) if number}
    if numbers:
        return str(order.broker_order_id) in numbers
    return bool(order.client_order_id) and order.client_order_id == submission.client_order_id


def may_be_resting(stop: LiveOrderSubmission, book: list) -> bool:
    """Is this stop working at the broker, or too new for this book to say?

    A stop placed after the book was read, or still on its way to the broker,
    is on no line of it. Read as missing, it got a second stop beside it, and
    when both filled the position reversed. So for ``IN_FLIGHT_SECONDS`` a stop
    the book does not mention counts as there; after that it does not exist.
    """
    rows = [order for order in book if is_same_order(stop, order)]
    if rows:
        return any(order.status not in TERMINAL_STATUSES for order in rows)
    created = stop.created_at
    if created is None:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (datetime.now(UTC) - created).total_seconds() < IN_FLIGHT_SECONDS


async def lock_stops(session: AsyncSession, instrument_token: str) -> None:
    """One stop decision per share at a time, until this session next commits.

    The scanner protects a fresh fill on one machine while the minute sweep
    repairs stops on another. ``_place_exit`` commits its row before sending, so
    whoever waited here sees that row when it counts what already covers.
    """
    await session.scalar(select(func.pg_advisory_xact_lock(func.hashtext(f"live-stop:{instrument_token}"))))


def _net_quantity(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        return None


async def _held_quantity(
    adapter: BrokerAdapter, token: str, symbol: str | None, *, product: str | None = None
) -> Decimal | None:
    """The broker's own net quantity for this position, or None if unreadable.

    Filters by ``product`` when both the entry and broker row report one so a flat
    INTRADAY row never masks an open DELIVERY row (or vice versa).
    """
    matched_any = False
    total = Decimal("0")
    for record in await adapter.normalised_positions():
        if not record.identifies(token, symbol):
            continue
        rec_product = getattr(record, "product", None)
        if product and rec_product and rec_product != product:
            continue
        if record.net_quantity is None:
            return None
        matched_any = True
        total += record.net_quantity
    return total if matched_any else Decimal("0")


async def covering_stops(
    session: AsyncSession,
    *,
    instrument_token: str,
    exit_side: str,
    book: list | None,
    start: datetime,
    end: datetime,
) -> list[LiveOrderSubmission]:
    """Our stops on this instrument and side that are working at the broker now.

    Every signal's stops, not just one signal's. The broker holds one net
    position per share, and every stop resting against it closes part of that
    one position, whichever trade placed it. On 28 October two IDFCFIRSTB
    entries of 198 each were protected by a stop for 198 and then a stop for
    396 -- the second sized to the whole net position while the first still
    rested. Both triggered, 594 were sold against 396 held, and the account was
    short 198 shares for seven minutes. JSWSTEEL did the same on 6 November.

    An unreadable book returns every stop recorded as accepted. That counts a
    stop that may already be gone as cover, which leaves the position under-
    stopped until the next sweep reads the book. The other direction -- not
    counting a stop that is still working -- reverses the position, which is
    the failure this function exists for.
    """
    rows = (
        await session.scalars(
            select(LiveOrderSubmission).where(
                LiveOrderSubmission.status.in_(STOP_STATUSES),
                LiveOrderSubmission.created_at >= start,
                LiveOrderSubmission.created_at < end,
            )
        )
    ).all()
    stops = [
        row
        for row in rows
        if row.canonical_order_type == STOP_MARKET
        and row.instrument_token == instrument_token
        and row.canonical_side == exit_side
    ]
    if book is None:
        return stops
    return [stop for stop in stops if may_be_resting(stop, book)]


async def _already_covered(
    session: AsyncSession, adapter: BrokerAdapter, *, signal: PaperSignal, net: Decimal
) -> int:
    """How much of this position working stops already close.

    This trade's own included: the minute sweep may have placed one first.
    """
    try:
        book = await adapter.normalised_orders()
    except Exception as exc:  # noqa: BLE001 - this path must not raise
        logger.warning("live_protection.book_unreadable_for_cover error=%s", exc)
        book = None
    start, end = session_bounds_utc(datetime.now(MARKET_TIMEZONE).date())
    stops = await covering_stops(
        session,
        instrument_token=signal.instrument_token,
        exit_side=_exit_side(net > 0),
        book=book,
        start=start,
        end=end,
    )
    return sum(int(stop.quantity or 0) for stop in stops)


async def _place_exit(
    session: AsyncSession,
    adapter: BrokerAdapter,
    *,
    instrument_token: str,
    side: str,
    quantity: int,
    product: str,
    order_type: str,
    trigger_price: Decimal,
    paper_signal_id: Any,
    tick: Decimal = TICK,
    desk: str | None = None,
) -> tuple[str, list[str], str]:
    """Write the exit down, commit, then send it. Returns (status, ids, detail).

    The same write-ahead order as an entry, for the same reason: if the process
    dies between the send and the write, an exit order exists at the broker that
    this system has no record of.
    """
    request = LiveOrderRequest(
        instrument_token=instrument_token,
        side=side,
        quantity=quantity,
        order_type=order_type,
        product=product,
        # A market exit carries no price, and the adapter zeroes it for SL-M
        # too; the trigger is what the broker acts on.
        price=Decimal("0"),
        trigger_price=trigger_price,
        tick=tick,
        desk=normalise_desk(desk),
    )
    client_order_id = new_client_order_id()
    description = await adapter.describe(request.to_broker_order(client_order_id))
    if not description.resolved:
        return "UNRESOLVED", [], f"{instrument_token} cannot be named at this broker: {description.detail}"

    record = await prepare_submission(
        session,
        request,
        description,
        broker=adapter.name,
        client_order_id=client_order_id,
        paper_signal_id=paper_signal_id,
    )
    await session.commit()
    await session.refresh(record)
    try:
        outcome = await send_prepared_order(adapter, record, request, description)
    except Exception as exc:  # noqa: BLE001 - the order may still be live
        logger.exception("live_protection.exit_send_raised client_order_id=%s", client_order_id)
        outcome = SubmissionOutcome(status=UNKNOWN, detail=f"Exit submission raised locally: {exc}")

    apply_outcome(record, outcome)
    await session.commit()
    return outcome.status, list(outcome.broker_order_numbers), outcome.detail


async def protect_after_fill(
    session: AsyncSession,
    settings: Settings,
    adapter: BrokerAdapter,
    submission: LiveOrderSubmission,
) -> ProtectionOutcome:
    """Place a stop behind whatever the entry actually filled. Never raises."""
    try:
        return await _protect(session, settings, adapter, submission)
    except Exception as exc:  # noqa: BLE001
        logger.exception("live_protection.failed client_order_id=%s", submission.client_order_id)
        return ProtectionOutcome(False, "error", f"{type(exc).__name__}: {exc}")


async def _cancel_entry(adapter: BrokerAdapter, submission: LiveOrderSubmission) -> tuple[bool, str]:
    """Cancel whatever is left of this entry order. Never raises.

    Never raises: this runs on the path whose whole job is to leave an account
    safe, and a cancellation that fails is something to report rather than
    something to crash on.

    Cancelling an order that has in fact completed is harmless -- the broker
    refuses it -- and is the right way round. The alternative, leaving a live
    order resting because it *might* have filled, is how an account acquires a
    position nobody is watching.

    Returns whether everything was withdrawn, and the order numbers either way,
    so the caller can say which of the two situations it is reporting.
    """
    numbers = [str(number) for number in (submission.broker_order_numbers or []) if number]
    if not numbers:
        return True, ""

    withdrawn: list[str] = []
    stuck: list[str] = []
    for number in numbers:
        try:
            ok, detail = await adapter.cancel(number)
        except Exception as exc:  # noqa: BLE001
            logger.warning("live_protection.cancel_raised order=%s error=%s", number, exc)
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        (withdrawn if ok else stuck).append(number if ok else f"{number} ({detail})")

    return (not stuck), ("; ".join(stuck) if stuck else ", ".join(withdrawn))


async def _broker_verdict(adapter: BrokerAdapter, submission: LiveOrderSubmission) -> tuple[bool, str]:
    """Is this order still working, and what did the broker say about it?

    A cancellation fails for two quite different reasons and only one of them is
    a hanging risk: the order is already finished, or the broker would not do
    it. Asked of the order book rather than of the refusal text, for the same
    reason the exit manager asks there.

    On 7 October a PAYTM entry was accepted over the API and then refused by the
    exchange. The cancellation that followed failed -- an order that is already
    rejected cannot be cancelled -- and this path reported "it may still be live
    at the broker, cancel it by hand", about an order that no longer existed.
    The broker's own words for the refusal were sitting in the order book,
    unread: "you have entered an invalid order price". The operator found them
    by opening the broker's app.

    Returns (still_working, what the broker said). An unreadable book answers
    "still working", because unknown exposure is the one to escalate.
    """
    numbers = {str(number) for number in (submission.broker_order_numbers or []) if number}
    try:
        book = await adapter.normalised_orders()
    except Exception as exc:  # noqa: BLE001 - this path must not raise
        logger.warning("live_protection.book_unreadable error=%s", exc)
        return True, ""
    rows = [record for record in book if str(record.broker_order_id) in numbers]
    if not rows:
        return False, ""
    working = any(record.status in OPEN_STATUSES for record in rows)
    filled = any(record.status == STATUS_COMPLETE or (record.filled_quantity or 0) > 0 for record in rows)
    said = next((record.status_message for record in rows if record.status_message), "")
    state = next((record.status for record in rows if record.status), "")
    detail = f"{state}: {said}".strip(": ").strip()
    if filled and not working:
        return False, f"FILLED ({detail})" if detail else "FILLED"
    return working, detail


async def _withdraw_unfilled(adapter: BrokerAdapter, submission: LiveOrderSubmission) -> tuple[bool, str]:
    """Cancel an entry that showed 0 held during initial poll.

    Returns ``(safely_flat, message)``. Never reports ``safely_flat=True`` if a
    failed cancel reveals the entry actually filled or remained open.
    """
    if not [number for number in (submission.broker_order_numbers or []) if number]:
        if getattr(submission, "status", None) not in UNCONFIRMED_STATUSES:
            return True, "Nothing filled; there is no position to protect."
        return await _withdraw_unconfirmed(adapter, submission)
    ok, detail = await _cancel_entry(adapter, submission)
    if ok:
        return True, f"Nothing filled. The resting entry was withdrawn ({detail})."

    working, verdict = await _broker_verdict(adapter, submission)
    if verdict.startswith("FILLED"):
        return (
            False,
            f"Cancel refused because the entry filled during protection ({verdict}). Check position and stop immediately.",
        )
    if not working:
        # Not a hanging order. The cancellation failed because there was nothing
        # left to cancel, and the broker's reason is the thing worth saying.
        return True, (
            f"Nothing filled. {adapter.name} had already finished with the entry"
            + (f" — {verdict}." if verdict else ", so there was nothing to withdraw.")
        )
    return False, (
        "Nothing filled, and the entry could not be withdrawn: "
        f"{detail}. It is still working at the broker -- cancel it by hand before "
        "it fills with no stop behind it." + (f" The broker says: {verdict}." if verdict else "")
    )


async def _withdraw_unconfirmed(adapter: BrokerAdapter, submission: LiveOrderSubmission) -> tuple[bool, str]:
    """An entry whose send was never confirmed: find it by our own tag and withdraw it."""
    unsure = (
        "Nothing is held, but the entry was never confirmed by the broker and may still be working. "
        "Check the order book and cancel it by hand."
    )
    try:
        rows = [order for order in await adapter.normalised_orders() if is_same_order(submission, order)]
        if any(order.status == STATUS_COMPLETE or (order.filled_quantity or 0) > 0 for order in rows):
            return False, "The unconfirmed entry filled during protection. Check position and stop immediately."
        for order in rows:
            if order.status in TERMINAL_STATUSES:
                continue
            ok, _detail = await adapter.cancel(str(order.broker_order_id))
            if not ok:
                return False, unsure
    except Exception as exc:  # noqa: BLE001 - this path must not raise
        logger.warning("live_protection.unconfirmed_entry_unreadable error=%s", exc)
        return False, unsure
    if not rows:
        return False, unsure
    return True, "Nothing filled. The unconfirmed entry was found and is no longer working."


async def _protect(
    session: AsyncSession,
    settings: Settings,
    adapter: BrokerAdapter,
    submission: LiveOrderSubmission,
) -> ProtectionOutcome:
    if submission.paper_signal_id is None:
        return ProtectionOutcome(False, "no_signal", "Submission carries no signal; no stop price to work from.")

    signal = await session.get(PaperSignal, submission.paper_signal_id)
    if signal is None:
        return ProtectionOutcome(False, "no_signal", "The signal behind this submission is gone.")

    # Fast-path immediate broker refusals that never received an exchange order id.
    if getattr(submission, "status", None) in {"REJECTED", "FAILED"} and not (submission.broker_order_numbers or []):
        return ProtectionOutcome(True, "flat", "Entry was refused before reaching the book; nothing filled.")

    # The token is what the order was placed against and what the position book
    # can be joined on; the symbol is what the alert should say.
    token = submission.instrument_token
    symbol = submission.trading_symbol
    entry_product = getattr(submission, "canonical_product", None)
    net: Decimal | None = Decimal("0")
    for attempt in range(FILL_POLL_ATTEMPTS):
        net = await _held_quantity(adapter, token, symbol, product=entry_product)
        if net is None or net != 0:
            break
        if attempt < FILL_POLL_ATTEMPTS - 1:
            await asyncio.sleep(FILL_POLL_SECONDS)

    if net is None:
        # Deliberately no stop. A stop for a guessed quantity can open a
        # position rather than close one.
        return ProtectionOutcome(
            False,
            "unreadable",
            f"Broker net quantity for {symbol} could not be read. No stop was placed; "
            "check the position by hand immediately.",
        )
    if net == 0:
        safely_flat, note = await _withdraw_unfilled(adapter, submission)
        # Re-read net: a cancel accepted by the broker can still lose to a fill.
        late_net = await _held_quantity(adapter, token, symbol, product=entry_product)
        if late_net is None:
            return ProtectionOutcome(False, "unreadable", note)
        if late_net == 0:
            if safely_flat:
                return ProtectionOutcome(True, "flat", note)
            if "filled during protection" in note.lower():
                return ProtectionOutcome(False, "late_fill", note)
            # Nothing is held, but the entry is still working: it can fill with no stop.
            return ProtectionOutcome(False, "entry_still_working", note)
        net = late_net

    # A partial fill leaves the rest of the entry resting, and that half was
    # invisible here: the stop below is sized to what filled, the remainder goes
    # on working, and when it fills twenty minutes later the position is larger
    # than the stop behind it. The minute sweep then sees a working stop and
    # holds, because it checked that a stop existed rather than that it covered
    # anything. A limit for 2 that filled 1 could run the second share naked to
    # the square-off.
    #
    # Withdrawn before the stop is placed, so the exposure stops growing first.
    # The quantity is then read again rather than assumed: the remainder can
    # fill while the cancellation is in flight, and a stop sized to the earlier
    # reading would leave the same gap one share smaller.
    ordered = int(submission.quantity or 0)
    still_resting = ""
    if ordered and abs(net) < ordered:
        withdrawn, detail = await _cancel_entry(adapter, submission)
        logger.info(
            "live_protection.partial_entry_withdrawn symbol=%s held=%s ordered=%s ok=%s",
            symbol,
            net,
            ordered,
            withdrawn,
        )
        if not withdrawn:
            # The remainder may still fill. What is held is stopped now all the
            # same, and the minute sweep covers any shares that arrive later.
            still_resting = (
                f"Part of the entry for {ordered} could not be withdrawn ({detail}) and may still fill. "
                "Cancel it by hand."
            )
        after = await _held_quantity(adapter, token, symbol, product=entry_product)
        if after is None:
            return ProtectionOutcome(
                False,
                "unreadable",
                f"Broker net quantity for {symbol} could not be read after withdrawing the rest of a "
                "partial entry. No stop was placed; check the position by hand immediately.",
            )
        if after == 0:
            return ProtectionOutcome(True, "flat", "The partial fill was closed before a stop was needed.")
        net = after

    # Only the part no working stop already closes. The net quantity is
    # the whole position on this share, and when an earlier entry on it still
    # has a stop resting, a stop sized to all of it closes the earlier shares
    # twice -- and opens the reverse position when both trigger.
    await lock_stops(session, token)
    covered = await _already_covered(session, adapter, signal=signal, net=net)
    if covered:
        remaining = int(abs(net)) - covered
        logger.info(
            "live_protection.partly_covered symbol=%s held=%s already_covered=%s", symbol, abs(net), covered
        )
        if remaining <= 0:
            await session.commit()  # Nothing to place: let go of the lock.
            if still_resting:
                return ProtectionOutcome(False, "partial_unwithdrawn", still_resting)
            return ProtectionOutcome(
                True,
                "covered",
                f"{abs(net)} of {symbol} is held and stops already working cover {covered}. "
                "No further stop was placed, because one more would close more than is held.",
            )
        net = Decimal(remaining) if net > 0 else Decimal(-remaining)

    # The canonical product, never submission.product. That field holds what
    # the broker was asked for -- "I" at Upstox -- and describe() translates
    # again on the way out, so passing it back raised "Unsupported order field:
    # 'I'" and refused both the stop AND the close that would have covered for
    # it. INTRADAY is the fallback only for rows written before the snapshot
    # carried this, and it is what every order this system places uses.
    #
    # On the intraday desk only. A swing entry with no readable product gets no
    # guessed stop: an INTRADAY sell-stop behind delivery shares opens a short
    # when it triggers. The operator is told instead (app.services.desks).
    try:
        product = exit_product(submission.desk, submission.canonical_product).product
    except ExitProductUnknownError as exc:
        return ProtectionOutcome(False, "product_unknown", str(exc), int(abs(net)))
    outcome = await protect_position(
        session,
        adapter,
        signal=signal,
        net=net,
        product=product,
        symbol=symbol,
    )
    if not still_resting:
        return outcome
    return replace(
        outcome,
        protected=False,
        step="partial_unwithdrawn",
        detail=f"{outcome.detail} {still_resting}".strip(),
    )


async def protect_position(
    session: AsyncSession,
    adapter: BrokerAdapter,
    *,
    signal: PaperSignal,
    net: Decimal,
    product: str,
    symbol: str | None = None,
    stop_price: Decimal | None = None,
) -> ProtectionOutcome:
    """Put a stop behind a held position, or close it if one cannot be placed.

    Separate from ``protect_after_fill`` so it can be run again later. That one
    fires once, immediately after the entry, and for a long time it was the only
    attempt this system ever made: a stop rejected at 09:37 left the position
    naked for the rest of the day, with nothing scheduled that would notice. On
    5 October that cost more than twice the planned risk on a trade whose stop
    had simply been refused for an invalid tick price. The minute sweep now
    calls this for any open position with no stop behind it.

    ``net`` is the broker's signed quantity, so the side and size come from what
    is actually held rather than from what was ordered.

    ``stop_price`` overrides the signal's level, for a stop that has since been
    moved. It defaults to the signal's, which is where a trade's first stop
    goes; a trail passes the level it worked out, because re-reading the signal
    would put a moved stop back where it started every time this ran.
    """
    quantity = int(abs(net))
    exit_side = _exit_side(net > 0)
    name = symbol or signal.instrument_token
    # The instrument's own grid, not a segment-wide guess. A stop refused for an
    # invalid trigger leaves a position with nothing behind it, which is the
    # failure this whole module exists to prevent.
    tick = await instrument_tick_size(session, signal.instrument_token) or TICK
    # On the exchange's tick grid before anything is said about it. The request
    # normalises it anyway, but a number announced to the operator that the
    # broker never saw is its own small lie -- and this path announced
    # "Stop at 977.9632" on a day the broker rejected exactly that price.
    stop_price = round_to_tick(
        Decimal(str(stop_price if stop_price is not None else signal.stop_price)), exit_side, tick=tick
    )

    for attempt in range(STOP_PLACE_ATTEMPTS):
        status, ids, detail = await _place_exit(
            session,
            adapter,
            instrument_token=signal.instrument_token,
            side=exit_side,
            quantity=quantity,
            product=product,
            order_type=STOP_MARKET,
            trigger_price=stop_price,
            paper_signal_id=signal.id,
            tick=tick,
            desk=signal.desk,
        )
        if status == ACCEPTED:
            logger.info(
                "live_protection.stop_placed symbol=%s qty=%s trigger=%s ids=%s", name, quantity, stop_price, ids
            )
            return ProtectionOutcome(True, "stopped", f"Stop at {stop_price}.", quantity, ids)
        if status == UNKNOWN:
            # A stop may or may not be resting. Retrying could leave two, and
            # when one triggers the other opens a reversed position; flattening
            # could do the same. The order book settles this, not another order.
            return ProtectionOutcome(
                False,
                "unknown_stop",
                f"The stop for {quantity} of {name} returned no usable answer ({detail}). "
                "It may or may not be resting. Check the order book before doing anything else.",
                quantity,
            )
        logger.warning(
            "live_protection.stop_attempt_failed attempt=%s symbol=%s status=%s detail=%s",
            attempt + 1,
            name,
            status,
            detail,
        )

    # Could not protect it. Closing at market is the lesser harm: a small
    # crystallised loss against an open position with nothing behind it.
    close_status, close_ids, close_detail = await _place_exit(
        session,
        adapter,
        instrument_token=signal.instrument_token,
        side=exit_side,
        quantity=quantity,
        product=product,
        order_type=MARKET,
        trigger_price=Decimal("0"),
        paper_signal_id=signal.id,
        tick=tick,
        desk=signal.desk,
    )
    if close_status == ACCEPTED:
        return ProtectionOutcome(
            False,
            "flattened",
            f"The stop could not be placed, so the position was closed at market. {close_detail}".strip(),
            quantity,
            close_ids,
            flattened=True,
        )
    return ProtectionOutcome(
        False,
        "exposed",
        f"The stop could not be placed AND the position could not be closed ({close_detail}). "
        f"{quantity} of {name} is open with nothing behind it. Close it by hand now.",
        quantity,
    )
