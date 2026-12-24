"""The Manual Desk's paper orders and holdings, played on daily candles.

PAPER ONLY. An order here is a row in ``manual_orders``; nothing reads it but
this file and the screen. An entry exists only because a person approved it.

An order is judged only on sessions that opened after it was placed, and a
changed stop or target only on sessions that opened after the change, so nothing
can be decided with prices already seen. Each session of a holding, in order:
orders to sell go at the open, then the stop, then the target. Where a daily
candle cannot say which came first the worse is assumed, as in ``tracking``.

A position remembers the last session played on it, so a run may be repeated,
and a session missed because its price was late is played on the next run.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import ApplicationSetting, CorporateEvent, ManualFill, ManualIdea, ManualOrder, ManualPosition
from app.db.session import SessionLocal
from app.services.manual_desk import config, facts, history, notify, tracking, universe
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from app.services.swing_backtest import CostModel
from app.services.swing_data import adjustments, confirmed_adjustments_many, load_daily_many

logger = structlog.get_logger("manual_desk.paper")

DESK_LOCK = 0x51D7A002  # pg advisory lock: one change to the paper book at a time
STATE_KEY = "manual_desk_paper"
PENDING, FILLED, CANCELLED, EXPIRED = "PENDING", "FILLED", "CANCELLED", "EXPIRED"
OPEN, CLOSED = "OPEN", "CLOSED"
PAPER, OWN = "PAPER", "OWN"
ENTRY, BOOK, EXIT, STOP, TARGET = "ENTRY", "BOOK", "EXIT", "STOP", "TARGET"
LOOKBACK = timedelta(days=400)
BOOK_AT = 2  # times the risk
YOU_CANCELLED = "You cancelled it."
ADVISED = {BOOK: "consider booking half.", EXIT: "consider selling."}
COSTS = CostModel()


async def lock(session: AsyncSession) -> None:
    await session.execute(select(func.pg_advisory_xact_lock(DESK_LOCK)))


async def pending_orders(session: AsyncSession) -> list[ManualOrder]:
    query = select(ManualOrder).where(ManualOrder.status == PENDING)
    return list((await session.scalars(query.order_by(ManualOrder.submitted_at))).all())


async def open_positions(session: AsyncSession) -> list[ManualPosition]:
    query = select(ManualPosition).where(ManualPosition.status == OPEN)
    return list((await session.scalars(query.order_by(ManualPosition.entry_date, ManualPosition.symbol))).all())


async def played_through(session: AsyncSession) -> date | None:
    """The last session every open order and holding has been played on."""
    row = await session.get(ApplicationSetting, STATE_KEY)
    return date.fromisoformat(row.value["through"]) if row and row.value.get("through") else None


# --- one position ------------------------------------------------------------------------


def note_change(position: ManualPosition, at: datetime, stop: Decimal | None, target: Decimal | None) -> None:
    """Set the stop and target, and remember from when they count."""
    position.stop_price, position.target_price = stop, target
    change = {"at": at.isoformat(), "stop": stop and str(stop), "target": target and str(target)}
    position.detail = {**position.detail, "changes": [*position.detail.get("changes", []), change]}


def _levels(position: ManualPosition, opened_at: datetime) -> tuple[Decimal | None, Decimal | None]:
    """The stop and target as they stood when a session opened."""
    known = [row for row in position.detail.get("changes", []) if datetime.fromisoformat(row["at"]) <= opened_at]
    if not known:
        return None, None
    return tuple(known[-1][name] and Decimal(known[-1][name]) for name in ("stop", "target"))


def _restate(position: ManualPosition, orders: Sequence[ManualOrder], factor: Decimal) -> None:
    """A split or bonus: the same holding in the new share count."""

    def price(value: Any) -> Decimal | None:
        return None if value is None else Decimal(str(value)) / factor

    position.initial_quantity = int(position.initial_quantity * factor)
    position.open_quantity = int(position.open_quantity * factor)
    for name in ("entry_price", "initial_stop", "stop_price", "target_price"):
        setattr(position, name, price(getattr(position, name)))
    changes = [
        {**row, **{name: row[name] and str(price(row[name])) for name in ("stop", "target")}}
        for row in position.detail.get("changes", [])
    ]
    position.detail = {**position.detail, "changes": changes}
    for order in orders:
        order.quantity, order.stop_price = int(order.quantity * factor), price(order.stop_price)


def sell(
    session: AsyncSession,
    position: ManualPosition,
    order: ManualOrder,
    quantity: int,
    price: Decimal,
    day: date,
) -> None:
    """Fill a sale. The position closes when nothing is left."""
    charges = COSTS.sell(price * quantity)
    bought = COSTS.buy(position.entry_price * quantity)
    gross = (price - position.entry_price) * quantity
    order.status, order.quantity = FILLED, quantity
    session.add(
        ManualFill(
            order_id=order.id,
            position_id=position.id,
            session_date=day,
            quantity=quantity,
            price=price,
            charges=charges,
        )
    )
    position.open_quantity -= quantity
    position.realized_pnl += gross
    position.charges += charges
    sale = {
        "day": day.isoformat(),
        "purpose": order.purpose,
        "quantity": quantity,
        "price": float(price),
        "net": round(float(gross - charges - bought), 2),
    }
    position.detail = {**position.detail, "sales": [*position.detail.get("sales", []), sale]}
    if position.open_quantity == 0:
        position.status, position.exit_date, position.exit_reason = CLOSED, day, order.reason[:64]


async def _sell_now(
    session: AsyncSession, position: ManualPosition, bar: CompletedCandle, purpose: str, price: Decimal, reason: str
) -> None:
    """The stop or the target: the desk's own sale, on the terms the person approved."""
    order = ManualOrder(
        idea_id=position.idea_id,
        position_id=position.id,
        instrument_token=position.instrument_token,
        symbol=position.symbol,
        side="SELL",
        purpose=purpose,
        order_type="MARKET",
        quantity=position.open_quantity,
        submitted_at=bar.opened_at,
        reason=reason,
    )
    session.add(order)
    await session.flush()
    sell(session, position, order, position.open_quantity, price, bar.session_date)


@dataclass
class _Share:
    """One share's bars and everything open in it."""

    session: AsyncSession
    bars: list[CompletedCandle]
    splits: dict[date, Decimal]
    orders: list[ManualOrder]
    positions: list[ManualPosition]
    events: list[str] = field(default_factory=list)

    async def play(self) -> None:
        for bar in self.bars:
            for position in list(self.positions):
                if position.status == OPEN and bar.session_date > date.fromisoformat(position.detail["through"]):
                    await self._hold(position, bar)
            for order in self.orders:
                if order.side == "BUY" and order.status == PENDING and bar.opened_at > order.submitted_at:
                    await self._buy(order, bar)
        for order in self.orders:
            if order.status == PENDING and order.position_id in {p.id for p in self.positions if p.status == CLOSED}:
                order.status, order.reason = CANCELLED, "The holding was already closed."

    async def _close(self, position: ManualPosition, bar: CompletedCandle, purpose: str, price: Decimal) -> None:
        reason = "Stop reached." if purpose == STOP else "Target reached."
        await _sell_now(self.session, position, bar, purpose, price, reason)
        self._sold(position)

    def _sold(self, position: ManualPosition) -> None:
        sale = position.detail["sales"][-1]
        why = {STOP: "stop loss", TARGET: "target", BOOK: "part sale", EXIT: "your exit"}[sale["purpose"]]
        result = f"{'+' if sale['net'] >= 0 else '-'}Rs {abs(sale['net']):,.0f} after charges"
        day = date.fromisoformat(sale["day"])
        self.events.append(
            f"Sold {sale['quantity']} {position.symbol} at {sale['price']:,.2f}, {day:%d %b} ({why}): {result}"
        )

    async def _buy(self, order: ManualOrder, bar: CompletedCandle) -> None:
        day = bar.session_date
        if order.expires_on and day > order.expires_on:
            _end(order)
            return
        placed = order.submitted_at.astimezone(MARKET_TIMEZONE).date()
        if any(placed < ex_date <= day for ex_date in self.splits):
            order.status, order.reason = CANCELLED, "A split or bonus changed the share's price. Place it again."
            return
        price = tracking._fill(order.order_type, order.trigger_price or order.limit_price, bar)
        if price is None:
            if day == order.expires_on:
                _end(order)
            return
        if price <= order.stop_price or (order.target_price and price >= order.target_price):
            order.status, order.reason = CANCELLED, "It opened past the stop or the target, so it was not bought."
            return
        share = universe.describe(order.instrument_token, order.symbol)
        charges = COSTS.buy(price * order.quantity)
        idea = order.idea_id and await self.session.get(ManualIdea, order.idea_id)
        position = ManualPosition(
            source=PAPER,
            idea_id=order.idea_id,
            instrument_token=order.instrument_token,
            symbol=order.symbol,
            sector=share.sector,
            status=OPEN,
            initial_quantity=order.quantity,
            open_quantity=order.quantity,
            entry_date=day,
            entry_price=price,
            initial_stop=order.stop_price,
            realized_pnl=Decimal("0"),
            charges=charges,
            detail={"through": day.isoformat(), "holding_days": idea.detail.get("holding_days") if idea else None},
        )
        note_change(position, bar.opened_at, order.stop_price, order.target_price)
        self.session.add(position)
        await self.session.flush()
        order.status, order.position_id, order.reason = FILLED, position.id, None
        self.session.add(
            ManualFill(
                order_id=order.id,
                position_id=position.id,
                session_date=day,
                quantity=order.quantity,
                price=price,
                charges=charges,
            )
        )
        self.positions.append(position)
        self.events.append(f"Bought {order.quantity} {order.symbol} at {price:,.2f}, {day:%d %b}")
        if bar.low <= position.stop_price:
            await self._close(position, bar, STOP, position.stop_price)
        elif order.order_type == "MARKET" and position.target_price and bar.high >= position.target_price:
            await self._close(position, bar, TARGET, position.target_price)

    async def _hold(self, position: ManualPosition, bar: CompletedCandle) -> None:
        day = bar.session_date
        waiting = [o for o in self.orders if o.position_id == position.id and o.status == PENDING]
        known = position.source == PAPER or day > position.created_at.astimezone(MARKET_TIMEZONE).date()
        if known and (factor := self.splits.get(day)):
            _restate(position, waiting, factor)
        position.detail = {**position.detail, "through": day.isoformat()}
        if position.source == OWN:
            return  # held at a broker: watched and advised on, never sold here
        for order in waiting:
            if bar.opened_at <= order.submitted_at:
                continue
            quantity = position.open_quantity if order.purpose == EXIT else min(order.quantity, position.open_quantity)
            sell(self.session, position, order, quantity, bar.open, day)
            self._sold(position)
            if position.status == CLOSED:
                return
            if order.stop_price and order.stop_price > (position.stop_price or 0):
                note_change(position, bar.opened_at, order.stop_price, position.target_price)
        stop, target = _levels(position, bar.opened_at)
        if stop and bar.low <= stop:
            await self._close(position, bar, STOP, min(stop, bar.open))
        elif target and bar.high >= target:
            await self._close(position, bar, TARGET, max(target, bar.open))


def _end(order: ManualOrder) -> None:
    if order.reason == YOU_CANCELLED:
        order.status = CANCELLED
    else:
        order.status, order.reason = EXPIRED, "The entry price was not reached in time."


# --- advice ------------------------------------------------------------------------------


def advise(position: ManualPosition, bars: Sequence[CompletedCandle], results: date | None, most_days: int) -> dict:
    """HOLD, BOOK or EXIT by rule, from adjusted candles. It is shown, never carried out."""
    held = [bar for bar in bars if bar.session_date >= position.entry_date]
    if not held:
        return {"action": "HOLD", "why": "No closing price since it was bought yet."}
    last, close = held[-1], float(held[-1].close)
    stop, entry = position.stop_price, position.entry_price
    booked = any(sale["purpose"] == BOOK for sale in position.detail.get("sales", []))
    days = int(position.detail.get("holding_days") or most_days)
    if position.source == OWN and stop and last.low <= stop:
        return {"action": "EXIT", "why": "The price went through your stop loss. Check it at your broker."}
    if results and last.session_date <= results <= last.session_date + timedelta(days=facts.RESULTS_AVOID_DAYS):
        return {"action": "EXIT", "why": f"Results on {results:%d %b}: the price can jump past the stop."}
    if booked and len(bars) > 30:
        closes = [float(bar.close) for bar in bars]
        average, low = facts._ema(closes[-100:], 20), min(float(bar.low) for bar in bars[-11:-1])
        if close < average or close < low:
            return {"action": "EXIT", "why": "It closed below its 20-day average or its 10-day low."}
    if len(held) >= days:
        return {"action": "EXIT", "why": f"Held for {len(held)} trading days; the plan was at most {days}."}
    risk = entry - position.initial_stop if position.initial_stop else Decimal("0")
    if not booked and risk > 0 and position.open_quantity > 1 and max(b.high for b in held) >= entry + BOOK_AT * risk:
        return {"action": "BOOK", "why": "It has made twice the risk. Sell half and move the stop to your entry price."}
    return {"action": "HOLD", "why": "Nothing asks for a change."}


async def results_ahead(session: AsyncSession, tokens: Sequence[str], since: date) -> dict[str, date]:
    """The next results date the app knows for each share."""
    rows = await session.execute(
        select(CorporateEvent.instrument_token, func.min(CorporateEvent.ex_date))
        .where(
            CorporateEvent.event_type == "RESULTS",
            CorporateEvent.instrument_token.in_(tokens),
            CorporateEvent.ex_date >= since,
        )
        .group_by(CorporateEvent.instrument_token)
    )
    return dict(rows.all())


# --- the run -----------------------------------------------------------------------------


async def play(
    session: AsyncSession, day: date, recent: Mapping[str, list[CompletedCandle]] | None = None
) -> list[str]:
    """Play every session up to ``day`` on every open order and holding. The caller commits.

    Returns what happened, a line each, for the message.
    """
    await lock(session)
    orders, positions = await pending_orders(session), await open_positions(session)
    tokens = list({row.instrument_token for row in (*orders, *positions)})
    events: list[str] = []
    if not tokens:
        return events
    raw = await load_daily_many(session, tokens, from_date=day - LOOKBACK)
    confirmed = await confirmed_adjustments_many(session, tokens)
    results = await results_ahead(session, tokens, day)
    most_days = (await config.load(session)).max_holding_days
    for token in tokens:
        bars = history.with_recent(raw[token], (recent or {}).get(token, ()))
        bars = [bar for bar in bars if bar.session_date <= day]
        share = _Share(
            session,
            bars,
            {event.ex_date: event.price_factor for event in adjustments(bars, confirmed[token])},
            [order for order in orders if order.instrument_token == token],
            [position for position in positions if position.instrument_token == token],
        )
        await share.play()
        for order in share.orders:
            # No candle came for its last day (a halted share): it ends all the same.
            if order.status == PENDING and order.expires_on and order.expires_on < day:
                _end(order)
            if order.side == "BUY" and order.status in (EXPIRED, CANCELLED) and order.reason != YOU_CANCELLED:
                share.events.append(f"{order.symbol} was not bought. {order.reason}")
        restated = facts.adjust_all(bars, confirmed[token])
        for position in share.positions:
            if position.status == OPEN and bars:
                before = position.detail.get("advice") or {}
                advice = advise(position, restated, results.get(token), most_days)
                if advice["action"] != before.get("action") and advice["action"] in ADVISED:
                    share.events.append(f"{position.symbol}: {ADVISED[advice['action']]} {advice['why']}")
                position.detail = {
                    **position.detail,
                    "last": {"day": bars[-1].session_date.isoformat(), "close": float(bars[-1].close)},
                    "advice": advice,
                }
        events += share.events
    return events


async def settle(settings: Settings, now: datetime | None = None) -> date | None:
    """Play the sessions that have finished since the last run. Does nothing in market hours."""
    now = now or datetime.now(MARKET_TIMEZONE)
    async with SessionLocal() as session:
        orders, positions = await pending_orders(session), await open_positions(session)
        through = await played_through(session)
    tokens = list({row.instrument_token for row in (*orders, *positions)})
    if not tokens:
        return None
    try:
        day = await history.last_session(settings, now)
    except history.HistoryError:
        return None  # the day's prices are not final yet; a later run plays them
    done = all(row.detail["through"] >= day.isoformat() and "advice" in row.detail for row in positions)
    if through == day and done:
        return day
    recent, missing = await history.unstored(settings, tokens, day, now)
    async with SessionLocal() as session:
        events = await play(session, day, recent)
        if not missing:
            row = await session.get(ApplicationSetting, STATE_KEY)
            value = {"through": day.isoformat(), "at": datetime.now(UTC).isoformat()}
            if row is None:
                session.add(ApplicationSetting(key=STATE_KEY, value=value))
            else:
                row.value = value
        await session.commit()
    logger.info("manual_desk.paper_played", day=day.isoformat(), shares=len(tokens), missing=len(missing))
    if events:
        await notify.send(settings, notify.paper_text(events))
    return day
