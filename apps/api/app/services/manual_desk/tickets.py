"""What a person does on the Manual Desk: a paper ticket, a sale, a new stop, a share held elsewhere.

PAPER ONLY. ``approve`` writes one row to ``manual_orders`` and ``paper`` plays
it. Every limit of the desk is worked out in ``review``, which the form shows
while it is filled in and ``approve`` runs again under the lock, so what is
stored was inside the limits at that moment.

A holding bought at a broker (``OWN``) is watched and advised on. It is not part
of the paper capital, so it counts towards no limit.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.models import ManualBrief, ManualFill, ManualIdea, ManualNews, ManualOrder, ManualPosition
from app.services.manual_desk import (
    collect,
    config,
    facts,
    history,
    nse,
    paper,
    records,
    rules,
    tracking,
    universe,
)
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from app.services.trading_calendar import TradingCalendar, runtime_calendar

NEWS_DAYS = timedelta(days=5)
HISTORY = 100
Price = Field(gt=0, le=1_000_000, max_digits=12, decimal_places=2)


class DeskError(RuntimeError):
    """Refused; the message is for the screen."""


class _Form(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Ticket(_Form):
    symbol: str = Field(min_length=1, max_length=40)
    order_type: Literal["MARKET", "TRIGGER", "LIMIT"]
    price: Decimal | None = Field(default=None, gt=0, le=1_000_000, max_digits=12, decimal_places=2)
    stop: Decimal = Price
    target: Decimal | None = Field(default=None, gt=0, le=1_000_000, max_digits=12, decimal_places=2)
    quantity: int = Field(ge=1, le=10_000_000)
    idea_id: UUID | None = None


class Levels(_Form):
    stop: Decimal | None = Field(default=None, gt=0, le=1_000_000, max_digits=12, decimal_places=2)
    target: Decimal | None = Field(default=None, gt=0, le=1_000_000, max_digits=12, decimal_places=2)


class OwnHolding(Levels):
    symbol: str = Field(min_length=1, max_length=40)
    quantity: int = Field(ge=1, le=10_000_000)
    price: Decimal = Price
    bought_on: date


class Sale(_Form):
    purpose: Literal["BOOK", "EXIT"]
    # Only for a share held at a broker: what it was really sold at.
    quantity: int | None = Field(default=None, ge=1, le=10_000_000)
    price: Decimal | None = Field(default=None, gt=0, le=1_000_000, max_digits=12, decimal_places=2)
    sold_on: date | None = None


def _now() -> datetime:
    return datetime.now(MARKET_TIMEZONE)


def _money(value: Decimal | float) -> float:
    return round(float(value), 2)


async def _share(session: AsyncSession, settings: Settings, desk: config.ManualDeskSettings, symbol: str):  # noqa: ANN202
    wanted = symbol.strip().upper()
    for share in await universe.shares(session, settings, desk):
        if share.symbol.upper() == wanted:
            return share
    raise DeskError(f"{wanted} is not one of the shares this desk looks at.")


async def last_open(calendar: TradingCalendar, now: datetime) -> datetime | None:
    """When the newest session opened."""
    for back in range(history.RECENT_DAYS):
        day = now.date() - timedelta(days=back)
        session = calendar.session_for(day)
        if session and (opened := datetime.combine(day, session.regular_open, tzinfo=MARKET_TIMEZONE)) <= now:
            return opened
    return None


async def next_session(settings: Settings, now: datetime) -> date | None:
    """The first session an order placed now can be filled in; None when the calendar does not know."""
    calendar = await runtime_calendar(settings)
    for ahead in range(history.RECENT_DAYS):
        day = now.date() + timedelta(days=ahead)
        session = calendar.session_for(day)
        if session and datetime.combine(day, session.regular_open, tzinfo=MARKET_TIMEZONE) > now:
            return day
    return None


# --- the book against the limits ---------------------------------------------------------


async def book(session: AsyncSession, desk: config.ManualDeskSettings, today: date) -> dict[str, Any]:
    """The paper money in use: holdings, and orders to buy as if they were already filled."""
    held = [row for row in await paper.open_positions(session) if row.source == paper.PAPER]
    waiting = [row for row in await paper.pending_orders(session) if row.purpose == paper.ENTRY]
    lines = [
        (
            row.instrument_token,
            row.sector,
            row.entry_price * row.open_quantity,
            max(Decimal("0"), row.entry_price - (row.stop_price or Decimal("0"))) * row.open_quantity,
        )
        for row in held
    ] + [
        (
            row.instrument_token,
            universe.describe(row.instrument_token, row.symbol).sector,
            paper.order_price(row) * row.quantity,
            (paper.order_price(row) - row.stop_price) * row.quantity,
        )
        for row in waiting
    ]
    first = today.replace(day=1).isoformat()
    sold = await session.scalars(
        select(ManualPosition).where(
            ManualPosition.source == paper.PAPER,
            (ManualPosition.status == paper.OPEN) | (ManualPosition.exit_date >= today.replace(day=1)),
        )
    )
    month = sum(sale["net"] for row in sold.all() for sale in row.detail.get("sales", []) if sale["day"] >= first)
    stance, market, note = await paper.stance(session, today, await runtime_calendar(get_settings()))
    return {
        "lines": lines,
        "invested": sum((line[2] for line in lines), Decimal("0")),
        "open_risk": sum((line[3] for line in lines), Decimal("0")),
        "count": len(lines),
        "month": month,
        "stance": stance,
        "regime": market,
        "stance_note": note,
        "invested_limit": paper.invested_limit(desk, stance),
    }


async def _last_price(
    session: AsyncSession, token: str, now: datetime
) -> tuple[CompletedCandle | None, list[CompletedCandle]]:
    """The newest candle known for a share, and its adjusted history."""
    bars = (await facts.adjusted(session, [token], now.date() - facts.LOOKBACK, {}))[token]
    newest = await history.last_price(token, now)
    if newest and (not bars or newest.session_date >= bars[-1].session_date):
        return newest, bars
    return (bars[-1] if bars else None), bars


async def review(session: AsyncSession, settings: Settings, ticket: Ticket, now: datetime | None = None) -> dict:
    """The ticket worked out in rupees against every limit. Writes nothing."""
    now = now or _now()
    today, desk = now.date(), await config.load(session)
    share = await _share(session, settings, desk, ticket.symbol)
    last, bars = await _last_price(session, share.instrument_token, now)
    blocks: list[str] = []
    warnings: list[str] = []
    if not desk.enabled:
        blocks.append("The Manual Desk is off. Turn it on in Settings.")
    if last is None or len(bars) < history.MIN_SESSIONS:
        raise DeskError(f"{share.symbol} has less than a year of price history. Fetch it in Data.")
    close = last.close
    entry = close if ticket.order_type == "MARKET" else ticket.price
    if entry is None:
        raise DeskError("Give the entry price.")
    if ticket.stop >= entry:
        raise DeskError("The stop loss must be below the entry price.")
    if ticket.target and ticket.target <= entry:
        raise DeskError("The target must be above the entry price.")
    if ticket.order_type == "TRIGGER" and entry <= close:
        blocks.append(f"A trigger must be above the last price, {close:.2f}. Use Market or Limit.")
    if ticket.order_type == "LIMIT" and entry >= close:
        blocks.append(f"A limit must be below the last price, {close:.2f}. Use Market or Trigger.")

    quantity, capital = ticket.quantity, Decimal(str(desk.capital))
    amount, distance = entry * quantity, entry - ticket.stop
    risk = distance * quantity
    measured = facts.measure(bars)
    atr = Decimal(str(measured["atr"]))
    now_held = await book(session, desk, today)
    checks, over, suggested = rules.limit_checks(
        desk,
        now_held["lines"],
        now_held["month"],
        now_held["invested_limit"],
        share.instrument_token,
        share.symbol,
        share.sector,
        entry,
        ticket.stop,
        quantity,
        measured["turnover_crore"],
        now_held["regime"],
    )
    blocks += over
    if now_held["stance_note"]:
        warnings.append(now_held["stance_note"])

    charges = paper.COSTS.buy(amount) + paper.COSTS.sell((ticket.target or entry) * quantity)
    reward = ((ticket.target - entry) * quantity - charges) / risk if ticket.target else None
    blocks += rules.eligibility(entry, close, atr, ticket.stop, ticket.target, quantity)
    if reward is not None and rules.MIN_REWARD <= reward < 2:
        warnings.append(f"The target pays {reward:.1f} times the risk, less than the usual 2.")

    calendar = await runtime_calendar(settings)
    blocks += await collect.stale(session, settings, now)
    closed = rules.latest_close(calendar, now)
    if closed is None or last.session_date < closed.date():
        blocks.append(f"The price of {share.symbol} is out of date: the last one is of {last.session_date:%d %b}.")
    listed = await records.surveillance(session)
    watched = bool(listed and share.instrument_token in listed.detail.get("shares", {}))
    first = await next_session(settings, now)
    if first is None:
        blocks.append("The next trading day is not known. Confirm the NSE holiday list in Settings.")
    results = (await records.results_dates(session, today)).next(share.instrument_token, share.symbol)
    if results is None:
        warnings.append("No results date is listed by NSE for this share.")
    elif first is not None and results <= rules.results_block_until(calendar, first - timedelta(days=1)):
        pass  # refused below
    elif results <= today + timedelta(days=desk.max_holding_days * 2):
        warnings.append(f"Results on {results:%d %b}, while you may still hold it.")
    until = None if first is None else rules.results_block_until(calendar, first - timedelta(days=1))
    blocks += rules.exclusions(watched, results, until)
    if drop := (await records.unresolved_drops(session)).get(share.instrument_token):
        blocks.append(f"The morning check of {drop['day']:%d %b} said DROP. Resolve it in Ideas first.")
    if due := rules.morning_due(calendar, now):
        checked = await session.scalar(
            select(ManualBrief.id)
            .where(ManualBrief.kind == "MORNING", ManualBrief.session_date == due, ManualBrief.status == "DONE")
            .limit(1)
        )
        if checked is None:
            blocks.append(f"The morning check of {due:%d %b} has not been completed, so nothing new is approved.")

    expires, idea = tracking.valid_until(today, calendar), None
    edited: list[str] = []
    if ticket.idea_id:
        idea = await session.get(ManualIdea, ticket.idea_id)
        if idea is None or idea.instrument_token != share.instrument_token:
            raise DeskError("That idea is for another share.")
        if idea.status == tracking.REJECTED:
            blocks.append("You rejected that idea.")
        elif idea.status not in (*tracking.OPEN, "WATCHING"):
            blocks.append("That idea has ended.")
        elif idea.valid_until and today > idea.valid_until:
            blocks.append("That idea is past its date.")
        elif idea.valid_until and idea.valid_until < expires:
            expires = idea.valid_until
        if await _taken(session, idea.id):
            blocks.append("That idea already has an order.")
        if edited := edits(idea, ticket):
            warnings.append(f"Edited from AI plan: {', '.join(edited)}.")
        if await paper.superseded(session, idea):
            blocks.append(f"A newer idea for {share.symbol} replaces this one.")
        if idea.list_name == "WATCH":
            latest = await session.scalar(
                select(ManualBrief.id)
                .where(ManualBrief.kind.in_(("DAILY", "WEEKLY")), ManualBrief.status == "DONE")
                .order_by(ManualBrief.session_date.desc(), ManualBrief.finished_at.desc())
                .limit(1)
            )
            if idea.brief_id != latest:
                blocks.append("That watch list has been replaced by a newer one.")
        if ((idea.detail or {}).get("morning") or {}).get("verdict") in rules.WARNING:
            warnings.append(f"Morning check: {idea.detail['morning'].get('why', '')}")
    if first is not None and first > expires:
        expires = first
    return {
        "share": {
            "token": share.instrument_token,
            "symbol": share.symbol,
            "name": share.name,
            "sector": share.sector,
        },
        "last": {"price": _money(close), "day": last.session_date},
        "entry": _money(entry),
        "quantity": quantity,
        "suggested": suggested,
        "amount": _money(amount),
        "capital_percent": _money(amount / capital * 100),
        "risk": _money(risk),
        "charges": _money(charges),
        "reward": None if reward is None else _money(reward),
        "stance": now_held["stance"],
        "checks": checks,
        "blocks": blocks,
        "warnings": warnings,
        "first_session": first,
        "expires_on": expires,
        "edited": edited,
        "paper_only": True,
    }


async def approve(
    session: AsyncSession, settings: Settings, ticket: Ticket, user_id: UUID | None, now: datetime | None = None
) -> ManualOrder:
    """Store the order a person approved. The caller commits, which also lets go of the lock."""
    now = now or _now()
    await paper.lock(session)
    found = await review(session, settings, ticket, now)
    if found["blocks"]:
        raise DeskError(" ".join(found["blocks"]))
    entry = Decimal(str(found["entry"]))
    order = ManualOrder(
        idea_id=ticket.idea_id,
        instrument_token=found["share"]["token"],
        symbol=found["share"]["symbol"],
        side="BUY",
        purpose=paper.ENTRY,
        order_type=ticket.order_type,
        status=paper.PENDING,
        quantity=ticket.quantity,
        # A market order keeps the price it was sized at: the limits count it until it is filled.
        limit_price=None if ticket.order_type == "TRIGGER" else entry,
        trigger_price=entry if ticket.order_type == "TRIGGER" else None,
        stop_price=ticket.stop,
        target_price=ticket.target,
        submitted_at=now,
        expires_on=found["expires_on"],
        approved_by_user_id=user_id,
    )
    # A held order stays in the history, marked as replaced.
    held = await session.scalars(
        select(ManualOrder).where(
            ManualOrder.status == paper.HELD, ManualOrder.instrument_token == order.instrument_token
        )
    )
    for old in held.all():
        old.status, old.reason = paper.CANCELLED, "Replaced by a new approval."
    session.add(order)
    await session.flush()
    if ticket.idea_id and (idea := await session.get(ManualIdea, ticket.idea_id)):
        noted = {"order_id": str(order.id), "edited": bool(found["edited"]), "changes": found["edited"]}
        idea.detail = {**idea.detail, "ticket": {**noted, "at": now.isoformat()}}
    return order


def edits(idea: ManualIdea, ticket: Ticket) -> list[str]:
    """What the ticket changed from the AI's plan."""
    if idea.entry_price is None:
        return []
    cent = Decimal("0.01")
    found = []
    if ticket.order_type != idea.entry_type:
        found.append("order type")
    elif ticket.order_type != "MARKET" and ticket.price and ticket.price != idea.entry_price.quantize(cent):
        found.append("entry")
    if idea.stop_price is not None and ticket.stop != idea.stop_price.quantize(cent):
        found.append("stop")
    if idea.target_price is not None and (ticket.target is None or ticket.target != idea.target_price.quantize(cent)):
        found.append("target")
    if (planned := idea.detail.get("quantity")) and ticket.quantity != planned:
        found.append("quantity")
    return found


async def _taken(session: AsyncSession, idea_id: UUID) -> bool:
    """A waiting or filled purchase was already made from this idea."""
    found = await session.scalar(
        select(ManualOrder.id)
        .where(
            ManualOrder.idea_id == idea_id,
            ManualOrder.purpose == paper.ENTRY,
            ManualOrder.status.in_((paper.PENDING, paper.FILLED)),
        )
        .limit(1)
    )
    return found is not None


class Rejection(_Form):
    reason: Literal["RISK", "SETUP", "NEWS", "SECTOR", "CASH", "OTHER"]
    note: str = Field(default="", max_length=500)


REASONS = {
    "RISK": "Too risky",
    "SETUP": "Do not trust the setup",
    "NEWS": "News about the company or market",
    "SECTOR": "Enough in this sector",
    "CASH": "No money for it",
    "OTHER": "Another reason",
}


async def reject(
    session: AsyncSession, idea_id: UUID, rejection: Rejection, user_id: UUID | None, now: datetime | None = None
) -> str:
    """Turn an idea down, with a reason. Its prices are still followed for the scorecard."""
    now = now or _now()
    await paper.lock(session)
    idea = await session.get(ManualIdea, idea_id)
    if idea is None or idea.status not in (tracking.PENDING, "WATCHING"):
        raise DeskError("Only an idea that is still waiting for its entry can be rejected.")
    note = rejection.note.strip()
    if rejection.reason == "OTHER" and len(note) < 10:
        raise DeskError("Say in at least 10 characters why.")
    if await _taken(session, idea.id):
        raise DeskError("An order was placed from this idea. Cancel it first.")
    held = await session.scalars(
        select(ManualOrder).where(ManualOrder.status == paper.HELD, ManualOrder.idea_id == idea.id)
    )
    for order in held.all():
        order.status, order.reason = paper.CANCELLED, "You rejected the idea."
    records.move(idea, tracking.REJECTED, f"user:{user_id}" if user_id else "user", note or rejection.reason, now)
    idea.detail = {
        **idea.detail,
        "rejected": {"reason": rejection.reason, "label": REASONS[rejection.reason], "note": note},
    }
    return f"{idea.symbol} rejected. No order was placed."


class Resolution(_Form):
    idea_id: UUID | None = None
    brief_id: UUID
    reason: str = Field(min_length=30, max_length=1000)


async def resolve_drop(
    session: AsyncSession, drop_id: UUID, resolution: Resolution, user_id: UUID | None, now: datetime | None = None
) -> str:
    """A person's answer to a morning DROP. It creates and revives no order."""
    now = now or _now()
    await paper.lock(session)
    found = await records.drops(session)
    drop = next((row for row in found if row["id"] == str(drop_id)), None)
    if drop is None:
        raise DeskError("That DROP is not known.")
    newest = next(row for row in found if row["token"] == drop["token"])
    if newest["id"] != drop["id"] or newest["brief_id"] != str(resolution.brief_id):
        raise DeskError("A newer morning check has said DROP since. Read it first.")
    if drop["resolution"] is not None:
        raise DeskError("That DROP is already resolved.")
    wanted = str(resolution.idea_id) if resolution.idea_id else None
    if (wanted not in drop["idea_ids"]) if drop["idea_ids"] else wanted is not None:
        raise DeskError("That idea is not the one this DROP is about.")
    if len(resolution.reason.strip()) < 30:
        raise DeskError("Say in at least 30 characters why you set the DROP aside.")
    detail = {
        "idea_id": wanted,
        "brief_id": str(resolution.brief_id),
        "reason": resolution.reason.strip(),
        "user_id": user_id and str(user_id),
        "at": now.isoformat(),
    }
    session.add(
        ManualNews(
            kind=nse.DROP_CLEARED,
            external_id=drop["id"],
            day=now.date(),
            instrument_token=drop["token"],
            symbol=drop["symbol"],
            headline=detail["reason"],
            detail=detail,
        )
    )
    await session.flush()
    return f"The DROP on {drop['symbol']} is resolved. No order was placed."


# --- orders and holdings -----------------------------------------------------------------


async def cancel(session: AsyncSession, settings: Settings, order_id: UUID, now: datetime | None = None) -> str:
    now = now or _now()
    await paper.lock(session)
    order = await session.get(ManualOrder, order_id)
    if order is None or order.status != paper.PENDING:
        raise DeskError("That order is no longer waiting.")
    opened = await last_open(await runtime_calendar(settings), now)
    through = await paper.played_through(session)
    # A session has opened that this order has not been played on. Its prices are
    # already known, so they decide first; cancelling then would be hindsight.
    if opened and opened > order.submitted_at and (through is None or through < opened.date()):
        if order.side == "SELL":
            raise DeskError("The market has opened since, so this is sold at that opening price.")
        order.expires_on = min(order.expires_on or opened.date(), opened.date())
        order.reason = paper.YOU_CANCELLED
        return f"It ends with the session of {opened:%d %b}. If that day's prices reached the entry, it was bought."
    order.status, order.reason = paper.CANCELLED, paper.YOU_CANCELLED
    return "Order cancelled."


async def _held(session: AsyncSession, position_id: UUID) -> ManualPosition:
    await paper.lock(session)
    position = await session.get(ManualPosition, position_id)
    if position is None or position.status != paper.OPEN:
        raise DeskError("That holding is closed.")
    return position


async def sell(
    session: AsyncSession,
    position_id: UUID,
    sale: Sale,
    user_id: UUID | None,
    now: datetime | None = None,
) -> str:
    """A paper sale at the next opening price, or the record of a sale made at a broker."""
    now = now or _now()
    position = await _held(session, position_id)
    half = position.open_quantity // 2
    if sale.purpose == paper.BOOK and half < 1:
        raise DeskError("There is only one share left. Exit instead.")
    order = ManualOrder(
        idea_id=position.idea_id,
        position_id=position.id,
        instrument_token=position.instrument_token,
        symbol=position.symbol,
        side="SELL",
        purpose=sale.purpose,
        order_type="MARKET",
        status=paper.PENDING,
        quantity=half if sale.purpose == paper.BOOK else position.open_quantity,
        submitted_at=now,
        approved_by_user_id=user_id,
        reason="You booked half." if sale.purpose == paper.BOOK else "You sold it.",
    )
    if position.source == paper.OWN:
        if sale.price is None or sale.sold_on is None:
            raise DeskError("Give the price and the day you sold at.")
        if not position.entry_date <= sale.sold_on <= now.date():
            raise DeskError("The day of the sale must be between the day you bought and today.")
        quantity = sale.quantity or order.quantity
        if quantity > position.open_quantity:
            raise DeskError(f"You hold only {position.open_quantity}.")
        session.add(order)
        await session.flush()
        paper.sell(session, position, order, quantity, sale.price, sale.sold_on)
        return "Sale recorded."
    if any(row.position_id == position.id for row in await paper.pending_orders(session)):
        raise DeskError("A sale is already waiting for this holding.")
    if sale.purpose == paper.BOOK and position.entry_price > (position.stop_price or 0):
        order.stop_price = position.entry_price
    session.add(order)
    return "It will be sold at the next opening price."


async def change_levels(
    session: AsyncSession, position_id: UUID, levels: Levels, now: datetime | None = None
) -> ManualPosition:
    now = now or _now()
    position = await _held(session, position_id)
    before = position.stop_price
    if before and (levels.stop is None or levels.stop < before):
        raise DeskError(f"A stop loss is never moved down. It is {before:.2f} now.")
    known = position.detail.get("last")
    last = Decimal(str(known["close"])) if known else position.entry_price
    if levels.stop and levels.stop != before and levels.stop >= last:
        raise DeskError(f"The stop loss must be below the last price, {last:.2f}. To sell now, use Exit.")
    if levels.target and levels.stop and levels.target <= levels.stop:
        raise DeskError("The target must be above the stop loss.")
    if levels.target and levels.target != position.target_price and levels.target <= last:
        raise DeskError(f"The target must be above the last price, {last:.2f}. To sell now, use Exit.")
    if position.initial_stop is None:
        position.initial_stop = levels.stop
    paper.note_change(position, now, levels.stop, levels.target)
    return position


async def add_own(
    session: AsyncSession, settings: Settings, own: OwnHolding, now: datetime | None = None
) -> ManualPosition:
    """A share held at a broker, entered by hand to be watched."""
    now = now or _now()
    if own.bought_on > now.date():
        raise DeskError("The day you bought is in the future.")
    if own.target and own.stop and own.target <= own.stop:
        raise DeskError("The target must be above the stop loss.")
    share = await _share(session, settings, await config.load(session), own.symbol)
    await paper.lock(session)
    position = ManualPosition(
        source=paper.OWN,
        instrument_token=share.instrument_token,
        symbol=share.symbol,
        sector=share.sector,
        status=paper.OPEN,
        initial_quantity=own.quantity,
        open_quantity=own.quantity,
        entry_date=own.bought_on,
        entry_price=own.price,
        # Above the buying price it is a trailed stop, which says nothing about the first risk.
        initial_stop=own.stop if own.stop and own.stop < own.price else None,
        realized_pnl=Decimal("0"),
        charges=paper.COSTS.buy(own.price * own.quantity),
        detail={"through": now.date().isoformat()},
    )
    paper.note_change(position, now, own.stop, own.target)
    session.add(position)
    await session.flush()
    return position


async def remove_own(session: AsyncSession, position_id: UUID) -> str:
    """Take back a holding entered by mistake. One with a sale is history and stays."""
    position = await _held(session, position_id)
    if position.source != paper.OWN or position.detail.get("sales"):
        raise DeskError("Only a holding you added yourself, with nothing sold, can be removed.")
    await session.delete(position)
    return position.symbol


# --- the screen --------------------------------------------------------------------------


def _number(value: Decimal | None) -> float | None:
    return None if value is None else _money(value)


def _position_view(position: ManualPosition, advice: dict | None, news: Sequence[dict], selling: bool) -> dict:
    last = position.detail.get("last")
    paid = position.entry_price * position.open_quantity
    # Never a price from before it was bought.
    seen = last if last and last["day"] >= position.entry_date.isoformat() else None
    value = Decimal(str(seen["close"])) * position.open_quantity if seen else paid
    pnl = position.realized_pnl + value - paid - position.charges
    return {
        "id": str(position.id),
        "source": position.source,
        "symbol": position.symbol,
        "sector": position.sector,
        "status": position.status,
        "quantity": position.open_quantity,
        "bought_quantity": position.initial_quantity,
        "entry_date": position.entry_date,
        "entry": _money(position.entry_price),
        "initial_stop": _number(position.initial_stop),
        "stop": _number(position.stop_price),
        "target": _number(position.target_price),
        "last": seen,
        "value": _money(value),
        "pnl": _money(pnl),
        "charges": _money(position.charges),
        "exit_date": position.exit_date,
        "exit_reason": position.exit_reason,
        "sales": position.detail.get("sales", []),
        "edited": bool(position.detail.get("edited")),
        "advice": advice,
        "selling": selling,
        "news": list(news),
    }


def _order_view(order: ManualOrder, fill: Any, edited: bool = False) -> dict:
    return {
        "id": str(order.id),
        "symbol": order.symbol,
        "side": order.side,
        "purpose": order.purpose,
        "order_type": order.order_type,
        "status": order.status,
        "quantity": order.quantity,
        "price": None if order.order_type == "MARKET" else _money(paper.order_price(order)),
        "stop": _number(order.stop_price),
        "target": _number(order.target_price),
        "submitted_at": order.submitted_at,
        "expires_on": order.expires_on,
        "cancelling": order.status == paper.PENDING and order.reason == paper.YOU_CANCELLED,
        "reason": order.reason,
        "edited": edited,
        "filled_on": fill and fill.session_date,
        "filled_price": fill and _money(fill.price),
        "charges": fill and _money(fill.charges),
    }


async def _advice(session: AsyncSession, position: ManualPosition, watched: set[str]) -> dict:
    """The rule's advice, or REVIEW when news asks a person to look."""
    advice = position.detail.get("advice") or {"action": "HOLD", "why": "Not checked yet. It is checked each evening."}
    if advice["action"] == "EXIT":
        return advice
    if flags := position.detail.get("eod_flags"):
        return {"action": "REVIEW", "why": list(flags.values())[-1]}
    if position.instrument_token in watched:
        return {"action": "REVIEW", "why": "It is on NSE's ASM, GSM or ESM list."}
    idea = await session.get(ManualIdea, position.idea_id) if position.idea_id else None
    morning = position.detail.get("morning") or ((idea.detail or {}).get("morning") if idea else None)
    if (
        morning
        and morning["verdict"] in (*rules.CANCELLING, *rules.WARNING)
        and morning["day"] >= position.entry_date.isoformat()
    ):
        return {"action": "REVIEW", "why": f"Morning check: {morning['why']}"}
    return advice


async def view(session: AsyncSession) -> dict:
    """Holdings, orders and the money in use."""
    today, desk = _now().date(), await config.load(session)
    positions, waiting = await paper.open_positions(session), await paper.pending_orders(session)
    watched = (await facts._surveillance(session, today))[0]
    tokens = list({row.instrument_token for row in positions})
    news: dict[str, list[dict]] = {}
    for row in await facts.news_since(session, today - NEWS_DAYS, tokens) if tokens else []:
        news.setdefault(row.pop("token"), []).append(row)
    selling = {row.position_id for row in waiting if row.side == "SELL"}
    closed = await session.scalars(
        select(ManualPosition)
        .where(ManualPosition.status == paper.CLOSED)
        .order_by(ManualPosition.exit_date.desc(), ManualPosition.symbol)
        .limit(HISTORY)
    )
    done = (
        await session.execute(
            select(ManualOrder, ManualFill)
            .outerjoin(ManualFill, ManualFill.order_id == ManualOrder.id)
            .where(ManualOrder.status != paper.PENDING)
            .order_by(func.coalesce(ManualOrder.updated_at, ManualOrder.submitted_at).desc())
            .limit(HISTORY)
        )
    ).all()
    now_held = await book(session, desk, today)
    limits = config.limits(desk)
    ids = {row.idea_id for row in (*waiting, *(order for order, _ in done)) if row.idea_id}
    ideas = await session.scalars(select(ManualIdea).where(ManualIdea.id.in_(ids)))
    by_id = {idea.id: idea for idea in ideas.all()}

    def changed(order: ManualOrder) -> bool:
        return order.idea_id in by_id and paper.edited_order(by_id[order.idea_id], order.id)

    return {
        "enabled": desk.enabled,
        "summary": {
            "capital": desk.capital,
            "positions": now_held["count"],
            "max_positions": desk.max_positions,
            "invested": _money(now_held["invested"]),
            "invested_limit": _money(now_held["invested_limit"]),
            "stance": now_held["stance"],
            "open_risk": _money(now_held["open_risk"]),
            "open_risk_limit": limits["max_open_risk"],
            "month": _money(now_held["month"]),
            "month_limit": limits["monthly_loss_stop"],
        },
        "played_through": await paper.played_through(session),
        "holdings": [
            _position_view(
                row,
                await _advice(session, row, watched),
                news.get(row.instrument_token, [])[:5],
                row.id in selling,
            )
            for row in positions
        ],
        "closed": [_position_view(row, None, [], False) for row in closed.all()],
        "orders": [_order_view(row, None, changed(row)) for row in waiting],
        "order_history": [_order_view(order, fill, changed(order)) for order, fill in done],
        "paper_only": True,
    }
