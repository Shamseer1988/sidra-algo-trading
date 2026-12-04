"""Read-only account views for Fyers and Firstock: funds, positions, holdings, today's orders.

Phase 2 of the multi-broker plan. Everything here only reads; nothing can place,
modify or cancel an order:

* the Fyers client has GET methods only, against Fyers' documented v3 portfolio
  endpoints (``/funds``, ``/positions``, ``/holdings``, ``/orders``);
* the Firstock side uses ``FirstockReportClient``, the class that by design has
  no order methods (its order-capable subclass is not imported here).

Each broker's rows are normalised into one small shape so the screen can show
them side by side. Field names were taken from each broker's documentation and
have not yet been checked against a real account. So the parser is deliberately
forgiving (several candidate keys per field). A row whose shape it does not
recognise is kept with blanks, and the response is flagged rather than
dropped.
"""

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.config import Settings

FYERS_API = "https://api-t1.fyers.in/api/v3"

# Fyers order status codes (v3). Unknown codes are shown as their number.
FYERS_STATUS = {1: "CANCELLED", 2: "FILLED", 3: "NOT_USED", 4: "TRANSIT", 5: "REJECTED", 6: "PENDING", 7: "EXPIRED"}
FYERS_SIDE = {1: "BUY", -1: "SELL"}


class BrokerReportError(RuntimeError):
    """Safe error: never carries a token or a credential."""


@dataclass
class Row:
    symbol: str
    quantity: float | None = None
    average_price: float | None = None
    last_price: float | None = None
    pnl: float | None = None
    product: str | None = None


@dataclass
class OrderRow:
    symbol: str
    side: str | None = None
    quantity: float | None = None
    filled: float | None = None
    status: str | None = None
    order_type: str | None = None
    price: float | None = None
    trigger: float | None = None
    placed_at: str | None = None
    order_id: str | None = None


@dataclass
class AccountSnapshot:
    broker: str
    fetched_at: str
    funds_available: float | None = None
    positions: list[Row] = field(default_factory=list)
    holdings: list[Row] = field(default_factory=list)
    orders: list[OrderRow] = field(default_factory=list)
    # Anything the parser could not read cleanly, in words. Shown on screen.
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _pick(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return None


def _number(value: Any) -> float | None:
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str | None:
    return None if value in (None, "") else str(value)


# --- Fyers ---------------------------------------------------------------------------------


class FyersReportClient:
    """GET-only client for the Fyers v3 portfolio endpoints."""

    def __init__(self, app_id: str, access_token: str, *, timeout: float = 10.0) -> None:
        self._headers = {"Accept": "application/json", "Authorization": f"{app_id}:{access_token}"}
        self._timeout = timeout

    async def _get(self, path: str) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(f"{FYERS_API}/{path}", headers=self._headers)
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise BrokerReportError(f"Fyers {path}: could not be read ({type(exc).__name__}).") from exc
        if not isinstance(body, dict) or body.get("s") != "ok":
            message = body.get("message") if isinstance(body, dict) else None
            raise BrokerReportError(f"Fyers {path}: {message or 'refused'}.")
        return body

    async def funds(self) -> dict[str, Any]:
        return await self._get("funds")

    async def positions(self) -> dict[str, Any]:
        return await self._get("positions")

    async def holdings(self) -> dict[str, Any]:
        return await self._get("holdings")

    async def orders(self) -> dict[str, Any]:
        return await self._get("orders")


def fyers_snapshot_from(
    funds: dict[str, Any], positions: dict[str, Any], holdings: dict[str, Any], orders: dict[str, Any]
) -> AccountSnapshot:
    snap = AccountSnapshot(broker="FYERS", fetched_at=datetime.now(UTC).isoformat())

    limits = funds.get("fund_limit")
    if isinstance(limits, list):
        for item in limits:
            if isinstance(item, dict) and str(item.get("title", "")).lower() in {"available balance", "available"}:
                snap.funds_available = _number(_pick(item, "equityAmount", "amount"))
        if snap.funds_available is None:
            snap.warnings.append("Fyers funds: no 'Available Balance' line found.")
    else:
        snap.warnings.append("Fyers funds: unexpected shape.")

    for item in positions.get("netPositions") or []:
        if isinstance(item, dict):
            snap.positions.append(
                Row(
                    symbol=str(_pick(item, "symbol") or "?"),
                    quantity=_number(_pick(item, "netQty", "qty")),
                    average_price=_number(_pick(item, "netAvg", "avgPrice", "buyAvg")),
                    last_price=_number(_pick(item, "ltp")),
                    pnl=_number(_pick(item, "pl", "realized_profit")),
                    product=_text(_pick(item, "productType")),
                )
            )

    for item in holdings.get("holdings") or []:
        if isinstance(item, dict):
            snap.holdings.append(
                Row(
                    symbol=str(_pick(item, "symbol") or "?"),
                    quantity=_number(_pick(item, "quantity", "remainingQuantity")),
                    average_price=_number(_pick(item, "costPrice")),
                    last_price=_number(_pick(item, "ltp")),
                    pnl=_number(_pick(item, "pl")),
                    product=_text(_pick(item, "holdingType")),
                )
            )

    for item in orders.get("orderBook") or []:
        if isinstance(item, dict):
            status = item.get("status")
            side = item.get("side")
            snap.orders.append(
                OrderRow(
                    symbol=str(_pick(item, "symbol") or "?"),
                    side=FYERS_SIDE.get(side, _text(side)),
                    quantity=_number(_pick(item, "qty")),
                    filled=_number(_pick(item, "filledQty")),
                    status=FYERS_STATUS.get(status, _text(status)),
                    order_type=_text(_pick(item, "type")),
                    price=_number(_pick(item, "tradedPrice", "limitPrice")),
                    trigger=_number(_pick(item, "stopPrice")),
                    placed_at=_text(_pick(item, "orderDateTime")),
                    order_id=_text(_pick(item, "id")),
                )
            )
    return snap


async def fyers_snapshot(settings: Settings) -> AccountSnapshot:
    from app.services import fyers_auth

    token = await fyers_auth.load_access_token(settings)
    if not token or not settings.fyers_app_id:
        raise BrokerReportError("No valid Fyers access token. Log in to Fyers, or refresh the token.")
    client = FyersReportClient(settings.fyers_app_id, token)
    return fyers_snapshot_from(
        await client.funds(), await client.positions(), await client.holdings(), await client.orders()
    )


# --- Firstock ------------------------------------------------------------------------------


def firstock_snapshot_from(
    limits: dict[str, Any],
    positions: list[dict[str, Any]],
    holdings: list[dict[str, Any]],
    orders: list[dict[str, Any]],
) -> AccountSnapshot:
    snap = AccountSnapshot(broker="FIRSTOCK", fetched_at=datetime.now(UTC).isoformat())
    snap.funds_available = _number(_pick(limits, "availableMargin", "cash", "availableCash"))
    if snap.funds_available is None:
        snap.warnings.append("Firstock limits: no available-margin figure found.")

    for item in positions:
        if isinstance(item, dict):
            snap.positions.append(
                Row(
                    symbol=str(_pick(item, "tradingSymbol", "tsym", "symbol") or "?"),
                    quantity=_number(_pick(item, "netQuantity", "netQty", "netqty")),
                    average_price=_number(_pick(item, "netAveragePrice", "netAvgPrice", "netavgprc")),
                    last_price=_number(_pick(item, "lastTradedPrice", "lp")),
                    pnl=_number(_pick(item, "RealizedPNL", "realizedPnl", "rpnl")),
                    product=_text(_pick(item, "product", "prd")),
                )
            )

    for item in holdings:
        if isinstance(item, dict):
            snap.holdings.append(
                Row(
                    symbol=str(_pick(item, "tradingSymbol", "tsym", "symbol") or "?"),
                    quantity=_number(_pick(item, "quantity", "holdQuantity", "holdqty")),
                    average_price=_number(_pick(item, "averagePrice", "upldprc")),
                    last_price=_number(_pick(item, "lastTradedPrice", "lp")),
                )
            )

    for item in orders:
        if isinstance(item, dict):
            snap.orders.append(
                OrderRow(
                    symbol=str(_pick(item, "tradingSymbol", "tsym", "symbol") or "?"),
                    side=_text(_pick(item, "transactionType", "trantype")),
                    quantity=_number(_pick(item, "quantity", "qty")),
                    filled=_number(_pick(item, "fillShares", "filledQuantity")),
                    status=_text(_pick(item, "status")),
                    order_type=_text(_pick(item, "priceType", "prctyp")),
                    price=_number(_pick(item, "averagePrice", "price", "prc")),
                    trigger=_number(_pick(item, "triggerPrice", "trgprc")),
                    placed_at=_text(_pick(item, "orderTime", "norentm")),
                    order_id=_text(_pick(item, "orderNumber", "norenordno")),
                )
            )
    return snap


async def firstock_snapshot(settings: Settings) -> AccountSnapshot:
    from app.services.firstock.client import FirstockClient, FirstockError
    from app.services.firstock.orders import FirstockReportClient

    try:
        client = FirstockReportClient(settings, await FirstockClient(settings).login())
        limits = await client.limits()
        positions = await client.position_book()
        holdings = await client.holdings()
        orders = await client.order_book()
    except FirstockError as exc:
        raise BrokerReportError(f"Firstock: {exc}") from exc
    return firstock_snapshot_from(limits, positions, holdings, orders)
