"""Fyers API v3 order and report clients.

Phase 3 of the multi-broker plan. Shaped like ``upstox_orders`` and
``firstock.orders``: a report client that can only read, and an order-capable
subclass that only ``live_execution_gateway`` constructs. Reconciliation,
recovery and the shadow evaluator hold the report client, which has no
placement method at all.

Endpoints and fields are Fyers' documented v3 API (read 4 Dec 2026):

* place   ``POST   /orders/sync``  -> ``{s, code, message, id}``
* cancel  ``DELETE /orders/sync``  body ``{"id": ...}``
* margin  ``POST   /multiorder/margin`` -> ``data.{margin_avail, margin_total}``
* read    ``GET /orders`` (``orderBook``), ``/positions`` (``netPositions``),
  ``/holdings`` (``holdings``), ``/funds`` (``fund_limit``)

**Outcome classification is the safety property.** Fyers' docs say a timeout
or a code-201 answer ("request made but not acknowledged") must be checked
against the order book before anything is sent again. Both, every transport
failure, an unparseable body, any 5xx and any 429 are raised as
``FyersTransportUnknown``. The adapter turns that into UNKNOWN, which sends the
submission to recovery instead of to a retry. A duplicate live order is the
failure this module is arranged to avoid; a needless NEEDS_REVIEW is the
price.
"""

import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import Settings

FYERS_API = "https://api-t1.fyers.in/api/v3"

# Token problems: the request was refused before any order existed.
AUTH_CODES = frozenset({-8, -15, -16, -17})
# Fyers says a 201 answer was "not acknowledged": the order may exist.
NOT_ACKNOWLEDGED = 201

# orderTag: 1-30 letters or digits, nothing else (Fyers v3 single-order docs).
_TAG_ALLOWED = re.compile(r"^[A-Za-z0-9]{1,30}$")


class FyersError(RuntimeError):
    """Base class. Messages never carry a token or a credential."""


class FyersAuthError(FyersError):
    """The token was refused. No order was created."""


class FyersApiError(FyersError):
    """Fyers answered with a definite refusal."""

    def __init__(self, message: str, *, code: int | None) -> None:
        super().__init__(message)
        self.code = code


class FyersTransportUnknown(FyersError):
    """We cannot tell whether Fyers acted. Must be resolved from the order book."""


@dataclass(frozen=True)
class FyersSession:
    app_id: str
    access_token: str


def order_tag(client_order_id: str) -> str:
    """Our client order id in the only alphabet Fyers' ``orderTag`` accepts.

    ``sidra-0123456789abcdef`` becomes ``sidra0123456789abcdef``. Refuses
    (ValueError) rather than truncating: a shortened tag could collide with
    another order's, and recovery matches on it.
    """
    tag = re.sub(r"[^A-Za-z0-9]", "", client_order_id or "")
    if not _TAG_ALLOWED.match(tag):
        raise ValueError(f"Client order id {client_order_id!r} cannot be expressed as a Fyers orderTag")
    return tag


def tag_from_book(value: Any) -> str | None:
    """The tag as Fyers echoes it, without its ``1:`` (user) prefix.

    ``2:`` marks Fyers' own internal tags (``2:Untagged``); those are not ours
    and read as None.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.startswith("2:"):
        return None
    if text.startswith("1:"):
        text = text[2:]
    return text or None


class FyersReportClient:
    """GET-only Fyers client. Nothing here can place, modify or cancel an order."""

    def __init__(self, settings: Settings, session: FyersSession, *, timeout: float = 10.0) -> None:
        self._session = session
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"{self._session.app_id}:{self._session.access_token}",
        }

    async def _call(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{FYERS_API}/{path}"
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.request(method, url, headers=self._headers(), json=payload)
        except httpx.TimeoutException as exc:
            raise FyersTransportUnknown(f"Fyers {path} timed out") from exc
        except httpx.HTTPError as exc:
            raise FyersTransportUnknown(f"Fyers {path} transport failure ({type(exc).__name__})") from exc

        if response.status_code >= 500 or response.status_code == 429:
            raise FyersTransportUnknown(f"Fyers {path} answered HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError as exc:
            raise FyersTransportUnknown(f"Fyers {path} returned an unparseable response") from exc
        if not isinstance(body, dict):
            raise FyersTransportUnknown(f"Fyers {path} returned an unexpected shape")
        return self._raise_for_envelope(path, body, response.status_code)

    @staticmethod
    def _raise_for_envelope(path: str, body: dict[str, Any], http_status: int) -> dict[str, Any]:
        code = body.get("code")
        try:
            code = int(code) if code is not None else None
        except (TypeError, ValueError):
            code = None
        message = str(body.get("message") or "").strip()
        if code == NOT_ACKNOWLEDGED:
            raise FyersTransportUnknown(f"Fyers {path}: request not acknowledged ({message or 'code 201'})")
        if code in {-429, -360}:
            raise FyersTransportUnknown(f"Fyers {path}: rate limited ({message or code})")
        if body.get("s") == "ok":
            return body
        if code in AUTH_CODES or http_status == 401:
            raise FyersAuthError(f"Fyers {path}: token refused ({message or code})")
        raise FyersApiError(f"Fyers {path}: {message or 'refused'}", code=code)

    async def order_book(self) -> list[dict[str, Any]]:
        body = await self._call("GET", "orders")
        rows = body.get("orderBook")
        return rows if isinstance(rows, list) else []

    async def positions(self) -> list[dict[str, Any]]:
        body = await self._call("GET", "positions")
        rows = body.get("netPositions")
        return rows if isinstance(rows, list) else []

    async def holdings(self) -> list[dict[str, Any]]:
        body = await self._call("GET", "holdings")
        rows = body.get("holdings")
        return rows if isinstance(rows, list) else []

    async def funds(self) -> list[dict[str, Any]]:
        body = await self._call("GET", "funds")
        rows = body.get("fund_limit")
        return rows if isinstance(rows, list) else []

    async def order_margin(
        self,
        *,
        symbol: str,
        qty: int,
        side: int,
        order_type: int,
        product: str,
        limit_price: float,
        stop_price: float,
    ) -> dict[str, Any]:
        """Margin for one order. A calculator: it reads, it does not place."""
        body = await self._call(
            "POST",
            "multiorder/margin",
            {
                "data": [
                    {
                        "symbol": symbol,
                        "qty": qty,
                        "side": side,
                        "type": order_type,
                        "productType": product,
                        "limitPrice": limit_price,
                        "stopPrice": stop_price,
                        "stopLoss": 0.0,
                        "takeProfit": 0.0,
                    }
                ]
            },
        )
        data = body.get("data")
        return data if isinstance(data, dict) else {}


class FyersOrderClient(FyersReportClient):
    """Adds placement and cancellation. Constructed only by the live gateway."""

    async def place_order(
        self,
        *,
        symbol: str,
        qty: int,
        side: int,
        order_type: int,
        product: str,
        limit_price: float,
        stop_price: float,
        validity: str,
        tag: str,
    ) -> list[str]:
        body = await self._call(
            "POST",
            "orders/sync",
            {
                "symbol": symbol,
                "qty": qty,
                "type": order_type,
                "side": side,
                "productType": product,
                "limitPrice": limit_price,
                "stopPrice": stop_price,
                "validity": validity,
                "disclosedQty": 0,
                "offlineOrder": False,
                "stopLoss": 0,
                "takeProfit": 0,
                "orderTag": tag,
            },
        )
        order_id = str(body.get("id") or "").strip()
        return [order_id] if order_id else []

    async def cancel_order(self, order_id: str) -> dict[str, Any]:
        return await self._call("DELETE", "orders/sync", {"id": order_id})
