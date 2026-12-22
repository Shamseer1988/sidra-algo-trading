"""The monthly SIP desk in manual mode: the app plans, Shamseer places the orders on Kite, the app reads and books.

Design approved by Shamseer on 5 December 2026 (reports/monthly-sip-desk-design).
The plan and the book are the live portfolio desk's own (``portfolio_live``), so
switching to Approve & send later continues from the same lots. What this module
adds:

* **No order is ever sent.** A manual plan's status is ``OPEN``, never APPROVED or
  SENDING, so the live risk gate (``portfolio_live.plan_line_check``) refuses any
  swing-desk order while it exists. Nothing here imports an order path.
* **Fills are read, then confirmed.** From Zerodha's API (today's trades) or from
  a tradebook CSV he exports from Kite or Console when the API is not working.
  Either way the reading is matched to the plan lines and shown; only his
  **Confirm** books it, with any line corrected by hand.
* **A day is closed by him, not by the clock.** A new plan is not made while an
  earlier one is still open, because a plan made from unbooked holdings would
  be wrong.
* **NRI Non-PIS cash and tax.** Zerodha blocks 23.92% of a sale as provisional TDS
  until T+2, so a plan does not spend it the same day (``portfolio_live``). On
  each confirmed sale the desk books an *estimated* TDS (STCG 23.92%, LTCG 14.95%,
  no ₹1.25 lakh exemption, losses carried within the financial year); the
  actual figure from Zerodha's TDS statement replaces it when he enters it.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import portfolio_desk as pd
from app.services.broker_adapter import BUY, SELL
from app.services.swing_backtest import CostModel
from app.services.trading_calendar import MARKET_TIMEZONE

logger = structlog.get_logger("portfolio_manual")

MANUAL, APPROVE_AND_SEND = "MANUAL", "APPROVE_AND_SEND"
ZERODHA, ROUTED = "ZERODHA", "ROUTED"
RESIDENT, NRI_TDS = "RESIDENT", "NRI_TDS"
OPEN = "OPEN"

STCG_TDS = Decimal("0.2392")  # 20% + 15% surcharge + 4% cess
LTCG_TDS = Decimal("0.1495")  # 12.5% + 15% surcharge + 4% cess
PROVISIONAL_TDS = STCG_TDS  # of the sale amount, blocked until T+2
SALE_DAY_HELD = Decimal("0.25")  # Zerodha lets a Non-PIS account reuse only 75% of a sale the same day
AUTO_READ_AT = time(15, 35)
RETRY_REFUSED_MINUTES = 15
NO_PLAN_AFTER = time(15, 15)  # a plan made by hand later than this could not be traded today
REHEARSAL_LEFT = "The rehearsal is not cleared yet, so no plan can be made. Clear it: Portfolio > Live > Rehearsal."
MAX_CSV_BYTES = 1_000_000
MAX_CSV_ROWS = 5_000
PAISA = Decimal("0.01")
ZERO = Decimal("0")


@dataclass(frozen=True)
class ZerodhaNriCosts(CostModel):
    """Zerodha NRI Non-PIS delivery: brokerage 0.5% or ₹100 an order, whichever is lower.

    Zerodha's NRI page says ₹50 and its pricing page ₹100; the higher is used so
    the estimate never flatters. DP charge ₹13.50 + GST per scrip per sale day.
    Statutory charges are CostModel's. Every figure is an estimate until a
    contract note is checked.
    """

    brokerage_rate: Decimal = Decimal("0.005")
    brokerage_cap: Decimal = Decimal("100")
    dp_charge_per_sale: Decimal = Decimal("15.93")

    def _fees(self, value: Decimal) -> Decimal:
        return min(value * self.brokerage_rate, self.brokerage_cap) + value * (self.exchange_rate + self.sebi_rate)

    def buy(self, value: Decimal) -> Decimal:
        return value * (self.stt_rate + self.stamp_rate) + self._fees(value) * (1 + self.gst_rate)

    def sell(self, value: Decimal) -> Decimal:
        return value * self.stt_rate + self._fees(value) * (1 + self.gst_rate) + self.dp_charge_per_sale


@dataclass(frozen=True)
class ZerodhaResidentCosts(CostModel):
    """Zerodha resident delivery: zero brokerage, DP charge ₹13.50 + GST per scrip per sale day."""

    brokerage_per_order: Decimal = Decimal("0")
    dp_charge_per_sale: Decimal = Decimal("15.93")


async def desk_costs(session: AsyncSession, cfg) -> CostModel:  # noqa: ANN001 - PortfolioLiveSettings
    from app.services.charges import swing_cost_model

    if cfg.broker == ZERODHA:
        return ZerodhaNriCosts() if cfg.tax_regime == NRI_TDS else ZerodhaResidentCosts()
    return await swing_cost_model(session)


# ---------------------------------------------------------------- reading trades (pure)


def symbol_key(symbol: str) -> str:
    """``RELIANCE``, ``RELIANCE-EQ``, ``reliance nse`` -> ``RELIANCE``."""
    text = str(symbol or "").strip().upper().split()[0] if str(symbol or "").strip() else ""
    return re.sub(r"-(EQ|BE|BZ|SM|ST)$", "", text)


_HEADERS = {
    "symbol": ("symbol", "tradingsymbol", "instrument", "scrip", "stock"),
    "side": ("tradetype", "transactiontype", "type", "side", "buysell"),
    "quantity": ("quantity", "qty", "filledquantity", "tradedqty", "tradedquantity"),
    "price": ("averageprice", "avgprice", "tradeprice", "tradedprice", "price", "rate"),
    "exchange": ("exchange",),
    "status": ("status",),
    "date": ("tradedate", "date", "orderexecutiontime", "executiontime", "time", "filltimestamp", "tradetime"),
    "product": ("product",),
    "trade_id": ("tradeid", "orderid", "tradeno", "orderno"),
}
_DONE_STATUSES = {"", "COMPLETE", "COMPLETED", "EXECUTED", "TRADED", "FILLED"}


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.lower())


def _date_of(text: str) -> date | None:
    text = text.strip()
    for pattern, order in ((r"(\d{4})-(\d{2})-(\d{2})", "ymd"), (r"(\d{2})[-/](\d{2})[-/](\d{4})", "dmy")):
        found = re.search(pattern, text)
        if found:
            a, b, c = (int(x) for x in found.groups())
            try:
                return date(a, b, c) if order == "ymd" else date(c, b, a)
            except ValueError:
                return None
    return None


def parse_tradebook(text: str, day: date) -> tuple[list[dict[str, Any]], list[str]]:
    """Trades from a Kite or Console tradebook / orders CSV. Returns (trades, warnings).

    Columns are found by name, so either export works: Console's tradebook
    (symbol, trade_type, quantity, price, trade_date, ...) or Kite's orders
    download (Instrument, Type, Qty., Avg. price, Status, Time). Rows of
    another date, rejected or cancelled-unfilled orders, and unreadable rows are
    left out and counted in the warnings.
    """
    if len(text.encode("utf-8")) > MAX_CSV_BYTES:
        raise ValueError("The file is larger than 1 MB; export only the day's trades.")
    text = text.lstrip("﻿")
    rows = list(csv.reader(io.StringIO(text)))
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        raise ValueError("The file is empty.")
    if len(rows) > MAX_CSV_ROWS:
        raise ValueError(f"The file has more than {MAX_CSV_ROWS} rows; export only the day's trades.")
    header = [_norm(cell) for cell in rows[0]]
    column: dict[str, int] = {}
    for field, names in _HEADERS.items():
        for name in names:
            if name in header:
                column[field] = header.index(name)
                break
    missing = [field for field in ("symbol", "side", "quantity", "price") if field not in column]
    if missing:
        raise ValueError(
            f"Could not find the column(s) {', '.join(missing)}. Export the tradebook from Console "
            "(Reports > Tradebook) or the executed orders from Kite, as CSV."
        )

    def cell(row: list[str], field: str) -> str:
        index = column.get(field)
        return row[index].strip() if index is not None and index < len(row) else ""

    trades: list[dict[str, Any]] = []
    other_day = skipped = unreadable = 0
    for row in rows[1:]:
        side = cell(row, "side").upper()
        side = {"B": BUY, "S": SELL}.get(side, side)
        if side not in {BUY, SELL}:
            unreadable += 1
            continue
        when = _date_of(cell(row, "date")) if "date" in column else None
        if when is not None and when != day:
            other_day += 1
            continue
        status = cell(row, "status").upper()
        qty_text = cell(row, "quantity").replace(",", "")
        filled_text = qty_text.split("/")[0].strip()
        try:
            quantity = int(Decimal(filled_text))
            price = Decimal(cell(row, "price").replace(",", "").replace("₹", "").strip())
        except (InvalidOperation, ValueError):
            unreadable += 1
            continue
        if status not in _DONE_STATUSES and not ("/" in qty_text and quantity > 0):
            skipped += 1
            continue
        if quantity <= 0 or price <= 0:
            skipped += 1
            continue
        trades.append(
            {
                "symbol": symbol_key(cell(row, "symbol")),
                "side": side,
                "quantity": quantity,
                "price": price,
                "exchange": cell(row, "exchange").upper(),
                "trade_id": cell(row, "trade_id"),
                "product": cell(row, "product").upper(),
            }
        )
    warnings = []
    if other_day:
        warnings.append(f"{other_day} row(s) from another date were left out (the plan is for {day.isoformat()}).")
    if skipped:
        warnings.append(f"{skipped} row(s) were not executed trades (rejected, cancelled or zero) and were left out.")
    if unreadable:
        warnings.append(f"{unreadable} row(s) could not be read and were left out.")
    if not trades:
        warnings.append("No executed trades for the plan's date were found in the file.")
    return trades, warnings


def match_fills(lines: list[dict], trades: list[dict], source: str) -> dict[str, Any]:
    """Spread the day's trades over the plan lines, by share and side, in line order.

    The total for a share and side is the sum of its trades, at their volume-
    weighted average price. Lines of the same share and side (a sell split into
    10% orders) are filled in order; anything beyond the plan goes onto the last
    of them, because it was bought or sold all the same. Trades with no plan line,
    and trades that are not delivery (MIS), are listed as outside the desk.
    """
    totals: dict[tuple[str, str], list[Decimal]] = {}
    outside: list[dict[str, Any]] = []
    for trade in trades:
        product = str(trade.get("product") or "")
        key = (symbol_key(trade["symbol"]), trade["side"])
        if product and product not in {"CNC", "DELIVERY", "D"}:
            outside.append(
                {**_row(key, trade["quantity"], trade["price"] * trade["quantity"]), "note": f"{product}, not delivery"}
            )
            continue
        qty_value = totals.setdefault(key, [ZERO, ZERO])
        qty_value[0] += trade["quantity"]
        qty_value[1] += trade["price"] * trade["quantity"]

    by_key: dict[tuple[str, str], list[dict]] = {}
    for line in sorted(lines, key=lambda x: int(x["n"])):
        by_key.setdefault((symbol_key(line["symbol"]), line["side"]), []).append(line)

    out_lines = []
    for key, group in by_key.items():
        quantity, value = totals.pop(key, [ZERO, ZERO])
        left = int(quantity)
        price = (value / quantity).quantize(PAISA) if quantity else None
        for i, line in enumerate(group):
            take = left if i == len(group) - 1 else min(left, int(line["quantity"]))
            left -= take
            out_lines.append({"n": int(line["n"]), "filled": take, "average_price": str(price) if take else None})
    for key, (quantity, value) in sorted(totals.items()):
        outside.append({**_row(key, int(quantity), value), "note": "not in the plan"})
    out_lines.sort(key=lambda x: x["n"])
    return {
        "source": source,
        "read_at": datetime.now(UTC).isoformat(),
        "lines": out_lines,
        "outside": outside,
        "warnings": [],
    }


def _row(key: tuple[str, str], quantity: int, value: Decimal) -> dict[str, Any]:
    return {
        "symbol": key[0],
        "side": key[1],
        "quantity": int(quantity),
        "average_price": str((value / quantity).quantize(PAISA)) if quantity else None,
    }


# ---------------------------------------------------------------- NRI TDS (pure)


def realised_gains(
    lots: list[dict], token: str, quantity: int, net_per_share: Decimal, sold: date
) -> tuple[Decimal, Decimal]:
    """(short-term, long-term) gain of selling ``quantity`` of ``token`` from the oldest lots. Does not change ``lots``."""
    short = long = ZERO
    left = quantity
    for lot in lots:
        if lot["token"] != token or left <= 0:
            continue
        take = min(left, int(lot["quantity"]))
        gain = (net_per_share - Decimal(str(lot["price"]))) * take
        if pd.is_short_term(date.fromisoformat(lot["buy_date"]), sold):
            short += gain
        else:
            long += gain
        left -= take
    return short.quantize(PAISA), long.quantize(PAISA)


def day_tds(short: Decimal, long: Decimal, carry: dict[str, str]) -> tuple[Decimal, dict[str, str]]:
    """The TDS on one day's gains, as Zerodha nets them, and the losses carried on.

    Losses carry forward within the financial year: a short-term loss offsets
    short- then long-term gains, a long-term loss only long-term gains. The
    ₹1.25 lakh LTCG exemption is not given at source.
    """
    st_loss, lt_loss = Decimal(carry.get("st_loss", "0")), Decimal(carry.get("lt_loss", "0"))
    if short < 0:
        st_loss, short = st_loss - short, ZERO
    if long < 0:
        lt_loss, long = lt_loss - long, ZERO
    use = min(short, st_loss)
    short, st_loss = short - use, st_loss - use
    use = min(long, lt_loss)
    long, lt_loss = long - use, lt_loss - use
    use = min(long, st_loss)
    long, st_loss = long - use, st_loss - use
    tds = (short * STCG_TDS + long * LTCG_TDS).quantize(PAISA)
    return tds, {"st_loss": str(st_loss), "lt_loss": str(lt_loss)}


# ---------------------------------------------------------------- book changes (pure)


def _tax(book_value: dict) -> dict:
    return book_value.setdefault("tax", {"years": {}, "entries": [], "refunds": []})


def book_confirmed(book_value: dict, plan: dict, costs: CostModel, today: date, regime: str) -> dict[str, Any]:
    """Book every line's new fills into lots and cash, with the day's estimated TDS. Returns what was booked."""
    from app.services.portfolio_live import apply_fills, new_fill

    short = long = sold = ZERO
    lots = [dict(lot) for lot in book_value["lots"]]
    for line in sorted(plan["lines"], key=lambda x: int(x["n"])):
        fill = new_fill(line)
        if fill is None or line["side"] != SELL:
            continue
        new, _price, value = fill
        sold += value
        net = (value - costs.sell(value)) / new
        st, lt = realised_gains(lots, line["token"], new, net, today)
        short, long = short + st, long + lt
        left = new  # consume the copy the same way apply_fills will
        for lot in lots:
            if lot["token"] != line["token"] or left <= 0:
                continue
            take = min(left, int(lot["quantity"]))
            lot["quantity"] = int(lot["quantity"]) - take
            left -= take
        lots = [lot for lot in lots if int(lot["quantity"]) > 0]

    cash_before = Decimal(book_value["cash"])
    apply_fills(book_value, plan, costs, today)
    booked = {"short_gain": str(short), "long_gain": str(long), "tds": "0"}
    if regime == NRI_TDS and (short or long):
        tax = _tax(book_value)
        year = str(pd.financial_year(today))
        tds, carry = day_tds(short, long, tax["years"].get(year, {}))
        tax["years"][year] = carry
        tax["entries"].append(
            {
                "date": today.isoformat(),
                "plan_id": plan["id"],
                "short_gain": str(short),
                "long_gain": str(long),
                "estimated": str(tds),
                "actual": None,
            }
        )
        book_value["cash"] = str((Decimal(book_value["cash"]) - tds).quantize(PAISA))
        booked["tds"] = str(tds)
    elif short or long:
        # Residents pay at filing, not at source: keep the FY STCG/LTCG ledger, deduct nothing.
        _tax(book_value)["entries"].append(
            {
                "date": today.isoformat(),
                "plan_id": plan["id"],
                "short_gain": str(short),
                "long_gain": str(long),
                "estimated": "0",
                "actual": None,
                "regime": RESIDENT,
            }
        )
    if regime == NRI_TDS and sold > 0:
        # Zerodha blocks 23.92% of the sale until T+2; the estimate above is already out of cash.
        blocked = max(sold * PROVISIONAL_TDS - Decimal(booked["tds"]), ZERO).quantize(PAISA)
        book_value.setdefault("blocked_sales", []).append({"date": today.isoformat(), "amount": str(blocked)})
    booked["cash_change"] = str((Decimal(book_value["cash"]) - cash_before).quantize(PAISA))
    return booked


def still_blocked(book_value: dict, calendar, today: date) -> Decimal:  # noqa: ANN001
    """Provisional TDS of recent sales that Zerodha has not released by ``today`` (released at T+2)."""
    total = ZERO
    for sale in book_value.get("blocked_sales") or []:
        day, sessions = date.fromisoformat(sale["date"]), 0
        while day < today and sessions < 2:
            day += timedelta(days=1)
            if calendar.session_for(day) is not None:
                sessions += 1
        if sessions < 2:
            total += Decimal(sale["amount"])
    return total


def merge_buys(lines: list[dict]) -> list[dict]:
    """One BUY a share: an entry and its top-up have the same limit, and he places each line by hand."""
    out: list[dict] = []
    first: dict[str, dict] = {}
    for line in lines:
        seen = first.get(line["token"]) if line["side"] == BUY else None
        if seen is not None and seen["limit_price"] == line["limit_price"]:
            seen["quantity"] = int(seen["quantity"]) + int(line["quantity"])
            continue
        line = {**line, "n": len(out) + 1}
        if line["side"] == BUY:
            first.setdefault(line["token"], line)
        out.append(line)
    return out


def set_actual_tds(book_value: dict, day: date, amount: Decimal) -> Decimal:
    """Replace the estimate for ``day`` with Zerodha's actual TDS. Returns the cash change."""
    if amount < 0:
        raise ValueError("TDS cannot be negative.")
    tax = _tax(book_value)
    entries = [e for e in tax["entries"] if e["date"] == day.isoformat()]
    if not entries:
        tax["entries"].append(
            {
                "date": day.isoformat(),
                "plan_id": None,
                "short_gain": "0",
                "long_gain": "0",
                "estimated": "0",
                "actual": None,
            }
        )
        entries = tax["entries"][-1:]
    booked = sum((Decimal(e["actual"] if e["actual"] is not None else e["estimated"]) for e in entries), ZERO)
    change = booked - amount
    entries[0]["actual"] = str(amount)
    for extra in entries[1:]:
        extra["actual"] = "0"
    book_value["cash"] = str((Decimal(book_value["cash"]) + change).quantize(PAISA))
    return change


def add_refund(book_value: dict, day: date, amount: Decimal, note: str) -> None:
    if amount <= 0:
        raise ValueError("A refund must be more than zero.")
    _tax(book_value)["refunds"].append({"date": day.isoformat(), "amount": str(amount), "note": note[:200]})
    book_value["cash"] = str((Decimal(book_value["cash"]) + amount).quantize(PAISA))


def tax_summary(book_value: dict | None) -> dict[str, str]:
    tax = (book_value or {}).get("tax") or {"entries": [], "refunds": []}
    estimated = sum((Decimal(e["estimated"]) for e in tax["entries"] if e.get("actual") is None), ZERO)
    actual = sum((Decimal(e["actual"]) for e in tax["entries"] if e.get("actual") is not None), ZERO)
    refunds = sum((Decimal(r["amount"]) for r in tax["refunds"]), ZERO)
    return {"tds_estimated": str(estimated), "tds_actual": str(actual), "refunds": str(refunds)}


def apply_reading(plan: dict, edits: list[dict]) -> list[str]:
    """Put the confirmed figures on the plan lines. Returns problems; empty means it may be booked."""
    lines = {int(line["n"]): line for line in plan["lines"]}
    reading = {int(row["n"]): row for row in (plan.get("reading") or {}).get("lines", [])}
    problems: list[str] = []
    staged: dict[int, tuple[int, str | None, str]] = {}
    notes: list[str] = []
    for edit in edits:
        n = int(edit["n"])
        line = lines.get(n)
        if line is None:
            problems.append(f"Line {n} is not in this plan.")
            continue
        filled = int(edit["filled"])
        price = edit.get("average_price")
        if filled < int(line.get("applied") or 0):
            problems.append(f"Line {n} ({line['symbol']}): {filled} is less than the {line['applied']} already booked.")
            continue
        if filled > 0:
            try:
                if price is None or Decimal(str(price)) <= 0:
                    raise InvalidOperation
                price = str(Decimal(str(price)).quantize(PAISA))
            except (InvalidOperation, ValueError):
                problems.append(f"Line {n} ({line['symbol']}): give the average price.")
                continue
        else:
            price = None
        if filled and filled == int(line.get("applied") or 0) and price != line.get("average_price"):
            # Booked already: the line keeps the price its cash and lot were booked at.
            notes.append(
                f"{line['symbol']}: already booked at {line['average_price']}; {price} was not applied. "
                "Record the difference as a cash correction."
            )
            price = line["average_price"]
        read = reading.get(n)
        same = read is not None and int(read["filled"]) == filled and (read.get("average_price") == price or not filled)
        source = (plan.get("reading") or {}).get("source", "MANUAL") if same else "MANUAL"
        staged[n] = (filled, price, source)

    # A sell beyond the desk's own shares would book shares it never had.
    if not problems:
        problems.extend(_oversold(plan, staged))
    if problems:
        return problems
    for n, (filled, price, source) in staged.items():
        line = lines[n]
        line["filled"], line["average_price"], line["fill_source"] = filled, price, source
    for note in notes:
        if note not in plan["warnings"]:
            plan["warnings"].append(note)
    return []


def _oversold(plan: dict, staged: dict[int, tuple[int, str | None, str]]) -> list[str]:
    planned: dict[str, int] = {}
    names: dict[str, str] = {}
    for line in plan["lines"]:
        if line["side"] == SELL:
            filled = staged.get(int(line["n"]), (int(line.get("filled") or 0), None, ""))[0]
            planned[line["token"]] = planned.get(line["token"], 0) + filled
            names[line["token"]] = line["symbol"]
    limit = plan.get("sell_limits") or {}
    return [
        f"{names[token]}: {qty} sold but the desk held {limit.get(token, 0)}; the rest was not the desk's to book."
        for token, qty in planned.items()
        if qty > int(limit.get(token, 0))
    ]


def copy_text(plan: dict) -> str:
    """The order list as plain text, sells first, for placing on Kite."""
    rows = [f"Plan {plan['month']} ({plan['variant']}), made {plan['created_on']}"]
    for side in (SELL, BUY):
        for line in plan["lines"]:
            if line["side"] == side:
                rows.append(f"{side} {line['symbol']} {line['quantity']} CNC LIMIT {line['limit_price']}")
    return "\n".join(rows)


# ---------------------------------------------------------------- the flow (database)


def _check_plan(plan: dict | None, plan_id: str) -> dict:
    if not plan or plan["id"] != plan_id:
        raise ValueError("That plan is no longer the current one; reload and check the new plan.")
    if plan.get("mode") != MANUAL or plan["status"] != OPEN:
        raise ValueError(f"Only an open manual plan can take fills (this one is {plan['status']}).")
    return plan


def _still_time(clock: time | None) -> None:
    if (clock or datetime.now(MARKET_TIMEZONE).time()) >= NO_PLAN_AFTER:
        raise ValueError("It is too late to place orders today. The next plan is made at 9:00 AM on a trading day.")


async def replan(
    session: AsyncSession,
    settings,  # noqa: ANN001
    calendar,  # noqa: ANN001
    today: date,
    *,
    skip_broker_check: bool,
    user_id,  # noqa: ANN001
    clock: time | None = None,
) -> dict:
    """Make today's plan now, by hand: after a refusal, or without the Zerodha holdings check."""
    from app.services import portfolio_live as pl

    cfg = await pl.live_settings(session)
    if not cfg.enabled or cfg.mode != MANUAL:
        raise ValueError("The desk must be switched on and in manual mode.")
    if calendar.session_for(today) is None:
        raise ValueError("Today is not a trading day.")
    _still_time(clock)
    await pl.lock_desk(session)
    plan = await pl.current_plan(session)
    if plan is not None and plan["status"] in (*pl.ACTIVE, pl.CLOSING, OPEN):
        raise ValueError("A plan is still open. Confirm its fills and close it first.")
    book_value = await pl.book(session)
    if book_value is None:
        await pl._put(session, pl.BOOK_KEY, pl.new_book(Decimal(str(cfg.capital)), today))
        book_value = await pl.book(session)
    if book_value.get("rehearsal"):
        raise ValueError("The rehearsal's book is still here. Clear it first.")
    reason = pl.not_due_reason(book_value, calendar, today, cfg.plan_from_day)
    if reason:
        raise ValueError(reason)
    plan = await pl.propose(session, settings, calendar, today, skip_broker_check=skip_broker_check)
    plan["made_by_hand"] = {"by": str(user_id) if user_id else None, "skip_broker_check": skip_broker_check}
    await pl.save_plan(session, plan, "manual_replan", user_id)
    await session.commit()
    await announce(settings, plan, "proposed")
    return plan


async def read_from_kite(session: AsyncSession, settings, plan_id: str, today: date) -> dict:  # noqa: ANN001
    """Today's trades from Zerodha, matched to the plan (not booked)."""
    from app.services import portfolio_live as pl
    from app.services import zerodha_read as zr
    from app.services.credential_store import effective_settings

    plan = _check_plan(await pl.current_plan(session), plan_id)
    if plan["created_on"] != today.isoformat():
        raise ValueError(
            "Zerodha's API gives only today's trades, and this plan is from "
            f"{plan['created_on']}. Upload that day's tradebook CSV instead."
        )
    reader = await zr.KiteReader.connect(await effective_settings(settings))
    trades = zr.normalise_trades(await reader.trades())
    # Only now, so Zerodha's answer is not waited for with the desk held; and the
    # plan is read again, because it may have been confirmed or closed meanwhile.
    await pl.lock_desk(session)
    plan = _check_plan(await pl.current_plan(session), plan_id)
    reading = match_fills(plan["lines"], trades, "KITE")
    plan["reading"] = reading
    await pl.save_plan(session, plan, "fills_read")
    await session.commit()
    return plan


async def read_from_csv(session: AsyncSession, plan_id: str, filename: str, text: str) -> dict:
    """A tradebook exported from Kite or Console, matched to the plan (not booked)."""
    from app.services import portfolio_live as pl

    await pl.lock_desk(session)
    plan = _check_plan(await pl.current_plan(session), plan_id)
    trades, warnings = parse_tradebook(text, date.fromisoformat(plan["created_on"]))
    reading = match_fills(plan["lines"], trades, "CSV")
    reading["warnings"] = warnings
    reading["filename"] = filename[:120]
    plan["reading"] = reading
    await pl.save_plan(session, plan, "fills_uploaded")
    await session.commit()
    return plan


async def confirm(session: AsyncSession, plan_id: str, edits: list[dict], user_id, today: date) -> dict:  # noqa: ANN001
    """Book the figures he confirmed. Lines left out keep what they had."""
    from app.services import portfolio_live as pl

    await pl.lock_desk(session)
    plan = _check_plan(await pl.current_plan(session), plan_id)
    problems = apply_reading(plan, edits)
    if problems:
        raise ValueError(" ".join(problems))
    cfg = await pl.live_settings(session)
    book_value = await pl.book(session)
    booked = book_confirmed(
        book_value, plan, await desk_costs(session, cfg), date.fromisoformat(plan["created_on"]), cfg.tax_regime
    )
    plan.setdefault("confirmations", []).append(
        {"at": datetime.now(UTC).isoformat(), "by": str(user_id) if user_id else None, **booked}
    )
    short_by = "The desk's cash is below zero: more was bought than the plan had money for. Check it against Kite."
    if Decimal(book_value["cash"]) < 0 and short_by not in plan["warnings"]:
        plan["warnings"].append(short_by)
    await pl._put(session, pl.BOOK_KEY, book_value)
    await pl.save_plan(session, plan, "fills_confirmed", user_id)
    await session.commit()
    return plan


async def close_day(session: AsyncSession, plan_id: str, finish_month: bool, user_id, reason: str) -> dict:  # noqa: ANN001
    """End this plan. What is unfilled is planned again next trading day, unless the month is finished."""
    from app.services import portfolio_live as pl

    await pl.lock_desk(session)
    plan = _check_plan(await pl.current_plan(session), plan_id)
    unbooked = [
        line["symbol"] for line in plan["lines"] if int(line.get("filled") or 0) > int(line.get("applied") or 0)
    ]
    if unbooked:
        raise ValueError(f"Confirm the fills first; not booked yet: {', '.join(unbooked)}.")
    reading = {int(r["n"]): int(r["filled"]) for r in (plan.get("reading") or {}).get("lines", [])}
    unconfirmed = [
        line["symbol"] for line in plan["lines"] if reading.get(int(line["n"]), 0) > int(line.get("applied") or 0)
    ]
    if unconfirmed:
        raise ValueError(f"The last reading shows fills not yet confirmed: {', '.join(unconfirmed)}.")
    complete = all(int(line.get("applied") or 0) >= int(line["quantity"]) for line in plan["lines"])
    plan["status"] = pl.CLOSED
    plan["closed_reason"] = reason
    book_value = await pl.book(session)
    month = book_value["months"].setdefault(plan["month"], {"attempts": 1})
    if complete:
        month["done"] = "FILLED"
    elif finish_month:
        month["done"] = "FINISHED_BY_HAND"
    elif int(month.get("attempts", 0)) >= pl.MAX_ATTEMPTS:
        month["done"] = "GAVE_UP"
        plan["warnings"].append(
            f"That was the month's last of {pl.MAX_ATTEMPTS} plan days. What did not fill waits for next month's plan."
        )
    await pl._put(session, pl.BOOK_KEY, book_value)
    await pl.save_plan(session, plan, "closed", user_id)
    await session.commit()
    return plan


async def record_tds(session: AsyncSession, day: date, amount: Decimal, user_id) -> dict:  # noqa: ANN001
    from app.db.models import AuditLog
    from app.services import portfolio_live as pl

    await pl.lock_desk(session)
    book_value = await pl.book(session)
    if book_value is None:
        raise ValueError("The desk has no book yet.")
    change = set_actual_tds(book_value, day, amount)
    await pl._put(session, pl.BOOK_KEY, book_value)
    session.add(
        AuditLog(
            user_id=user_id,
            event_type="portfolio_live.tds_actual",
            metadata_json={"date": day.isoformat(), "amount": str(amount), "cash_change": str(change)},
        )
    )
    await session.commit()
    return book_value


async def record_refund(session: AsyncSession, day: date, amount: Decimal, note: str, user_id) -> dict:  # noqa: ANN001
    from app.db.models import AuditLog
    from app.services import portfolio_live as pl

    await pl.lock_desk(session)
    book_value = await pl.book(session)
    if book_value is None:
        raise ValueError("The desk has no book yet.")
    add_refund(book_value, day, amount, note)
    await pl._put(session, pl.BOOK_KEY, book_value)
    session.add(
        AuditLog(
            user_id=user_id,
            event_type="portfolio_live.tax_refund",
            metadata_json={"date": day.isoformat(), "amount": str(amount)},
        )
    )
    await session.commit()
    return book_value


async def rehearse(
    session: AsyncSession,
    settings,  # noqa: ANN001
    calendar,  # noqa: ANN001
    today: date,
    user_id,  # noqa: ANN001
    clock: time | None = None,
) -> dict:
    """A one-share plan to try the whole manual day with real trades, on a book of its own.

    The first call makes the real plan as if today were the plan day (candles,
    ranking, Zerodha holdings) and keeps one share of its cheapest buy. Once
    that share is booked, the next call, on a later trading day, is a plan to
    sell it. ``clear_rehearsal`` then removes the book, so the real desk starts
    empty with its own starting capital and first month. Nothing is sent.
    """
    from app.services import portfolio_live as pl

    cfg = await pl.live_settings(session)
    if cfg.mode != MANUAL:
        raise ValueError("A rehearsal needs manual mode.")
    if calendar.session_for(today) is None:
        raise ValueError("Today is not a trading day.")
    _still_time(clock)
    await pl.lock_desk(session)
    plan = await pl.current_plan(session)
    if plan is not None and plan["status"] in (*pl.ACTIVE, pl.CLOSING, pl.PROPOSED, OPEN):
        raise ValueError("A plan is still open. Confirm its fills and close it first.")
    book_value = await pl.book(session)
    # Switching the desk on makes an empty book at once; nothing is lost by rehearsing on top of it.
    if book_value is not None and not book_value.get("rehearsal") and not pl.book_unused(book_value):
        raise ValueError("The desk's real book has started, so a rehearsal is no longer possible.")
    lots = (book_value or {}).get("lots") or []
    if lots:
        plan = await _rehearsal_sale(session, settings, cfg, lots, calendar, today)
    else:
        await pl._put(session, pl.BOOK_KEY, {**pl.new_book(Decimal(str(cfg.capital)), today), "rehearsal": True})
        plan = await pl.propose(session, settings, calendar, today, rehearsal=True)
        buys = [line for line in plan["lines"] if line["side"] == BUY]
        if plan["status"] == OPEN and buys:
            line = min(buys, key=lambda x: (Decimal(x["limit_price"]), x["symbol"]))
            plan["lines"] = [{**line, "n": 1, "quantity": 1, "reason": "rehearsal: one share"}]
            plan["warnings"] = [w for w in plan["warnings"] if line["symbol"] in w]
        elif not plan["refused"]:
            plan["status"], plan["refused"] = pl.REJECTED, "The rule has nothing to buy today, so there is no share."
    plan["rehearsal"] = True
    await pl.save_plan(session, plan, "rehearsal", user_id)
    await session.commit()
    await announce(settings, plan, "proposed")
    return plan


async def _rehearsal_sale(session: AsyncSession, settings, cfg, lots: list[dict], calendar, today: date) -> dict:  # noqa: ANN001
    from uuid import uuid4

    from app.services import portfolio_live as pl
    from app.services.price_ticks import TICK, round_to_tick
    from app.services.swing_data import load_daily
    from app.services.trading_symbols import instrument_tick_size

    lot = lots[0]
    token, held = lot["token"], pl.holdings(lots)[lot["token"]]
    if date.fromisoformat(lot["buy_date"]) >= today:
        raise ValueError("Bought today. A Non-PIS account is delivery only: sell it from the next trading day.")
    broker, note = await pl._manual_broker_holdings(settings, lots, cfg.broker != ZERODHA)
    if broker.get(token, 0) < held:
        raise ValueError(f"Zerodha shows {broker.get(token, 0)} {lot['symbol']}, the book {held}. Check Kite first.")
    bars = await load_daily(session, token, from_date=today - timedelta(days=15), to_date=today - timedelta(days=1))
    if not bars:
        raise ValueError(f"No recent daily candle for {lot['symbol']}.")
    close = bars[-1].close
    band = Decimal(str(cfg.limit_band_percent)) / 100
    tick = await instrument_tick_size(session, token) or TICK
    return {
        "id": uuid4().hex,
        "created_on": today.isoformat(),
        "created_at": datetime.now(UTC).isoformat(),
        "month": pl.month_key(today),
        "variant": cfg.variant,
        "mode": MANUAL,
        "status": OPEN,
        "lines": [
            {
                "n": 1,
                "side": SELL,
                "token": token,
                "symbol": lot["symbol"],
                "quantity": held,
                "ref_price": str(close),
                "limit_price": str(round_to_tick(close * (1 - band), SELL, tick=tick)),
                "reason": "rehearsal: sell it again",
                "status": pl.L_PENDING,
                "submission_id": None,
                "filled": 0,
                "average_price": None,
                "applied": 0,
                "detail": "",
            }
        ],
        "warnings": [note] if note else [],
        "refused": None,
        "sell_limits": {token: held},
    }


async def clear_rehearsal(session: AsyncSession, user_id, reason: str, discard_shares: bool = False) -> None:  # noqa: ANN001
    """Remove a rehearsal's book and plan (kept in the audit log). Never touches a real book."""
    from app.db.models import ApplicationSetting, AuditLog
    from app.services import portfolio_live as pl

    await pl.lock_desk(session)
    book_value = await pl.book(session)
    plan = await pl.current_plan(session)
    if not (book_value or {}).get("rehearsal"):
        raise ValueError("There is no rehearsal to clear; the desk's real book is never removed here.")
    if plan is not None and plan["status"] == OPEN:
        raise ValueError("The rehearsal plan is still open. Confirm its fills and close it first.")
    if book_value["lots"] and not discard_shares:
        names = ", ".join(f"{lot['symbol']} x {lot['quantity']}" for lot in book_value["lots"])
        raise ValueError(
            f"The rehearsal still holds {names}. Sell and book it, or confirm you will handle it yourself."
        )
    session.add(
        AuditLog(
            user_id=user_id,
            event_type="portfolio_live.rehearsal_cleared",
            metadata_json={"reason": reason[:300], "book": book_value, "plan": plan},
        )
    )
    for key in (pl.BOOK_KEY, pl.PLAN_KEY):
        row = await session.get(ApplicationSetting, key)
        if row is not None:
            await session.delete(row)
    await session.commit()


async def manual_tick(settings, calendar, now: datetime) -> str:  # noqa: ANN001
    """Every two minutes in market hours. Plans, and reads fills at 3:35 PM. Never sends anything."""
    from app.db.session import SessionLocal
    from app.services import portfolio_live as pl

    today, clock = now.date(), now.time()
    if calendar.session_for(today) is None:
        return "closed"
    async with SessionLocal() as session:
        await pl.lock_desk(session)
        cfg = await pl.live_settings(session)
        plan = await pl.current_plan(session)
        if plan is not None and plan["status"] == OPEN:
            if cfg.broker != ZERODHA:
                # Manual mode on the routed broker: Zerodha's API is not the account's
                # tradebook, so fills come from an uploaded CSV or are entered by hand.
                return "open"
            if (
                plan["created_on"] == today.isoformat()
                and clock >= AUTO_READ_AT
                and plan.get("auto_read_on") != today.isoformat()
            ):
                plan["auto_read_on"] = today.isoformat()
                await pl.save_plan(session, plan)
                await session.commit()
                try:
                    plan = await read_from_kite(session, settings, plan["id"], today)
                except Exception as exc:  # noqa: BLE001 - he can read again or upload the CSV
                    logger.warning("portfolio_manual.auto_read_failed", error=str(exc))
                    await announce(settings, plan, "read_failed", detail=str(exc))
                    return "read_failed"
                await announce(settings, plan, "read")
                return "read"
            return "open"
        if not cfg.enabled:
            return "disabled"
        book_value = await pl.book(session)
        if book_value is None:
            await pl._put(session, pl.BOOK_KEY, pl.new_book(Decimal(str(cfg.capital)), today))
            await session.commit()
            await pl.lock_desk(session)
            book_value = await pl.book(session)
        if book_value.get("rehearsal"):
            due = pl.first_trading_day(calendar, today, cfg.plan_from_day) == today
            if due and clock >= pl.PLAN_AT and book_value.get("blocked_on") != today.isoformat():
                book_value["blocked_on"] = today.isoformat()
                await pl._put(session, pl.BOOK_KEY, book_value)
                await session.commit()
                await _send(settings, f"⛔ <b>SIP PLAN NOT MADE</b>\n\n{REHEARSAL_LEFT}")
                return "rehearsal"
            return "idle"
        if not (pl.PLAN_AT <= clock < pl.LAST_PLAN_AT) or not pl.month_due(
            book_value, calendar, today, cfg.plan_from_day
        ):
            return "idle"
        fresh = plan is None or plan["created_on"] != today.isoformat()
        retry = (
            not fresh
            and plan["status"] == pl.REJECTED
            and plan.get("refused")
            and not plan.get("rejected_reason")
            and (now - datetime.fromisoformat(plan.get("tried_at") or plan["created_at"])).total_seconds()
            >= RETRY_REFUSED_MINUTES * 60
        )
        if not (fresh or retry):
            return "idle"
        plan = await pl.propose(session, settings, calendar, today)
        plan["tried_at"] = now.isoformat()
        await pl.save_plan(session, plan)
        await session.commit()
        if fresh or plan["status"] != pl.REJECTED:
            await announce(settings, plan, "proposed")
        return "proposed"


async def remind(settings, calendar, now: datetime | None = None) -> str:  # noqa: ANN001
    """7:30 PM: if the next trading day makes a plan, say so, and ask for the Zerodha login that morning."""
    from app.db.session import SessionLocal
    from app.services import portfolio_live as pl

    local = (now or datetime.now(UTC)).astimezone(MARKET_TIMEZONE)
    async with SessionLocal() as session:
        cfg = await pl.live_settings(session)
        book_value = await pl.book(session)
        plan = await pl.current_plan(session)
    if not cfg.enabled or cfg.mode not in (MANUAL, APPROVE_AND_SEND):
        return "disabled"
    rehearsing = bool((book_value or {}).get("rehearsal"))
    if rehearsing:
        book_value = None
    day = local.date() + timedelta(days=1)
    for _ in range(10):
        if calendar.session_for(day) is not None:
            break
        day += timedelta(days=1)
    else:
        return "no_session"
    due = (
        pl.month_due(book_value, calendar, day, cfg.plan_from_day)
        if book_value
        else pl.first_trading_day(calendar, day, cfg.plan_from_day) == day
    )
    if not due:
        return "not_due"
    open_note = (
        "\n⚠️ An earlier plan is still open: confirm its fills and close it, or no new plan can be made."
        if plan and plan["status"] == OPEN
        else ""
    )
    if rehearsing:
        open_note += f"\n⚠️ {REHEARSAL_LEFT}"
    if cfg.mode == MANUAL and cfg.broker == ZERODHA:
        action = (
            "Log in to Zerodha in the app between 6:00 and 9:00 AM that morning (Portfolio > Live). "
            "A login made tonight ends at 6:00 AM, before the plan reads your holdings."
        )
    elif cfg.mode == MANUAL:
        action = "The plan is made at 9:00 AM. Place the orders yourself, then upload the tradebook CSV to book them."
    else:
        action = (
            "The plan is made at 9:00 AM and waits for your Approve. Check the broker login, "
            "funds for the month's SIP and the DDPI/eDIS authorisation for sells before then."
        )
    if cfg.mode == APPROVE_AND_SEND and plan and plan["status"] in (*pl.ACTIVE, pl.CLOSING):
        open_note = f"\n⚠️ An earlier plan is still {plan['status']}."
    await _send(settings, f"\U0001f5d3 <b>SIP PLAN {day.strftime('%a %d %b')}, 9:00 AM</b>\n\n{action}" + open_note)
    return "reminded"


async def _send(settings, text: str) -> None:  # noqa: ANN001
    try:
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        if effective.telegram_is_configured:
            await TelegramNotificationService(effective).send_message(text, parse_mode="HTML")
    except Exception as exc:  # noqa: BLE001 - a missed message never stops the desk
        logger.warning("portfolio_manual.telegram_failed", error=str(exc))


async def announce(settings, plan: dict, what: str, detail: str = "") -> None:  # noqa: ANN001
    from html import escape

    if what == "proposed" and plan["status"] == "REJECTED":
        text = (
            f"⛔ <b>SIP PLAN NOT MADE</b> {plan['month']}\n\n{escape(str(plan.get('refused') or ''))}\n\n"
            "It is tried again every 15 minutes until 2:00 PM, or press Make plan on the Portfolio screen."
        )
    elif what == "proposed" and plan["status"] == OPEN:
        rows = [
            f"{line['side']} {escape(line['symbol'])} {line['quantity']} @ {line['limit_price']}"
            for line in plan["lines"]
        ]
        text = (
            ("\U0001f9ea <b>REHEARSAL, one share</b>\n" if plan.get("rehearsal") else "")
            + f"\U0001f4cb <b>SIP PLAN {plan['month']}</b> ({plan['variant']}) — place these on Kite, sells first\n\n"
            + "\n".join(rows[:40])
            + (f"\n… and {len(rows) - 40} more" if len(rows) > 40 else "")
            + "".join(f"\n⚠️ {escape(w)}" for w in plan["warnings"][:5])
            + "\n\nCNC LIMIT orders. The app sends nothing."
        )
    elif what == "proposed":
        text = f"✅ <b>SIP PLAN {plan['month']}</b>: nothing to trade this month."
    elif what == "read":
        reading = plan.get("reading") or {}
        full = sum(
            1
            for row in reading.get("lines", [])
            for line in plan["lines"]
            if int(line["n"]) == int(row["n"]) and int(row["filled"]) >= int(line["quantity"])
        )
        text = (
            f"\U0001f4e5 <b>SIP FILLS READ</b> {plan['month']}\n\n{full} of {len(plan['lines'])} lines filled in full"
            + (f", {len(reading.get('outside', []))} trade(s) outside the plan" if reading.get("outside") else "")
            + ".\n\nCheck and press Confirm on the Portfolio screen. Nothing is booked until you do."
        )
    else:
        text = (
            f"⚠️ <b>SIP FILLS NOT READ</b> {plan['month']}\n\n{escape(detail)}\n\n"
            "Read again from the Portfolio screen, or upload the day's tradebook CSV from Kite / Console."
        )
    await _send(settings, text)
