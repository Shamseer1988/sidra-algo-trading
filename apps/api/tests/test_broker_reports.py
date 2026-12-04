"""Phase 2: read-only Fyers and Firstock account views.

The claims: the parsers turn each broker's documented payloads into one shape,
flag what they cannot read instead of dropping it, and nothing in the module can
send an order.
"""

import inspect
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.routes import connections as routes
from app.core.config import get_settings
from app.services import broker_reports
from app.services.broker_reports import FyersReportClient, firstock_snapshot_from, fyers_snapshot_from

FYERS_FUNDS = {
    "s": "ok",
    "fund_limit": [
        {"id": 1, "title": "Total Balance", "equityAmount": 60000.0},
        {"id": 10, "title": "Available Balance", "equityAmount": 48250.5},
    ],
}
FYERS_POSITIONS = {
    "s": "ok",
    "netPositions": [
        {"symbol": "NSE:SBIN-EQ", "netQty": 10, "netAvg": 801.5, "ltp": 805.0, "pl": 35.0, "productType": "INTRADAY"}
    ],
}
FYERS_HOLDINGS = {
    "s": "ok",
    "holdings": [
        {"symbol": "NSE:ITC-EQ", "quantity": 20, "costPrice": 410.0, "ltp": 415.5, "pl": 110.0, "holdingType": "HLD"}
    ],
}
FYERS_ORDERS = {
    "s": "ok",
    "orderBook": [
        {
            "id": "26120400001",
            "symbol": "NSE:SBIN-EQ",
            "side": 1,
            "qty": 10,
            "filledQty": 10,
            "status": 2,
            "type": 1,
            "limitPrice": 801.5,
            "tradedPrice": 801.5,
            "stopPrice": 0,
            "orderDateTime": "04-Dec-2026 09:46:01",
        },
        {"id": "26120400002", "symbol": "NSE:SBIN-EQ", "side": -1, "qty": 10, "filledQty": 0, "status": 99},
    ],
}


def test_fyers_payloads_become_one_shape():
    snap = fyers_snapshot_from(FYERS_FUNDS, FYERS_POSITIONS, FYERS_HOLDINGS, FYERS_ORDERS)
    assert snap.broker == "FYERS" and snap.funds_available == 48250.5
    assert snap.positions[0].symbol == "NSE:SBIN-EQ" and snap.positions[0].quantity == 10
    assert snap.holdings[0].average_price == 410.0
    assert snap.orders[0].side == "BUY" and snap.orders[0].status == "FILLED" and snap.orders[0].price == 801.5
    # an unknown status code is shown as itself, not dropped or guessed
    assert snap.orders[1].side == "SELL" and snap.orders[1].status == "99"
    assert snap.warnings == []


def test_fyers_funds_without_an_available_line_is_flagged_not_invented():
    snap = fyers_snapshot_from({"s": "ok", "fund_limit": []}, {}, {}, {})
    assert snap.funds_available is None
    assert any("Available Balance" in warning for warning in snap.warnings)


def test_firstock_payloads_become_one_shape():
    snap = firstock_snapshot_from(
        {"availableMargin": "51234.75"},
        [{"tradingSymbol": "SBIN-EQ", "netQuantity": "-5", "netAveragePrice": "800.10", "product": "I"}],
        [{"tradingSymbol": "ITC-EQ", "quantity": "20", "averagePrice": "410"}],
        [
            {
                "tradingSymbol": "SBIN-EQ",
                "transactionType": "S",
                "quantity": "5",
                "status": "COMPLETE",
                "orderNumber": "123",
            }
        ],
    )
    assert snap.funds_available == 51234.75
    assert snap.positions[0].quantity == -5.0 and snap.positions[0].product == "I"
    assert snap.holdings[0].quantity == 20.0
    assert snap.orders[0].status == "COMPLETE" and snap.orders[0].order_id == "123"


def test_firstock_limits_without_margin_are_flagged():
    assert firstock_snapshot_from({}, [], [], []).warnings


def test_the_fyers_report_client_can_only_read():
    methods = {
        name for name, _ in inspect.getmembers(FyersReportClient, inspect.isfunction) if not name.startswith("__")
    }
    assert methods == {"_get", "funds", "positions", "holdings", "orders"}
    source = inspect.getsource(broker_reports)
    assert ".post(" not in source and "FirstockOrderClient" not in source
    assert "place_order" not in source and "cancel_order" not in source


async def test_the_account_view_refuses_without_a_token():
    with pytest.raises(HTTPException) as refused:
        await routes.broker_account(
            "fyers", get_settings().model_copy(update={"fyers_app_id": None}), SimpleNamespace(id=None)
        )
    assert refused.value.status_code == 409


async def test_the_account_view_returns_the_snapshot(monkeypatch):
    async def snapshot(_settings):
        return fyers_snapshot_from(FYERS_FUNDS, FYERS_POSITIONS, FYERS_HOLDINGS, FYERS_ORDERS)

    monkeypatch.setattr(broker_reports, "fyers_snapshot", snapshot)
    body = await routes.broker_account("fyers", get_settings(), SimpleNamespace(id=None))
    assert body["funds_available"] == 48250.5 and body["orders"][0]["status"] == "FILLED"
