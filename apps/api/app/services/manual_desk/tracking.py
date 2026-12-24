"""What became of every idea, taken or not, replayed from daily candles.

Stateless: each run replays an idea from the first session that opened after it was given, so a
late or corrected candle only needs another run. Where a daily candle cannot say
which came first the worse is assumed: a stop and a target on one day is a stop,
and a target on the day of a trigger or limit entry does not count.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CorporateEvent, ManualIdea
from app.services.manual_desk import facts, history, records
from app.services.market_calculations import CompletedCandle
from app.services.swing_backtest import CostModel
from app.services.swing_data import adjustments, confirmed_adjustments_many, load_daily_many

PENDING, ACTIVE, REFUSED = "PENDING", "ACTIVE", "REFUSED"
OPEN = (PENDING, ACTIVE)
VALID_WEEKDAYS = 5
OLD_PRICES = "Made from the prices of an earlier day, so it is not counted."


@dataclass(frozen=True)
class Outcome:
    status: str  # PENDING, ACTIVE, TARGET, STOP, TIME, EXPIRED
    reason: str
    entry_day: date | None = None
    entry_price: Decimal | None = None
    exit_day: date | None = None
    exit_price: Decimal | None = None
    r: Decimal | None = None


def valid_until(day: date) -> date:
    left = VALID_WEEKDAYS
    while left:
        day += timedelta(days=1)
        left -= day.weekday() < 5
    return day


def _fill(entry_type: str, entry: Decimal, bar: CompletedCandle) -> Decimal | None:
    if entry_type == "MARKET":
        return bar.open
    if entry_type == "TRIGGER":
        return max(entry, bar.open) if bar.high >= entry else None
    return min(entry, bar.open) if bar.low <= entry else None


def replay(
    entry_type: str,
    entry: Decimal,
    stop: Decimal,
    target: Decimal,
    quantity: int,
    until: date,
    holding_days: int,
    bars: Sequence[CompletedCandle],
    costs: CostModel | None = None,
) -> Outcome:
    """``bars`` are the sessions after the idea, in the idea's own share count, oldest first."""
    costs = costs or CostModel()
    filled: tuple[int, date, Decimal] | None = None

    def closed(status: str, reason: str, bar: CompletedCandle, price: Decimal) -> Outcome:
        _, day, paid = filled
        charges = costs.buy(paid * quantity) + costs.sell(price * quantity)
        r = ((price - paid) * quantity - charges) / ((paid - stop) * quantity)
        return Outcome(status, reason, day, paid, bar.session_date, price, r.quantize(Decimal("0.0001")))

    for i, bar in enumerate(bars):
        entry_day = filled is None
        if entry_day:
            if bar.session_date > until:
                return Outcome("EXPIRED", "The entry price was not reached in time.")
            price = _fill(entry_type, entry, bar)
            if price is None:
                continue
            if price <= stop or price >= target:
                return Outcome("EXPIRED", "It opened past the stop or the target, so it was not bought.")
            filled = (i, bar.session_date, price)
        if bar.low <= stop:
            return closed("STOP", "Stop reached.", bar, stop if entry_day else min(stop, bar.open))
        if bar.high >= target and (not entry_day or entry_type == "MARKET"):
            return closed("TARGET", "Target reached.", bar, target if entry_day else max(target, bar.open))
        if i - filled[0] + 1 >= holding_days:
            return closed("TIME", f"Closed after {holding_days} sessions.", bar, bar.close)
    if filled:
        return Outcome(ACTIVE, "Bought; neither the stop nor the target reached yet.", filled[1], filled[2])
    if bars and bars[-1].session_date >= until:
        return Outcome("EXPIRED", "The entry price was not reached in time.")
    return Outcome(PENDING, "Waiting for the entry price.")


def follow(
    idea: ManualIdea,
    bars: Sequence[CompletedCandle],
    confirmed: Sequence[CorporateEvent],
    *,
    entry: Decimal,
    stop: Decimal,
    target: Decimal,
    quantity: int,
) -> tuple[Outcome, Decimal, Decimal | None]:
    """Replay a plan given with ``idea``, on its own share or another's, over ``bars`` as stored.

    Returns the outcome, the split factor since the idea and the last close.
    """
    factor = Decimal("1")
    for event in adjustments(bars, confirmed):
        if bars and idea.session_date < event.ex_date <= bars[-1].session_date:
            factor *= event.price_factor
    later = [bar for bar in facts.adjust_all(list(bars), confirmed) if bar.session_date > idea.session_date]
    # A session that had opened when the idea was given could not have been traded on it.
    after = [bar for bar in later if bar.opened_at > idea.created_at]
    last = after[-1].close if after else None
    if any(bar.closed_at <= idea.created_at for bar in later):
        return Outcome("EXPIRED", OLD_PRICES), factor, last
    outcome = replay(
        idea.entry_type,
        entry / factor,
        stop / factor,
        target / factor,
        max(1, int(quantity * factor)),
        idea.valid_until,
        int(idea.detail.get("holding_days", 15)),
        after,
    )
    return outcome, factor, last


async def update(session: AsyncSession, recent: Mapping[str, list[CompletedCandle]] | None = None) -> int:
    """Replay every open buy idea. The caller commits. ``recent`` is ``history.recent_candles``."""
    await records.lock(session)  # the morning check writes to the same rows
    query = select(ManualIdea).where(ManualIdea.list_name == "BUY", ManualIdea.status.in_(OPEN))
    ideas = (await session.scalars(query.execution_options(populate_existing=True))).all()
    if not ideas:
        return 0
    tokens = list({idea.instrument_token for idea in ideas})
    # One session of overlap, so a split on the first day after an idea is seen.
    raw = await load_daily_many(session, tokens, from_date=min(idea.session_date for idea in ideas))
    confirmed = await confirmed_adjustments_many(session, tokens)
    for idea in ideas:
        bars = history.with_recent(raw[idea.instrument_token], (recent or {}).get(idea.instrument_token, ()))
        detail = dict(idea.detail or {})
        outcome, factor, last = follow(
            idea,
            bars,
            confirmed[idea.instrument_token],
            entry=idea.entry_price,
            stop=idea.stop_price,
            target=idea.target_price,
            quantity=int(detail.get("quantity", 1)),
        )
        idea.status, idea.outcome_r = outcome.status, outcome.r
        detail["outcome"] = {
            "reason": outcome.reason,
            "split_factor": float(factor),
            "entry_day": outcome.entry_day and outcome.entry_day.isoformat(),
            "entry_price": outcome.entry_price and round(float(outcome.entry_price), 2),
            "exit_day": outcome.exit_day and outcome.exit_day.isoformat(),
            "exit_price": outcome.exit_price and round(float(outcome.exit_price), 2),
            "last_close": last and round(float(last), 2),
        }
        idea.detail = detail
    return len(ideas)
