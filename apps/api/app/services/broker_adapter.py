"""One order shape, two brokers behind it.

The live-execution layer was written against Firstock and speaks Firstock's
vocabulary throughout: ``tradingSymbol``, ``priceType``, ``B`` and ``S``,
``remarks``. Upstox speaks a different one — ``instrument_token``,
``order_type``, ``BUY`` and ``SELL``, ``tag`` — and an operator is now allowed
to choose between them, so the execution path cannot keep speaking either.

This module is the seam. ``BrokerOrder`` describes an order in terms the system
already holds, and each adapter translates it on the way out. Everything above
this line — the write-ahead record, the gates, the approval flow, the recovery
lookup — stays broker-agnostic, which is what makes adding a third broker a new
file rather than an edit to the code that can place orders.

Four things the adapters are responsible for, and the reasons they are here
rather than at the call site:

**Identity.** Both brokers accept a client-chosen string on a placement and echo
it back on the order book, and it is the only thing that can resolve a
submission whose response was lost. Upstox calls it ``tag``, Firstock calls it
``remarks``, and each adapter knows which. ``find_client_order_id`` reads it back
out, so recovery never has to know which broker it is talking to.

**Instrument naming.** Upstox takes the ``instrument_token`` the scanner already
holds, unchanged. Firstock needs a translated ``tradingSymbol``, and that
translation can fail — for an index, or for a name with no verified mapping. A
failure there is a refusal, not an exception, because the caller is deciding
whether to send an order and needs an answer either way.

**Outcome classification.** Both adapters return the same three outcomes.
Collapsing UNKNOWN into REJECTED produces duplicate live orders and into
ACCEPTED produces phantom positions, so the distinction is preserved across the
seam rather than re-derived on the other side of it.

**Reading broker state back.** Reconciliation and recovery are worth testing
exhaustively, and they can only be tested against one shape — so the order book
and position book are normalised here into ``BrokerOrderRecord`` and
``BrokerPositionRecord`` rather than parsed at two call sites that would then
each need a Firstock case and an Upstox case. Statuses map onto a canonical set,
and a status that no map recognises becomes ``STATUS_UNREADABLE`` rather than
falling into the gap between "open" and "terminal", where it would be ignored.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.trading_calendar import MARKET_TIMEZONE

ACCEPTED = "ACCEPTED"
REJECTED = "REJECTED"
UNKNOWN = "UNKNOWN"

# Canonical vocabulary. Adapters translate outward; nothing above this line uses
# a broker's own spelling.
BUY = "BUY"
SELL = "SELL"
MARKET = "MARKET"
LIMIT = "LIMIT"
STOP_LIMIT = "SL"
STOP_MARKET = "SL-M"
INTRADAY = "INTRADAY"
DELIVERY = "DELIVERY"

BROKER_UPSTOX = "UPSTOX"
BROKER_FIRSTOCK = "FIRSTOCK"
BROKER_FYERS = "FYERS"
SUPPORTED_BROKERS = frozenset({BROKER_UPSTOX, BROKER_FIRSTOCK, BROKER_FYERS})

# Canonical order statuses. Each broker's own spelling is mapped onto these, and
# anything a map does not recognise becomes STATUS_UNREADABLE rather than being
# quietly dropped into "not open, not terminal" — a status we cannot read is a
# state we cannot reconcile, and callers have to be able to see that.
STATUS_OPEN = "OPEN"
STATUS_COMPLETE = "COMPLETE"
STATUS_CANCELLED = "CANCELLED"
STATUS_REJECTED = "REJECTED"
STATUS_UNREADABLE = "UNREADABLE"

OPEN_STATUSES = frozenset({STATUS_OPEN})
TERMINAL_STATUSES = frozenset({STATUS_COMPLETE, STATUS_CANCELLED, STATUS_REJECTED})

# Order-book keys that may carry the identifier we sent, per broker, in
# preference order. Module-level because the Firstock contract probe reports on
# them: whether the order book echoes ``remarks`` is the one dependency of live
# recovery that Firstock's documentation does not confirm, and the diagnostic
# that answers it has to check the same names this code does.
UPSTOX_CLIENT_ID_KEYS = ("tag",)
FIRSTOCK_CLIENT_ID_KEYS = ("remarks", "remark", "Remarks")


@dataclass(frozen=True)
class BrokerOrder:
    """One order, in the terms this system already holds."""

    instrument_token: str
    side: str
    quantity: int
    order_type: str
    product: str
    price: Decimal
    client_order_id: str
    trigger_price: Decimal = Decimal("0")
    validity: str = "DAY"


@dataclass(frozen=True)
class BrokerOrderDescription:
    """Exactly what the broker will be asked for, resolved before it is asked.

    This exists so the write-ahead record can name the order in the broker's own
    terms. A record that stored only the canonical form would say "BUY 10 of
    NSE_EQ|INE002A01018" while the broker was asked for "B 10 RELIANCE-EQ", and
    an operator resolving an UNKNOWN at two in the afternoon would be doing the
    translation by hand, from memory, against a live position.

    ``resolved`` is false when the instrument cannot be named at this broker —
    an index, or a symbol with no verified mapping. That is a refusal the caller
    has to see before it writes anything down, not an exception thrown from
    inside a send.
    """

    resolved: bool
    exchange: str = ""
    symbol: str = ""
    side: str = ""
    order_type: str = ""
    product: str = ""
    validity: str = ""
    detail: str = ""


@dataclass(frozen=True)
class BrokerSubmission:
    """What came back, classified identically whichever broker answered."""

    status: str
    broker_order_ids: list[str] = field(default_factory=list)
    detail: str = ""
    failure_code: str | None = None
    failure_name: str | None = None

    @property
    def is_unknown(self) -> bool:
        return self.status == UNKNOWN


@dataclass(frozen=True)
class BrokerOrderRecord:
    """One order-book row, in terms reconciliation and recovery can use.

    Normalising here rather than at the call site is the point of the seam: the
    reconciliation logic is worth testing exhaustively, and it can only be
    tested against one shape. ``raw`` is kept so an operator-facing report can
    still show what the broker actually said.
    """

    broker_order_id: str
    client_order_id: str | None
    status: str
    symbol: str
    # The fields a person reads on an order book. Parsed here, in the adapter,
    # because the brokers name them differently and a route that reached into
    # ``raw`` to display them would put broker vocabulary back on the far side
    # of the seam this class exists to hold.
    #
    # Every one is optional and None means "the broker did not say" -- never
    # zero, which would read as a quantity or a price the broker reported.
    side: str | None = None
    order_type: str | None = None
    quantity: int | None = None
    filled_quantity: int | None = None
    average_price: Decimal | None = None
    placed_at: str | None = None
    # The two fields that explain a stop. ``average_price`` is meaningless on an
    # order that never filled -- a rejected stop reads ₹0.00 -- while the
    # trigger is the whole of what was asked for, and the broker's own message
    # is the whole of why it was refused. Both were sitting unparsed in ``raw``
    # on the day an operator had to open the broker's app to find out that a
    # trigger price was not a multiple of the tick size.
    trigger_price: Decimal | None = None
    status_message: str | None = None
    # ``limit_price`` is what the broker is resting the order at, which is not
    # always the kind of order we asked for. On 8 October two protective stops
    # went out as SL-M; Upstox's book answered "SL" for the one still resting
    # and "LIMIT" for the one that had triggered, and the triggered one filled
    # at exactly its trigger. Any of three things explains that -- a protected
    # market order, a conversion to stop-limit, or a 9-share fill that simply
    # landed on the bid -- and the order's own limit price tells them apart.
    # It was sitting unparsed in ``raw`` while the question was open.
    limit_price: Decimal | None = None
    # When the exchange acted, as against ``placed_at``, when it was asked.
    # A stop's placement time says nothing about when it was hit, so a day's
    # orders could be read without being able to tell a stop that triggered in
    # forty seconds from one that held for three hours.
    exchange_at: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def _normalise_position_product(raw: Any) -> str | None:
    text = str(raw or "").strip().upper()
    if not text:
        return None
    if text in {"I", "INTRADAY", "MIS"}:
        return INTRADAY
    if text in {"D", "DELIVERY", "C", "CNC"}:
        return DELIVERY
    return text


@dataclass(frozen=True)
class BrokerPositionRecord:
    """One position-book row.

    ``net_quantity`` is None when the broker's value could not be parsed, never
    zero. Zero means flat, which means safe; unreadable means the exposure is
    unknown, which is the opposite, and collapsing the two would turn a reason
    to stop into a reason to continue.

    ``day_pnl`` is realised plus unrealised for this position, and follows the
    same rule for the same reason: the daily stop is computed from it, and a
    position whose P&L we cannot read is a day whose P&L we cannot bound.

    ``instrument_token`` exists because ``symbol`` could not be joined against
    anything. An order is placed against a token; the position book reports a
    tradable name. On Upstox those are "NSE_EQ|INE397D01024" and "BHARTIARTL",
    and every piece of code that tried to match an order to the position it
    opened compared one against the other and concluded there was no position:
    no protective stop was placed behind a real fill, the reconciler called the
    position unexplained and blocked trading, and the exit manager reported an
    entry it could not find. One live short, three failures, one mismatch.

    So the token travels with the row and is the join key; ``symbol`` is for
    operators to read. It is optional only because a broker may not return it,
    and a row without one still has to be reportable.
    """

    symbol: str
    net_quantity: Decimal | None
    day_pnl: Decimal | None = None
    # Split as well as combined, because an operator reading a position asks
    # two different questions of it: what has this already cost or made
    # (realised), and what is still moving (unrealised). ``day_pnl`` stays the
    # sum because the daily stop is measured on it and must not change meaning.
    realised: Decimal | None = None
    unrealised: Decimal | None = None
    average_price: Decimal | None = None
    last_price: Decimal | None = None
    instrument_token: str | None = None
    product: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def canonical_product(self) -> str | None:
        """INTRADAY or DELIVERY, or None when the broker's word was not understood."""
        return self.product if self.product in (INTRADAY, DELIVERY) else None

    @property
    def is_intraday(self) -> bool:
        """``product`` is normalised on the way in (see _normalise_position_product)."""
        return self.product == INTRADAY

    def identifies(self, token: str | None, symbol: str | None) -> bool:
        """Whether this row is the position that order opened.

        Token first, because it is exact. Symbol only as a fallback, and only
        when neither side is empty -- matching two blanks would make every
        unidentifiable row match every order.
        """
        if token and self.instrument_token and self.instrument_token == token:
            return True
        if token and self.symbol and self.symbol == token:
            # A broker that reports the token in the symbol field, which is what
            # this adapter's own describe() does. Matching it keeps a row
            # identifiable rather than silently unmatched.
            return True
        return bool(symbol and self.symbol and self.symbol == symbol)

    def same_holding(self, other: "BrokerPositionRecord") -> bool:
        """Whether ``other`` is this position read at another moment: same share, same product."""
        return self.product == other.product and self.identifies(other.instrument_token, other.symbol)


@dataclass(frozen=True)
class MarginQuote:
    """What one order needs against what the account has.

    ``readable`` is separate from the comparison because "the broker would not
    tell us" and "the broker told us there is not enough" are different facts
    that happen to have the same consequence today. A caller that could only see
    the numbers would have to invent a sentinel to tell them apart.
    """

    readable: bool
    required: Decimal | None
    available: Decimal | None
    detail: str

    @property
    def affordable(self) -> bool:
        if not self.readable or self.required is None or self.available is None:
            return False
        return self.required <= self.available


# Formats the brokers use for an order timestamp. None of them carries a
# timezone, and both brokers mean IST.
_STAMP_FORMATS = ("%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S", "%d-%b-%Y %H:%M:%S", "%Y-%m-%dT%H:%M:%S")


def _timestamp_or_none(value: Any) -> str | None:
    """A broker's order time, as an instant rather than as a wall clock reading.

    Upstox and Firstock both report ``"2026-10-05 09:37:01"`` -- the exchange's
    local time, with nothing saying so. Passed through as that string it reaches
    a browser, which parses an unzoned timestamp as *its own* local time. An
    operator in Qatar then read an order placed at 09:37 IST as 14:51, two and a
    half hours in the future, on a panel whose own header said it had been read
    at 12:29. Order times are how you tell whether the trade window has closed,
    so a clock that is confidently wrong is worse than one that is absent.

    Stamping it here is the seam doing its job: the browser should not have to
    know which timezone a broker thinks in, any more than it should have to know
    that Firstock spells BUY as "B".

    A value that cannot be parsed is passed through unchanged. An unreadable
    time is still better than no time, and inventing an offset for a format
    nobody recognised would be guessing about money.
    """
    text = _text_or_none(value)
    if text is None:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = None
        for shape in _STAMP_FORMATS:
            try:
                parsed = datetime.strptime(text, shape)
                break
            except ValueError:
                continue
    if parsed is None:
        return text
    # Already zoned -- the broker said what it meant, and we do not second-guess it.
    if parsed.tzinfo is not None:
        return parsed.isoformat()
    return parsed.replace(tzinfo=MARKET_TIMEZONE).isoformat()


def _text_or_none(value: Any) -> str | None:
    """A broker string, or None for absent and blank alike.

    Empty is folded into None deliberately: an empty token that compared equal
    to another empty token would make two unidentifiable positions match.
    """
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _int_or_none(value: Any) -> int | None:
    """A broker count. Unreadable is None, never zero -- zero is a real answer."""
    parsed = _decimal_or_none(value)
    return int(parsed) if parsed is not None else None


def _decimal_or_none(value: Any) -> Decimal | None:
    """Parse a broker number. Unreadable is None, never a default."""
    if value is None:
        return None
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError):
        return None


def _combined_pnl(raw: dict[str, Any], *, total_keys: tuple[str, ...], parts: tuple[str, ...]) -> Decimal | None:
    """A position's P&L: a single total if the broker gives one, else its parts.

    Falls back to summing rather than to zero, and to None rather than to a
    partial sum. A missing half would understate the day by exactly the amount
    nobody noticed, which on the losing side is the amount that matters.

    ``parts`` is read as "realised, then whichever unrealised spelling exists",
    so a broker documenting two names for the same field costs a lookup rather
    than a wrong number.
    """
    for key in total_keys:
        total = _decimal_or_none(raw.get(key))
        if total is not None:
            return total
    if not parts:
        return None
    realised = _decimal_or_none(raw.get(parts[0]))
    if realised is None:
        return None
    for key in parts[1:]:
        unrealised = _decimal_or_none(raw.get(key))
        if unrealised is not None:
            return realised + unrealised
    return None


class BrokerAdapter(Protocol):
    """What the execution layer is allowed to assume about a broker."""

    name: str

    async def describe(self, order: BrokerOrder) -> BrokerOrderDescription: ...

    async def submit(self, order: BrokerOrder, description: BrokerOrderDescription) -> BrokerSubmission: ...

    async def cancel(self, broker_order_id: str) -> tuple[bool, str]: ...

    async def order_book(self) -> list[dict[str, Any]]: ...

    async def positions(self) -> list[dict[str, Any]]: ...

    async def order_margin(self, order: BrokerOrder, description: BrokerOrderDescription) -> MarginQuote: ...

    async def normalised_orders(self) -> list[BrokerOrderRecord]: ...

    async def normalised_positions(self) -> list[BrokerPositionRecord]: ...

    def find_client_order_id(self, record: dict[str, Any]) -> str | None: ...


class UpstoxAdapter:
    """Upstox V3 placement.

    The simpler of the two: ``instrument_token`` passes through untranslated, so
    the instrument the scanner analysed is provably the instrument the order
    names. There is no mapping step to get wrong.
    """

    name = BROKER_UPSTOX

    _SIDE = {BUY: "BUY", SELL: "SELL"}
    _ORDER_TYPE = {MARKET: "MARKET", LIMIT: "LIMIT", STOP_LIMIT: "SL", STOP_MARKET: "SL-M"}
    _PRODUCT = {INTRADAY: "I", DELIVERY: "D"}
    # The order book echoes the placement's tag under this key.
    _CLIENT_ID_KEYS = UPSTOX_CLIENT_ID_KEYS
    # Upstox's documented order statuses, lower-case on the wire. Every state
    # that is not finished maps to OPEN, including the two failed-request states
    # ("not cancelled", "not modified") where the original order is still live.
    # Anything absent from this map is STATUS_UNREADABLE, never silently open.
    _STATUS = {
        "open": STATUS_OPEN,
        "open pending": STATUS_OPEN,
        "validation pending": STATUS_OPEN,
        "modify pending": STATUS_OPEN,
        "modify validation pending": STATUS_OPEN,
        "modified": STATUS_OPEN,
        "not modified": STATUS_OPEN,
        "trigger pending": STATUS_OPEN,
        "cancel pending": STATUS_OPEN,
        "not cancelled": STATUS_OPEN,
        "put order req received": STATUS_OPEN,
        "after market order req received": STATUS_OPEN,
        "modify after market order req received": STATUS_OPEN,
        "complete": STATUS_COMPLETE,
        "cancelled": STATUS_CANCELLED,
        "cancelled after market order": STATUS_CANCELLED,
        "rejected": STATUS_REJECTED,
    }
    _SEGMENT = "SEC"

    def __init__(self, client: Any) -> None:
        self._client = client

    async def describe(self, order: BrokerOrder) -> BrokerOrderDescription:
        """Resolution is a lookup in three dictionaries and cannot reach a broker.

        The instrument token is passed through unchanged, so there is no naming
        step that can fail — only an order type or product this adapter has not
        been taught, which is a refusal rather than a KeyError at send time.
        """
        token = (order.instrument_token or "").strip()
        if not token:
            return BrokerOrderDescription(False, detail="Order carries no instrument token.")
        try:
            return BrokerOrderDescription(
                True,
                # Upstox tokens are "SEGMENT|ISIN"; the segment is the venue.
                exchange=token.split("|", 1)[0] if "|" in token else "",
                symbol=token,
                side=self._SIDE[order.side],
                order_type=self._ORDER_TYPE[order.order_type],
                product=self._PRODUCT[order.product],
                validity=order.validity,
            )
        except KeyError as exc:
            return BrokerOrderDescription(False, detail=f"Unsupported order field: {exc}")

    async def submit(self, order: BrokerOrder, description: BrokerOrderDescription) -> BrokerSubmission:
        from app.services.upstox_orders import (
            UpstoxApiError,
            UpstoxAuthError,
            UpstoxRateLimitError,
            UpstoxTransportUnknown,
        )

        if not description.resolved:
            return BrokerSubmission(status=REJECTED, detail=description.detail, failure_name="SYMBOL_UNRESOLVED")

        try:
            order_ids = await self._client.place_order(
                instrument_token=description.symbol,
                quantity=order.quantity,
                product=description.product,
                order_type=description.order_type,
                transaction_type=description.side,
                price=float(order.price),
                trigger_price=float(order.trigger_price),
                tag=order.client_order_id,
                validity=description.validity,
            )
        except UpstoxTransportUnknown as exc:
            return BrokerSubmission(status=UNKNOWN, detail=str(exc))
        except UpstoxRateLimitError as exc:
            # HTTP 429 stopped the request before placement: never escalate to UNKNOWN.
            return BrokerSubmission(status=REJECTED, detail=str(exc), failure_name="RATE_LIMIT")
        except UpstoxAuthError as exc:
            # Answered before an order exists, so nothing was placed.
            return BrokerSubmission(status=REJECTED, detail=str(exc), failure_name="UNAUTHORISED")
        except UpstoxApiError as exc:
            return BrokerSubmission(status=REJECTED, detail=str(exc), failure_code=exc.code)
        except KeyError as exc:
            return BrokerSubmission(status=REJECTED, detail=f"Unsupported order field: {exc}")

        if not order_ids:
            # A success envelope with no id is an order we cannot cancel.
            return BrokerSubmission(status=UNKNOWN, detail="Broker accepted without returning an order id.")
        return BrokerSubmission(
            status=ACCEPTED, broker_order_ids=order_ids, detail=f"Accepted as {', '.join(order_ids)}"
        )

    async def cancel(self, broker_order_id: str) -> tuple[bool, str]:
        from app.services.upstox_orders import UpstoxError

        try:
            data = await self._client.cancel_order(broker_order_id)
        except UpstoxError as exc:
            return False, f"Cancellation failed: {exc}"
        if not str(data.get("order_id") or "").strip():
            return False, "Cancellation response carried no order id."
        return True, "Broker accepted the cancellation; confirm from the order book."

    async def order_book(self) -> list[dict[str, Any]]:
        return await self._client.order_book()

    async def positions(self) -> list[dict[str, Any]]:
        return await self._client.positions()

    async def last_prices(self, tokens: list[str]) -> dict[str, Decimal]:
        """Last traded price per instrument token. Read-only; a price it cannot read is left out."""
        out: dict[str, Decimal] = {}
        for raw in (await self._client.last_prices(list(tokens))).values():
            if not isinstance(raw, dict):
                continue
            token = str(raw.get("instrument_token") or "")
            price = _decimal_or_none(raw.get("last_price"))
            if token and price is not None and price > 0:
                out[token] = price
        return out

    async def normalised_holdings(self) -> dict[str, int]:
        """Delivery shares held per instrument token, settled plus T1. Read-only.

        Only the portfolio desk asks, and only to refuse: a desk that believes it
        owns more of a share than the account holds must not plan to sell it.
        """
        out: dict[str, int] = {}
        for raw in await self._client.holdings():
            if not isinstance(raw, dict) or not raw.get("instrument_token"):
                continue
            quantity = _decimal_or_none(raw.get("quantity")) or Decimal("0")
            t1 = _decimal_or_none(raw.get("t1_quantity")) or Decimal("0")
            token = str(raw["instrument_token"])
            out[token] = out.get(token, 0) + int(quantity + t1)
        return out

    async def order_margin(self, order: BrokerOrder, description: BrokerOrderDescription) -> MarginQuote:
        """Two calls, because Upstox answers the two halves separately.

        ``final_margin`` rather than ``required_margin``: the former is the cost
        after margin benefit, which is what actually has to be in the account.
        """
        from app.services.upstox_orders import UpstoxError

        if not description.resolved:
            return MarginQuote(False, None, None, description.detail)
        try:
            quote = await self._client.order_margin(
                instrument_token=description.symbol,
                quantity=order.quantity,
                product=description.product,
                transaction_type=description.side,
                price=float(order.price),
            )
            funds = await self._client.funds_and_margin(self._SEGMENT)
        except UpstoxError as exc:
            return MarginQuote(False, None, None, f"Margin check failed: {exc}")

        required = _decimal_or_none(quote.get("final_margin"))
        if required is None:
            required = _decimal_or_none(quote.get("required_margin"))
        equity = funds.get(self._SEGMENT.lower()) if isinstance(funds, dict) else None
        if not isinstance(equity, dict):
            equity = funds.get("equity") if isinstance(funds, dict) else None
        available = _decimal_or_none(equity.get("available_margin")) if isinstance(equity, dict) else None

        if required is None or available is None:
            return MarginQuote(False, required, available, "Broker margin response was not readable.")
        if required > available:
            return MarginQuote(True, required, available, f"Order needs {required} against {available} available.")
        return MarginQuote(True, required, available, f"Broker margin {available} covers {required}.")

    async def normalised_orders(self) -> list[BrokerOrderRecord]:
        records = []
        for raw in await self._client.order_book():
            if not isinstance(raw, dict):
                continue
            records.append(
                BrokerOrderRecord(
                    broker_order_id=str(raw.get("order_id") or "").strip(),
                    client_order_id=self.find_client_order_id(raw),
                    status=self._STATUS.get(str(raw.get("status") or "").strip().lower(), STATUS_UNREADABLE),
                    symbol=str(raw.get("trading_symbol") or raw.get("instrument_token") or "unknown"),
                    side=_text_or_none(raw.get("transaction_type")),
                    order_type=_text_or_none(raw.get("order_type")),
                    quantity=_int_or_none(raw.get("quantity")),
                    filled_quantity=_int_or_none(raw.get("filled_quantity")),
                    average_price=_decimal_or_none(raw.get("average_price")),
                    placed_at=_timestamp_or_none(raw.get("order_timestamp")),
                    trigger_price=_decimal_or_none(raw.get("trigger_price")),
                    status_message=_text_or_none(raw.get("status_message") or raw.get("status_message_raw")),
                    limit_price=_decimal_or_none(raw.get("price")),
                    exchange_at=_timestamp_or_none(raw.get("exchange_timestamp")),
                    raw=raw,
                )
            )
        return records

    async def normalised_positions(self) -> list[BrokerPositionRecord]:
        records = []
        for raw in await self._client.positions():
            if not isinstance(raw, dict):
                continue
            records.append(
                BrokerPositionRecord(
                    symbol=str(raw.get("trading_symbol") or raw.get("instrument_token") or "unknown"),
                    net_quantity=_decimal_or_none(raw.get("quantity")),
                    day_pnl=_combined_pnl(raw, total_keys=("pnl",), parts=("realised", "unrealised")),
                    realised=_decimal_or_none(raw.get("realised")),
                    unrealised=_decimal_or_none(raw.get("unrealised")),
                    average_price=_decimal_or_none(raw.get("average_price") or raw.get("buy_price")),
                    last_price=_decimal_or_none(raw.get("last_price")),
                    # The field orders are actually placed against, and so the
                    # only one an order can be matched back to.
                    instrument_token=_text_or_none(raw.get("instrument_token")),
                    product=_normalise_position_product(raw.get("product")),
                    raw=raw,
                )
            )
        return records

    def find_client_order_id(self, record: dict[str, Any]) -> str | None:
        for key in self._CLIENT_ID_KEYS:
            value = record.get(key)
            if value is not None:
                return str(value).strip()
        return None


class FirstockAdapter:
    """Firstock V1 placement.

    Carries the symbol translation Upstox does not need. It holds a database
    session because that translation reads the verified symbol map, and it
    refuses rather than raises when a token cannot be named at the broker: the
    caller is deciding whether to send an order and needs an answer either way.
    """

    name = BROKER_FIRSTOCK

    _SIDE = {BUY: "B", SELL: "S"}
    _ORDER_TYPE = {MARKET: "MKT", LIMIT: "LMT", STOP_LIMIT: "SL-LMT", STOP_MARKET: "SL-MKT"}
    _PRODUCT = {INTRADAY: "I", DELIVERY: "C"}
    _CLIENT_ID_KEYS = FIRSTOCK_CLIENT_ID_KEYS
    # Firstock's documented order statuses, upper-case on the wire.
    _STATUS = {
        "OPEN": STATUS_OPEN,
        "PENDING": STATUS_OPEN,
        "TRIGGER_PENDING": STATUS_OPEN,
        "TRIGGER PENDING": STATUS_OPEN,
        "COMPLETE": STATUS_COMPLETE,
        "FILLED": STATUS_COMPLETE,
        "CANCELED": STATUS_CANCELLED,
        "CANCELLED": STATUS_CANCELLED,
        "REJECTED": STATUS_REJECTED,
    }

    def __init__(self, client: Any, session: AsyncSession) -> None:
        self._client = client
        self._session = session

    async def describe(self, order: BrokerOrder) -> BrokerOrderDescription:
        """Resolution reads the verified symbol map, and can legitimately fail.

        It refuses rather than raising: the caller is deciding whether to send an
        order and needs an answer either way.
        """
        from app.services.live_symbols import translate_for_order

        translation = await translate_for_order(self._session, order.instrument_token)
        if not translation.resolved or not translation.trading_symbol or not translation.exchange:
            return BrokerOrderDescription(False, detail=translation.reason)
        try:
            return BrokerOrderDescription(
                True,
                exchange=translation.exchange,
                symbol=translation.trading_symbol,
                side=self._SIDE[order.side],
                order_type=self._ORDER_TYPE[order.order_type],
                product=self._PRODUCT[order.product],
                validity=order.validity,
            )
        except KeyError as exc:
            return BrokerOrderDescription(False, detail=f"Unsupported order field: {exc}")

    async def submit(self, order: BrokerOrder, description: BrokerOrderDescription) -> BrokerSubmission:
        from app.services.firstock.orders import (
            FirstockApiError,
            FirstockAuthError,
            FirstockRateLimitError,
            FirstockTransportUnknown,
        )
        from app.services.live_orders import _order_numbers

        if not description.resolved:
            return BrokerSubmission(status=REJECTED, detail=description.detail, failure_name="SYMBOL_UNRESOLVED")

        try:
            data = await self._client.place_order(
                exchange=description.exchange,
                trading_symbol=description.symbol,
                product=description.product,
                price_type=description.order_type,
                transaction_type=description.side,
                retention=description.validity,
                quantity=str(order.quantity),
                price=str(order.price),
                trigger_price=str(order.trigger_price),
                remarks=order.client_order_id,
            )
        except FirstockTransportUnknown as exc:
            return BrokerSubmission(status=UNKNOWN, detail=str(exc))
        except FirstockRateLimitError as exc:
            return BrokerSubmission(status=REJECTED, detail=str(exc), failure_name="RATE_LIMIT")
        except FirstockAuthError as exc:
            return BrokerSubmission(status=REJECTED, detail=str(exc), failure_name="INVALID_JKEY")
        except FirstockApiError as exc:
            return BrokerSubmission(status=REJECTED, detail=str(exc), failure_code=exc.code, failure_name=exc.name)
        except KeyError as exc:
            return BrokerSubmission(status=REJECTED, detail=f"Unsupported order field: {exc}")

        numbers = _order_numbers(data)
        if not numbers:
            return BrokerSubmission(status=UNKNOWN, detail="Broker accepted without returning an order number.")
        return BrokerSubmission(status=ACCEPTED, broker_order_ids=numbers, detail=f"Accepted as {', '.join(numbers)}")

    async def cancel(self, broker_order_id: str) -> tuple[bool, str]:
        from app.services.firstock.client import FirstockError
        from app.services.firstock.orders import cancellation_confirmed

        try:
            data = await self._client.cancel_order(broker_order_id)
        except FirstockError as exc:
            return False, f"Cancellation failed: {exc}"
        return cancellation_confirmed(data)

    async def order_book(self) -> list[dict[str, Any]]:
        return await self._client.order_book()

    async def positions(self) -> list[dict[str, Any]]:
        return await self._client.position_book()

    async def order_margin(self, order: BrokerOrder, description: BrokerOrderDescription) -> MarginQuote:
        """One call, which answers both halves — and can refuse inside a success.

        The documented response reports insufficient balance in ``remarks`` while
        the envelope still says success, so that field is read as a refusal even
        when the numbers would pass.
        """
        from app.services.firstock.client import FirstockError

        if not description.resolved:
            return MarginQuote(False, None, None, description.detail)
        try:
            data = await self._client.order_margin(
                exchange=description.exchange,
                product=description.product,
                price_type=description.order_type,
                trading_symbol=description.symbol,
                transaction_type=description.side,
                price=str(order.price),
                quantity=str(order.quantity),
            )
        except FirstockError as exc:
            return MarginQuote(False, None, None, f"Margin check failed: {exc}")

        required = _decimal_or_none(data.get("marginOnNewOrder"))
        available = _decimal_or_none(data.get("availableMargin"))
        if required is None or available is None:
            return MarginQuote(False, required, available, "Broker margin response was not readable.")
        if required > available:
            return MarginQuote(True, required, available, f"Order needs {required} against {available} available.")

        remarks = str(data.get("remarks") or "").strip()
        if remarks and "insufficient" in remarks.lower():
            return MarginQuote(False, required, available, f"Broker reported: {remarks}")
        return MarginQuote(True, required, available, f"Broker margin {available} covers {required}.")

    async def normalised_orders(self) -> list[BrokerOrderRecord]:
        records = []
        for raw in await self._client.order_book():
            if not isinstance(raw, dict):
                continue
            records.append(
                BrokerOrderRecord(
                    broker_order_id=str(raw.get("orderNumber") or "").strip(),
                    side=_text_or_none(raw.get("transactionType")),
                    order_type=_text_or_none(raw.get("priceType")),
                    quantity=_int_or_none(raw.get("quantity")),
                    filled_quantity=_int_or_none(raw.get("filledShares")),
                    average_price=_decimal_or_none(raw.get("averagePrice")),
                    placed_at=_timestamp_or_none(raw.get("orderTime")),
                    trigger_price=_decimal_or_none(raw.get("triggerPrice")),
                    # Never ``remarks``: that field carries our own client order
                    # id at Firstock, and reading it here would print our tag
                    # back as the broker's explanation.
                    status_message=_text_or_none(raw.get("rejectReason") or raw.get("rejReason")),
                    limit_price=_decimal_or_none(raw.get("price")),
                    # Both spellings are guesses: Firstock's order-book response
                    # is not documented in this repository and no live session
                    # has been run against it. An absent key parses to None,
                    # which already means "the broker did not say", so being
                    # wrong here costs a blank column and never a wrong time.
                    exchange_at=_timestamp_or_none(raw.get("exchangeTime") or raw.get("exchangeUpdateTime")),
                    client_order_id=self.find_client_order_id(raw),
                    status=self._STATUS.get(str(raw.get("status") or "").strip().upper(), STATUS_UNREADABLE),
                    symbol=str(raw.get("tradingSymbol") or "unknown"),
                    raw=raw,
                )
            )
        return records

    async def normalised_positions(self) -> list[BrokerPositionRecord]:
        records = []
        for raw in await self._client.position_book():
            if not isinstance(raw, dict):
                continue
            records.append(
                BrokerPositionRecord(
                    symbol=str(raw.get("tradingSymbol") or "unknown"),
                    net_quantity=_decimal_or_none(raw.get("netQuantity")),
                    realised=_decimal_or_none(raw.get("RealizedPNL")),
                    unrealised=_decimal_or_none(raw.get("unrealizedMTOM") or raw.get("totalMTM")),
                    average_price=_decimal_or_none(raw.get("netAveragePrice")),
                    last_price=_decimal_or_none(raw.get("lastTradedPrice")),
                    instrument_token=_text_or_none(raw.get("token") or raw.get("instrumentToken")),
                    # Firstock's own reference contradicts itself here: the prose
                    # names unrealizedMTOM and the sample response shows totalMTM.
                    # Both spellings are tried rather than picking the one that
                    # happened to be written down twice.
                    day_pnl=_combined_pnl(
                        raw,
                        total_keys=("totalPNL",),
                        parts=("RealizedPNL", "unrealizedMTOM", "totalMTM"),
                    ),
                    product=_normalise_position_product(raw.get("product") or raw.get("prd")),
                    raw=raw,
                )
            )
        return records

    def find_client_order_id(self, record: dict[str, Any]) -> str | None:
        for key in self._CLIENT_ID_KEYS:
            value = record.get(key)
            if value is not None:
                return str(value).strip()
        return None


class FyersAdapter:
    """Fyers v3 placement.

    Names the instrument the way Fyers does (``NSE:SBIN-EQ``) from the same
    verified symbol map Firstock uses, so an instrument with no verified mapping
    is refused here exactly as it is there.

    The client order id travels in ``orderTag``, which Fyers restricts to letters
    and digits and echoes back as ``1:<tag>``. ``find_client_order_id`` undoes
    both, so recovery compares the id it wrote down with the id it reads back,
    character for character, as it does for the other two brokers.
    """

    name = BROKER_FYERS

    _SIDE = {BUY: 1, SELL: -1}
    _SIDE_BACK = {1: BUY, -1: SELL}
    _ORDER_TYPE = {LIMIT: 1, MARKET: 2, STOP_MARKET: 3, STOP_LIMIT: 4}
    _ORDER_TYPE_BACK = {1: LIMIT, 2: MARKET, 3: STOP_MARKET, 4: STOP_LIMIT}
    _PRODUCT = {INTRADAY: "INTRADAY", DELIVERY: "CNC"}
    _VALIDITY = {"DAY": "DAY", "IOC": "IOC"}
    # Fyers' documented codes. 3 is "not used"; absent from the map on purpose,
    # so it reads as UNREADABLE rather than being guessed at. 4 (transit) is an
    # order on its way to the exchange: open, never terminal.
    _STATUS = {
        1: STATUS_CANCELLED,
        2: STATUS_COMPLETE,
        4: STATUS_OPEN,
        5: STATUS_REJECTED,
        6: STATUS_OPEN,
        7: STATUS_CANCELLED,
    }

    def __init__(self, client: Any, session: AsyncSession) -> None:
        self._client = client
        self._session = session

    async def describe(self, order: BrokerOrder) -> BrokerOrderDescription:
        from app.services.live_symbols import translate_for_order

        translation = await translate_for_order(self._session, order.instrument_token)
        if not translation.resolved or not translation.trading_symbol or not translation.exchange:
            return BrokerOrderDescription(False, detail=translation.reason)
        if order.side not in self._SIDE or order.order_type not in self._ORDER_TYPE:
            return BrokerOrderDescription(False, detail=f"Unsupported order field: {order.side} {order.order_type}")
        if order.product not in self._PRODUCT or order.validity not in self._VALIDITY:
            return BrokerOrderDescription(False, detail=f"Unsupported order field: {order.product} {order.validity}")
        return BrokerOrderDescription(
            True,
            exchange=translation.exchange,
            symbol=f"{translation.exchange}:{translation.trading_symbol}",
            side=order.side,
            order_type=order.order_type,
            product=self._PRODUCT[order.product],
            validity=self._VALIDITY[order.validity],
        )

    def _prices(self, order: BrokerOrder) -> tuple[float, float]:
        """(limitPrice, stopPrice), with the field each type does not use at 0."""
        limit = float(order.price) if order.order_type in {LIMIT, STOP_LIMIT} else 0.0
        stop = float(order.trigger_price) if order.order_type in {STOP_LIMIT, STOP_MARKET} else 0.0
        return limit, stop

    async def submit(self, order: BrokerOrder, description: BrokerOrderDescription) -> BrokerSubmission:
        from app.services.fyers_orders import (
            FyersApiError,
            FyersAuthError,
            FyersTransportUnknown,
            order_tag,
        )

        if not description.resolved:
            return BrokerSubmission(status=REJECTED, detail=description.detail, failure_name="SYMBOL_UNRESOLVED")
        try:
            tag = order_tag(order.client_order_id)
        except ValueError as exc:
            # Refused before anything is sent: an order recovery could not find
            # is worse than an order not placed.
            return BrokerSubmission(status=REJECTED, detail=str(exc), failure_name="TAG_UNREPRESENTABLE")

        limit, stop = self._prices(order)
        try:
            order_ids = await self._client.place_order(
                symbol=description.symbol,
                qty=order.quantity,
                side=self._SIDE[order.side],
                order_type=self._ORDER_TYPE[order.order_type],
                product=description.product,
                limit_price=limit,
                stop_price=stop,
                validity=description.validity,
                tag=tag,
            )
        except FyersTransportUnknown as exc:
            return BrokerSubmission(status=UNKNOWN, detail=str(exc))
        except FyersAuthError as exc:
            return BrokerSubmission(status=REJECTED, detail=str(exc), failure_name="UNAUTHORISED")
        except FyersApiError as exc:
            return BrokerSubmission(
                status=REJECTED,
                detail=str(exc),
                failure_code=str(exc.code) if exc.code is not None else None,
            )

        if not order_ids:
            return BrokerSubmission(status=UNKNOWN, detail="Broker accepted without returning an order id.")
        return BrokerSubmission(
            status=ACCEPTED, broker_order_ids=order_ids, detail=f"Accepted as {', '.join(order_ids)}"
        )

    async def cancel(self, broker_order_id: str) -> tuple[bool, str]:
        from app.services.fyers_orders import FyersError

        try:
            data = await self._client.cancel_order(broker_order_id)
        except FyersError as exc:
            return False, f"Cancellation failed: {exc}"
        if data.get("s") != "ok":
            return False, "Cancellation was not confirmed by the broker."
        return True, "Broker accepted the cancellation; confirm from the order book."

    async def order_book(self) -> list[dict[str, Any]]:
        return await self._client.order_book()

    async def positions(self) -> list[dict[str, Any]]:
        return await self._client.positions()

    async def normalised_holdings(self) -> dict[str, int]:
        """Delivery shares per Upstox-style token (``NSE_EQ|<ISIN>``), so the
        portfolio desk can compare them with what it planned.

        ``remainingQuantity`` (start of day less today's sales) plus T1, the
        smaller reading of what can still be sold. The desk only uses this to
        refuse, so the smaller number is the safe one.
        """
        out: dict[str, int] = {}
        for raw in await self._client.holdings():
            if not isinstance(raw, dict):
                continue
            isin = _text_or_none(raw.get("isin"))
            if not isin or str(raw.get("exchange", "10")) not in {"10", "NSE"}:
                continue
            settled = _decimal_or_none(raw.get("remainingQuantity"))
            if settled is None:
                settled = _decimal_or_none(raw.get("quantity")) or Decimal("0")
            t1 = _decimal_or_none(raw.get("qty_t1")) or Decimal("0")
            token = f"NSE_EQ|{isin}"
            out[token] = out.get(token, 0) + int(settled + t1)
        return out

    async def order_margin(self, order: BrokerOrder, description: BrokerOrderDescription) -> MarginQuote:
        """``margin_total`` (extra margin after existing positions) against
        ``margin_avail`` (already net of margin in use), as Fyers documents."""
        from app.services.fyers_orders import FyersError

        if not description.resolved:
            return MarginQuote(False, None, None, description.detail)
        limit, stop = self._prices(order)
        try:
            data = await self._client.order_margin(
                symbol=description.symbol,
                qty=order.quantity,
                side=self._SIDE[order.side],
                order_type=self._ORDER_TYPE[order.order_type],
                product=description.product,
                limit_price=limit,
                stop_price=stop,
            )
        except FyersError as exc:
            return MarginQuote(False, None, None, f"Margin check failed: {exc}")

        required = _decimal_or_none(data.get("margin_total"))
        available = _decimal_or_none(data.get("margin_avail"))
        if required is None or available is None:
            return MarginQuote(False, required, available, "Broker margin response was not readable.")
        if required > available:
            return MarginQuote(True, required, available, f"Order needs {required} against {available} available.")
        return MarginQuote(True, required, available, f"Broker margin {available} covers {required}.")

    def _status(self, value: Any) -> str:
        code = _int_or_none(value)
        return self._STATUS.get(code, STATUS_UNREADABLE) if code is not None else STATUS_UNREADABLE

    async def normalised_orders(self) -> list[BrokerOrderRecord]:
        records = []
        for raw in await self._client.order_book():
            if not isinstance(raw, dict):
                continue
            side = _int_or_none(raw.get("side"))
            kind = _int_or_none(raw.get("type"))
            records.append(
                BrokerOrderRecord(
                    broker_order_id=str(raw.get("id") or "").strip(),
                    client_order_id=self.find_client_order_id(raw),
                    status=self._status(raw.get("status")),
                    symbol=str(raw.get("symbol") or "unknown"),
                    side=self._SIDE_BACK.get(side) if side is not None else None,
                    order_type=self._ORDER_TYPE_BACK.get(kind) if kind is not None else None,
                    quantity=_int_or_none(raw.get("qty")),
                    filled_quantity=_int_or_none(raw.get("filledQty")),
                    # tradedPrice is the average fill; 0 on an unfilled order is
                    # "no fill", not a price.
                    average_price=(_decimal_or_none(raw.get("tradedPrice")) or None),
                    placed_at=_timestamp_or_none(raw.get("orderDateTime")),
                    trigger_price=_decimal_or_none(raw.get("stopPrice")),
                    status_message=_text_or_none(raw.get("message")),
                    limit_price=_decimal_or_none(raw.get("limitPrice")),
                    raw=raw,
                )
            )
        return records

    async def normalised_positions(self) -> list[BrokerPositionRecord]:
        records = []
        for raw in await self._client.positions():
            if not isinstance(raw, dict):
                continue
            records.append(
                BrokerPositionRecord(
                    symbol=str(raw.get("symbol") or "unknown"),
                    net_quantity=_decimal_or_none(raw.get("netQty")),
                    day_pnl=_combined_pnl(raw, total_keys=("pl",), parts=("realized_profit", "unrealized_profit")),
                    realised=_decimal_or_none(raw.get("realized_profit")),
                    unrealised=_decimal_or_none(raw.get("unrealized_profit")),
                    average_price=_decimal_or_none(raw.get("netAvg") or raw.get("avgPrice")),
                    last_price=_decimal_or_none(raw.get("ltp")),
                    # Fyers has no Upstox token on a position; matching falls
                    # back to the symbol, which describe() wrote in Fyers' form.
                    instrument_token=None,
                    product=_normalise_position_product(raw.get("productType")),
                    raw=raw,
                )
            )
        return records

    def find_client_order_id(self, record: dict[str, Any]) -> str | None:
        """``1:sidra0123456789abcdef`` back to ``sidra-0123456789abcdef``.

        Only a tag of exactly our shape is turned back into our id. Anything
        else is returned as Fyers wrote it, which cannot equal any id of ours,
        so a stranger's order can never be mistaken for one we placed.
        """
        from app.services.fyers_orders import tag_from_book
        from app.services.live_orders import CLIENT_ORDER_ID_PREFIX

        tag = tag_from_book(record.get("orderTag"))
        if tag is None:
            return None
        rest = tag[len(CLIENT_ORDER_ID_PREFIX) :]
        if tag.startswith(CLIENT_ORDER_ID_PREFIX) and re.fullmatch(r"[0-9a-f]{16}", rest):
            return f"{CLIENT_ORDER_ID_PREFIX}-{rest}"
        return tag
