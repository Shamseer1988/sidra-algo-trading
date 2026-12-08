"""Phase 3: the Fyers order adapter.

The claims, in order of what would cost money if wrong:

1. A submission whose outcome Fyers did not make clear is UNKNOWN, never
   REJECTED: timeouts, transport failures, 5xx, 429, code 201 ("not
   acknowledged"), and a success with no order id. REJECTED would allow a retry,
   and a retry of an order that did exist is a duplicate live order.
2. The client order id survives Fyers' orderTag rules (letters and digits only,
   echoed as ``1:<tag>``) exactly, so recovery finds the order it placed, and a
   tag that is not ours never matches one of ours.
3. Only the live gateway can build a client that places orders.
"""

import inspect
import pathlib
from decimal import Decimal

import httpx
import pytest

from app.core.config import get_settings
from app.services import broker_adapter, fyers_orders, live_execution_gateway
from app.services.broker_adapter import (
    ACCEPTED,
    BUY,
    DELIVERY,
    INTRADAY,
    LIMIT,
    MARKET,
    REJECTED,
    SELL,
    STATUS_CANCELLED,
    STATUS_COMPLETE,
    STATUS_OPEN,
    STATUS_REJECTED,
    STATUS_UNREADABLE,
    STOP_LIMIT,
    STOP_MARKET,
    UNKNOWN,
    BrokerOrder,
    FyersAdapter,
)
from app.services.fyers_orders import (
    FyersApiError,
    FyersAuthError,
    FyersOrderClient,
    FyersReportClient,
    FyersSession,
    FyersTransportUnknown,
    order_tag,
    tag_from_book,
)
from app.services.live_orders import new_client_order_id
from app.services.live_symbols import SymbolTranslation

TOKEN = "NSE_EQ|INE062A01020"


def order(**overrides) -> BrokerOrder:
    base = {
        "instrument_token": TOKEN,
        "side": BUY,
        "quantity": 1,
        "order_type": LIMIT,
        "product": INTRADAY,
        "price": Decimal("801.50"),
        "client_order_id": "sidra-0123456789abcdef",
        "trigger_price": Decimal("0"),
    }
    return BrokerOrder(**{**base, **overrides})


@pytest.fixture(autouse=True)
def resolved_symbols(monkeypatch):
    async def translate(_session, token):
        if token == TOKEN:
            return SymbolTranslation(True, "test map", exchange="NSE", trading_symbol="SBIN-EQ")
        return SymbolTranslation(False, f"{token} is not mapped")

    monkeypatch.setattr("app.services.live_symbols.translate_for_order", translate)


class FakeClient:
    def __init__(self, *, place=None, raises=None, book=(), positions=(), holdings=(), margin=None, cancel=None):
        self.calls: list[dict] = []
        self._place, self._raises = place, raises
        self._book, self._positions, self._holdings = list(book), list(positions), list(holdings)
        self._margin, self._cancel = margin or {}, cancel

    async def place_order(self, **kwargs):
        self.calls.append(kwargs)
        if self._raises:
            raise self._raises
        return self._place

    async def cancel_order(self, order_id):
        if isinstance(self._cancel, Exception):
            raise self._cancel
        return self._cancel or {}

    async def order_book(self):
        return self._book

    async def positions(self):
        return self._positions

    async def holdings(self):
        return self._holdings

    async def order_margin(self, **kwargs):
        self.calls.append(kwargs)
        return self._margin


async def submit(client: FakeClient, **overrides):
    adapter = FyersAdapter(client, session=None)
    the_order = order(**overrides)
    return await adapter.submit(the_order, await adapter.describe(the_order))


# --- 1. outcome classification --------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        FyersTransportUnknown("timed out"),
        FyersTransportUnknown("request not acknowledged (201)"),
        FyersTransportUnknown("answered HTTP 503"),
    ],
)
async def test_an_unclear_answer_is_unknown_never_rejected(error):
    assert (await submit(FakeClient(raises=error))).status == UNKNOWN


async def test_success_without_an_order_id_is_unknown():
    assert (await submit(FakeClient(place=[]))).status == UNKNOWN


async def test_a_definite_refusal_is_rejected_with_its_code():
    result = await submit(FakeClient(raises=FyersApiError("Fyers orders/sync: price out of range", code=-99)))
    assert result.status == REJECTED and result.failure_code == "-99"
    result = await submit(FakeClient(raises=FyersAuthError("token refused")))
    assert result.status == REJECTED and result.failure_name == "UNAUTHORISED"


async def test_accepted_sends_fyers_vocabulary():
    client = FakeClient(place=["808058117761"])
    result = await submit(client, side=SELL, product=DELIVERY)
    assert result.status == ACCEPTED and result.broker_order_ids == ["808058117761"]
    sent = client.calls[0]
    assert sent["symbol"] == "NSE:SBIN-EQ" and sent["side"] == -1 and sent["product"] == "CNC"
    assert sent["order_type"] == 1 and sent["limit_price"] == 801.5 and sent["stop_price"] == 0.0
    assert sent["tag"] == "sidra0123456789abcdef" and sent["validity"] == "DAY"


@pytest.mark.parametrize(
    ("kind", "code", "limit", "stop"),
    [(MARKET, 2, 0.0, 0.0), (STOP_MARKET, 3, 0.0, 795.0), (STOP_LIMIT, 4, 801.5, 795.0)],
)
async def test_each_order_type_sends_only_the_prices_it_uses(kind, code, limit, stop):
    client = FakeClient(place=["1"])
    await submit(client, order_type=kind, trigger_price=Decimal("795"))
    sent = client.calls[0]
    assert (sent["order_type"], sent["limit_price"], sent["stop_price"]) == (code, limit, stop)


async def test_an_unmapped_instrument_is_refused_before_anything_is_sent():
    client = FakeClient(place=["1"])
    result = await submit(client, instrument_token="NSE_EQ|UNKNOWN")
    assert result.status == REJECTED and result.failure_name == "SYMBOL_UNRESOLVED" and client.calls == []


async def test_an_id_fyers_cannot_tag_is_refused_before_anything_is_sent():
    client = FakeClient(place=["1"])
    result = await submit(client, client_order_id="x" * 31)
    assert result.status == REJECTED and result.failure_name == "TAG_UNREPRESENTABLE" and client.calls == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"s": "ok", "code": 201, "message": "not acknowledged"}, FyersTransportUnknown),
        ({"s": "error", "code": -429, "message": "rate"}, FyersTransportUnknown),
        ({"s": "error", "code": -16, "message": "auth"}, FyersAuthError),
        ({"s": "error", "code": -8, "message": "expired"}, FyersAuthError),
        ({"s": "error", "code": -99, "message": "rejected"}, FyersApiError),
    ],
)
def test_the_envelope_is_classified(body, expected):
    with pytest.raises(expected):
        FyersReportClient._raise_for_envelope("orders/sync", body, 200)


def test_a_plain_success_passes_through():
    body = {"s": "ok", "code": 1101, "id": "808058117761"}
    assert FyersReportClient._raise_for_envelope("orders/sync", body, 200) is body


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("down"),
        httpx.Response(500, json={"s": "error"}),
        httpx.Response(429, json={"s": "error"}),
        httpx.Response(200, content=b"<html>gateway</html>"),
    ],
)
async def test_transport_trouble_on_placement_is_unknown(monkeypatch, answer):
    async def request(self, method, url, **kwargs):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(httpx.AsyncClient, "request", request)
    client = FyersOrderClient(get_settings(), FyersSession("XB1-100", "token"))
    with pytest.raises(FyersTransportUnknown):
        await client.place_order(
            symbol="NSE:SBIN-EQ",
            qty=1,
            side=1,
            order_type=2,
            product="INTRADAY",
            limit_price=0,
            stop_price=0,
            validity="DAY",
            tag="sidra0123456789abcdef",
        )


# --- 2. identity ----------------------------------------------------------------------


def test_every_new_client_order_id_round_trips_through_an_order_tag():
    adapter = FyersAdapter(FakeClient(), session=None)
    for _ in range(200):
        client_order_id = new_client_order_id()
        tag = order_tag(client_order_id)
        assert tag.isalnum() and 1 <= len(tag) <= 30
        assert adapter.find_client_order_id({"orderTag": f"1:{tag}"}) == client_order_id


def test_tags_that_are_not_ours_never_match_ours():
    adapter = FyersAdapter(FakeClient(), session=None)
    assert adapter.find_client_order_id({"orderTag": "2:Untagged"}) is None
    assert adapter.find_client_order_id({}) is None
    assert adapter.find_client_order_id({"orderTag": "1:manualorder"}) == "manualorder"
    # our prefix but not our shape stays as written, so it cannot equal an id of ours
    assert adapter.find_client_order_id({"orderTag": "1:sidra0123"}) == "sidra0123"
    assert tag_from_book("1:abc") == "abc"


# --- reading back ---------------------------------------------------------------------


async def test_order_book_statuses_map_and_unknown_codes_are_unreadable():
    book = [
        {"id": "1", "status": 2, "side": 1, "type": 2, "qty": 5, "filledQty": 5, "tradedPrice": 801.5},
        {"id": "2", "status": 6, "side": -1, "type": 3, "qty": 5, "filledQty": 0, "tradedPrice": 0, "stopPrice": 795},
        {"id": "3", "status": 4},
        {"id": "4", "status": 1},
        {"id": "5", "status": 5, "message": "RMS: margin shortfall"},
        {"id": "6", "status": 7},
        {"id": "7", "status": 3},
        {"id": "8", "status": None},
    ]
    records = await FyersAdapter(FakeClient(book=book), session=None).normalised_orders()
    assert [r.status for r in records] == [
        STATUS_COMPLETE,
        STATUS_OPEN,
        STATUS_OPEN,
        STATUS_CANCELLED,
        STATUS_REJECTED,
        STATUS_CANCELLED,
        STATUS_UNREADABLE,
        STATUS_UNREADABLE,
    ]
    assert records[0].side == BUY and records[0].order_type == MARKET and records[0].average_price == Decimal("801.5")
    assert records[1].side == SELL and records[1].order_type == STOP_MARKET and records[1].average_price is None
    assert records[1].trigger_price == Decimal("795") and records[4].status_message == "RMS: margin shortfall"


async def test_positions_carry_pnl_and_an_unreadable_quantity_is_none():
    rows = [
        {"symbol": "NSE:SBIN-EQ", "netQty": -5, "pl": -42.5, "realized_profit": -10, "unrealized_profit": -32.5},
        {"symbol": "NSE:ITC-EQ", "netQty": "?", "realized_profit": 4, "unrealized_profit": 1},
    ]
    records = await FyersAdapter(FakeClient(positions=rows), session=None).normalised_positions()
    assert records[0].net_quantity == Decimal("-5") and records[0].day_pnl == Decimal("-42.5")
    assert records[0].identifies(TOKEN, "NSE:SBIN-EQ")
    assert records[1].net_quantity is None and records[1].day_pnl == Decimal("5")


async def test_holdings_are_keyed_like_upstox_and_count_what_can_still_be_sold():
    rows = [
        {"isin": "INE062A01020", "exchange": 10, "quantity": 20, "remainingQuantity": 15, "qty_t1": 2},
        {"isin": "INE154A01025", "exchange": 12, "quantity": 9},
    ]
    held = await FyersAdapter(FakeClient(holdings=rows), session=None).normalised_holdings()
    assert held == {TOKEN: 17}


async def test_margin_compares_the_extra_margin_with_what_is_available():
    adapter = FyersAdapter(FakeClient(margin={"margin_total": 900.0, "margin_avail": 500.0}), session=None)
    quote = await adapter.order_margin(order(), await adapter.describe(order()))
    assert quote.readable and not quote.affordable
    adapter = FyersAdapter(FakeClient(margin={"margin_avail": 500.0}), session=None)
    quote = await adapter.order_margin(order(), await adapter.describe(order()))
    assert not quote.readable and not quote.affordable


async def test_cancel_needs_the_broker_to_say_ok():
    assert (await FyersAdapter(FakeClient(cancel={"s": "ok", "id": "1"}), None).cancel("1"))[0] is True
    assert (await FyersAdapter(FakeClient(cancel={}), None).cancel("1"))[0] is False
    failed = await FyersAdapter(FakeClient(cancel=FyersApiError("not pending", code=-51)), None).cancel("1")
    assert failed[0] is False


# --- 3. who can place -----------------------------------------------------------------


def test_the_report_client_cannot_place_or_cancel():
    assert not hasattr(FyersReportClient, "place_order")
    assert not hasattr(FyersReportClient, "cancel_order")
    assert hasattr(FyersOrderClient, "place_order")


def test_only_the_gateway_constructs_the_fyers_order_client():
    app_dir = pathlib.Path(inspect.getsourcefile(live_execution_gateway)).parents[1]
    users = sorted(
        str(path.relative_to(app_dir)).replace("\\", "/")
        for path in app_dir.rglob("*.py")
        if "FyersOrderClient" in path.read_text(encoding="utf-8")
    )
    assert users == ["services/fyers_orders.py", "services/live_execution_gateway.py"]


async def test_the_gateway_refuses_fyers_without_a_token(monkeypatch):
    async def no_token(_settings):
        return None

    monkeypatch.setattr("app.services.fyers_auth.load_access_token", no_token)
    with pytest.raises(live_execution_gateway.BrokerNotSelectedError):
        await live_execution_gateway.live_order_adapter(get_settings(), None, "FYERS")


async def test_the_gateway_builds_a_placing_client_only_for_the_order_adapter(monkeypatch):
    async def token(_settings):
        return "access-token"

    monkeypatch.setattr("app.services.fyers_auth.load_access_token", token)
    settings = get_settings().model_copy(update={"fyers_app_id": "XB12345-100"})
    placing = await live_execution_gateway.live_order_adapter(settings, None, "FYERS")
    reading = await live_execution_gateway.live_report_adapter(settings, None, "FYERS")
    assert isinstance(placing, FyersAdapter) and isinstance(placing._client, FyersOrderClient)
    assert type(reading._client) is FyersReportClient


def test_fyers_is_a_selectable_live_broker_and_none_stays_the_default():
    from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TradingControls

    assert "FYERS" in broker_adapter.SUPPORTED_BROKERS
    assert TradingControls.model_validate({**DEFAULT_TRADING_CONTROLS, "live_broker": "FYERS"}).live_broker == "FYERS"
    assert DEFAULT_TRADING_CONTROLS["live_broker"] == "NONE"
    assert fyers_orders.FYERS_API.startswith("https://")
