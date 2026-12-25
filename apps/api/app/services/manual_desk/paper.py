"""The Manual Desk's paper orders and holdings, played on daily candles.

PAPER ONLY. An order here is a row in ``manual_orders``; nothing reads it but
this file and the screen. An entry exists only because a person approved it.

Sessions are played one at a time across every share. In each, holdings are sold
first and then waiting orders are bought, oldest first, against the money as it
stood before that session: nothing sold in a session pays for a purchase in it.
A waiting order is bought only if everything known before the open still allows
it; otherwise it is HELD, which is final.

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
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.models import ApplicationSetting, ManualBrief, ManualFill, ManualIdea, ManualOrder, ManualPosition
from app.db.session import SessionLocal
from app.services.manual_desk import config, facts, history, notify, records, rules, tracking, universe
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from app.services.swing_backtest import CostModel
from app.services.swing_data import adjustments, confirmed_adjustments_many, load_daily_many
from app.services.trading_calendar import TradingCalendar, runtime_calendar

logger = structlog.get_logger("manual_desk.paper")

STATE_KEY = "manual_desk_paper"
PENDING, FILLED, CANCELLED, EXPIRED, HELD = "PENDING", "FILLED", "CANCELLED", "EXPIRED", "HELD"
OPEN, CLOSED = "OPEN", "CLOSED"
PAPER, OWN = "PAPER", "OWN"
ENTRY, BOOK, EXIT, STOP, TARGET = "ENTRY", "BOOK", "EXIT", "STOP", "TARGET"
LOOKBACK = timedelta(days=400)
BOOK_AT = 2  # times the risk
YOU_CANCELLED = "You cancelled it."
ADVISED = {BOOK: "consider booking half.", EXIT: "consider selling."}
COSTS = CostModel()


MIN_BARS = 63  # what facts.measure needs
lock = records.lock


def order_price(order: ManualOrder) -> Decimal | None:
    return order.trigger_price or order.limit_price


async def stance(
    session: AsyncSession, today: date, calendar: TradingCalendar, before: datetime | None = None
) -> tuple[str, str, str | None]:
    """The measured market state of the last analysis, and the regime the risk rule takes from it.

    Without an analysis of the last three trading days the weakest is assumed.
    """
    since = rules.sessions_back(calendar, today, rules.STANCE_SESSIONS)
    query = select(ManualBrief).where(ManualBrief.kind.in_(("DAILY", "WEEKLY")), ManualBrief.session_date >= since)
    if before:
        query = query.where(ManualBrief.started_at < before)
    for brief in (await session.scalars(query.order_by(ManualBrief.started_at.desc()).limit(10))).all():
        market = (brief.facts or {}).get("market") or {}
        if (found := market.get("stance")) in ("STRONG", "RANGE", "WEAK"):
            return found, rules.regime(market), None
    note = f"No analysis in the last {rules.STANCE_SESSIONS} trading days, so the market is treated as weak."
    return "WEAK", "WEAK", note


def invested_limit(desk: config.ManualDeskSettings, market: str) -> Decimal:
    percent = {
        "STRONG": desk.invested_strong_percent,
        "RANGE": desk.invested_range_percent,
        "WEAK": desk.invested_weak_percent,
    }[market]
    return Decimal(str(desk.capital)) * Decimal(str(percent)) / 100


def edited_order(idea: ManualIdea, order_id: UUID) -> bool:
    """The order was not placed on the AI's own numbers."""
    ticket = (idea.detail or {}).get("ticket") or {}
    return ticket.get("order_id") == str(order_id) and bool(ticket.get("edited"))


async def superseded(session: AsyncSession, idea: ManualIdea, before: datetime | None = None) -> bool:
    """A later analysis gave a new idea for the same share."""
    query = select(ManualIdea.id).where(
        ManualIdea.instrument_token == idea.instrument_token,
        ManualIdea.list_name == "BUY",
        ManualIdea.status != tracking.REFUSED,
        ManualIdea.created_at > idea.created_at,  # ideas of one analysis share their moment
    )
    if before:
        query = query.where(ManualIdea.created_at < before)
    return await session.scalar(query.limit(1)) is not None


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
    confirmed: list
    orders: list[ManualOrder]
    positions: list[ManualPosition]
    events: list[str] = field(default_factory=list)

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

    async def _buy(self, order: ManualOrder, bar: CompletedCandle, price: Decimal) -> None:
        day = bar.session_date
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
            detail={
                "through": day.isoformat(),
                "holding_days": idea.detail.get("holding_days") if idea else None,
                "edited": bool(idea and edited_order(idea, order.id)),
            },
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


# --- the run -----------------------------------------------------------------------------


def _hold_order(order: ManualOrder, reason: str) -> None:
    order.status, order.reason = (CANCELLED, order.reason) if order.reason == YOU_CANCELLED else (HELD, reason[:200])


@dataclass
class _Gate:
    """What was known before one session opened."""

    day: date
    opens: datetime
    stale: list[str]
    checked: set[str] | None  # the symbols the morning check answered for; None when it was not completed
    drops: dict[str, dict]
    watched: set[str]
    results: records.ResultsDates
    results_until: date
    previous: date | None


async def _gate(session: AsyncSession, calendar: TradingCalendar, day: date) -> _Gate:
    opening = calendar.session_for(day)
    opens = datetime.combine(day, opening.regular_open if opening else time(9, 15), tzinfo=MARKET_TIMEZONE)
    morning = await session.scalar(
        select(ManualBrief)
        .where(
            ManualBrief.kind == "MORNING",
            ManualBrief.session_date == day,
            ManualBrief.status == "DONE",
            ManualBrief.finished_at < opens,
        )
        .order_by(ManualBrief.finished_at.desc())
        .limit(1)
    )
    checked = None
    if morning is not None:
        verdicts = (morning.result or {}).get("verdicts", [])
        checked = {row["symbol"] for row in verdicts if row["verdict"] != "NOT_CHECKED"}
    listed = await records.surveillance(session, opens)
    return _Gate(
        day=day,
        opens=opens,
        stale=rules.stale_sources(await records.latest_reads(session, opens), calendar, opens),
        checked=checked,
        drops=await records.unresolved_drops(session, opens),
        watched=set(listed.detail.get("shares", {})) if listed else set(),
        results=await records.results_dates(session, day, opens),
        results_until=rules.results_block_until(calendar, day - timedelta(days=1)),
        previous=rules.previous_session(calendar, day),
    )


async def _snapshot(session: AsyncSession, day: date) -> tuple[list[rules.Line], float]:
    """The money in use and the month's result as the last session before ``day`` left them.

    Worked back from each holding's sales, so it is the same whether the sales of
    ``day`` have been played yet or not.
    """
    rows = await session.scalars(
        select(ManualPosition).where(
            ManualPosition.source == PAPER,
            (ManualPosition.status == OPEN) | (ManualPosition.exit_date >= day.replace(day=1)),
        )
    )
    lines: list[rules.Line] = []
    month = 0.0
    first, this = day.replace(day=1).isoformat(), day.isoformat()
    for row in rows.all():
        sales = row.detail.get("sales", [])
        month += sum(sale["net"] for sale in sales if first <= sale["day"] < this)
        quantity = row.open_quantity + sum(sale["quantity"] for sale in sales if sale["day"] >= this)
        if quantity and row.entry_date <= day:
            risk = max(Decimal("0"), row.entry_price - (row.stop_price or Decimal("0")))
            lines.append((row.instrument_token, row.sector, row.entry_price * quantity, risk * quantity))
    return lines, month


def _line(order: ManualOrder, price: Decimal) -> rules.Line:
    sector = universe.describe(order.instrument_token, order.symbol).sector
    return (order.instrument_token, sector, price * order.quantity, (price - order.stop_price) * order.quantity)


async def _decide(
    session: AsyncSession,
    desk: config.ManualDeskSettings,
    share: _Share,
    order: ManualOrder,
    bar: CompletedCandle,
    gate: _Gate,
    lines: list[rules.Line],
    month: float,
    limit: Decimal,
    market: str,
) -> Decimal | None:
    """The price one waiting order is bought at in this session, or None; an order that may not be is marked.

    Only the opening price and the price it would be bought at are judged. The
    day's high and low say whether its price was reached and nothing else.
    """
    day = gate.day
    placed = order.submitted_at.astimezone(MARKET_TIMEZONE).date()
    if any(placed < ex_date <= day for ex_date in share.splits):
        order.status, order.reason = CANCELLED, "A split or bonus changed the share's price. Place it again."
        return None
    known = facts.adjust_all([row for row in share.bars if row.session_date <= day], share.confirmed)
    before = known[:-1]
    if len(before) <= MIN_BARS:
        _hold_order(order, "There is too little price history to judge it.")
        return None
    if before[-1].session_date < gate.previous:
        _hold_order(order, "The price of the session before is missing.")
        return None
    measured = facts.measure(before[-260:])
    close, atr = before[-1].close, Decimal(str(measured["atr"]))
    approved = order_price(order) or close
    if found := rules.opening_gate(bar.open, close, atr, order.stop_price):
        action, reason = found
        if action == rules.CANCEL:
            order.status, order.reason = CANCELLED, reason
        else:
            _hold_order(order, reason)
        return None
    price = tracking._fill(order.order_type, approved, bar)
    if price is None:
        if day == order.expires_on:
            _end(order)
        return None
    if order.target_price and price >= order.target_price:
        order.status, order.reason = CANCELLED, "It opened past the stop or the target, so it was not bought."
        return None

    reasons = list(gate.stale)
    if gate.checked is None:
        reasons.append("The morning check was not completed before the open.")
    elif order.symbol not in gate.checked:
        reasons.append("The morning check did not cover it.")
    if order.instrument_token in gate.drops:
        reasons.append("The morning check said DROP and it has not been resolved.")
    if order.instrument_token in gate.watched:
        reasons.append("It is on NSE's ASM, GSM or ESM list.")
    due = gate.results.next(order.instrument_token, order.symbol)
    if due and due <= gate.results_until:
        reasons.append(f"Results on {due:%d %b}.")
    idea = order.idea_id and await session.get(ManualIdea, order.idea_id)
    if idea and await superseded(session, idea, gate.opens):
        reasons.append("A newer idea replaces the one it was placed from.")
    if reason := rules.slipped(approved, price, atr):
        reasons.append(reason)
    reasons += rules.quality(price, atr, order.stop_price, order.target_price, order.quantity)
    sector = universe.describe(order.instrument_token, order.symbol).sector
    reasons += rules.limit_checks(
        desk,
        lines,
        month,
        limit,
        order.instrument_token,
        order.symbol,
        sector,
        price,
        order.stop_price,
        order.quantity,
        measured["turnover_crore"],
        market,
    )[1]
    if reasons:
        _hold_order(order, " ".join(reasons))
        return None
    return price


async def _entries(
    session: AsyncSession,
    desk: config.ManualDeskSettings,
    calendar: TradingCalendar,
    shares: Mapping[str, _Share],
    waiting: Sequence[ManualOrder],
    day: date,
    last: bool,
) -> bool:
    """Buy what may be bought in one session. False when a price is still to come, so nothing was decided."""
    gate = await _gate(session, calendar, day)
    due = []
    for order in waiting:
        if order.status != PENDING or order.submitted_at >= gate.opens:
            continue
        if order.expires_on and day > order.expires_on:
            _end(order)
            continue
        due.append(order)
    if not due:
        return True
    bars = {token: bar for token, share in shares.items() for bar in share.bars if bar.session_date == day}
    if last and any(order.instrument_token not in bars for order in due):
        return False
    lines, month = await _snapshot(session, day)
    # The month's loss stop ends every waiting purchase, whether or not its price is reached.
    loss_stop = Decimal(str(desk.capital)) * Decimal(str(desk.monthly_loss_stop_percent)) / 100
    if Decimal(str(month)) <= -loss_stop:
        for order in due:
            if order.reason != YOU_CANCELLED:
                order.reason = "This month's loss stop was reached, so it was cancelled."
            order.status = CANCELLED
        return True
    kind, market, _ = await stance(session, day, calendar, gate.opens)
    limit = invested_limit(desk, kind)
    reserved: list[rules.Line] = []  # older orders that go on waiting keep their room
    for order in sorted(due, key=lambda row: (row.submitted_at, str(row.id))):
        bar = bars.get(order.instrument_token)
        if bar is None:
            _hold_order(order, "No price came for that day.")
            continue
        if await session.scalar(select(ManualFill.id).where(ManualFill.order_id == order.id).limit(1)):
            continue
        share = shares[order.instrument_token]
        price = await _decide(session, desk, share, order, bar, gate, lines + reserved, month, limit, market)
        if price is not None:
            await share._buy(order, bar, price)
            lines.append(_line(order, price))
        elif order.status == PENDING:
            reserved.append(_line(order, order_price(order) or bar.open))
    return True


async def play(
    session: AsyncSession,
    day: date,
    recent: Mapping[str, list[CompletedCandle]] | None = None,
    calendar: TradingCalendar | None = None,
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
    if calendar is None:
        calendar = await runtime_calendar(get_settings())
    raw = await load_daily_many(session, tokens, from_date=day - LOOKBACK)
    confirmed = await confirmed_adjustments_many(session, tokens)
    results = await records.results_dates(session, day)
    desk = await config.load(session)
    state = await session.get(ApplicationSetting, STATE_KEY)
    done = state and state.value.get("entries_through")
    entered = date.fromisoformat(done) if done else date.min

    shares: dict[str, _Share] = {}
    for token in tokens:
        bars = history.with_recent(raw[token], (recent or {}).get(token, ()))
        bars = [bar for bar in bars if bar.session_date <= day]
        shares[token] = _Share(
            session,
            bars,
            {event.ex_date: event.price_factor for event in adjustments(bars, confirmed[token])},
            confirmed[token],
            [order for order in orders if order.instrument_token == token],
            [position for position in positions if position.instrument_token == token],
            events,
        )
    waiting = [order for order in orders if order.side == "BUY"]
    first = min((order.submitted_at.astimezone(MARKET_TIMEZONE).date() for order in waiting), default=day)
    first = min([first, *(date.fromisoformat(row.detail["through"]) for row in positions)])
    sessions = sorted({bar.session_date for share in shares.values() for bar in share.bars})
    allocate = True
    for current in (row for row in sessions if row >= first):
        for share in shares.values():
            bar = next((row for row in share.bars if row.session_date == current), None)
            if bar is None:
                continue
            for position in list(share.positions):
                if position.status == OPEN and current > date.fromisoformat(position.detail["through"]):
                    await share._hold(position, bar)
        if allocate and current > entered:
            if await _entries(session, desk, calendar, shares, waiting, current, current == day):
                entered = current
            else:
                allocate = False  # a later session must not be bought before this one is

    for token, share in shares.items():
        closed = {position.id for position in share.positions if position.status == CLOSED}
        for order in share.orders:
            if order.status == PENDING and order.position_id in closed:
                order.status, order.reason = CANCELLED, "The holding was already closed."
            # No candle came for its last day (a halted share): it ends all the same.
            if order.status == PENDING and order.expires_on and order.expires_on < day:
                _end(order)
            if order.side == "BUY" and order.reason != YOU_CANCELLED:
                if order.status in (EXPIRED, CANCELLED):
                    events.append(f"{order.symbol} was not bought. {order.reason}")
                elif order.status == HELD:
                    events.append(f"{order.symbol}: the order is held. {order.reason}")
        restated = facts.adjust_all(share.bars, confirmed[token])
        for position in share.positions:
            if position.status == OPEN and share.bars:
                before = position.detail.get("advice") or {}
                advice = advise(position, restated, results.next(token, position.symbol), desk.max_holding_days)
                if advice["action"] != before.get("action") and advice["action"] in ADVISED:
                    events.append(f"{position.symbol}: {ADVISED[advice['action']]} {advice['why']}")
                position.detail = {
                    **position.detail,
                    "last": {"day": share.bars[-1].session_date.isoformat(), "close": float(share.bars[-1].close)},
                    "advice": advice,
                }
    if entered != date.min:
        value = {**(state.value if state else {}), "entries_through": entered.isoformat()}
        if state is None:
            session.add(ApplicationSetting(key=STATE_KEY, value=value))
        else:
            state.value = value
    return events


RECHECK = timedelta(days=10)
CLOSE_ENOUGH = Decimal("0.005")  # half a percent: more than a rounding difference


async def reconcile(session: AsyncSession, today: date) -> list[str]:
    """Compare recent paper fills with the official daily candles now stored. The caller commits.

    A fill made on an evening's provisional candle is never rewritten: a difference
    is noted on the holding for a person to judge, and said once.
    """
    await lock(session)
    since = today - RECHECK
    query = select(ManualPosition).where(
        ManualPosition.source == PAPER,
        (ManualPosition.status == OPEN) | (ManualPosition.exit_date >= since),
    )
    positions = list((await session.scalars(query)).all())
    if not positions:
        return []
    fills = (
        await session.execute(
            select(ManualFill, ManualOrder)
            .join(ManualOrder, ManualOrder.id == ManualFill.order_id)
            .where(ManualFill.position_id.in_([row.id for row in positions]), ManualFill.session_date >= since)
        )
    ).all()
    tokens = list({row.instrument_token for row in positions})
    stored = await load_daily_many(session, tokens, from_date=since)
    confirmed = await confirmed_adjustments_many(session, tokens)
    events: list[str] = []
    for position in positions:
        # After a split or bonus the two are in different share counts and cannot be compared.
        if adjustments(stored[position.instrument_token], confirmed[position.instrument_token]):
            continue
        official = {bar.session_date: bar for bar in stored[position.instrument_token]}
        found: dict[str, str] = {}
        for fill, order in fills:
            bar = official.get(fill.session_date)
            if fill.position_id != position.id or bar is None:
                continue
            day, slack = fill.session_date, fill.price * CLOSE_ENOUGH
            side = "Bought" if order.side == "BUY" else "Sold"
            if not bar.low - slack <= fill.price <= bar.high + slack:
                found[str(fill.id)] = (
                    f"{side} at {fill.price:,.2f} on {day:%d %b}; the official day ran {bar.low:,.2f} "
                    f"to {bar.high:,.2f}."
                )
            elif order.side == "BUY" and order.order_type == "MARKET" and abs(fill.price - bar.open) > slack:
                found[str(fill.id)] = (
                    f"Bought at {fill.price:,.2f} on {day:%d %b}; the official opening price was {bar.open:,.2f}."
                )
        if position.status == OPEN:
            through = date.fromisoformat(position.detail["through"])
            for day, bar in sorted(official.items()):
                if not position.entry_date <= day <= through:
                    continue
                stop = _levels(position, bar.opened_at)[0]
                if stop and bar.low <= stop:
                    found[f"stop:{day}"] = f"The official low of {day:%d %b} reached the stop, but it was not sold."
        noted = position.detail.get("eod_flags", {})
        if new := {key: text for key, text in found.items() if key not in noted}:
            position.detail = {**position.detail, "eod_flags": {**noted, **new}}
            events += [f"{position.symbol}: check this against the official prices. {text}" for text in new.values()]
    return events


async def settle(settings: Settings, now: datetime | None = None) -> date | None:
    """Play the sessions that have finished since the last run. Does nothing in market hours."""
    now = now or datetime.now(MARKET_TIMEZONE)
    async with SessionLocal() as session:
        differences = await reconcile(session, now.date())
        await session.commit()
    if differences:
        await notify.send(settings, notify.paper_text(differences))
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
        events = await play(session, day, recent, await runtime_calendar(settings))
        if not missing:
            row = await session.get(ApplicationSetting, STATE_KEY)
            value = {**(row.value if row else {}), "through": day.isoformat(), "at": datetime.now(UTC).isoformat()}
            if row is None:
                session.add(ApplicationSetting(key=STATE_KEY, value=value))
            else:
                row.value = value
        await session.commit()
    logger.info("manual_desk.paper_played", day=day.isoformat(), shares=len(tokens), missing=len(missing))
    if events:
        await notify.send(settings, notify.paper_text(events))
    return day
