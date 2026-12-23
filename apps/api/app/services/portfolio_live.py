"""The monthly portfolio desk with real money: a plan, the operator's Approve, then orders.

Design approved by Shamseer on 3 December 2026. The rule is the paper desk's
(``portfolio_desk``, V1 Momentum 20 by default); this module only turns its
monthly rebalance into live DELIVERY orders, under these rules:

* **Plan at 9:00 AM** on the month's plan day: its first trading day on or after
  ``plan_from_day`` (1 = the first trading day of the month), from the stored
  closes of the signal day, the session before the plan day.
  Shown on the Portfolio screen and announced on Telegram.
* **Nothing is sent until the operator presses Approve** on that exact plan.
  A plan not approved by 2:45 PM expires and a fresh one is proposed the next
  trading day (up to ``MAX_ATTEMPTS`` days). Reject skips the month.
* **From 9:30 AM: sells first, then buys**, as DELIVERY LIMIT orders at the
  last close +/- the band. Buys wait until no sell is still working.
* **3:00 PM: anything unfilled is cancelled.** What did fill is booked; the
  next trading day's plan is computed from the new holdings, so the remainder
  is shown again for approval rather than sent on yesterday's approval.
* **Sells only the desk's own shares** (its lots, not the account's), and only
  if the broker's holdings show at least that many. Each order is at most 10%
  of the desk's capital. A buy is never sent beyond the desk's cash.
* **The desk's own breaker:** 15% below its peak value is an alert; 40% (V1) or
  25% (V2) stops buys. Sells continue. There are no stop orders on this desk.

Every order goes through ``submit_live_order``: the emergency stop, the
administrator's activation, reconciliation and broker margin all still apply.
The live risk gate admits a swing-desk order only when it matches a line of
today's approved plan that is being sent at that moment (``plan_line_check``).

State lives in ``application_settings`` (settings, book, current plan), so no
migration was needed. Plans are also written to the audit log as they change.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_FLOOR, Decimal
from html import escape
from typing import Any
from uuid import uuid4

import structlog
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.db.models import ApplicationSetting, AuditLog, CorporateEvent, LiveOrderSubmission
from app.services import portfolio_desk as pd
from app.services.broker_adapter import BUY, DELIVERY, LIMIT, SELL, TERMINAL_STATUSES
from app.services.code_changes import change_for
from app.services.desks import SWING_DESK
from app.services.price_ticks import round_to_tick

logger = structlog.get_logger("portfolio_live")

SETTINGS_KEY = "portfolio_live"
BOOK_KEY = "portfolio_live_book"
PLAN_KEY = "portfolio_live_plan"
DESK_LOCK = 0x51D7A001  # pg advisory lock: one change to the book or plan at a time

PLAN_AT = time(9, 0)
LAST_PLAN_AT = time(14, 0)
SEND_FROM = time(9, 30)
SEND_UNTIL = time(14, 45)
CANCEL_AT = time(15, 0)
MAX_ATTEMPTS = 5  # trading days a month's rebalance is proposed before it is skipped
ORDER_CAP = Decimal("0.10")  # of the desk's current NAV/capital, per order
ALERT_DRAWDOWN = Decimal("0.15")
HALT_BUYS_DRAWDOWN = {
    "V1_MOM20": Decimal("0.40"),
    "V2_MOMLV20": Decimal("0.25"),
    "V3_SHARPE_MOM20": Decimal("0.35"),
    "V4_COMPACT_MOMLV12": Decimal("0.25"),
}
PAISA = Decimal("0.01")

PROPOSED, APPROVED, SENDING, CLOSING, CLOSED, REJECTED, EXPIRED = (
    "PROPOSED",
    "APPROVED",
    "SENDING",
    "CLOSING",
    "CLOSED",
    "REJECTED",
    "EXPIRED",
)
ACTIVE = (APPROVED, SENDING)
# Line states. SENDING is the instant between writing the line down and the
# broker's answer; it is the only state the risk gate admits.
L_PENDING, L_SENDING, L_SENT, L_REFUSED, L_SKIPPED, L_DONE = (
    "PENDING",
    "SENDING",
    "SENT",
    "REFUSED",
    "SKIPPED",
    "DONE",
)


class PortfolioLiveSettings(BaseModel):
    """Settings > Portfolio desk > Live. Off by default.

    ``mode`` MANUAL (5 Dec 2026): the app plans and reads fills; Shamseer places
    the orders himself (``portfolio_manual``). APPROVE_AND_SEND is the 3 Dec flow.
    ``broker`` ZERODHA is read-only, so it is allowed only with MANUAL; ROUTED
    sends through the Portfolio desk broker setting, as before.
    """

    enabled: bool = False
    variant: str = "V1_MOM20"
    capital: float = Field(default=500_000, ge=10_000, le=100_000_000)
    limit_band_percent: float = Field(default=0.5, ge=0.1, le=2.0)
    mode: str = "MANUAL"
    broker: str = "ZERODHA"
    monthly_sip: float = Field(default=100_000, ge=0, le=10_000_000)
    tax_regime: str = "NRI_TDS"
    # The month's plan is made on the first trading day on or after this day of
    # the month (18 Dec 2026: Shamseer's salary arrives on the 10th). 1 = the
    # first trading day of the month, as before. Up to 20, so the five attempt
    # days still fit in the month.
    plan_from_day: int = Field(default=1, ge=1, le=20)

    @field_validator("variant")
    @classmethod
    def known_variant(cls, value: str) -> str:
        if value not in pd.VARIANTS:
            raise ValueError(f"Unknown portfolio rule: {value}")
        return value

    @field_validator("mode")
    @classmethod
    def known_mode(cls, value: str) -> str:
        if value not in ("MANUAL", "APPROVE_AND_SEND"):
            raise ValueError("Mode must be MANUAL or APPROVE_AND_SEND.")
        return value

    @field_validator("broker")
    @classmethod
    def known_broker(cls, value: str) -> str:
        if value not in ("ZERODHA", "ROUTED"):
            raise ValueError("Broker must be ZERODHA or ROUTED.")
        return value

    @field_validator("tax_regime")
    @classmethod
    def known_regime(cls, value: str) -> str:
        if value not in ("RESIDENT", "NRI_TDS"):
            raise ValueError("Tax regime must be RESIDENT or NRI_TDS.")
        return value

    @model_validator(mode="after")
    def zerodha_is_read_only(self) -> PortfolioLiveSettings:
        if self.broker == "ZERODHA" and self.mode != "MANUAL":
            raise ValueError("Zerodha is connected read-only: Approve & send through Zerodha is not built yet.")
        return self


# ---------------------------------------------------------------- storage


async def _get(session: AsyncSession, key: str) -> dict | None:
    row = await session.get(ApplicationSetting, key)
    return copy.deepcopy(row.value) if row and isinstance(row.value, dict) else None


async def _put(session: AsyncSession, key: str, value: dict) -> None:
    row = await session.get(ApplicationSetting, key)
    if row is None:
        session.add(ApplicationSetting(key=key, value=copy.deepcopy(value)))
        # A second write in the same transaction must find this row, not add another.
        await session.flush()
    else:
        row.value = copy.deepcopy(value)
        flag_modified(row, "value")


async def lock_desk(session: AsyncSession) -> None:
    """Hold the desk until this transaction ends, and re-read its rows.

    The plan and the book are whole JSON values. Without this, a fill reading
    that started before a Confirm and saved after it would put the old plan back
    (nothing booked yet), and the next Confirm would book the same shares twice.
    """
    await session.flush()
    await session.execute(select(func.pg_advisory_xact_lock(DESK_LOCK)))
    for key in (SETTINGS_KEY, BOOK_KEY, PLAN_KEY):
        await session.get(ApplicationSetting, key, populate_existing=True)


async def live_settings(session: AsyncSession) -> PortfolioLiveSettings:
    return PortfolioLiveSettings.model_validate(await _get(session, SETTINGS_KEY) or {})


async def current_plan(session: AsyncSession) -> dict | None:
    return await _get(session, PLAN_KEY)


async def save_plan(session: AsyncSession, plan: dict, event: str | None = None, user_id=None) -> None:  # noqa: ANN001
    await _put(session, PLAN_KEY, plan)
    if event:
        session.add(
            AuditLog(
                user_id=user_id,
                event_type=f"portfolio_live.{event}",
                metadata_json={"plan_id": plan["id"], "status": plan["status"], "lines": plan["lines"]},
            )
        )


def new_book(capital: Decimal, today: date) -> dict:
    return {
        "started_on": today.isoformat(),
        "contributed": str(capital),
        "cash": str(capital),
        "peak_value": str(capital),
        "lots": [],  # {token, symbol, quantity, buy_date, price}
        "months": {},  # "YYYY-MM" -> {"attempts": n, "done": "FILLED" | "SKIPPED" | "GAVE_UP"}
    }


def book_unused(book_value: dict) -> bool:
    """The empty book made the moment the desk is switched on: no share, plan, month or cash entry yet."""
    fresh = new_book(Decimal(str(book_value["contributed"])), date.fromisoformat(book_value["started_on"]))
    return book_value == fresh


async def book(session: AsyncSession) -> dict | None:
    """The desk's book, with every lot under its share's current code."""
    from app.services.trade_counter import current_session_date

    value = await _get(session, BOOK_KEY)
    if value and value.get("lots"):
        plan = await current_plan(session)
        # Fills of a plan still open are booked by the code its lines were written with.
        busy = (
            {line["token"] for line in plan["lines"]}
            if plan and plan["status"] not in (CLOSED, REJECTED, EXPIRED)
            else set()
        )
        apply_code_changes(value, current_session_date(), busy)
    return value


def apply_code_changes(book_value: dict, today: date, busy: set[str] = frozenset()) -> None:
    """Move lots held under a share's old code to its new one, in the new share count.

    Safe to repeat: a moved lot no longer has the old code. Kept in
    ``code_change_notes`` until the next plan shows it.
    """
    applied = set(book_value.get("applied_corporate_events", []))
    for lot in book_value["lots"]:
        change = change_for(lot["token"], today)
        if change is None or lot["token"] in busy:
            continue
        day = change.ex_date.isoformat()
        kinds = ("SPLIT", "BONUS")
        counted = any(f"{change.old_token}:{day}:{kind}" in applied for kind in kinds)
        if not counted and lot["buy_date"] < day:
            quantity = change.shares(int(lot["quantity"]))
            if quantity <= 0:
                continue
            lot["quantity"] = quantity
            lot["price"] = str((Decimal(str(lot["price"])) / change.price_factor).quantize(PAISA))
        lot["token"] = change.new_token
        # The same split recorded as an event on the new code must not count twice.
        applied |= {f"{change.new_token}:{day}:{kind}" for kind in kinds}
        book_value["applied_corporate_events"] = sorted(applied)
        notes = book_value.setdefault("code_change_notes", [])
        if change.note() not in notes:
            notes.append(change.note())


def holdings(lots: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for lot in lots:
        out[lot["token"]] = out.get(lot["token"], 0) + int(lot["quantity"])
    return out


def apply_split_adjustments(book_value: dict, confirmed_events: list[Any], up_to: date) -> list[str]:
    """Idempotently restate live lots for confirmed SPLIT/BONUS events with ex_date <= up_to.

    Multiplies lot quantity by ``price_factor`` and divides lot cost price by
    ``price_factor`` for lots purchased strictly before ``ex_date``, so live
    holdings, broker reconciliation, valuation, and FIFO tax stay accurate after
    corporate actions (e.g. a 1:1 bonus or 2:1 split).
    """
    applied_keys: set[str] = set(book_value.setdefault("applied_corporate_events", []))
    notes: list[str] = []
    lots = book_value.get("lots") or []
    ordered = sorted(confirmed_events, key=lambda ev: (ev.ex_date, str(getattr(ev, "id", ""))))
    for ev in ordered:
        if getattr(ev, "event_type", "") not in {"SPLIT", "BONUS"}:
            continue
        if not getattr(ev, "confirmed", False) or ev.ex_date > up_to:
            continue
        raw_factor = getattr(ev, "price_factor", None)
        if raw_factor is None:
            continue
        factor = Decimal(str(raw_factor))
        if factor <= 0 or factor == Decimal("1"):
            continue
        ev_key = f"{ev.instrument_token}:{ev.ex_date.isoformat()}:{ev.event_type}"
        if ev_key in applied_keys:
            continue
        touched = 0
        for lot in lots:
            if lot["token"] != ev.instrument_token:
                continue
            if date.fromisoformat(lot["buy_date"]) >= ev.ex_date:
                continue
            old_qty = int(lot["quantity"])
            new_qty = int((Decimal(old_qty) * factor).to_integral_value(rounding=ROUND_FLOOR))
            if new_qty <= 0:
                continue
            old_px = Decimal(str(lot["price"]))
            lot["quantity"] = new_qty
            lot["price"] = str((old_px / factor).quantize(PAISA))
            touched += 1
        applied_keys.add(ev_key)
        if touched:
            sym = getattr(ev, "symbol", ev.instrument_token)
            notes.append(f"Adjusted {touched} live lot(s) of {sym} for {ev.event_type} ({factor}x on {ev.ex_date}).")
    book_value["applied_corporate_events"] = sorted(applied_keys)
    return notes


def month_key(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


# ---------------------------------------------------------------- the plan (pure)


@dataclass(frozen=True)
class PlanInputs:
    variant: str
    ranking: list[pd.Score]
    lots: list[dict]
    refs: dict[str, Decimal]  # last stored close, the price the limits are set from
    signal_closes: dict[str, Decimal]
    symbols: dict[str, str]
    cash: Decimal
    capital: Decimal
    peak_value: Decimal
    band: Decimal  # fraction, 0.005 = 0.5%
    broker_holdings: dict[str, int]
    # Fraction of the day's sale value not usable for buys the same day
    # (Zerodha frees 75% of an NRI sale on the day, the rest by T+2). 0 for a resident.
    sale_reserve: Decimal = Decimal("0")
    # Sale money from an earlier day the broker still holds (T+2 not reached).
    held_back: Decimal = Decimal("0")
    # Optional per-token NSE tick sizes so limit prices land on the exchange grid.
    ticks: dict[str, Decimal] | None = None


def _floor(x: Decimal) -> int:
    return int(x.to_integral_value(rounding=ROUND_FLOOR))


def build_plan(inputs: PlanInputs, costs) -> dict:  # noqa: ANN001 - swing_backtest.CostModel
    """The day's lines from the rule. Pure: everything it reads is in ``inputs``."""
    warnings: list[str] = []
    held = holdings(inputs.lots)

    # A held share with no price would count as worth nothing: a false loss, and
    # room to buy the same share again under a new code.
    unpriced = sorted({lot["symbol"] for lot in inputs.lots if lot["token"] not in inputs.refs})
    if unpriced:
        return {
            "refused": f"No stored price for {', '.join(unpriced)}, which the desk holds. "
            "Its code may have changed or it left the NIFTY 200 list; the app needs an update before a plan.",
            "lines": [],
            "warnings": [],
        }

    # The desk sells only shares it owns, and only if the broker holds them.
    short = {t: (q, inputs.broker_holdings.get(t, 0)) for t, q in held.items() if inputs.broker_holdings.get(t, 0) < q}
    if short:
        names = ", ".join(f"{inputs.symbols.get(t, t)} desk {q} / broker {b}" for t, (q, b) in sorted(short.items()))
        refused = f"Holdings do not reconcile with the broker: {names}."
        for old in sorted(short):
            # An ISIN's first nine letters name the company and the kind of share; a split changes only the rest.
            same = [t for t in inputs.broker_holdings if t != old and t not in held and t[:16] == old[:16]]
            if len(old) == 19 and same:
                refused += (
                    f" The broker shows {inputs.symbols.get(old, old)} under a new code ({same[0].split('|')[-1]}): "
                    "the app needs an update before a plan."
                )
        return {"refused": refused, "lines": [], "warnings": []}

    value = inputs.cash + sum((inputs.refs.get(t, Decimal("0")) * q for t, q in held.items()), Decimal("0"))
    peak = max(inputs.peak_value, value)
    drawdown = (peak - value) / peak if peak > 0 else Decimal("0")
    halt_at = HALT_BUYS_DRAWDOWN.get(inputs.variant, Decimal("0.25"))
    if drawdown >= ALERT_DRAWDOWN:
        warnings.append(f"The desk is {drawdown:.1%} below its peak (alert at {ALERT_DRAWDOWN:.0%}).")
    buys_halted = drawdown >= halt_at
    if buys_halted:
        warnings.append(f"Buys stopped: {drawdown:.1%} below the peak, past the {halt_at:.0%} limit. Sells continue.")

    spec = pd.VARIANTS[inputs.variant]
    buy_candidates, _keep = pd.select_targets(inputs.variant, inputs.ranking)
    usable = inputs.cash
    if inputs.held_back > 0:
        usable = max(inputs.cash - inputs.held_back, Decimal("0"))
        warnings.append(
            f"₹{inputs.held_back:,.0f} from a sale in the last two trading days is still blocked at Zerodha "
            "(provisional TDS, usable from T+2), so this plan does not spend it."
        )
    rebalance = pd.plan_rebalance(
        inputs.ranking,
        held,
        inputs.refs,
        inputs.signal_closes,
        inputs.symbols,
        usable,
        costs,
        inputs.band,
        n_hold=spec.n_hold,
        n_keep=spec.n_keep,
        buy_candidates=buy_candidates,
    )
    if inputs.sale_reserve > 0 and rebalance.sells:
        # The sells do not depend on cash, so planning again with the held-back
        # part removed keeps the same sells and only shrinks the buys.
        reserve = (sum((t.value for t in rebalance.sells), Decimal("0")) * inputs.sale_reserve).quantize(PAISA)
        rebalance = pd.plan_rebalance(
            inputs.ranking,
            held,
            inputs.refs,
            inputs.signal_closes,
            inputs.symbols,
            usable - reserve,
            costs,
            inputs.band,
            n_hold=spec.n_hold,
            n_keep=spec.n_keep,
            buy_candidates=buy_candidates,
        )
        warnings.append(
            f"₹{reserve:,.0f} of today's sale money is held back for Zerodha's provisional TDS "
            "(usable from T+2); it is invested next month."
        )
    # Scale the 10% single-order cap with current desk NAV so growing SIP books
    # are never frozen at Month 1's starting capital.
    cap_basis = max(inputs.capital, value)
    cap = cap_basis * ORDER_CAP
    ticks = inputs.ticks or {}
    lines: list[dict] = []

    def add(side: str, trade: pd.Trade, quantity: int) -> None:
        tick = ticks.get(trade.token)
        limit_px = round_to_tick(trade.price, side, tick=tick) if tick else trade.price.quantize(PAISA)
        lines.append(
            {
                "n": len(lines) + 1,
                "side": side,
                "token": trade.token,
                "symbol": trade.symbol,
                "quantity": quantity,
                "ref_price": str(inputs.refs[trade.token]),
                "limit_price": str(limit_px),
                "reason": trade.reason,
                "status": L_PENDING,
                "submission_id": None,
                "filled": 0,
                "average_price": None,
                "applied": 0,
                "detail": "",
            }
        )

    for trade in rebalance.sells:
        chunk = max(1, _floor(cap / trade.price))
        left = trade.quantity
        while left > 0:
            add(SELL, trade, min(chunk, left))
            left -= min(chunk, left)
    if not buys_halted:
        for trade in rebalance.buys:
            quantity = min(trade.quantity, _floor(cap / trade.price))
            if quantity <= 0:
                warnings.append(f"{trade.symbol}: one share is more than 10% of the desk's capital; not bought.")
                continue
            add(BUY, trade, quantity)
    warnings.extend(rebalance.skipped)
    return {
        "refused": None,
        "lines": lines,
        "warnings": warnings,
        "value": str(value.quantize(PAISA)),
        "peak_value": str(peak.quantize(PAISA)),
        "drawdown": str(drawdown.quantize(Decimal("0.0001"))),
        "buys_halted": buys_halted,
        "cash": str(inputs.cash.quantize(PAISA)),
        "target_value": str(rebalance.target_value),
    }


# ---------------------------------------------------------------- calendar


def first_trading_day(calendar, today: date, from_day: int = 1) -> date | None:  # noqa: ANN001
    """The month's plan day: its first session on or after ``from_day``, if that is not after today."""
    day = today.replace(day=from_day)
    while day <= today:
        if calendar.session_for(day) is not None:
            return day
        day += timedelta(days=1)
    return None


def not_due_reason(book_value: dict, calendar, today: date, from_day: int = 1) -> str | None:  # noqa: ANN001
    """Why no plan is made today, or None when this month's rebalance is still to be done."""
    first = first_trading_day(calendar, today, from_day)
    if first is None:
        return f"This month's plan day has not come yet: the first trading day on or after day {from_day}."
    started = date.fromisoformat(book_value["started_on"])
    # A desk switched on mid-month starts with the next month, unless it was
    # switched on before (or on) that month's first trading day.
    if month_key(started) == month_key(today) and started > first:
        return f"The desk was started on {started}, after this month's plan day ({first}); it begins next month."
    state = book_value.get("months", {}).get(month_key(today), {})
    if state.get("done"):
        return f"This month's rebalance is already done ({state['done']})."
    if int(state.get("attempts", 0)) >= MAX_ATTEMPTS:
        return f"This month's {MAX_ATTEMPTS} plan days are used up."
    return None


def month_due(book_value: dict, calendar, today: date, from_day: int = 1) -> bool:  # noqa: ANN001
    """Is this month's rebalance still to be done today."""
    return not_due_reason(book_value, calendar, today, from_day) is None


def next_plan_day(book_value: dict | None, calendar, start: date, from_day: int = 1) -> date | None:  # noqa: ANN001
    """The first day from ``start`` a plan is due. Without a book, as if the desk were switched on at ``start``."""
    value = book_value or new_book(Decimal("0"), start)
    for offset in range(75):
        day = start + timedelta(days=offset)
        if calendar.session_for(day) is not None and month_due(value, calendar, day, from_day):
            return day
    return None


# ---------------------------------------------------------------- gate


async def plan_line_check(session: AsyncSession, order) -> tuple[bool, str]:  # noqa: ANN001 - BrokerOrder
    """Admit a swing-desk order only if it is a line of today's approved plan being sent now."""
    from app.services.trade_counter import current_session_date

    plan = await current_plan(session)
    if not plan or plan.get("status") not in ACTIVE:
        return False, "No approved portfolio plan is being executed, so no swing-desk order may be sent."
    if plan.get("created_on") != current_session_date().isoformat():
        return False, "The approved portfolio plan is from an earlier day; it needs a fresh approval."
    for line in plan["lines"]:
        if (
            line["status"] == L_SENDING
            and line["token"] == order.instrument_token
            and line["side"] == order.side
            and int(line["quantity"]) == int(order.quantity)
            and str(order.order_type).upper() == LIMIT
            and str(order.product).upper() == DELIVERY
        ):
            return True, f"Line {line['n']} of approved portfolio plan {plan['id'][:8]}."
    return False, "This order is not a line of the approved portfolio plan."


# ---------------------------------------------------------------- propose / approve


async def _broker_holdings(adapter) -> dict[str, int]:  # noqa: ANN001
    read = getattr(adapter, "normalised_holdings", None)
    if read is None:
        raise RuntimeError(f"{getattr(adapter, 'name', 'This broker')} cannot report holdings yet.")
    return await read()


async def _manual_broker_holdings(settings, lots: list[dict], skip_check: bool) -> tuple[dict[str, int], str | None]:  # noqa: ANN001
    """Zerodha's holdings for a manual plan, or the desk's own lots when he chose to plan without the check."""
    if skip_check:
        return holdings(lots), (
            "Made without reading Zerodha: the desk's holdings were not checked against the account. "
            "Check them on Kite before placing the orders."
        )
    from app.services import zerodha_read as zr
    from app.services.credential_store import effective_settings

    reader = await zr.KiteReader.connect(await effective_settings(settings))
    return zr.normalise_holdings(await reader.holdings()), None


def _previous_trading_day(calendar, before_day: date) -> date | None:  # noqa: ANN001
    day = before_day - timedelta(days=1)
    for _ in range(15):
        if calendar.session_for(day) is not None:
            return day
        day -= timedelta(days=1)
    return None


def _scale_peak_for_inflow(book_value: dict, inflow: Decimal) -> None:
    """Scale peak_value with money paid in (or, negative, taken out), so neither changes the drawdown %."""
    peak = Decimal(book_value["peak_value"])
    prev_val = Decimal(str(book_value.get("last_value") or "0"))
    if prev_val > 0 and peak > prev_val:
        book_value["peak_value"] = str((peak * (prev_val + inflow) / prev_val).quantize(PAISA))
    else:
        book_value["peak_value"] = str(max(peak + inflow, Decimal("0")).quantize(PAISA))
    if prev_val > 0:
        # So a second deposit before the next valuation scales from the new value.
        book_value["last_value"] = str((prev_val + inflow).quantize(PAISA))


async def adjust_cash(
    session: AsyncSession,
    day: date,
    amount: Decimal,
    note: str,
    user_id,  # noqa: ANN001
    kind: str = "TRANSFER",
) -> dict:
    """Record money moved in (+) or out (-), or a CORRECTION: a dividend, a charge, a match to broker cash.

    A transfer changes what was paid in or withdrawn. A correction is the desk's
    own gain or cost, so it changes the cash alone; counted as a transfer, a
    charge would have been added back to the profit as money withdrawn.
    """
    if kind not in ("TRANSFER", "CORRECTION"):
        raise ValueError("The kind must be TRANSFER or CORRECTION.")
    if amount == 0:
        raise ValueError("Amount cannot be zero.")
    await lock_desk(session)
    book_value = await book(session)
    if book_value is None:
        raise ValueError("The desk has no book yet.")
    new_cash = (Decimal(book_value["cash"]) + amount).quantize(PAISA)
    if new_cash < 0:
        raise ValueError(f"Withdrawal exceeds desk cash (₹{book_value['cash']}).")
    book_value["cash"] = str(new_cash)
    if kind == "CORRECTION":
        pass
    elif amount > 0:
        book_value["contributed"] = str((Decimal(book_value["contributed"]) + amount).quantize(PAISA))
        _scale_peak_for_inflow(book_value, amount)
    else:
        book_value["withdrawn"] = str((Decimal(book_value.get("withdrawn", "0")) + abs(amount)).quantize(PAISA))
        _scale_peak_for_inflow(book_value, amount)
    book_value.setdefault("cash_adjustments", []).append(
        {"date": day.isoformat(), "amount": str(amount.quantize(PAISA)), "note": note[:200], "type": kind}
    )
    await _put(session, BOOK_KEY, book_value)
    session.add(
        AuditLog(
            user_id=user_id,
            event_type="portfolio_live.cash_adjusted",
            metadata_json={
                "date": day.isoformat(),
                "amount": str(amount),
                "note": note[:200],
                "type": kind,
                "cash": str(new_cash),
            },
        )
    )
    await session.commit()
    return book_value


async def propose(
    session: AsyncSession,
    settings,  # noqa: ANN001
    calendar,  # noqa: ANN001
    today: date,
    *,
    skip_broker_check: bool = False,
    rehearsal: bool = False,
) -> dict:
    """Write today's plan (PROPOSED, OPEN in manual mode, or REJECTED with the reason). The caller commits.

    ``rehearsal``: ranked as if today were the plan day (``portfolio_manual.rehearse``).
    """
    from app.services import portfolio_manual as pm
    from app.services import portfolio_runner as pr
    from app.services.corporate_actions_sync import sync_corporate_actions_from_db_candles
    from app.services.live_execution_gateway import live_order_adapter
    from app.services.swing_universe import nifty200
    from app.services.trading_symbols import instrument_tick_size

    cfg = await live_settings(session)
    manual = cfg.mode == pm.MANUAL
    book_value = await book(session)
    month = month_key(today)
    state = book_value["months"].setdefault(month, {"attempts": 0})
    state["attempts"] = int(state.get("attempts", 0)) + 1

    # Money added in Settings since the last plan is added ONLY if cfg.capital
    # exceeds total already paid in (contributed + sip_total), preventing a
    # phantom-cash injection if an operator updates cfg.capital on a mature SIP book.
    capital = Decimal(str(cfg.capital))
    contributed = Decimal(book_value["contributed"])
    sip_total = Decimal(book_value.get("sip_total", "0"))
    total_paid_in = contributed + sip_total
    if capital > total_paid_in:
        added = capital - total_paid_in
        book_value["cash"] = str((Decimal(book_value["cash"]) + added).quantize(PAISA))
        _scale_peak_for_inflow(book_value, added)
        book_value["contributed"] = str((contributed + added).quantize(PAISA))
    # The monthly SIP: every month after the first, once. The first month's
    # money is the starting capital.
    first_month = book_value.setdefault("first_month", month)
    sip = Decimal(str(cfg.monthly_sip))
    if month != first_month and sip > 0 and "sip_added" not in state:
        book_value["cash"] = str((Decimal(book_value["cash"]) + sip).quantize(PAISA))
        _scale_peak_for_inflow(book_value, sip)
        book_value["sip_total"] = str((sip_total + sip).quantize(PAISA))
        state["sip_added"] = str(sip)

    plan: dict[str, Any] = {
        "id": uuid4().hex,
        "created_on": today.isoformat(),
        "created_at": datetime.now(UTC).isoformat(),
        "month": month,
        "variant": cfg.variant,
        "mode": cfg.mode,
        "status": PROPOSED,
        "lines": [],
        "warnings": [],
        "refused": None,
    }
    try:
        if book_value.get("rehearsal") and not rehearsal:
            raise RuntimeError("The rehearsal's book is still here. Clear it on the Portfolio screen first.")
        plan["warnings"].extend(book_value.get("code_change_notes", []))
        # Auto-detect & apply any confirmed split/bonus corporate actions to live lots
        # before loading broker holdings so lot quantities and cost basis match Demat.
        members = nifty200()
        try:
            # A savepoint, so a failed write here cannot spoil the plan's own transaction.
            async with session.begin_nested():
                await sync_corporate_actions_from_db_candles(
                    session, members, from_date=today - timedelta(days=45), to_date=today - timedelta(days=1)
                )
        except Exception as sync_exc:  # noqa: BLE001 - the plan still runs on the events already confirmed
            logger.warning("portfolio_live.corp_action_sync_failed", error=f"{type(sync_exc).__name__}: {sync_exc}")
            plan["warnings"].append(
                "The split and bonus check could not run. Compare the share quantities with your Demat holdings."
            )
        confirmed_events = list(
            (
                await session.scalars(
                    select(CorporateEvent).where(CorporateEvent.confirmed.is_(True), CorporateEvent.ex_date <= today)
                )
            ).all()
        )
        split_notes = apply_split_adjustments(book_value, confirmed_events, today)
        if split_notes:
            plan["warnings"].extend(split_notes)

        from_day = today.day if rehearsal else cfg.plan_from_day
        first_day = first_trading_day(calendar, today, from_day)
        if first_day is None:
            raise RuntimeError(f"Calendar has no trading session in {month} from day {from_day} to today.")
        signal_cutoff = first_day - timedelta(days=1)
        expected_signal = _previous_trading_day(calendar, first_day)
        market = await pr.load_market(
            session,
            settings.upstox_nifty_benchmark_key,
            members,
            signal_cutoff - timedelta(days=pr.HISTORY_DAYS),
            today - timedelta(days=1),
        )
        eligible_days = [d for d in market.index_days if d <= signal_cutoff]
        if not eligible_days:
            raise RuntimeError(f"No stored index daily candles on or before {signal_cutoff}.")
        signal = max(eligible_days)
        if expected_signal is not None and signal < expected_signal:
            raise RuntimeError(
                f"Daily candles are stale: latest index bar is {signal}, expected {expected_signal}. "
                "Refresh daily candles before making the monthly plan."
            )
        # On the month's later plan days the ranking stays, but the limit prices
        # come from yesterday: without yesterday's candles they would be older.
        yesterday = _previous_trading_day(calendar, today)
        if yesterday is not None and max(market.index_days) < yesterday:
            raise RuntimeError(
                f"Daily candles are stale: latest index bar is {max(market.index_days)}, expected {yesterday}. "
                "Refresh daily candles before making the monthly plan."
            )
        scores = market.scores(signal)
        if market.members_on(signal) < pr.MIN_MEMBERS_ON_FILL_DAY or len(scores) < pr.MIN_SCORED:
            raise RuntimeError(
                f"Daily candles for {signal} are incomplete ({market.members_on(signal)} shares, "
                f"{len(scores)} scored); the ranking would be wrong."
            )
        ranking = pd.rank(cfg.variant, scores)
        buy_candidates, keep_tokens = pd.select_targets(cfg.variant, ranking)
        lots = book_value["lots"]
        tokens = set(holdings(lots)) | keep_tokens | {s.token for s in buy_candidates}
        last_closes = {t: c for t in tokens if (c := market.close_on_or_before(t, today - timedelta(days=1)))}
        refs = {t: c[0] for t, c in last_closes.items()}
        closes = {t: c[0] for t in tokens if (c := market.close_on_or_before(t, signal))}
        ticks: dict[str, Decimal] = {}
        for t in tokens:
            tk = await instrument_tick_size(session, t)
            if tk is not None:
                ticks[t] = tk
        if cfg.broker == pm.ZERODHA:
            broker, note = await _manual_broker_holdings(settings, lots, skip_broker_check)
            if note:
                plan["warnings"].append(note)
        else:
            adapter = await live_order_adapter(settings, session, desk=SWING_DESK)
            broker = await _broker_holdings(adapter)
        result = build_plan(
            PlanInputs(
                variant=cfg.variant,
                ranking=ranking,
                lots=lots,
                refs=refs,
                signal_closes=closes,
                symbols=market.symbols,
                cash=Decimal(book_value["cash"]),
                capital=capital,
                peak_value=Decimal(book_value["peak_value"]),
                band=Decimal(str(cfg.limit_band_percent)) / Decimal("100"),
                broker_holdings=broker,
                held_back=pm.still_blocked(book_value, calendar, today)
                if cfg.tax_regime == pm.NRI_TDS
                else Decimal("0"),
                sale_reserve=pm.SALE_DAY_HELD if cfg.tax_regime == pm.NRI_TDS else Decimal("0"),
                ticks=ticks or None,
            ),
            await pm.desk_costs(session, cfg),
        )
        if manual:
            result["lines"] = pm.merge_buys(result["lines"])
        result["warnings"] = plan["warnings"] + result.get("warnings", [])
        for name in dict.fromkeys(
            f"{row['symbol']} ({last_closes[row['token']][1]})"
            for row in [*result["lines"], *lots]
            if yesterday is not None and row["token"] in last_closes and last_closes[row["token"]][1] < yesterday
        ):
            result["warnings"].append(f"{name}: no candle for the last session; check its price before ordering.")
        plan.update(result)
        if not plan["refused"]:
            book_value.pop("code_change_notes", None)  # shown on this plan
        plan["signal_date"] = signal.isoformat()
        plan["sell_limits"] = holdings(lots)
        if result.get("peak_value"):
            book_value["peak_value"] = result["peak_value"]
        if result.get("value"):
            book_value["last_value"] = result["value"]
    except Exception as exc:  # noqa: BLE001 - a plan that cannot be built is a refusal, never a guess
        plan["refused"] = f"{type(exc).__name__}: {exc}"
    if plan["refused"]:
        plan["status"] = REJECTED
        if manual:
            # A refusal (not logged in, candles late) is retried the same day
            # and does not use up one of the month's attempts.
            state["attempts"] = int(state["attempts"]) - 1
    elif not plan["lines"]:
        plan["status"] = CLOSED
        state["done"] = "FILLED"
    elif manual:
        plan["status"] = pm.OPEN
    await _put(session, BOOK_KEY, book_value)
    await save_plan(session, plan, "proposed")
    return plan


async def approve(session: AsyncSession, plan_id: str, user_id, today: date) -> dict:  # noqa: ANN001
    plan = await current_plan(session)
    if not plan or plan["id"] != plan_id:
        raise ValueError("That plan is no longer the current one; reload and check the new plan.")
    if plan["status"] != PROPOSED or plan["created_on"] != today.isoformat():
        raise ValueError(f"Only today's proposed plan can be approved (this one is {plan['status']}).")
    plan["status"] = APPROVED
    plan["approved_at"] = datetime.now(UTC).isoformat()
    plan["approved_by"] = str(user_id) if user_id else None
    await save_plan(session, plan, "approved", user_id)
    await session.commit()
    return plan


async def reject(session: AsyncSession, plan_id: str, user_id, reason: str) -> dict:  # noqa: ANN001
    plan = await current_plan(session)
    if not plan or plan["id"] != plan_id or plan["status"] != PROPOSED:
        raise ValueError("Only the current proposed plan can be rejected.")
    plan["status"] = REJECTED
    plan["rejected_reason"] = reason
    book_value = await book(session)
    book_value["months"].setdefault(plan["month"], {})["done"] = "SKIPPED"
    await _put(session, BOOK_KEY, book_value)
    await save_plan(session, plan, "rejected", user_id)
    await session.commit()
    return plan


# ---------------------------------------------------------------- execution


async def _submissions(session: AsyncSession, plan: dict) -> dict[str, LiveOrderSubmission]:
    from uuid import UUID

    ids = [UUID(line["submission_id"]) for line in plan["lines"] if line.get("submission_id")]
    if not ids:
        return {}
    rows = await session.scalars(select(LiveOrderSubmission).where(LiveOrderSubmission.id.in_(ids)))
    return {str(row.id): row for row in rows.all()}


def _line_open(line: dict, sub: LiveOrderSubmission | None) -> bool:
    """Could this line still trade at the broker."""
    if line["status"] in (L_PENDING, L_SENDING):
        return True
    if line["status"] != L_SENT:
        return False
    # Fail closed: a SENT line whose submission has not been synced yet is still
    # treated as open so BUYs never fire before newly placed SELLs settle.
    if sub is None:
        return True
    if sub.status == "UNKNOWN":
        return True
    if sub.status in {"REJECTED", "FAILED"}:
        return False
    return sub.broker_status not in TERMINAL_STATUSES


async def _sync(
    session: AsyncSession, adapter, plan: dict, *, return_broker_ids: bool = False
) -> dict[str, LiveOrderSubmission] | tuple[dict[str, LiveOrderSubmission], set[str]]:  # noqa: ANN001
    from app.services.live_fills import record_fills

    for line in plan["lines"]:
        if line["status"] == L_SENDING and not line.get("submission_id"):
            # Interrupted between the write-ahead row and our own record of it:
            # find the order by the reference it was sent with.
            found = await session.scalar(
                select(LiveOrderSubmission).where(
                    LiveOrderSubmission.approval_reference == f"portfolio:{plan['id'][:12]}:{line['n']}"
                )
            )
            if found is not None:
                line["status"], line["submission_id"] = L_SENT, str(found.id)
    subs = await _submissions(session, plan)
    broker_order_ids: set[str] = set()
    if subs:
        broker_orders = await adapter.normalised_orders()
        broker_order_ids = {str(o.broker_order_id) for o in broker_orders if getattr(o, "broker_order_id", None)}
        record_fills(list(subs.values()), broker_orders)
    for line in plan["lines"]:
        sub = subs.get(line.get("submission_id") or "")
        if sub is not None:
            line["filled"] = int(sub.filled_quantity or 0)
            line["average_price"] = str(sub.average_fill_price) if sub.average_fill_price is not None else None
            line["detail"] = f"{sub.status} / {sub.broker_status or 'no broker status yet'}"
    if return_broker_ids:
        return subs, broker_order_ids
    return subs


async def _send(session: AsyncSession, settings, adapter, redis, controls, plan: dict, line: dict) -> None:  # noqa: ANN001
    from app.services.live_execution import submit_live_order
    from app.services.live_orders import LiveOrderRequest
    from app.services.price_ticks import TICK
    from app.services.trading_symbols import instrument_tick_size

    line["status"] = L_SENDING
    plan["status"] = SENDING
    await save_plan(session, plan)
    await session.commit()  # the gate reads this line as SENDING
    try:
        request = LiveOrderRequest(
            instrument_token=line["token"],
            side=line["side"],
            quantity=int(line["quantity"]),
            order_type=LIMIT,
            product=DELIVERY,
            price=Decimal(line["limit_price"]),
            tick=await instrument_tick_size(session, line["token"]) or TICK,
            desk=SWING_DESK,
        )
        decision, record = await submit_live_order(
            session,
            settings,
            adapter,
            redis,
            approval_mode=controls.execution_approval_mode,
            request=request,
            # The operator approved this exact line on the Portfolio screen.
            operator_approved=True,
            approval_reference=f"portfolio:{plan['id'][:12]}:{line['n']}",
        )
    except Exception as exc:  # noqa: BLE001
        line["status"], line["detail"] = L_REFUSED, f"{type(exc).__name__}: {exc}"
        logger.exception("portfolio_live.send_failed", line=line["n"])
        return
    if record is None:
        line["status"], line["detail"] = L_REFUSED, decision.reason
    else:
        line["status"], line["submission_id"], line["detail"] = L_SENT, str(record.id), record.status


def _cash_after_fills(
    book_value: dict,
    plan: dict,
    costs,
    subs: dict[str, LiveOrderSubmission] | None = None,
) -> Decimal:  # noqa: ANN001
    """Desk cash once every fill so far is booked and every buy still working fills at its limit."""
    cash = Decimal(book_value["cash"])
    sub_map = subs or {}
    for line in plan["lines"]:
        new = int(line.get("filled") or 0) - int(line.get("applied") or 0)
        price = Decimal(line["average_price"]) if line.get("average_price") else Decimal(line["limit_price"])
        if line["side"] == SELL:
            if new > 0:
                value = price * new
                cash += value - costs.sell(value)
        elif line["status"] in (L_SENT, L_SENDING):
            sub = sub_map.get(line.get("submission_id") or "")
            is_terminal = sub is not None and (
                sub.status in {"REJECTED", "FAILED"} or sub.broker_status in TERMINAL_STATUSES
            )
            # Terminal (rejected/cancelled/complete) buys only lock cash for shares actually filled.
            working = new if is_terminal else int(line["quantity"]) - int(line.get("applied") or 0)
            if working > 0:
                value = max(price, Decimal(line["limit_price"])) * working
                cash -= value + costs.buy(value)
    return cash


async def execute(session: AsyncSession, settings, adapter, redis, plan: dict) -> None:  # noqa: ANN001
    """Send what is due: every pending sell, then buys once no sell is still working."""
    from app.services import portfolio_manual as pm
    from app.services.live_risk import live_controls

    controls = await live_controls(session)
    if controls is None:
        plan["warnings"].append("Trading controls unreadable; nothing sent.")
        return
    subs = await _sync(session, adapter, plan)
    sent_sells = False
    for line in plan["lines"]:
        if line["side"] == SELL and line["status"] == L_PENDING:
            await _send(session, settings, adapter, redis, controls, plan, line)
        if line["status"] == L_SENT:
            # Refresh immediately so a synchronously REJECTED buy frees its cash for the next line.
            subs = await _submissions(session, plan)
            sent_sells = True
    if sent_sells:
        # Refresh submission records so newly placed SELLs are visible to _line_open.
        subs = await _submissions(session, plan)
    sells_working = any(
        _line_open(line, subs.get(line.get("submission_id") or "")) for line in plan["lines"] if line["side"] == SELL
    )
    if sells_working:
        return
    cfg = await live_settings(session)
    costs = await pm.desk_costs(session, cfg)
    book_value = await book(session)
    for line in plan["lines"]:
        if line["side"] != BUY or line["status"] != L_PENDING:
            continue
        value = Decimal(line["limit_price"]) * int(line["quantity"])
        if value + costs.buy(value) > _cash_after_fills(book_value, plan, costs, subs):
            line["status"], line["detail"] = L_SKIPPED, "Not enough desk cash after the sells; not sent."
            continue
        await _send(session, settings, adapter, redis, controls, plan, line)
        if line["status"] == L_SENT:
            # Refresh immediately so a synchronously REJECTED buy frees its cash for the next line.
            subs = await _submissions(session, plan)


def new_fill(line: dict) -> tuple[int, Decimal, Decimal] | None:
    """(shares, price, value) filled since the last booking, or None.

    ``average_price`` is the average of everything filled so far, so what is
    new is the total's value less the value already booked. Booking the new
    shares at the overall average would miss the difference on the first ones.
    """
    applied = int(line.get("applied") or 0)
    filled = int(line.get("filled") or 0)
    new = filled - applied
    if new <= 0 or not line.get("average_price"):
        return None
    average = Decimal(line["average_price"])
    if applied and line.get("applied_value"):
        value = average * filled - Decimal(line["applied_value"])
        if value > 0:
            return new, (value / new).quantize(Decimal("0.0001")), value
    return new, average, average * new


def apply_fills(book_value: dict, plan: dict, costs, today: date) -> None:  # noqa: ANN001
    """Book every fill not yet booked into the desk's lots and cash. Idempotent per line."""
    lots = book_value["lots"]
    cash = Decimal(book_value["cash"])
    for line in plan["lines"]:
        fill = new_fill(line)
        if fill is None:
            continue
        new, price, value = fill
        if line["side"] == BUY:
            cash -= value + costs.buy(value)
            lots.append(
                {
                    "token": line["token"],
                    "symbol": line["symbol"],
                    "quantity": new,
                    "buy_date": today.isoformat(),
                    "price": str(price),
                }
            )
        else:
            cash += value - costs.sell(value)
            left = new
            for lot in [lot for lot in lots if lot["token"] == line["token"]]:  # oldest first
                take = min(left, int(lot["quantity"]))
                lot["quantity"] = int(lot["quantity"]) - take
                left -= take
                if left == 0:
                    break
            book_value["lots"] = lots = [lot for lot in lots if int(lot["quantity"]) > 0]
        line["applied"] = int(line["applied"] or 0) + new
        line["applied_value"] = str(Decimal(line["average_price"]) * int(line["applied"]))
    book_value["cash"] = str(cash.quantize(PAISA))


async def close(session: AsyncSession, adapter, plan: dict, today: date, *, stale: bool = False) -> None:  # noqa: ANN001
    """3:00 PM: cancel what is still working, book what filled, and close once nothing can fill."""
    from app.services import portfolio_manual as pm

    subs, broker_order_ids = await _sync(session, adapter, plan, return_broker_ids=True)
    still_open = False
    for line in plan["lines"]:
        sub = subs.get(line.get("submission_id") or "")
        if line["status"] in (L_PENDING, L_SENDING):
            line["status"], line["detail"] = L_SKIPPED, "Not sent before the 3:00 PM cancel."
            continue
        if not _line_open(line, sub):
            continue
        # Day LIMIT orders expire at 15:30 IST and disappear from next day's broker orderbook.
        # If the plan rolled over to a new trading day and the order is no longer in today's
        # broker orderbook, settle it at recorded fills instead of deadlocking in CLOSING forever.
        if stale and sub is not None:
            nums = [str(n) for n in (sub.broker_order_numbers or [])]
            if not nums or all(n not in broker_order_ids for n in nums):
                line["detail"] = f"Settled after day rollover at filled={line.get('filled', 0)} (verify on broker)."
                plan.setdefault("warnings", []).append(
                    f"{line['symbol']}: prior-day order no longer in broker day book; closed at {line.get('filled', 0)} filled."
                )
                continue
        still_open = True
        if sub is not None and sub.broker_status not in TERMINAL_STATUSES and not line.get("cancel_sent"):
            all_ok = True
            for number in sub.broker_order_numbers or []:
                ok, detail = await adapter.cancel(str(number))
                line["detail"] = detail
                if not ok:
                    all_ok = False
            if all_ok and (sub.broker_order_numbers or []):
                line["cancel_sent"] = True
    cfg = await live_settings(session)
    book_value = await book(session)
    pm.book_confirmed(book_value, plan, await pm.desk_costs(session, cfg), today, cfg.tax_regime)
    if not still_open:
        plan["status"] = CLOSED
        complete = all(int(line.get("filled") or 0) >= int(line["quantity"]) for line in plan["lines"])
        if complete:
            book_value["months"].setdefault(plan["month"], {})["done"] = "FILLED"
    else:
        plan["status"] = CLOSING
    await _put(session, BOOK_KEY, book_value)
    await save_plan(session, plan, "closed" if plan["status"] == CLOSED else None)


# ---------------------------------------------------------------- the minute job


async def tick(settings, calendar, now: datetime | None = None) -> str:  # noqa: ANN001, PLR0911, PLR0912
    """Run every two minutes in market hours. Each call does at most what is due."""
    from redis.asyncio import Redis

    from app.db.session import SessionLocal
    from app.services.live_execution_gateway import live_order_adapter
    from app.services.trading_calendar import MARKET_TIMEZONE

    now = (now or datetime.now(UTC)).astimezone(MARKET_TIMEZONE)
    today, clock = now.date(), now.time()
    async with SessionLocal() as session:
        mode = (await live_settings(session)).mode
        plan = await current_plan(session)
    if mode == "MANUAL" and not (plan is not None and plan["status"] in (*ACTIVE, CLOSING)):
        # Manual mode sends nothing, so it runs whatever the trading runtime is
        # (Shamseer, 5 Dec 2026). A plan still working at the broker from
        # Approve & send always finishes on the path below instead.
        from app.services.portfolio_manual import manual_tick

        return await manual_tick(settings, calendar, now)
    if settings.application_mode != "LIVE" or not settings.live_trading_enabled:
        return "runtime"
    if calendar.session_for(today) is None:
        return "closed"
    async with SessionLocal() as session:
        cfg = await live_settings(session)
        plan = await current_plan(session)
        stale = plan is not None and plan["created_on"] != today.isoformat()
        working = plan is not None and plan["status"] in (*ACTIVE, CLOSING)

        if working and (stale or clock >= CANCEL_AT):
            adapter = await live_order_adapter(settings, session, desk=SWING_DESK)
            await close(session, adapter, plan, date.fromisoformat(plan["created_on"]), stale=stale)
            await session.commit()
            if plan["status"] == CLOSED:
                await announce(settings, plan, "closed")
            return "closing"
        if plan is not None and plan["status"] == PROPOSED and (stale or clock >= SEND_UNTIL):
            plan["status"] = EXPIRED
            await save_plan(session, plan, "expired")
            await session.commit()
            return "expired"
        if plan is not None and plan["status"] in ACTIVE and not stale and SEND_FROM <= clock < SEND_UNTIL:
            if not cfg.enabled:
                # Switched off after approval: nothing more is sent; 3:00 PM
                # still cancels and books whatever was already working.
                return "disabled"
            adapter = await live_order_adapter(settings, session, desk=SWING_DESK)
            redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
            try:
                await execute(session, settings, adapter, redis, plan)
            finally:
                await redis.aclose()
            await save_plan(session, plan)
            await session.commit()
            return "executing"

        if not cfg.enabled:
            return "disabled"
        book_value = await book(session)
        if book_value is None:
            await _put(session, BOOK_KEY, new_book(Decimal(str(cfg.capital)), today))
            await session.commit()
            book_value = await book(session)
        if (
            (plan is None or stale)
            and PLAN_AT <= clock < LAST_PLAN_AT
            and month_due(book_value, calendar, today, cfg.plan_from_day)
        ):
            plan = await propose(session, settings, calendar, today)
            await session.commit()
            await announce(settings, plan, "proposed")
            return "proposed"
    return "idle"


async def announce(settings, plan: dict, what: str) -> None:  # noqa: ANN001
    """Telegram. Never raises: a missed message never stops the desk."""
    try:
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        if not effective.telegram_is_configured:
            return
        sells = [line for line in plan["lines"] if line["side"] == SELL]
        buys = [line for line in plan["lines"] if line["side"] == BUY]
        if what == "proposed" and plan["status"] == REJECTED:
            text = (
                f"⛔ <b>PORTFOLIO PLAN NOT MADE</b>\n\n{escape(str(plan.get('refused') or ''))}\n\n"
                "Nothing will be sent today."
            )
        elif what == "proposed":
            value = sum(Decimal(line["limit_price"]) * int(line["quantity"]) for line in buys)
            text = (
                f"\U0001f4cb <b>PORTFOLIO PLAN {plan['month']}</b> ({plan['variant']})\n\n"
                f"{len(sells)} sells, {len(buys)} buys (≈ ₹{value:,.0f})\n"
                + "".join(f"⚠️ {escape(str(w))}\n" for w in plan["warnings"][:5])
                + "\n<b>Nothing is sent until you press Approve on the Portfolio screen.</b>"
            )
        else:
            filled = sum(1 for line in plan["lines"] if int(line.get("filled") or 0) >= int(line["quantity"]))
            text = (
                f"✅ <b>PORTFOLIO DAY CLOSED</b> {plan['month']}\n\n"
                f"{filled} of {len(plan['lines'])} lines filled in full. Unfilled orders were cancelled; "
                "anything left is proposed again on the next trading day."
            )
        await TelegramNotificationService(effective).send_message(text, parse_mode="HTML")
    except Exception as exc:  # noqa: BLE001
        logger.warning("portfolio_live.announce_failed", error=str(exc))
