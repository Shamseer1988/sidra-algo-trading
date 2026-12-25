"""Regression suite for Stage 2 live execution safety hardening (B1-B10, H1-H8)."""

import json
import sys
from dataclasses import dataclass
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from app.api.routes.telegram import _REPLY_HEADINGS, UNPROTECTED_KIND
from app.core.config import Settings
from app.services import live_entry_bridge, live_exit_manager, live_protection, live_risk
from app.services.broker_adapter import (
    BrokerOrder,
    BrokerOrderDescription,
    BrokerOrderRecord,
    BrokerPositionRecord,
    FirstockAdapter,
    UpstoxAdapter,
)
from app.services.exit_rules import BREAKEVEN_AT_R, ExitRules
from app.services.firstock.client import FirstockSession
from app.services.firstock.orders import (
    FirstockRateLimitError,
    FirstockReportClient,
    FirstockTransportUnknown,
)
from app.services.firstock.orders import (
    shared_rate_limiter as firstock_shared_rate_limiter,
)
from app.services.live_exit_manager import ExitSweepOutcome, PositionExit
from app.services.live_order_recovery import (
    CONFIRM_NOT_AT_BROKER,
    NEEDS_REVIEW,
    RESOLVED_NOT_PLACED,
    RESOLVED_PLACED,
    clear_submission,
)
from app.services.live_reconciliation import _plausible_range
from app.services.safety import emergency_stop
from app.services.upstox_orders import (
    RateLimiter,
    UpstoxRateLimitError,
    UpstoxReportClient,
    UpstoxSession,
    UpstoxTransportUnknown,
)
from app.services.upstox_orders import (
    shared_rate_limiter as upstox_shared_rate_limiter,
)
from app.services.upstox_portfolio_streamer import (
    UpstoxPortfolioStreamerService,
    canonical_order_status,
    normalize_portfolio_message,
)

# ---------------------------------------------------------------------------
# B1: Manual clear_submission requires confirmation + checks broker book first
# ---------------------------------------------------------------------------


class _RecoveryAdapter:
    name = "UPSTOX"

    def __init__(self, book: list[BrokerOrderRecord]) -> None:
        self._book = book

    async def normalised_orders(self) -> list[BrokerOrderRecord]:
        return self._book


def _review_submission(status: str = NEEDS_REVIEW, client_order_id: str = "sidra-clear-1") -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        client_order_id=client_order_id,
        status=status,
        resolution_attempts=3,
        resolution_detail=None,
        broker_order_numbers=[],
        resolved_at=None,
    )


async def test_b1_clear_submission_requires_confirmation_and_reason() -> None:
    sub = _review_submission()
    adapter = _RecoveryAdapter([])

    with pytest.raises(ValueError, match="10 characters"):
        await clear_submission(adapter, sub, confirmation=CONFIRM_NOT_AT_BROKER, reason="short")

    with pytest.raises(ValueError, match=CONFIRM_NOT_AT_BROKER):
        await clear_submission(adapter, sub, confirmation="YES", reason="Verified manually in Upstox app")


async def test_b1_clear_submission_overrides_to_placed_if_found_at_broker() -> None:
    sub = _review_submission()
    book = [
        BrokerOrderRecord(
            broker_order_id="2601010000999",
            client_order_id="sidra-clear-1",
            status="OPEN",
            symbol="INFY",
            side="BUY",
            order_type="LIMIT",
            quantity=5,
            filled_quantity=0,
        )
    ]
    result = await clear_submission(
        _RecoveryAdapter(book),
        sub,
        confirmation=CONFIRM_NOT_AT_BROKER,
        reason="Verified manually in Upstox app",
    )
    assert result.status == RESOLVED_PLACED
    assert sub.status == RESOLVED_PLACED
    assert sub.broker_order_numbers == ["2601010000999"]


async def test_b1_clear_submission_marks_not_placed_when_absent_from_book() -> None:
    sub = _review_submission()
    result = await clear_submission(
        _RecoveryAdapter([]),
        sub,
        confirmation="not_at_broker",
        reason="Confirmed absent from Upstox order book after timeout",
    )
    assert result.status == RESOLVED_NOT_PLACED
    assert sub.status == RESOLVED_NOT_PLACED
    assert sub.resolved_at is not None

    with pytest.raises(ValueError, match=RESOLVED_NOT_PLACED):
        await clear_submission(
            _RecoveryAdapter([]),
            sub,
            confirmation=CONFIRM_NOT_AT_BROKER,
            reason="Trying to clear twice",
        )


# ---------------------------------------------------------------------------
# B2 & H6: ExitSweepOutcome.noteworthy, LTP trail guard, deadline failsafe
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "expected_noteworthy"),
    [
        ("unprotected", True),
        ("unreadable", True),
        ("unprotected_closing", True),
        ("stops_rejected_closing", True),
        ("trail_blocked", True),
        ("trail_failed", True),
        ("held", False),
        ("no_position", False),
        ("not_live", False),
    ],
)
def test_b2_exit_sweep_noteworthy_surfaces_unprotected_states(action: str, expected_noteworthy: bool) -> None:
    outcome = ExitSweepOutcome(
        ran=True,
        step="checked",
        detail="test",
        exits=[PositionExit(symbol="RVNL", acted=False, step=action, detail="test", quantity=10)],
    )
    assert (len(outcome.noteworthy) == 1) is expected_noteworthy


async def test_b2_trail_stop_aborts_when_live_ltp_already_touched_breakeven() -> None:
    class _FakeTrailAdapter:
        name = "UPSTOX"

        def __init__(self) -> None:
            self.cancelled: list[str] = []
            self.submitted: list[BrokerOrder] = []

        async def cancel(self, broker_order_id: str) -> tuple[bool, str]:
            self.cancelled.append(broker_order_id)
            return True, ""

        async def describe(self, _order: BrokerOrder) -> BrokerOrderDescription:
            return BrokerOrderDescription(resolved=True, exchange="NSE_EQ", symbol="RVNL", detail="")

        async def submit(self, order: BrokerOrder, _desc: BrokerOrderDescription):  # noqa: ANN202
            self.submitted.append(order)
            return SimpleNamespace(status="ACCEPTED", broker_order_ids=["new-stop"], detail="")

    adapter = _FakeTrailAdapter()
    pos = BrokerPositionRecord(
        symbol="RVNL",
        instrument_token="NSE_EQ|INE415G01027",
        net_quantity=Decimal("10"),
        average_price=Decimal("100.00"),
        last_price=Decimal("99.50"),  # already below entry breakeven!
    )
    signal = SimpleNamespace(
        id=uuid4(),
        instrument_token="NSE_EQ|INE415G01027",
        side="LONG",
        entry_price=Decimal("100.00"),
        stop_price=Decimal("95.00"),
        trailing_stop_price=None,
    )
    working_sub = SimpleNamespace(
        broker_order_numbers=["stop-1"],
        status=RESOLVED_PLACED,
        canonical_product="INTRADAY",
        quantity=10,
    )
    book = [
        BrokerOrderRecord(
            broker_order_id="stop-1",
            client_order_id="sidra-stop-1",
            status="OPEN",
            symbol="RVNL",
            side="SELL",
            order_type="SL-M",
            quantity=10,
            filled_quantity=0,
            trigger_price=Decimal("95.00"),
        )
    ]
    candle = SimpleNamespace(
        high=Decimal("106.00"),
        low=Decimal("99.50"),
        close=Decimal("101.00"),
    )
    rules = ExitRules(trailing_rule=BREAKEVEN_AT_R, trailing_trigger_r=1.0)
    session = AsyncMock()
    session.get = AsyncMock(return_value=None)
    session.scalar = AsyncMock(return_value=None)
    session.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: []))

    result = await live_exit_manager._trail_stop(
        session,
        adapter,  # type: ignore[arg-type]
        pos,
        signal,
        Decimal("10"),
        "RVNL",
        10,
        candle,
        [working_sub],  # type: ignore[list-item]
        book,
        rules,
    )
    assert result is not None
    assert result.step == "trail_blocked"
    assert adapter.cancelled == []
    assert adapter.submitted == []


async def test_h6_account_deadline_fails_safe_on_corrupt_setting() -> None:
    session = AsyncMock()
    session.get = AsyncMock(return_value=SimpleNamespace(value={"intraday_square_off_time": "not-a-time"}))
    # Invalid config falls back via validation to "15:10" or fail-safe "15:00" when get raises.
    assert await live_exit_manager._account_deadline(session) in {"15:00", "15:10"}

    session.get = AsyncMock(side_effect=RuntimeError("db unreachable"))
    assert await live_exit_manager._account_deadline(session) == "15:00"


# ---------------------------------------------------------------------------
# B3 & H8: Late-fill race in protect_after_fill & product-filtered _held_quantity
# ---------------------------------------------------------------------------


async def test_b3_late_fill_during_withdraw_never_reports_safely_flat() -> None:
    class _LateFillAdapter:
        name = "UPSTOX"

        def __init__(self) -> None:
            self._pos_calls = 0

        async def normalised_positions(self) -> list[BrokerPositionRecord]:
            self._pos_calls += 1
            if self._pos_calls == 1:
                return []  # initial poll lagged: shows flat
            return [
                BrokerPositionRecord(
                    symbol="RVNL",
                    instrument_token="NSE_EQ|INE415G01027",
                    net_quantity=Decimal("10"),
                    product="INTRADAY",
                )
            ]

        async def cancel(self, _order_id: str) -> tuple[bool, str]:
            return False, "Order already executed"

        async def normalised_orders(self) -> list[BrokerOrderRecord]:
            return [
                BrokerOrderRecord(
                    broker_order_id="entry-1",
                    client_order_id="sidra-entry-1",
                    status="COMPLETE",
                    symbol="RVNL",
                    side="BUY",
                    order_type="LIMIT",
                    quantity=10,
                    filled_quantity=10,
                    status_message="Filled",
                )
            ]

    sub = SimpleNamespace(
        client_order_id="sidra-entry-1",
        status="ACCEPTED",
        broker_order_numbers=["entry-1"],
        instrument_token="NSE_EQ|INE415G01027",
        trading_symbol="RVNL",
        canonical_product="INTRADAY",
        quantity=10,
    )
    adapter = _LateFillAdapter()
    safely_flat, msg = await live_protection._withdraw_unfilled(adapter, sub)  # type: ignore[arg-type]
    assert safely_flat is False
    assert "COMPLETE" in msg


async def test_h8_held_quantity_filters_by_canonical_product() -> None:
    class _MultiProductAdapter:
        async def normalised_positions(self) -> list[BrokerPositionRecord]:
            return [
                BrokerPositionRecord(
                    symbol="INFY",
                    instrument_token="NSE_EQ|INE009A01021",
                    net_quantity=Decimal("5"),
                    product="DELIVERY",
                ),
                BrokerPositionRecord(
                    symbol="INFY",
                    instrument_token="NSE_EQ|INE009A01021",
                    net_quantity=Decimal("20"),
                    product="INTRADAY",
                ),
            ]

    qty = await live_protection._held_quantity(
        _MultiProductAdapter(),  # type: ignore[arg-type]
        "NSE_EQ|INE009A01021",
        "INFY",
        product="DELIVERY",
    )
    assert qty == Decimal("5")


async def test_b10_adapters_normalise_position_product() -> None:
    class _UpstoxPosClient:
        async def positions(self) -> list[dict]:
            return [
                {"exchange": "NSE_EQ", "trading_symbol": "INFY", "instrument_token": "T1", "quantity": 4, "product": "I"},
                {"exchange": "NSE_EQ", "trading_symbol": "TCS", "instrument_token": "T2", "quantity": 2, "product": "D"},
            ]

    positions = await UpstoxAdapter(_UpstoxPosClient()).normalised_positions()  # type: ignore[arg-type]
    assert [p.product for p in positions] == ["INTRADAY", "DELIVERY"]


def test_b4_unprotected_telegram_heading_is_distinct_from_approved() -> None:
    assert "APPROVED" not in _REPLY_HEADINGS[UNPROTECTED_KIND]
    assert "NOT PROTECTED" in _REPLY_HEADINGS[UNPROTECTED_KIND]


# ---------------------------------------------------------------------------
# B6 & H1: Shared rate limiters, 429 vs 5xx transport error mapping
# ---------------------------------------------------------------------------


async def test_h1_shared_rate_limiters_deduplicate_per_event_loop() -> None:
    assert upstox_shared_rate_limiter(10.0) is upstox_shared_rate_limiter(10.0)
    assert upstox_shared_rate_limiter(10.0) is not upstox_shared_rate_limiter(5.0)
    assert firstock_shared_rate_limiter(10.0) is firstock_shared_rate_limiter(10.0)
    limiter = RateLimiter(1000.0)
    await limiter.acquire()


def test_b6_http_5xx_raises_transport_unknown() -> None:
    client = UpstoxReportClient(Settings(), UpstoxSession(access_token="tok"))
    with pytest.raises(UpstoxTransportUnknown, match="503"):
        client._raise_for_error(
            "POST",
            "/v3/order/place",
            503,
            {"status": "error", "errors": [{"errorCode": "UDAPI1000", "message": "upstream unavailable"}]},
        )


async def test_b6_firstock_http_502_raises_transport_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FirstockReportClient(
        SimpleNamespace(firstock_rate_limit_per_second=1000.0),  # type: ignore[arg-type]
        FirstockSession(user_id="U1", session_token="J1"),
    )

    class _FakeAsyncClient:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "_FakeAsyncClient":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def post(self, _url: str, json: dict, headers: dict | None = None) -> httpx.Response:  # noqa: ARG002
            return httpx.Response(502, text="Bad Gateway")

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    with pytest.raises(FirstockTransportUnknown, match="502"):
        await client._post("placeOrder", {"actid": "U1"})


async def test_b6_adapters_classify_rate_limit_as_rejected_not_error() -> None:
    class _RateLimitedUpstoxClient:
        async def place_order(self, **_kwargs: object) -> list[str]:
            raise UpstoxRateLimitError("429 too many")

    class _RateLimitedFirstockClient:
        async def place_order(self, **_kwargs: object) -> str:
            raise FirstockRateLimitError("rate limited")

    order = BrokerOrder(
        instrument_token="NSE_EQ|INE009A01021",
        side="BUY",
        quantity=1,
        order_type="LIMIT",
        product="INTRADAY",
        price=Decimal("100.00"),
        client_order_id="sidra-rl-1",
    )
    upstox_res = await UpstoxAdapter(_RateLimitedUpstoxClient()).submit(  # type: ignore[arg-type]
        order, BrokerOrderDescription(resolved=True, exchange="NSE_EQ", symbol="INFY")
    )
    assert upstox_res.status == "REJECTED"
    assert upstox_res.failure_name == "RATE_LIMIT"

    firstock_res = await FirstockAdapter(_RateLimitedFirstockClient(), None).submit(  # type: ignore[arg-type]
        order, BrokerOrderDescription(resolved=True, exchange="NSE", symbol="INFY-EQ")
    )
    assert firstock_res.status == "REJECTED"
    assert firstock_res.failure_name == "RATE_LIMIT"


# ---------------------------------------------------------------------------
# B9 & B10: Emergency stop revokes DB activation & UNKNOWN alerts clearly
# ---------------------------------------------------------------------------


async def test_b9_emergency_stop_revokes_live_activation_when_session_supplied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revoked_calls: list[str] = []

    async def _fake_revoke(_session: object, *, reason: str) -> None:
        revoked_calls.append(reason)

    import app.services.live_activation as la_mod

    monkeypatch.setattr(la_mod, "revoke_live_activation", _fake_revoke)
    redis = SimpleNamespace(hset=AsyncMock(), set=AsyncMock())
    await emergency_stop(redis, "manual panic button", "operator", session=AsyncMock())  # type: ignore[arg-type]
    assert len(revoked_calls) == 1
    assert "manual panic button" in revoked_calls[0]


async def test_b10_announce_automatic_warns_clearly_on_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    class _FakeNotifier:
        def __init__(self, _settings: object) -> None:
            pass

        async def send_message(self, text: str, **_kwargs: object) -> None:
            sent.append(text)

    async def _fake_cfg(_settings: object) -> SimpleNamespace:
        return SimpleNamespace(telegram_is_configured=True)

    import app.services.telegram as tg_mod
    import app.services.telegram_config as tgc_mod

    monkeypatch.setattr(tg_mod, "TelegramNotificationService", _FakeNotifier)
    monkeypatch.setattr(tgc_mod, "configured_settings", _fake_cfg)

    sig = SimpleNamespace(instrument_token="NSE_EQ|INFY", side="BUY", quantity=5, strategy_name="ORB")
    sub = SimpleNamespace(status="UNKNOWN", quantity=5, broker_order_numbers=[], failure_message="Read timed out")
    dec = SimpleNamespace(authorized=True, reason="Authorised")

    await live_entry_bridge._announce_automatic(Settings(), sig, dec, sub)  # type: ignore[arg-type]
    assert len(sent) == 1
    assert "OUTCOME UNKNOWN" in sent[0]
    assert "No position was opened" not in sent[0]


# ---------------------------------------------------------------------------
# H2 & H3: live_risk projected exposure + cost-to-risk & liquidity gates
# ---------------------------------------------------------------------------


async def test_h2_projected_exposure_refuses_oversized_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    @dataclass
    class _FakeControls:
        maximum_open_positions: int = 5
        maximum_open_exposure_percent: float = 10.0  # 10% of 100000 = 10000 ceiling
        account_capital: float = 100000.0
        intraday_leverage_enabled: bool = False
        intraday_leverage_multiplier: float = 1.0

    class _FakeSession:
        async def scalars(self, _query: object) -> SimpleNamespace:
            return SimpleNamespace(
                all=lambda: [SimpleNamespace(instrument_token="NSE_EQ|T1", desk="INTRADAY", price=Decimal("100"), quantity=20)]
            )

    class _FakeAdapter:
        async def normalised_positions(self) -> list[BrokerPositionRecord]:
            return [
                BrokerPositionRecord(
                    symbol="T0",
                    instrument_token="NSE_EQ|T0",
                    net_quantity=Decimal("10"),
                    last_price=Decimal("400"),  # existing exposure = 4000
                )
            ]

    monkeypatch.setattr(live_risk, "other_desk_tokens", AsyncMock(return_value=()))
    order = BrokerOrder(
        instrument_token="NSE_EQ|T2",
        side="BUY",
        quantity=25,
        order_type="LIMIT",
        product="INTRADAY",
        price=Decimal("200"),  # candidate = 5000 => projected 4000 + 2000 + 5000 = 11000 > 10000
        client_order_id="sidra-h2-1",
    )
    desc = BrokerOrderDescription(resolved=True, exchange="NSE_EQ", symbol="T2")
    chk = await live_risk._live_position_check(_FakeSession(), _FakeAdapter(), _FakeControls(), order, desc)  # type: ignore[arg-type]
    assert chk.passed is False
    assert "Projected live exposure" in chk.detail


async def test_h3_cost_and_liquidity_gates_refuse_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    controls = SimpleNamespace(
        max_cost_to_risk_percent=5.0,
        max_entry_spread_bps=10.0,
        min_orderbook_depth_multiple=2.0,
    )
    session = AsyncMock()
    session.get = AsyncMock(return_value=None)
    monkeypatch.setattr("app.services.orderbook_liquidity.load_orderbook", AsyncMock(return_value=None))

    order = BrokerOrder(
        instrument_token="NSE_EQ|INFY",
        side="BUY",
        quantity=100,
        order_type="LIMIT",
        product="INTRADAY",
        price=Decimal("1000.00"),
        client_order_id="sidra-h3-1",
    )
    checks = await live_risk._cost_and_liquidity_checks(
        session,
        Settings(),
        controls,
        order,
        100,
        Decimal("50.00"),  # tiny 1R risk makes statutory + slippage >> 5%
    )
    by_name = {c.key: c for c in checks}
    assert by_name["cost_to_risk"].passed is False
    # The reason, not only the refusal: a crash inside the check also refuses,
    # and on 10 December 2026 that hid a wrong method name behind a green test.
    assert "above the 5.0% limit" in by_name["cost_to_risk"].detail
    assert by_name["cost_to_risk"].data["allowed"] is False
    assert by_name["orderbook_liquidity"].passed is False


@pytest.mark.parametrize(
    ("side", "quantity", "price", "passes"),
    [
        ("SELL", 9, "1572.90", True),  # HCLTECH, about 8% of risk
        ("SELL", 37, "403.35", True),  # ETERNAL, about 9%
        ("BUY", 24, "1139.00", False),  # SBIN, about 16%: the tight stop buys too much
    ],
)
async def test_cost_gate_gives_a_real_verdict_on_the_orders_of_10_december(
    side: str, quantity: int, price: str, passes: bool
) -> None:
    """An order inside the cost limit must reach the broker, not only a bad one be refused."""
    session = AsyncMock()
    session.get = AsyncMock(return_value=None)
    order = BrokerOrder(
        instrument_token="NSE_EQ|COST",
        side=side,
        quantity=quantity,
        order_type="LIMIT",
        product="INTRADAY",
        price=Decimal(price),
        client_order_id="sidra-cost-1",
    )
    controls = SimpleNamespace(
        max_cost_to_risk_percent=12.0, max_entry_spread_bps=0.0, min_orderbook_depth_multiple=0.0
    )

    (check,) = await live_risk._cost_and_liquidity_checks(
        session, Settings(), controls, order, quantity, Decimal("250.00")
    )

    assert check.key == "cost_to_risk"
    assert check.passed is passes
    assert "check failed" not in check.detail
    assert check.data["allowed"] is passes
    assert check.data["max_allowed_percent"] == 12.0
    json.dumps(check.data)  # stored with the decision


# ---------------------------------------------------------------------------
# H4 & H5: Portfolio streamer statuses/event_key/backoff & reconciliation range
# ---------------------------------------------------------------------------


def test_h4_streamer_status_map_and_position_event_key() -> None:
    assert canonical_order_status("not cancelled", 0, 10) == "OPEN"
    assert canonical_order_status("cancel pending", 0, 10) == "OPEN"
    assert canonical_order_status("not modified", 0, 10) == "OPEN"
    assert canonical_order_status("modified", 0, 10) == "OPEN"

    p1 = {
        "update_type": "position",
        "instrument_token": "NSE_EQ|INFY",
        "trading_symbol": "INFY",
        "product": "I",
        "quantity": 10,
        "average_price": 1500.0,
        "exchange_timestamp": "2026-12-08 09:30:00",
    }
    p2 = {**p1, "exchange_timestamp": "2026-12-08 10:15:00"}
    ev1 = normalize_portfolio_message(p1)
    ev2 = normalize_portfolio_message(p2)
    assert len(ev1) == 1 and len(ev2) == 1
    assert ev1[0].event_key != ev2[0].event_key


async def test_h4_streamer_resets_backoff_after_healthy_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    streamer = UpstoxPortfolioStreamerService(Settings())
    sleeps: list[float] = []
    outcomes = iter([False, False, True])

    async def _fake_run(_redis: object, _ingestor: object, _tok: str, _sdk: object) -> bool:
        try:
            return next(outcomes)
        except StopIteration:
            streamer._stop.set()
            return False

    async def _fake_wait_for(coro: object, timeout: float) -> None:
        if hasattr(coro, "close"):
            coro.close()  # type: ignore[union-attr]
        sleeps.append(timeout)
        if len(sleeps) >= 3:
            streamer._stop.set()

    import app.services.upstox_portfolio_streamer as ups_mod

    fake_redis = SimpleNamespace(set=AsyncMock(), hset=AsyncMock(), aclose=AsyncMock())
    monkeypatch.setattr(ups_mod.Redis, "from_url", lambda *_a, **_kw: fake_redis)
    monkeypatch.setattr(streamer, "_token", AsyncMock(return_value="tok"))
    monkeypatch.setattr(streamer, "_run_session", _fake_run)
    monkeypatch.setattr(ups_mod.asyncio, "wait_for", _fake_wait_for)
    monkeypatch.setitem(sys.modules, "upstox_client", SimpleNamespace())

    await streamer._supervise()
    assert sleeps == [5, 10, 5]


def test_h5_plausible_range_skips_zero_fill_cancelled_orders() -> None:
    pos = BrokerPositionRecord(symbol="RVNL", net_quantity=Decimal("10"), instrument_token="NSE_EQ|RVNL")
    subs = [
        SimpleNamespace(
            status="ACCEPTED",
            broker_status="CANCELLED",
            filled_quantity=0,
            quantity=10,
            instrument_token="NSE_EQ|RVNL",
            trading_symbol="RVNL",
            canonical_side="BUY",
            canonical_order_type="LIMIT",
        ),
        SimpleNamespace(
            status="ACCEPTED",
            broker_status="CANCELLED",
            filled_quantity=3,
            quantity=10,
            instrument_token="NSE_EQ|RVNL",
            trading_symbol="RVNL",
            canonical_side="BUY",
            canonical_order_type="LIMIT",
        ),
    ]
    gross_long, gross_short = _plausible_range(subs, pos)  # type: ignore[arg-type]
    assert gross_long == Decimal("3")
    assert gross_short == Decimal("0")
