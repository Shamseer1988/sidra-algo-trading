"""Phase 5 unit & fault-injection tests: Portfolio Streamer, spread/depth liquidity, adaptive limit chase."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TradingControls
from app.services.adaptive_execution import (
    AdaptiveChaseConfig,
    QuoteTick,
    simulate_adaptive_limit_chase,
    simulate_static_limit,
)
from app.services.orderbook_liquidity import (
    MARKET_DEPTH_PREFIX,
    evaluate_liquidity,
    extract_orderbook,
    summarise_live_spreads,
)
from app.services.settings_catalog import SPECS_BY_KEY
from app.services.upstox_portfolio_streamer import (
    PORTFOLIO_METRICS_KEY,
    PORTFOLIO_ORDER_STATE_KEY,
    PORTFOLIO_RECENT_KEY,
    PortfolioStreamIngestor,
    canonical_order_status,
    is_out_of_order,
    normalize_portfolio_message,
    read_portfolio_stream_status,
)


class _FakePipeline:
    def __init__(self, redis: _FakeRedis) -> None:
        self._redis = redis
        self._ops: list[tuple[str, tuple[Any, ...]]] = []

    def lpush(self, key: str, value: str) -> None:
        self._ops.append(("lpush", (key, value)))

    def ltrim(self, key: str, start: int, end: int) -> None:
        self._ops.append(("ltrim", (key, start, end)))

    def hincrby(self, key: str, field: str, amount: int) -> None:
        self._ops.append(("hincrby", (key, field, amount)))

    def hset(self, key: str, field: str, value: str) -> None:
        self._ops.append(("hset", (key, field, value)))

    def expireat(self, key: str, when: Any, nx: bool = False) -> None:
        self._ops.append(("expireat", (key, when, nx)))

    def publish(self, channel: str, message: str) -> None:
        self._ops.append(("publish", (channel, message)))

    async def execute(self) -> list[Any]:
        for op, args in self._ops:
            if op == "lpush":
                self._redis.lists.setdefault(args[0], []).insert(0, args[1])
            elif op == "ltrim":
                items = self._redis.lists.get(args[0], [])
                self._redis.lists[args[0]] = items[args[1] : args[2] + 1]
            elif op == "hincrby":
                h = self._redis.hashes.setdefault(args[0], {})
                h[args[1]] = str(int(h.get(args[1], "0")) + int(args[2]))
            elif op == "hset":
                self._redis.hashes.setdefault(args[0], {})[args[1]] = args[2]
            elif op == "publish":
                self._redis.published.append((args[0], args[1]))
        return []


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}
        self.published: list[tuple[str, str]] = []

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:  # noqa: ARG002
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def delete(self, key: str) -> int:
        return 1 if self.kv.pop(key, None) is not None else 0

    async def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hincrby(self, key: str, field: str, amount: int) -> int:
        h = self.hashes.setdefault(key, {})
        val = int(h.get(field, "0")) + amount
        h[field] = str(val)
        return val

    async def lrange(self, key: str, start: int, end: int) -> list[str]:
        items = self.lists.get(key, [])
        return items[start : end + 1]

    async def scan_iter(self, match: str = "*", count: int = 100):  # noqa: ARG002
        prefix = match.rstrip("*")
        for key in list(self.kv):
            if key.startswith(prefix):
                yield key

    def pipeline(self) -> _FakePipeline:
        return _FakePipeline(self)


class _FakeSession:
    def __init__(self, *, fail_commit: bool = False, sink: list[Any] | None = None) -> None:
        self.fail_commit = fail_commit
        self.sink = sink if sink is not None else []
        self._pending: list[Any] = []

    def add(self, obj: Any) -> None:
        self._pending.append(obj)

    async def commit(self) -> None:
        if self.fail_commit:
            raise RuntimeError("Simulated PostgreSQL outage")
        self.sink.extend(self._pending)
        self._pending.clear()

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


# --- Part 6.1: Upstox Portfolio Streamer -------------------------------------


def test_portfolio_message_normalization_and_status_mapping() -> None:
    assert canonical_order_status("open", filled_qty=10, pending_qty=40) == "PARTIALLY_FILLED"
    assert canonical_order_status("complete", filled_qty=50, pending_qty=0) == "COMPLETE"
    assert canonical_order_status("rejected") == "REJECTED"
    assert canonical_order_status("cancelled") == "CANCELLED"

    events = normalize_portfolio_message(
        json.dumps(
            {
                "update_type": "order",
                "order_id": "2401010000123",
                "instrument_token": "NSE_EQ|INE002A01018",
                "trading_symbol": "RELIANCE",
                "transaction_type": "BUY",
                "order_type": "LIMIT",
                "status": "open",
                "quantity": 50,
                "filled_quantity": 20,
                "pending_quantity": 30,
                "average_price": 2450.5,
                "exchange_timestamp": "2026-12-08 09:45:01",
            }
        )
    )
    assert len(events) == 1
    ev = events[0]
    assert ev.canonical_status == "PARTIALLY_FILLED"
    assert ev.filled_quantity == 20
    assert ev.pending_quantity == 30
    assert ev.average_price == "2450.5"


@pytest.mark.asyncio
async def test_portfolio_ingestor_dedup_ordering_and_persist_before_mutate() -> None:
    redis = _FakeRedis()
    persisted_rows: list[Any] = []

    # 1. Fault-injection: DB commit failure MUST NOT mutate Redis state and MUST release dedup key
    failing_ingestor = PortfolioStreamIngestor(
        redis,  # type: ignore[arg-type]
        session_factory=lambda: _FakeSession(fail_commit=True, sink=persisted_rows),
    )
    partial = normalize_portfolio_message(
        {
            "update_type": "order",
            "order_id": "ORD-1",
            "instrument_token": "NSE_EQ|INE002A01018",
            "trading_symbol": "RELIANCE",
            "transaction_type": "BUY",
            "status": "open",
            "quantity": 100,
            "filled_quantity": 40,
            "pending_quantity": 60,
            "average_price": 1000.0,
            "exchange_timestamp": "2026-12-08 09:45:01",
        }
    )[0]
    res_fail = await failing_ingestor.ingest(partial)
    assert res_fail.accepted is False
    assert res_fail.reason == "persist_failed"
    assert len(persisted_rows) == 0
    assert PORTFOLIO_ORDER_STATE_KEY not in redis.hashes
    assert PORTFOLIO_RECENT_KEY not in redis.lists

    # 2. Retry after DB recovery succeeds and persists BEFORE updating Redis
    healthy_ingestor = PortfolioStreamIngestor(
        redis,  # type: ignore[arg-type]
        session_factory=lambda: _FakeSession(fail_commit=False, sink=persisted_rows),
    )
    res_ok = await healthy_ingestor.ingest(partial)
    assert res_ok.accepted is True
    assert res_ok.reason == "persisted"
    assert len(persisted_rows) == 1
    assert "ORD-1" in redis.hashes[PORTFOLIO_ORDER_STATE_KEY]

    # 3. Exact duplicate is dropped cleanly
    res_dup = await healthy_ingestor.ingest(partial)
    assert res_dup.accepted is False
    assert res_dup.reason == "duplicate"
    assert len(persisted_rows) == 1
    assert redis.hashes[PORTFOLIO_METRICS_KEY]["duplicates_dropped"] == "1"

    # 4. Complete fill advances state monotonically
    complete = normalize_portfolio_message(
        {
            "update_type": "order",
            "order_id": "ORD-1",
            "instrument_token": "NSE_EQ|INE002A01018",
            "trading_symbol": "RELIANCE",
            "transaction_type": "BUY",
            "status": "complete",
            "quantity": 100,
            "filled_quantity": 100,
            "pending_quantity": 0,
            "average_price": 1000.25,
            "exchange_timestamp": "2026-12-08 09:45:03",
        }
    )[0]
    assert (await healthy_ingestor.ingest(complete)).accepted is True
    assert len(persisted_rows) == 2

    # 5. Out-of-order stale OPEN after COMPLETE is rejected
    stale_open = normalize_portfolio_message(
        {
            "update_type": "order",
            "order_id": "ORD-1",
            "instrument_token": "NSE_EQ|INE002A01018",
            "trading_symbol": "RELIANCE",
            "transaction_type": "BUY",
            "status": "open",
            "quantity": 100,
            "filled_quantity": 0,
            "pending_quantity": 100,
            "average_price": 0,
            "exchange_timestamp": "2026-12-08 09:45:00",
        }
    )[0]
    assert is_out_of_order(json.loads(redis.hashes[PORTFOLIO_ORDER_STATE_KEY]["ORD-1"]), stale_open) is True
    res_ooo = await healthy_ingestor.ingest(stale_open)
    assert res_ooo.accepted is False
    assert res_ooo.reason == "out_of_order"
    assert len(persisted_rows) == 2

    status = await read_portfolio_stream_status(redis)  # type: ignore[arg-type]
    assert status["metrics"]["persisted"] == 2
    assert status["metrics"]["partial_fills"] == 1
    assert status["metrics"]["fills_complete"] == 1
    assert status["metrics"]["duplicates_dropped"] == 1
    assert status["metrics"]["out_of_order_dropped"] == 1


# --- Part 6.2: Live Bid-Ask Spread & Top-5 Order-Book Liquidity --------------


def test_extract_orderbook_and_liquidity_gates() -> None:
    now = datetime(2026, 12, 8, 4, 30, 0, tzinfo=UTC)
    full_feed = {
        "marketLevel": {
            "bidAskQuote": [
                {"bidP": 1000.00, "bidQ": 120, "askP": 1000.50, "askQ": 100},
                {"bidP": 999.80, "bidQ": 200, "askP": 1000.80, "askQ": 150},
            ]
        },
        "tbq": 5000,
        "tsq": 4200,
    }
    snap = extract_orderbook("NSE_EQ|TEST", full_feed, Decimal("1000.25"), now)
    assert snap is not None
    assert snap.best_bid == 1000.0
    assert snap.best_ask == 1000.5
    assert snap.spread_bps == pytest.approx(5.0, abs=0.05)
    assert snap.top5_ask_value == pytest.approx(1000.5 * 100 + 1000.8 * 150, abs=1.0)

    # Liquid order (₹25,000 notional vs ₹250k ask depth = 10x, 5 bps spread): PASS
    ok = evaluate_liquidity(
        snap,
        side="LONG",
        quantity=25,
        entry_price=Decimal("1000.25"),
        max_spread_bps=20.0,
        min_depth_multiple=3.0,
        now=now + timedelta(seconds=5),
    )
    assert ok.allowed is True
    assert ok.depth_coverage_ratio is not None and ok.depth_coverage_ratio > 9.0

    # Wide spread (35 bps > 20 bps): BLOCK
    wide_feed = {
        "marketLevel": {"bidAskQuote": [{"bidP": 998.0, "bidQ": 500, "askP": 1001.5, "askQ": 500}]},
    }
    wide_snap = extract_orderbook("NSE_EQ|WIDE", wide_feed, Decimal("1000"), now)
    assert wide_snap is not None
    wide_res = evaluate_liquidity(
        wide_snap,
        side="LONG",
        quantity=25,
        entry_price=Decimal("1000"),
        max_spread_bps=20.0,
        min_depth_multiple=3.0,
        now=now,
    )
    assert wide_res.allowed is False
    assert wide_res.reason is not None and "spread gate" in wide_res.reason

    # Thin depth (₹10,000 ask depth vs ₹25,000 order = 0.4x < 3x): BLOCK
    thin_feed = {
        "marketLevel": {"bidAskQuote": [{"bidP": 999.9, "bidQ": 500, "askP": 1000.1, "askQ": 10}]},
    }
    thin_snap = extract_orderbook("NSE_EQ|THIN", thin_feed, Decimal("1000"), now)
    assert thin_snap is not None
    thin_res = evaluate_liquidity(
        thin_snap,
        side="LONG",
        quantity=25,
        entry_price=Decimal("1000"),
        max_spread_bps=20.0,
        min_depth_multiple=3.0,
        now=now,
    )
    assert thin_res.allowed is False
    assert thin_res.reason is not None and "depth gate" in thin_res.reason

    # Stale snapshot (>30s): BLOCK
    stale_res = evaluate_liquidity(
        snap,
        side="LONG",
        quantity=25,
        entry_price=Decimal("1000"),
        max_spread_bps=20.0,
        min_depth_multiple=3.0,
        now=now + timedelta(seconds=45),
    )
    assert stale_res.allowed is False
    assert stale_res.reason is not None and "stale" in stale_res.reason


@pytest.mark.asyncio
async def test_summarise_live_spreads_and_catalog_controls() -> None:
    controls = TradingControls.model_validate(DEFAULT_TRADING_CONTROLS)
    assert controls.max_entry_spread_bps == 0.0
    assert controls.min_orderbook_depth_multiple == 0.0
    assert "max_entry_spread_bps" in SPECS_BY_KEY
    assert "min_orderbook_depth_multiple" in SPECS_BY_KEY

    redis = _FakeRedis()
    now = datetime.now(UTC)
    s1 = extract_orderbook(
        "NSE_EQ|A", {"marketLevel": {"bidAskQuote": [{"bidP": 100.0, "bidQ": 100, "askP": 100.05, "askQ": 100}]}}, Decimal("100"), now
    )
    s2 = extract_orderbook(
        "NSE_EQ|B", {"marketLevel": {"bidAskQuote": [{"bidP": 100.0, "bidQ": 100, "askP": 100.30, "askQ": 100}]}}, Decimal("100"), now
    )
    assert s1 and s2
    await redis.set(f"{MARKET_DEPTH_PREFIX}NSE_EQ|A", json.dumps(s1.as_dict()))
    await redis.set(f"{MARKET_DEPTH_PREFIX}NSE_EQ|B", json.dumps(s2.as_dict()))
    summary = await summarise_live_spreads(redis)  # type: ignore[arg-type]
    assert summary["available"] is True
    assert summary["instruments"] == 2
    assert summary["above_20bps_count"] == 1
    assert summary["widest"][0]["instrument_token"] == "NSE_EQ|B"


# --- Part 6.2 & 6.4: Adaptive Limit-Chase Simulator --------------------------


def test_adaptive_chase_forbids_market_fallback() -> None:
    with pytest.raises(ValueError, match="market-order fallback is prohibited"):
        AdaptiveChaseConfig(allow_market_fallback=True)


def test_adaptive_chase_partial_fills_and_bounded_reprice_vs_static() -> None:
    # Signal LONG @ 1000.00, stop @ 985.00 (15.00 stop distance -> 0.12R = 1.80, 15 bps = 1.50 -> cap = 1001.50)
    # Ask starts slightly above initial passive limit (1000.20) at 1000.40 with partial qty 40, then 1000.60 qty 60 at t=11s
    quotes = [
        QuoteTick(offset_seconds=1.0, bid=Decimal("1000.20"), ask=Decimal("1000.40"), bid_qty=100, ask_qty=40),
        QuoteTick(offset_seconds=6.0, bid=Decimal("1000.30"), ask=Decimal("1000.45"), bid_qty=100, ask_qty=40),
        QuoteTick(offset_seconds=11.0, bid=Decimal("1000.45"), ask=Decimal("1000.60"), bid_qty=100, ask_qty=80),
    ]
    adaptive = simulate_adaptive_limit_chase(
        side="LONG",
        quantity=100,
        signal_price=Decimal("1000.00"),
        stop_price=Decimal("985.00"),
        quotes=quotes,
    )
    assert adaptive.status == "FILLED"
    assert adaptive.filled_quantity == 100
    assert adaptive.remaining_quantity == 0
    assert adaptive.reprices_used >= 1
    assert adaptive.average_fill_price is not None and adaptive.average_fill_price <= 1000.60
    assert adaptive.implementation_shortfall_bps is not None and adaptive.implementation_shortfall_bps <= 6.0

    # Static 9s limit misses the t=11s remainder and gets only partial fill!
    static = simulate_static_limit(
        side="LONG",
        quantity=100,
        signal_price=Decimal("1000.00"),
        stop_price=Decimal("985.00"),
        quotes=quotes,
        cap_bps=15.0,
        cap_r=0.10,
        window_seconds=9.0,
    )
    assert static.status == "PARTIALLY_FILLED_ABANDONED"
    assert static.filled_quantity == 80
    assert static.remaining_quantity == 20


def test_adaptive_chase_abandons_runaway_price_without_market_order() -> None:
    # Price immediately runs away +50 bps past the 15 bps hard cap -> must ABANDON with 0 filled!
    quotes = [
        QuoteTick(offset_seconds=1.0, bid=Decimal("1004.50"), ask=Decimal("1005.00"), bid_qty=200, ask_qty=200),
        QuoteTick(offset_seconds=6.0, bid=Decimal("1005.50"), ask=Decimal("1006.00"), bid_qty=200, ask_qty=200),
        QuoteTick(offset_seconds=12.0, bid=Decimal("1006.50"), ask=Decimal("1007.00"), bid_qty=200, ask_qty=200),
        QuoteTick(offset_seconds=18.0, bid=Decimal("1007.50"), ask=Decimal("1008.00"), bid_qty=200, ask_qty=200),
    ]
    res = simulate_adaptive_limit_chase(
        side="LONG",
        quantity=50,
        signal_price=Decimal("1000.00"),
        stop_price=Decimal("985.00"),
        quotes=quotes,
    )
    assert res.status == "ABANDONED"
    assert res.filled_quantity == 0
    assert res.remaining_quantity == 50
    assert res.abandoned_reason is not None and "market-order fallback disabled" in res.abandoned_reason
    # Ensure no reprice ever violated hard_limit_cap (1001.50)
    assert all(step.limit_price <= res.hard_limit_cap for step in res.steps)


def test_adaptive_chase_short_side_floor_and_shortfall_sign() -> None:
    quotes = [
        QuoteTick(offset_seconds=1.0, bid=Decimal("999.60"), ask=Decimal("999.80"), bid_qty=100, ask_qty=100),
        QuoteTick(offset_seconds=6.0, bid=Decimal("999.55"), ask=Decimal("999.75"), bid_qty=100, ask_qty=100),
    ]
    res = simulate_adaptive_limit_chase(
        side="SHORT",
        quantity=50,
        signal_price=Decimal("1000.00"),
        stop_price=Decimal("1015.00"),
        quotes=quotes,
    )
    assert res.status == "FILLED"
    assert res.average_fill_price == pytest.approx(999.55, abs=0.05)
    # Short filled 0.45 below 1000 -> +4.5 bps adverse shortfall
    assert res.implementation_shortfall_bps == pytest.approx(4.5, abs=0.5)
