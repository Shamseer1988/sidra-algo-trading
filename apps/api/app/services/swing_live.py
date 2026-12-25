"""The swing desk with real money: an evening plan, the operator's Approve, then orders.

Plan: ``docs/plans/swing-live-plan-2026-12-07.md``, asked for by Shamseer on
7 Dec 2026. The rules are the paper desk's (``swing_backtest``), so the paper
desk stays this desk's comparison. **Off by default**: with ``enabled`` false
nothing here plans, and nothing is ever sent without a plan the operator
approved.

The day, on a trading day (IST):

* **Evening, after the daily candles (swing worker).** Each held position takes
  the day's candle: one more holding day, then the trail (after the 2R half)
  or the holding limit or results due soon marks it to be sold at the next
  open. Then tomorrow's plan is built from the *live* book and the live limits,
  and announced on Telegram. Nothing is sent from the evening.
* **9:05 AM: reconcile.** The broker's holdings must cover every share the desk
  held overnight. A shortfall stops the desk (no entry, no new stop) until it
  is resolved; the intraday desk is not touched.
* **From 9:15 AM, every two minutes (API scheduler):**
  - exits due at the open go out as DELIVERY LIMIT sells a band below the last
    price, repriced every ten minutes until they fill;
  - every other holding gets a DELIVERY **SL sell** for its full remaining
    quantity at its stop (a day order, so it is placed again every morning);
    a stop that cannot be placed three times running closes the position;
  - each approved line becomes a DELIVERY **SL BUY** at the trigger, or a
    LIMIT BUY when the price is already above it. A price more than the gap
    rule above the trigger skips the line, as on paper;
  - at 2R: the resting stop is cancelled, half is sold with a LIMIT, and the
    rest gets a new stop at entry. The target never rests at the broker: a
    resting target and a resting stop together would sell 1.5x the holding.
* **9:25 AM:** a plan not approved expires. **3:00 PM:** unfilled entries are
  cancelled.

**Which orders are gated.** Entries go through ``submit_live_order``: the
emergency stop, the activation, reconciliation and margin all apply, and the
live risk gate admits a swing entry only as a line of today's approved plan
being sent at that moment (``plan_line_check``). Stops and exits do not: as in
``live_protection``, a reason not to *open* a position is never a reason to
leave one unprotected or unsold. They use the same write-ahead record
(prepare, commit, send).

**A stop order does not bound the loss.** Upstox turns SL-M into SL with its own
band, and a gap through the stop may not fill; the stop's limit is therefore
set ``stop_band_percent`` below its trigger. Position size is the real bound.

State lives in ``application_settings`` (settings, book, plan), so no migration
was needed, as with the portfolio desk. Every plan change is audit-logged.
"""

from __future__ import annotations

import copy
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Any
from uuid import UUID, uuid4

import structlog
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.db.models import ApplicationSetting, AuditLog, LiveOrderSubmission
from app.services.broker_adapter import (
    BUY,
    DELIVERY,
    LIMIT,
    SELL,
    STOP_LIMIT,
    TERMINAL_STATUSES,
)
from app.services.desks import MODE_OFF, MODE_PAPER, SWING_DESK, desk_mode
from app.services.swing_backtest import CostModel, SwingRules, SwingTrade, choose_plans
from app.services.swing_strategies import SwingSetup
from app.services.trade_counter import LIVE_PLACED_STATUSES

logger = structlog.get_logger("swing_live")

SETTINGS_KEY = "swing_live"
BOOK_KEY = "swing_live_book"
PLAN_KEY = "swing_live_plan"

RECONCILE_AT = time(9, 5)
SEND_FROM = time(9, 15)
APPROVE_UNTIL = time(9, 25)
ENTRY_UNTIL = time(14, 45)
CANCEL_AT = time(15, 0)
CLOSE_AT = time(15, 30)
REPRICE_AFTER = timedelta(minutes=10)
STOP_ATTEMPTS = 3  # failed stop placements in a row before the position is closed instead
CLOSED_KEPT = 200
PAISA = Decimal("0.01")

# Plan states. SENDING is the instant between writing a line down and the
# broker's answer; it is the only state the risk gate admits.
PROPOSED, APPROVED, CLOSED, REJECTED, EXPIRED = "PROPOSED", "APPROVED", "CLOSED", "REJECTED", "EXPIRED"
L_PENDING, L_SENDING, L_SENT, L_REFUSED, L_SKIPPED = "PENDING", "SENDING", "SENT", "REFUSED", "SKIPPED"

# The kinds of order a position carries.
K_ENTRY, K_STOP, K_EXIT, K_HALF = "ENTRY", "STOP", "EXIT", "HALF"


class SwingLiveSettings(BaseModel):
    """Settings > Swing trading > Live. Off by default; smaller than the paper desk on purpose.

    Approval is manual only: AUTOMATIC is not offered for this desk.
    """

    enabled: bool = False
    capital: float = Field(default=50_000, ge=10_000, le=10_000_000)
    risk_per_trade_percent: float = Field(default=0.5, gt=0, le=2)
    max_open_positions: int = Field(default=3, ge=1, le=10)
    max_per_sector: int = Field(default=1, ge=1, le=5)
    heat_cap_percent: float = Field(default=2, gt=0, le=10)
    max_position_percent: float = Field(default=35, gt=0, le=100)
    alert_drawdown_percent: float = Field(default=10, gt=0, le=50)
    halt_drawdown_percent: float = Field(default=15, gt=0, le=60)
    entry_band_percent: float = Field(default=1.0, ge=0.1, le=3)
    stop_band_percent: float = Field(default=3.0, ge=0.5, le=10)
    exit_band_percent: float = Field(default=2.0, ge=0.1, le=5)

    @model_validator(mode="after")
    def _fits_together(self) -> SwingLiveSettings:
        if self.risk_per_trade_percent > self.heat_cap_percent:
            raise ValueError("Risk a trade is larger than the open-risk cap, so not even one trade could be taken.")
        if self.alert_drawdown_percent >= self.halt_drawdown_percent:
            raise ValueError("The drawdown alert must come before the drawdown stop.")
        return self

    def rules(self, paper: SwingRules, strategies: tuple[str, ...]) -> SwingRules:
        """The paper desk's rules (gap rule, regime average) with this desk's money and limits."""

        def dec(value: float) -> Decimal:
            return Decimal(str(value))

        return SwingRules(
            capital=dec(self.capital),
            risk_per_trade_percent=dec(self.risk_per_trade_percent),
            max_open_positions=self.max_open_positions,
            max_per_sector=self.max_per_sector,
            heat_cap_percent=dec(self.heat_cap_percent),
            max_position_percent=dec(self.max_position_percent),
            gap_skip=paper.gap_skip,
            regime_sma=paper.regime_sma,
            strategies=strategies,
        )


DEFAULT_SWING_LIVE = SwingLiveSettings().model_dump()


# ---------------------------------------------------------------- storage


async def _get(session: AsyncSession, key: str) -> dict | None:
    row = await session.get(ApplicationSetting, key)
    return copy.deepcopy(row.value) if row and isinstance(row.value, dict) else None


async def _put(session: AsyncSession, key: str, value: dict) -> None:
    row = await session.get(ApplicationSetting, key)
    if row is None:
        session.add(ApplicationSetting(key=key, value=copy.deepcopy(value)))
    else:
        row.value = copy.deepcopy(value)
        flag_modified(row, "value")


async def live_settings(session: AsyncSession) -> SwingLiveSettings:
    return SwingLiveSettings.model_validate({**DEFAULT_SWING_LIVE, **(await _get(session, SETTINGS_KEY) or {})})


async def desk_block(session: AsyncSession) -> str | None:
    """Why the swing desk may not buy with real money, from Settings > Desks & Trading, or None."""
    controls = await _get(session, "trading_controls") or {}
    mode = desk_mode(controls, SWING_DESK)
    if mode == MODE_OFF:
        return "The swing desk is off in Settings > Desks & Trading."
    if mode == MODE_PAPER:
        return "The swing desk is Paper only in Settings > Desks & Trading."
    return None


async def current_plan(session: AsyncSession) -> dict | None:
    return await _get(session, PLAN_KEY)


async def book(session: AsyncSession) -> dict | None:
    return await _get(session, BOOK_KEY)


async def save_book(session: AsyncSession, value: dict) -> None:
    await _put(session, BOOK_KEY, value)


async def save_plan(session: AsyncSession, plan: dict, event: str | None = None, user_id=None) -> None:  # noqa: ANN001
    await _put(session, PLAN_KEY, plan)
    if event:
        session.add(
            AuditLog(
                user_id=user_id,
                event_type=f"swing_live.{event}",
                metadata_json={"plan_id": plan["id"], "status": plan["status"], "lines": plan["lines"]},
            )
        )


def new_book(capital: Decimal, today: date) -> dict:
    return {
        "started_on": today.isoformat(),
        "capital": str(capital),
        "realised": "0",
        "peak_equity": str(capital),
        "positions": [],
        "closed": [],
        "halted": None,  # the reason the desk is stopped, or None
        "reconciled_on": None,
        "warnings": [],
    }


async def ensure_book(session: AsyncSession, cfg: SwingLiveSettings, today: date) -> dict:
    value = await book(session)
    if value is None:
        value = new_book(Decimal(str(cfg.capital)), today)
        await save_book(session, value)
    return value


# ---------------------------------------------------------------- pure rules


def _dec(value: Any) -> Decimal:
    return Decimal(str(value))


def _floor(x: Decimal) -> int:
    return int(x.to_integral_value(rounding=ROUND_FLOOR))


def open_positions(book_value: dict) -> list[dict]:
    return [p for p in book_value.get("positions", []) if int(p["remaining"]) > 0]


def held_tokens(book_value: dict | None) -> set[str]:
    """Shares the live swing desk holds. The intraday desk must not trade them."""
    if not book_value:
        return set()
    return {p["token"] for p in open_positions(book_value)}


def as_trade(position: dict) -> SwingTrade:
    """A position as the backtest's trade, for the limit checks (open risk, sector)."""
    setup = SwingSetup(
        strategy=position["strategy"],
        signal_date=date.fromisoformat(position["entry_date"]),
        entry_trigger=_dec(position["trigger"]),
        initial_stop=_dec(position["initial_stop"]),
        target=_dec(position["target"]),
        rank=0.0,
        max_holding_days=int(position["max_holding_days"]),
        trail=position.get("trail", "ema20"),
        reasons={},
    )
    trade = SwingTrade(
        token=position["token"],
        sector=position.get("sector", ""),
        setup=setup,
        quantity=int(position["quantity"]),
        entry_date=date.fromisoformat(position["entry_date"]),
        entry_price=_dec(position["entry_price"]),
        stop=_dec(position["stop"]),
    )
    trade.remaining = int(position["remaining"])
    trade.partial_done = bool(position.get("partial_done"))
    return trade


def equity(book_value: dict, marks: dict[str, Decimal]) -> Decimal:
    """Capital plus realised P&L plus open positions marked at ``marks`` (entry price when unmarked)."""
    value = _dec(book_value["capital"]) + _dec(book_value.get("realised", "0"))
    for p in open_positions(book_value):
        mark = marks.get(p["token"], _dec(p["entry_price"]))
        value += (mark - _dec(p["entry_price"])) * int(p["remaining"])
    return value


def drawdown_state(book_value: dict, marks: dict[str, Decimal], cfg: SwingLiveSettings) -> dict:
    """Equity, peak, drawdown and whether buys stop. The peak is raised here; the caller saves the book."""
    now = equity(book_value, marks)
    peak = max(_dec(book_value.get("peak_equity", now)), now)
    book_value["peak_equity"] = str(peak.quantize(PAISA))
    dd = (peak - now) / peak if peak > 0 else Decimal("0")
    return {
        "equity": now.quantize(PAISA),
        "peak": peak.quantize(PAISA),
        "drawdown": dd,
        "alert": dd * 100 >= _dec(cfg.alert_drawdown_percent),
        "halt": dd * 100 >= _dec(cfg.halt_drawdown_percent),
    }


def build_lines(
    found: list[tuple[str, SwingSetup]],
    book_value: dict,
    sectors: dict[str, str],
    symbols: dict[str, str],
    rules: SwingRules,
    avoid: dict[str, str],
) -> tuple[list[dict], list[tuple[str, str, str]]]:
    """Tomorrow's lines from the evening's setups, inside the live limits. Pure."""
    plans, refused = choose_plans(found, [as_trade(p) for p in open_positions(book_value)], sectors, rules, avoid=avoid)
    lines = []
    for n, (token, setup, quantity) in enumerate(plans, start=1):
        lines.append(
            {
                "n": n,
                "token": token,
                "symbol": symbols.get(token, token),
                "sector": sectors.get(token, ""),
                "strategy": setup.strategy,
                "trigger": str(setup.entry_trigger),
                "initial_stop": str(setup.initial_stop),
                "target": str(setup.target),
                "trail": setup.trail,
                "max_holding_days": setup.max_holding_days,
                "rank": setup.rank,
                "quantity": quantity,
                "risk": str((setup.risk_per_share * quantity).quantize(PAISA)),
                "status": L_PENDING,
                "submission_id": None,
                "filled": 0,
                "applied": 0,
                "average_price": None,
                "detail": "",
            }
        )
    return lines, [(symbols.get(t, t), s.strategy, why) for t, s, why in refused]


def entry_order(
    line: dict, last: Decimal | None, gap_skip: Decimal, band_percent: float
) -> tuple[str, Decimal, Decimal] | tuple[None, str]:
    """How to send this line now: (order type, limit price, trigger), or (None, why not). Pure.

    Below the trigger: an SL BUY that waits for it, its limit a band above. At or
    above the trigger but inside the gap rule: a LIMIT BUY a band above the
    price, never above the gap limit (an SL BUY with its trigger under the price
    is refused by the broker). Above the gap rule: skipped, as on paper.
    """
    if last is None:
        return None, "No last price could be read; not sent yet."
    trigger = _dec(line["trigger"])
    ceiling = trigger * (1 + gap_skip)
    band = _dec(band_percent) / 100
    if last > ceiling:
        return None, f"Gapped above the trigger: {last} is more than {gap_skip:.0%} above {trigger}."
    if last >= trigger:
        return LIMIT, min(last * (1 + band), ceiling), Decimal("0")
    return STOP_LIMIT, min(trigger * (1 + band), ceiling), trigger


def stop_prices(stop: Decimal, band_percent: float) -> tuple[Decimal, Decimal]:
    """(trigger, limit) of a protective SL sell: the limit a band below, so a fast fall still fills."""
    return stop, stop * (1 - _dec(band_percent) / 100)


def marketable_sell(last: Decimal, band_percent: float) -> Decimal:
    return last * (1 - _dec(band_percent) / 100)


def reconcile(book_value: dict, broker_holdings: dict[str, int], today: date) -> list[str]:
    """Shares the desk held before today that the broker's holdings do not cover. Pure.

    Bought today shows in the day's positions, not yet in holdings, so only
    what was held overnight is checked.
    """
    need: dict[str, tuple[str, int]] = {}
    for p in open_positions(book_value):
        if date.fromisoformat(p["entry_date"]) < today:
            symbol, q = need.get(p["token"], (p["symbol"], 0))
            need[p["token"]] = (symbol, q + int(p["remaining"]))
    return [
        f"{symbol}: desk {q}, broker {broker_holdings.get(token, 0)}"
        for token, (symbol, q) in sorted(need.items())
        if broker_holdings.get(token, 0) < q
    ]


def evening_update(position: dict, day: date, close: Decimal, trail: float | None, results: str | None) -> None:
    """One evening for a held position: count the day, then decide whether tomorrow's open sells the rest.

    The same order as the backtest's ``advance_open`` after the close: the trail
    once the half is sold, else the holding limit; results due soon always.
    """
    if position.get("last_day") == day.isoformat() or date.fromisoformat(position["entry_date"]) > day:
        return
    position["last_day"] = day.isoformat()
    position["holding_days"] = int(position.get("holding_days", 0)) + 1
    position["last_close"] = str(close)
    if position.get("exit_next_open"):
        return
    if position.get("partial_done") and trail is not None and float(close) < trail:
        position["exit_next_open"] = "trail"
    elif int(position["holding_days"]) >= int(position["max_holding_days"]):
        position["exit_next_open"] = "time"
    if results and not position.get("exit_next_open"):
        position["exit_next_open"] = "results"


def target_reached(position: dict, last: Decimal | None) -> bool:
    return (
        last is not None
        and not position.get("partial_done")
        and not position.get("exit_next_open")
        and last >= _dec(position["target"])
    )


def apply_sale(position: dict, quantity: int, price: Decimal, costs: CostModel) -> None:
    """Book a sale on a position. Pure."""
    quantity = min(quantity, int(position["remaining"]))
    if quantity <= 0:
        return
    value = price * quantity
    position["remaining"] = int(position["remaining"]) - quantity
    position["proceeds"] = str(_dec(position.get("proceeds", "0")) + value)
    position["charges"] = str(_dec(position.get("charges", "0")) + costs.sell(value))


def apply_buy(position: dict, quantity: int, price: Decimal, costs: CostModel) -> None:
    """Add bought shares to a position at their price, averaging. Pure."""
    old = int(position.get("quantity", 0))
    if old:
        position["entry_price"] = str(
            ((_dec(position["entry_price"]) * old + price * quantity) / (old + quantity)).quantize(Decimal("0.0001"))
        )
    else:
        position["entry_price"] = str(price)
    position["quantity"] = old + quantity
    position["remaining"] = int(position.get("remaining", 0)) + quantity
    position["charges"] = str(_dec(position.get("charges", "0")) + costs.buy(price * quantity))


def net_pnl(position: dict) -> Decimal:
    gross = _dec(position.get("proceeds", "0")) - _dec(position["entry_price"]) * int(position["quantity"])
    return gross - _dec(position.get("charges", "0"))


def position_from_line(plan: dict, line: dict, today: date) -> dict:
    return {
        "id": uuid4().hex,
        "plan_id": plan["id"],
        "line": line["n"],
        "token": line["token"],
        "symbol": line["symbol"],
        "sector": line.get("sector", ""),
        "strategy": line["strategy"],
        "trigger": line["trigger"],
        "initial_stop": line["initial_stop"],
        "stop": line["initial_stop"],
        "target": line["target"],
        "trail": line.get("trail", "ema20"),
        "max_holding_days": int(line["max_holding_days"]),
        "risk": line["risk"],
        "entry_date": today.isoformat(),
        "entry_price": "0",
        "quantity": 0,
        "remaining": 0,
        "proceeds": "0",
        "charges": "0",
        "holding_days": 0,
        "partial_done": False,
        "exit_next_open": None,
        "orders": [],  # {"kind", "id", "day", "at", "applied"}
        "stop_failures": 0,
        "target_step": None,  # None | "CANCEL_STOP" | "SELL_HALF"
        "protected_on": None,
    }


# ---------------------------------------------------------------- gate


async def plan_line_check(session: AsyncSession, order) -> tuple[bool, str]:  # noqa: ANN001 - BrokerOrder
    """Admit a swing-desk buy only if it is a line of today's approved swing plan being sent now."""
    from app.services.trade_counter import current_session_date

    plan = await current_plan(session)
    if not plan or plan.get("status") != APPROVED:
        return False, "No approved swing plan is being executed."
    if plan.get("for_session") != current_session_date().isoformat():
        return False, "The approved swing plan is for another session."
    if not (await live_settings(session)).enabled:
        return False, "The swing live desk is switched off in Settings."
    blocked = await desk_block(session)
    if blocked:
        return False, blocked
    for line in plan["lines"]:
        if (
            line["status"] == L_SENDING
            and line["token"] == order.instrument_token
            and order.side == BUY
            and int(line["quantity"]) == int(order.quantity)
            and str(order.order_type).upper() in (LIMIT, STOP_LIMIT)
            and str(order.product).upper() == DELIVERY
        ):
            return True, f"Line {line['n']} of approved swing plan {plan['id'][:8]}."
    return False, "This order is not a line of the approved swing plan."


# ---------------------------------------------------------------- approve / reject


async def approve(session: AsyncSession, plan_id: str, user_id, today: date, now: datetime | None = None) -> dict:  # noqa: ANN001
    from app.services.trading_calendar import MARKET_TIMEZONE

    plan = await current_plan(session)
    if not plan or plan["id"] != plan_id:
        raise ValueError("That plan is no longer the current one; reload and check the new plan.")
    if plan["status"] != PROPOSED:
        raise ValueError(f"Only a proposed plan can be approved (this one is {plan['status']}).")
    if plan["for_session"] < today.isoformat():
        raise ValueError("This plan was for an earlier session.")
    clock = (now or datetime.now(UTC)).astimezone(MARKET_TIMEZONE)
    if plan["for_session"] == today.isoformat() and clock.time() >= APPROVE_UNTIL:
        raise ValueError("Too late: a swing plan must be approved before 9:25 AM.")
    if not (await live_settings(session)).enabled:
        raise ValueError("The swing live desk is switched off in Settings.")
    blocked = await desk_block(session)
    if blocked:
        raise ValueError(blocked)
    plan["status"] = APPROVED
    plan["approved_at"] = datetime.now(UTC).isoformat()
    plan["approved_by"] = str(user_id) if user_id else None
    await save_plan(session, plan, "approved", user_id)
    await session.commit()
    return plan


async def reject(session: AsyncSession, plan_id: str, user_id, reason: str) -> dict:  # noqa: ANN001
    plan = await current_plan(session)
    if not plan or plan["id"] != plan_id or plan["status"] not in (PROPOSED, APPROVED):
        raise ValueError("Only the current proposed or approved plan can be rejected.")
    if any(line["status"] in (L_SENDING, L_SENT) for line in plan["lines"]):
        raise ValueError("Orders from this plan are already at the broker; cancel them there or wait for 3:00 PM.")
    plan["status"] = REJECTED
    plan["rejected_reason"] = reason
    await save_plan(session, plan, "rejected", user_id)
    await session.commit()
    return plan


# ---------------------------------------------------------------- the evening (swing worker)


async def run_evening(
    session: AsyncSession,
    day: date,
    *,
    next_session: date | None,
    series: dict,
    position_of: dict[str, dict[date, int]],
    bench_close: dict,
    regime_ok: bool,
    sectors: dict[str, str],
    symbols: dict[str, str],
    results_soon: dict[str, str],
    avoid: dict[str, str],
    strategies: dict,
    paper_rules: SwingRules,
) -> dict | None:
    """One evening for the live desk. Returns the new plan (or None). The caller commits.

    Held positions are always managed, on or off. A plan is made only when the
    desk is on, live strategies are chosen, the book reconciled this morning,
    no drawdown stop, NIFTY above its average, and ``day`` is the latest day
    (a catch-up run never makes a plan for a session already gone).
    """
    from app.services.swing_backtest import find_setups
    from app.services.swing_strategies import trail_level

    cfg = await live_settings(session)
    book_value = await book(session)
    if book_value is None and not cfg.enabled:
        return None
    book_value = await ensure_book(session, cfg, day)
    marks: dict[str, Decimal] = {}
    for p in open_positions(book_value):
        s = series.get(p["token"])
        i = position_of.get(p["token"], {}).get(day)
        if s is None or i is None:
            book_value.setdefault("warnings", []).append(f"{day}: no candle for {p['symbol']}.")
            continue
        close = _dec(s.bars[i].close)
        marks[p["token"]] = close
        evening_update(p, day, close, trail_level(s, i, p.get("trail", "ema20")), results_soon.get(p["token"]))
        if p.get("protected_on") != day.isoformat() and date.fromisoformat(p["entry_date"]) <= day:
            book_value.setdefault("warnings", []).append(
                f"{day}: {p['symbol']} had no stop recorded as working at the broker today."
            )
    book_value["warnings"] = book_value.get("warnings", [])[-50:]
    dd = drawdown_state(book_value, marks, cfg)
    await save_book(session, book_value)

    old = await current_plan(session)
    if old and old["status"] == PROPOSED:
        old["status"] = EXPIRED
        await save_plan(session, old, "expired")
    elif old and old["status"] == APPROVED and old["for_session"] <= day.isoformat():
        # Day orders have expired at the close; every fill was booked by the
        # minute job until 3:30 PM. Closed here so the new plan never hides it.
        old["status"] = CLOSED
        await save_plan(session, old, "closed")

    if next_session is None or not cfg.enabled or not strategies or await desk_block(session):
        return None
    plan: dict[str, Any] = {
        "id": uuid4().hex,
        "created_on": day.isoformat(),
        "created_at": datetime.now(UTC).isoformat(),
        "for_session": next_session.isoformat(),
        "status": PROPOSED,
        "lines": [],
        "refused": [],
        "warnings": [],
        "equity": str(dd["equity"]),
        "peak_equity": str(dd["peak"]),
        "drawdown": str(dd["drawdown"].quantize(Decimal("0.0001"))),
        "exits_at_open": [
            {"symbol": p["symbol"], "quantity": p["remaining"], "reason": p["exit_next_open"]}
            for p in open_positions(book_value)
            if p.get("exit_next_open")
        ],
    }
    if dd["alert"]:
        plan["warnings"].append(f"The live swing desk is {dd['drawdown']:.1%} below its peak.")
    why_not = None
    if book_value.get("halted"):
        why_not = f"Desk stopped: {book_value['halted']}"
    elif dd["halt"]:
        why_not = f"Buys stopped: {dd['drawdown']:.1%} below the peak (limit {cfg.halt_drawdown_percent}%)."
    elif not regime_ok:
        why_not = "NIFTY is below its average: no new plans."
    if why_not:
        plan["warnings"].append(why_not)
        plan["status"] = CLOSED
    else:
        rules = cfg.rules(paper_rules, tuple(strategies))
        found = find_setups(series, position_of, bench_close, day, strategies)
        plan["lines"], plan["refused"] = build_lines(found, book_value, sectors, symbols, rules, avoid)
        if not plan["lines"]:
            plan["status"] = CLOSED
    await save_plan(session, plan, "proposed")
    return plan


def evening_message(plan: dict | None, book_value: dict | None) -> str | None:
    if plan is None and not open_positions(book_value or {}):
        return None
    lines = ["💰 <b>SWING DESK — LIVE (real money)</b>"]
    for p in open_positions(book_value or {}):
        note = f", sell at the open ({p['exit_next_open']})" if p.get("exit_next_open") else ""
        lines.append(f"• Holding {p['symbol']} {p['remaining']} @ {p['entry_price']} (stop {p['stop']}){note}")
    if plan is not None:
        for w in plan.get("warnings", [])[:5]:
            lines.append(f"⚠️ {w}")
        if plan["lines"]:
            lines.append(f"<b>Plan for {plan['for_session']}</b>")
            for line in plan["lines"]:
                lines.append(
                    f"• {line['symbol']}: buy-stop {line['trigger']}, stop {line['initial_stop']}, "
                    f"qty {line['quantity']}, risk ₹{line['risk']}"
                )
            lines.append("<b>Nothing is sent until you press Approve on the Swing screen, before 9:25 AM.</b>")
        elif plan["status"] == CLOSED and not plan.get("warnings"):
            lines.append("No new setup fits the live limits tonight.")
    return "\n".join(lines)


# ---------------------------------------------------------------- the minute job (API scheduler)


def _working(sub: LiveOrderSubmission | None) -> bool:
    """Could this order still trade at the broker."""
    if sub is None:
        return False
    # NEEDS_REVIEW is an unknown that ran out of lookups, not one proven absent:
    # a second stop beside it would sell the holding twice.
    if sub.status in ("UNKNOWN", "PREPARED", "NEEDS_REVIEW"):
        return True
    # RESOLVED_PLACED: recovery found it in the broker's book.
    if sub.status not in LIVE_PLACED_STATUSES:
        return False
    return sub.broker_status not in TERMINAL_STATUSES


async def _subs(session: AsyncSession, ids: list[str]) -> dict[str, LiveOrderSubmission]:
    wanted = [UUID(i) for i in ids if i]
    if not wanted:
        return {}
    rows = await session.scalars(select(LiveOrderSubmission).where(LiveOrderSubmission.id.in_(wanted)))
    return {str(row.id): row for row in rows.all()}


async def _send_direct(
    session: AsyncSession,
    adapter,
    *,
    token: str,
    side: str,
    quantity: int,
    order_type: str,  # noqa: ANN001
    price: Decimal,
    trigger: Decimal,
    reference: str,
) -> tuple[LiveOrderSubmission | None, str]:
    """A stop or exit: written down, committed, then sent. Not gated (``live_protection``'s rule)."""
    from app.services.live_orders import (
        UNKNOWN,
        LiveOrderRequest,
        SubmissionOutcome,
        apply_outcome,
        new_client_order_id,
        prepare_submission,
        send_prepared_order,
    )
    from app.services.price_ticks import TICK
    from app.services.trading_symbols import instrument_tick_size

    request = LiveOrderRequest(
        instrument_token=token,
        side=side,
        quantity=quantity,
        order_type=order_type,
        product=DELIVERY,
        price=price,
        trigger_price=trigger,
        tick=await instrument_tick_size(session, token) or TICK,
        desk=SWING_DESK,
    )
    client_order_id = new_client_order_id()
    description = await adapter.describe(request.to_broker_order(client_order_id))
    if not description.resolved:
        return None, f"{token} cannot be named at this broker: {description.detail}"
    record = await prepare_submission(
        session,
        request,
        description,
        broker=adapter.name,
        client_order_id=client_order_id,
        approval_reference=reference,
    )
    await session.commit()
    await session.refresh(record)
    try:
        outcome = await send_prepared_order(adapter, record, request, description)
    except Exception as exc:  # noqa: BLE001 - the order may still be live
        logger.exception("swing_live.send_raised", reference=reference)
        outcome = SubmissionOutcome(status=UNKNOWN, detail=f"Submission raised locally: {exc}")
    apply_outcome(record, outcome)
    await session.commit()
    return record, outcome.detail


async def _cancel(adapter, sub: LiveOrderSubmission | None) -> str:  # noqa: ANN001
    if sub is None:
        return "nothing to cancel"
    details = []
    for number in sub.broker_order_numbers or []:
        ok, detail = await adapter.cancel(str(number))
        details.append(detail)
    return "; ".join(details) or "no broker order number"


def _order(position: dict, kind: str, sub: LiveOrderSubmission, today: date) -> None:
    position["orders"].append(
        {"kind": kind, "id": str(sub.id), "day": today.isoformat(), "at": datetime.now(UTC).isoformat(), "applied": 0}
    )


def _todays(position: dict, kind: str, today: date) -> list[dict]:
    return [o for o in position.get("orders", []) if o["kind"] == kind and o["day"] == today.isoformat()]


class Tick:
    """One run of the minute job, with what it read once (book, plan, orders, prices)."""

    def __init__(self, session: AsyncSession, settings, adapter, now: datetime) -> None:  # noqa: ANN001
        self.session, self.settings, self.adapter, self.now = session, settings, adapter, now
        self.today, self.clock = now.date(), now.time()
        self.notes: list[str] = []

    async def sync(self, book_value: dict, plan: dict | None, costs: CostModel) -> dict[str, LiveOrderSubmission]:
        """Read every order of this desk's from the broker and book what filled. Idempotent."""
        from app.services.live_fills import record_fills

        ids = [o["id"] for p in book_value["positions"] for o in p.get("orders", [])]
        if plan:
            ids += [line["submission_id"] for line in plan["lines"] if line.get("submission_id")]
            for line in plan["lines"]:
                if line["status"] == L_SENDING and not line.get("submission_id"):
                    found = await self.session.scalar(
                        select(LiveOrderSubmission).where(
                            LiveOrderSubmission.approval_reference == f"swing:{plan['id'][:12]}:{line['n']}"
                        )
                    )
                    if found is not None:
                        line["status"], line["submission_id"] = L_SENT, str(found.id)
                        ids.append(str(found.id))
        subs = await _subs(self.session, ids)
        if subs:
            record_fills(list(subs.values()), await self.adapter.normalised_orders())

        # Entries: a fill becomes (or adds to) a position.
        if plan:
            for line in plan["lines"]:
                sub = subs.get(line.get("submission_id") or "")
                if sub is None:
                    continue
                line["filled"] = int(sub.filled_quantity or 0)
                line["average_price"] = str(sub.average_fill_price) if sub.average_fill_price is not None else None
                line["detail"] = f"{sub.status} / {sub.broker_status or 'no broker status yet'}"
                new = line["filled"] - int(line.get("applied") or 0)
                if new > 0 and line["average_price"]:
                    position = next(
                        (
                            p
                            for p in book_value["positions"]
                            if p.get("plan_id") == plan["id"] and p["line"] == line["n"]
                        ),
                        None,
                    )
                    if position is None:
                        position = position_from_line(plan, line, self.today)
                        book_value["positions"].append(position)
                        position["orders"].append(
                            {"kind": K_ENTRY, "id": str(sub.id), "day": self.today.isoformat(), "at": "", "applied": 0}
                        )
                    apply_buy(position, new, _dec(line["average_price"]), costs)
                    line["applied"] = int(line.get("applied") or 0) + new
                    self.notes.append(f"Bought {line['symbol']} {new} @ {line['average_price']}")

        # Sales: stops, exits and the 2R half.
        for p in book_value["positions"]:
            for o in p.get("orders", []):
                if o["kind"] == K_ENTRY:
                    continue
                sub = subs.get(o["id"])
                if sub is None or sub.average_fill_price is None:
                    continue
                new = int(sub.filled_quantity or 0) - int(o.get("applied") or 0)
                if new <= 0:
                    continue
                apply_sale(p, new, _dec(sub.average_fill_price), costs)
                o["applied"] = int(o.get("applied") or 0) + new
                if o["kind"] == K_HALF:
                    p["partial_done"] = True
                    p["stop"] = str(max(_dec(p["stop"]), _dec(p["entry_price"])))
                    p["target_step"] = None
                reason = {
                    K_STOP: "breakeven stop" if p.get("partial_done") else "stop",
                    K_EXIT: p.get("exit_next_open"),
                }
                if int(p["remaining"]) == 0:
                    self._close(book_value, p, reason.get(o["kind"], "target"))
                else:
                    self.notes.append(f"Sold {p['symbol']} {new} @ {sub.average_fill_price} ({o['kind'].lower()})")
        return subs

    def _close(self, book_value: dict, p: dict, reason: str) -> None:
        pnl = net_pnl(p)
        p["exit_reason"], p["exit_date"], p["net_pnl"] = reason, self.today.isoformat(), str(pnl.quantize(PAISA))
        book_value["realised"] = str(_dec(book_value.get("realised", "0")) + pnl)
        book_value["positions"] = [q for q in book_value["positions"] if q is not p]
        book_value.setdefault("closed", []).append(p)
        book_value["closed"] = book_value["closed"][-CLOSED_KEPT:]
        self.notes.append(f"Closed {p['symbol']}: {reason}, net ₹{pnl:,.0f}")

    async def morning_reconcile(self, book_value: dict) -> None:
        if book_value.get("reconciled_on") == self.today.isoformat() or self.clock < RECONCILE_AT:
            return
        held = [p for p in open_positions(book_value) if date.fromisoformat(p["entry_date"]) < self.today]
        if held:
            try:
                holdings = await self.adapter.normalised_holdings()
            except Exception as exc:  # noqa: BLE001 - unreadable is not reconciled
                book_value["halted"] = f"Holdings could not be read: {type(exc).__name__}: {exc}"
                self.notes.append(f"⛔ {book_value['halted']}")
                return
            short = reconcile(book_value, holdings, self.today)
            if short:
                book_value["halted"] = "Holdings do not reconcile with the broker: " + "; ".join(short)
                self.notes.append(f"⛔ {book_value['halted']}")
                book_value["reconciled_on"] = self.today.isoformat()
                return
        book_value["halted"] = None
        book_value["reconciled_on"] = self.today.isoformat()
        # A new day: the stops and exits of earlier days have expired at the broker.
        for p in open_positions(book_value):
            p["stop_failures"] = 0
            p["target_step"] = None

    async def exits_at_open(self, book_value: dict, subs: dict, prices: dict[str, Decimal], cfg) -> None:  # noqa: ANN001
        for p in open_positions(book_value):
            if not p.get("exit_next_open"):
                continue
            mine = _todays(p, K_EXIT, self.today)
            working = [o for o in mine if _working(subs.get(o["id"]))]
            if working:
                last = working[-1]
                if self.now - datetime.fromisoformat(last["at"]) >= REPRICE_AFTER:
                    await _cancel(self.adapter, subs.get(last["id"]))
                continue
            stops = [o for o in _todays(p, K_STOP, self.today) if _working(subs.get(o["id"]))]
            for o in stops:  # an exit replaces the stop, never sits beside it
                await _cancel(self.adapter, subs.get(o["id"]))
            if stops:
                continue
            last = prices.get(p["token"])
            if last is None:
                self.notes.append(f"{p['symbol']}: no price to sell at yet.")
                continue
            sub, detail = await _send_direct(
                self.session,
                self.adapter,
                token=p["token"],
                side=SELL,
                quantity=int(p["remaining"]),
                order_type=LIMIT,
                price=marketable_sell(last, cfg.exit_band_percent),
                trigger=Decimal("0"),
                reference=f"swing-exit:{p['id'][:12]}",
            )
            if sub is not None:
                _order(p, K_EXIT, sub, self.today)
            self.notes.append(f"Exit {p['symbol']} ({p['exit_next_open']}): {detail}")

    async def protect(self, book_value: dict, subs: dict, prices: dict[str, Decimal], cfg, broker_qty) -> None:  # noqa: ANN001
        """A working SL sell behind every holding not being sold, for its full remaining quantity."""
        for p in open_positions(book_value):
            if p.get("exit_next_open"):
                continue  # being sold; ``exits_at_open`` owns it
            if p.get("target_step"):
                continue  # the 2R step owns the stop for these few minutes
            stops = _todays(p, K_STOP, self.today)
            working = [o for o in stops if _working(subs.get(o["id"]))]
            if working:
                if all(getattr(subs.get(o["id"]), "status", None) == "NEEDS_REVIEW" for o in working):
                    if p.get("unconfirmed_noted") != self.today.isoformat():
                        p["unconfirmed_noted"] = self.today.isoformat()
                        self.notes.append(
                            f"⛔ {p['symbol']}: its stop is not confirmed at the broker. Check the broker app and "
                            "resolve it on the Risk screen."
                        )
                    continue
                p["protected_on"] = self.today.isoformat()
                continue
            quantity = int(p["remaining"])
            if broker_qty is not None and p["entry_date"] != self.today.isoformat():
                # Halted: sell only what the broker says is held. A share it does
                # not list is not held, and a stop for it would open a short.
                quantity = min(quantity, broker_qty.get(p["token"], 0))
            if quantity <= 0:
                if p.get("no_holding_noted") != self.today.isoformat():
                    p["no_holding_noted"] = self.today.isoformat()
                    self.notes.append(
                        f"⛔ {p['symbol']}: the broker shows none held, so no stop was placed. Check the broker app."
                    )
                continue
            last = prices.get(p["token"])
            stop = _dec(p["stop"])
            if last is not None and last <= stop:
                # Already through the stop: sell now rather than place a stop under the price.
                p["exit_next_open"] = p.get("exit_next_open") or "stop"
                sub, detail = await _send_direct(
                    self.session,
                    self.adapter,
                    token=p["token"],
                    side=SELL,
                    quantity=quantity,
                    order_type=LIMIT,
                    price=marketable_sell(last, cfg.exit_band_percent),
                    trigger=Decimal("0"),
                    reference=f"swing-exit:{p['id'][:12]}",
                )
                if sub is not None:
                    _order(p, K_EXIT, sub, self.today)
                self.notes.append(f"⚠️ {p['symbol']} is below its stop {stop}; sold: {detail}")
                continue
            trigger, limit = stop_prices(stop, cfg.stop_band_percent)
            sub, detail = await _send_direct(
                self.session,
                self.adapter,
                token=p["token"],
                side=SELL,
                quantity=quantity,
                order_type=STOP_LIMIT,
                price=limit,
                trigger=trigger,
                reference=f"swing-stop:{p['id'][:12]}",
            )
            if sub is not None:
                _order(p, K_STOP, sub, self.today)
            if sub is None or sub.status == "REJECTED":
                p["stop_failures"] = int(p.get("stop_failures", 0)) + 1
                self.notes.append(f"⛔ Stop for {p['symbol']} not placed ({p['stop_failures']}): {detail}")
                if p["stop_failures"] >= STOP_ATTEMPTS:
                    p["exit_next_open"] = "unprotected"
                    self.notes.append(f"⛔ {p['symbol']}: no stop after {STOP_ATTEMPTS} tries; selling it.")
            else:
                p["stop_failures"] = 0
                p["protected_on"] = self.today.isoformat()

    async def take_target(self, book_value: dict, subs: dict, prices: dict[str, Decimal], cfg) -> None:  # noqa: ANN001
        """At 2R: cancel the stop, sell half, and the next ``protect`` places a stop at entry for the rest."""
        for p in open_positions(book_value):
            step = p.get("target_step")
            if step is None and not target_reached(p, prices.get(p["token"])):
                continue
            stops = [o for o in _todays(p, K_STOP, self.today) if _working(subs.get(o["id"]))]
            if step is None:
                p["target_step"] = "CANCEL_STOP"
                for o in stops:
                    await _cancel(self.adapter, subs.get(o["id"]))
                self.notes.append(f"{p['symbol']} reached 2R ({p['target']}); taking half.")
                if stops:
                    continue  # confirm the cancel on the next run before selling
                step = "CANCEL_STOP"
            if step == "CANCEL_STOP":
                if stops:
                    continue
                half = int(p["remaining"]) // 2
                if half == 0:
                    # One share: no half to sell; move the stop to entry.
                    p["partial_done"], p["target_step"] = True, None
                    p["stop"] = str(max(_dec(p["stop"]), _dec(p["entry_price"])))
                    continue
                last = prices.get(p["token"])
                if last is None:
                    continue
                sub, detail = await _send_direct(
                    self.session,
                    self.adapter,
                    token=p["token"],
                    side=SELL,
                    quantity=half,
                    order_type=LIMIT,
                    price=marketable_sell(last, cfg.exit_band_percent),
                    trigger=Decimal("0"),
                    reference=f"swing-half:{p['id'][:12]}",
                )
                if sub is not None:
                    _order(p, K_HALF, sub, self.today)
                    p["target_step"] = "SELL_HALF"
                else:
                    p["target_step"] = None
                self.notes.append(f"Half of {p['symbol']}: {detail}")
                continue
            if step == "SELL_HALF":
                halves = _todays(p, K_HALF, self.today)
                sub = subs.get(halves[-1]["id"]) if halves else None
                if _working(sub):
                    if self.now - datetime.fromisoformat(halves[-1]["at"]) >= REPRICE_AFTER:
                        await _cancel(self.adapter, sub)  # not filled in ten minutes: give the stop back
                    continue
                if not p.get("partial_done"):
                    p["target_step"] = None  # unfilled or refused; the stop goes back on, retried next touch

    async def entries(self, plan: dict, book_value: dict, prices: dict[str, Decimal], cfg, rules) -> None:  # noqa: ANN001
        from redis.asyncio import Redis

        from app.services.live_execution import submit_live_order
        from app.services.live_orders import LiveOrderRequest
        from app.services.live_risk import live_controls
        from app.services.price_ticks import TICK
        from app.services.trading_symbols import instrument_tick_size

        pending = [line for line in plan["lines"] if line["status"] == L_PENDING]
        if not pending:
            return
        controls = await live_controls(self.session)
        if controls is None:
            self.notes.append("Trading controls unreadable; no entry sent.")
            return
        redis = Redis.from_url(str(self.settings.redis_url), decode_responses=True)
        try:
            for line in pending:
                if line["token"] in held_tokens(book_value):
                    line["status"], line["detail"] = L_SKIPPED, "Already held."
                    continue
                how = entry_order(line, prices.get(line["token"]), rules.gap_skip, cfg.entry_band_percent)
                if how[0] is None:
                    if prices.get(line["token"]) is not None:
                        line["status"] = L_SKIPPED
                    line["detail"] = how[1]
                    continue
                order_type, price, trigger = how
                line["status"] = L_SENDING
                line["order_type"] = order_type
                await save_plan(self.session, plan)
                await self.session.commit()  # the gate reads this line as SENDING
                try:
                    request = LiveOrderRequest(
                        instrument_token=line["token"],
                        side=BUY,
                        quantity=int(line["quantity"]),
                        order_type=order_type,
                        product=DELIVERY,
                        price=price,
                        trigger_price=trigger,
                        tick=await instrument_tick_size(self.session, line["token"]) or TICK,
                        desk=SWING_DESK,
                    )
                    decision, record = await submit_live_order(
                        self.session,
                        self.settings,
                        self.adapter,
                        redis,
                        approval_mode=controls.execution_approval_mode,
                        request=request,
                        operator_approved=True,  # approved line by line on the Swing screen
                        approval_reference=f"swing:{plan['id'][:12]}:{line['n']}",
                        candidate_risk=_dec(line["risk"]),
                    )
                except Exception as exc:  # noqa: BLE001
                    line["status"], line["detail"] = L_REFUSED, f"{type(exc).__name__}: {exc}"
                    logger.exception("swing_live.entry_failed", line=line["n"])
                    continue
                if record is None:
                    line["status"], line["detail"] = L_REFUSED, decision.reason
                else:
                    line["status"], line["submission_id"], line["detail"] = L_SENT, str(record.id), record.status
                self.notes.append(f"Entry {line['symbol']} {order_type}: {line['detail']}")
        finally:
            await redis.aclose()

    async def cancel_entries(self, plan: dict, subs: dict) -> bool:
        """3:00 PM: cancel unfilled entries. True once nothing can fill any more."""
        still = False
        for line in plan["lines"]:
            if line["status"] in (L_PENDING, L_SENDING) and not line.get("submission_id"):
                line["status"], line["detail"] = L_SKIPPED, "Not sent before 3:00 PM."
                continue
            sub = subs.get(line.get("submission_id") or "")
            if _working(sub):
                still = True
                if not line.get("cancel_sent"):
                    line["detail"] = await _cancel(self.adapter, sub)
                    line["cancel_sent"] = True
        return not still


async def tick(settings, calendar, now: datetime | None = None) -> str:  # noqa: ANN001, PLR0911, PLR0912
    """Every two minutes on a trading day. Each run does only what is due."""
    from app.db.session import SessionLocal
    from app.services.charges import swing_cost_model
    from app.services.live_execution_gateway import live_order_adapter
    from app.services.swing_paper import swing_modes
    from app.services.swing_settings import swing_rules
    from app.services.trading_calendar import MARKET_TIMEZONE

    now = (now or datetime.now(UTC)).astimezone(MARKET_TIMEZONE)
    if settings.application_mode != "LIVE" or not settings.live_trading_enabled:
        return "runtime"
    if calendar.session_for(now.date()) is None:
        return "closed"
    if not (RECONCILE_AT <= now.time() < CLOSE_AT):
        return "outside"
    async with SessionLocal() as session:
        cfg = await live_settings(session)
        book_value = await book(session)
        plan = await current_plan(session)
        if book_value is None:
            return "disabled"  # never switched on: nothing held, nothing to do
        today = now.date().isoformat()
        if (
            plan
            and plan["status"] == PROPOSED
            and (plan["for_session"] < today or (plan["for_session"] == today and now.time() >= APPROVE_UNTIL))
        ):
            plan["status"] = EXPIRED
            await save_plan(session, plan, "expired")
            await session.commit()
            await announce(settings, "⏰ <b>SWING PLAN EXPIRED</b>\n\nNot approved by 9:25 AM; nothing was sent.")
        if not open_positions(book_value) and not (plan and plan["status"] == APPROVED):
            return "idle"
        adapter = await live_order_adapter(settings, session, desk=SWING_DESK)
        costs = await swing_cost_model(session)
        run = Tick(session, settings, adapter, now)
        todays_plan = plan if plan and plan["status"] == APPROVED and plan["for_session"] == today else None
        subs = await run.sync(book_value, todays_plan, costs)
        await run.morning_reconcile(book_value)
        if now.time() >= SEND_FROM and book_value.get("reconciled_on") == today:
            tokens = sorted(
                {p["token"] for p in open_positions(book_value)}
                | {line["token"] for line in (todays_plan or {}).get("lines", []) if line["status"] == L_PENDING}
            )
            try:
                prices = await adapter.last_prices(tokens) if tokens else {}
            except Exception as exc:  # noqa: BLE001 - stops are still placed without a price
                prices = {}
                run.notes.append(f"Prices unreadable: {type(exc).__name__}")
            halted = bool(book_value.get("halted"))
            if not halted:
                await run.exits_at_open(book_value, subs, prices, cfg)
                await run.take_target(book_value, subs, prices, cfg)
            broker_qty = None
            if halted:
                try:
                    broker_qty = await adapter.normalised_holdings()
                except Exception:  # noqa: BLE001
                    broker_qty = {}
            await run.protect(book_value, subs, prices, cfg, broker_qty)
            may_buy = cfg.enabled and not await desk_block(session)
            if todays_plan and not halted and may_buy and now.time() < ENTRY_UNTIL:
                paper = await swing_rules(session)
                live = tuple(k for k, v in (await swing_modes(session)).items() if v == "LIVE")
                await run.entries(todays_plan, book_value, prices, cfg, cfg.rules(paper, live))
            if todays_plan and now.time() >= CANCEL_AT and await run.cancel_entries(todays_plan, subs):
                todays_plan["status"] = CLOSED
                await save_plan(session, todays_plan, "closed")
        await save_book(session, book_value)
        if todays_plan:
            await save_plan(session, todays_plan)
        await session.commit()
    if run.notes:
        await announce(settings, "💰 <b>SWING LIVE</b>\n\n" + "\n".join(run.notes[:15]))
        return "acted"
    return "watching"


async def announce(settings, text: str) -> None:  # noqa: ANN001
    """Telegram. Never raises: a missed message never stops the desk."""
    try:
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        if effective.telegram_is_configured:
            await TelegramNotificationService(effective).send_message(text, parse_mode="HTML")
    except Exception as exc:  # noqa: BLE001
        logger.warning("swing_live.announce_failed", error=str(exc))
