"""Live bid-ask spread and top-5 order-book liquidity checks (Part 6.2).

Extracts top-of-book bid/ask and 5-level depth already streamed by Upstox V3
``MarketDataStreamerV3`` in ``"full"`` mode (``marketLevel.bidAskQuote``,
``tbq``, ``tsq``) at zero extra bandwidth cost.

Pure and broker-independent: evaluates whether an intended entry's spread and
aggressive-side liquidity meet configured thresholds before paper allocation
(never modifies protected live risk gates).
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from redis.asyncio import Redis

MARKET_DEPTH_PREFIX = "market:depth:"
DEPTH_TTL_SECONDS = 90


def _dec(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        parsed = Decimal(str(value))
        return parsed if parsed >= 0 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _int_val(value: object) -> int:
    try:
        parsed = int(value) if value is not None and value != "" else 0
        return max(parsed, 0)
    except (ValueError, TypeError):
        return 0


@dataclass(frozen=True)
class OrderBookSnapshot:
    """Normalized top-5 order book captured from Upstox V3 full feed."""

    instrument_token: str
    ltp: float
    best_bid: float
    best_ask: float
    best_bid_qty: int
    best_ask_qty: int
    top5_bid_value: float
    top5_ask_value: float
    total_buy_qty: int
    total_sell_qty: int
    spread_bps: float
    observed_at: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_token": self.instrument_token,
            "ltp": self.ltp,
            "best_bid": self.best_bid,
            "best_ask": self.best_ask,
            "best_bid_qty": self.best_bid_qty,
            "best_ask_qty": self.best_ask_qty,
            "top5_bid_value": self.top5_bid_value,
            "top5_ask_value": self.top5_ask_value,
            "total_buy_qty": self.total_buy_qty,
            "total_sell_qty": self.total_sell_qty,
            "spread_bps": self.spread_bps,
            "observed_at": self.observed_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OrderBookSnapshot | None:
        try:
            return cls(
                instrument_token=str(data["instrument_token"]),
                ltp=float(data.get("ltp") or 0),
                best_bid=float(data["best_bid"]),
                best_ask=float(data["best_ask"]),
                best_bid_qty=int(data.get("best_bid_qty") or 0),
                best_ask_qty=int(data.get("best_ask_qty") or 0),
                top5_bid_value=float(data.get("top5_bid_value") or 0),
                top5_ask_value=float(data.get("top5_ask_value") or 0),
                total_buy_qty=int(data.get("total_buy_qty") or 0),
                total_sell_qty=int(data.get("total_sell_qty") or 0),
                spread_bps=float(data.get("spread_bps") or 0),
                observed_at=str(data.get("observed_at") or ""),
            )
        except (KeyError, ValueError, TypeError):
            return None


def extract_orderbook(
    instrument_key: str,
    full_feed: dict[str, Any],
    ltp: Decimal,
    observed_at: datetime,
) -> OrderBookSnapshot | None:
    """Parse ``marketLevel.bidAskQuote`` + ``tbq``/``tsq`` from an Upstox V3 full message."""
    market_level = full_feed.get("marketLevel")
    if not isinstance(market_level, dict):
        return None
    quotes = market_level.get("bidAskQuote")
    if not isinstance(quotes, list) or not quotes:
        return None

    best_bid = Decimal("0")
    best_ask = Decimal("0")
    best_bid_qty = 0
    best_ask_qty = 0
    top5_bid_val = Decimal("0")
    top5_ask_val = Decimal("0")

    for level in quotes[:5]:
        if not isinstance(level, dict):
            continue
        bp = _dec(level.get("bidP")) or Decimal("0")
        bq = _int_val(level.get("bidQ"))
        ap = _dec(level.get("askP")) or Decimal("0")
        aq = _int_val(level.get("askQ"))
        if bp > 0 and bq > 0:
            if best_bid == 0 or bp > best_bid:
                best_bid = bp
                best_bid_qty = bq
            top5_bid_val += bp * bq
        if ap > 0 and aq > 0:
            if best_ask == 0 or ap < best_ask:
                best_ask = ap
                best_ask_qty = aq
            top5_ask_val += ap * aq

    if best_bid <= 0 or best_ask <= 0:
        return None

    mid = (best_bid + best_ask) / Decimal("2")
    spread_bps = float(((best_ask - best_bid) / mid) * Decimal("10000")) if mid > 0 else 0.0

    return OrderBookSnapshot(
        instrument_token=instrument_key,
        ltp=float(ltp),
        best_bid=float(best_bid),
        best_ask=float(best_ask),
        best_bid_qty=best_bid_qty,
        best_ask_qty=best_ask_qty,
        top5_bid_value=round(float(top5_bid_val), 2),
        top5_ask_value=round(float(top5_ask_val), 2),
        total_buy_qty=_int_val(full_feed.get("tbq")),
        total_sell_qty=_int_val(full_feed.get("tsq")),
        spread_bps=round(spread_bps, 2),
        observed_at=observed_at.isoformat(),
    )


@dataclass(frozen=True)
class LiquidityVerdict:
    allowed: bool
    spread_bps: float | None
    available_depth_value: float | None
    required_value: float
    depth_coverage_ratio: float | None
    reason: str | None = None


def evaluate_liquidity(
    snapshot: OrderBookSnapshot | None,
    *,
    side: str,
    quantity: int,
    entry_price: Decimal | float,
    max_spread_bps: float,
    min_depth_multiple: float,
    max_age_seconds: float = 30.0,
    now: datetime | None = None,
) -> LiquidityVerdict:
    """Check live bid-ask spread and top-5 aggressive-side order-book depth.

    When both thresholds are <= 0, the gate is disabled (always allows).
    """
    required_val = round(float(Decimal(str(entry_price)) * max(int(quantity), 0)), 2)
    if max_spread_bps <= 0 and min_depth_multiple <= 0:
        return LiquidityVerdict(
            allowed=True,
            spread_bps=snapshot.spread_bps if snapshot else None,
            available_depth_value=None,
            required_value=required_val,
            depth_coverage_ratio=None,
            reason=None,
        )

    if snapshot is None:
        return LiquidityVerdict(
            allowed=False,
            spread_bps=None,
            available_depth_value=None,
            required_value=required_val,
            depth_coverage_ratio=None,
            reason="Order-book liquidity gate: live depth snapshot unavailable",
        )

    check_now = now or datetime.now(UTC)
    if snapshot.observed_at:
        try:
            obs = datetime.fromisoformat(snapshot.observed_at)
            if obs.tzinfo is None:
                obs = obs.replace(tzinfo=UTC)
            age = (check_now - obs).total_seconds()
            if age > max_age_seconds:
                return LiquidityVerdict(
                    allowed=False,
                    spread_bps=snapshot.spread_bps,
                    available_depth_value=None,
                    required_value=required_val,
                    depth_coverage_ratio=None,
                    reason=f"Order-book liquidity gate: depth snapshot is stale ({age:.0f}s > {max_age_seconds:.0f}s)",
                )
        except ValueError:
            pass

    if snapshot.best_bid <= 0 or snapshot.best_ask <= 0 or snapshot.best_ask < snapshot.best_bid:
        return LiquidityVerdict(
            allowed=False,
            spread_bps=snapshot.spread_bps,
            available_depth_value=0.0,
            required_value=required_val,
            depth_coverage_ratio=0.0,
            reason=(
                f"Order-book liquidity gate: invalid quote book "
                f"(bid ₹{snapshot.best_bid:.2f} / ask ₹{snapshot.best_ask:.2f})"
            ),
        )

    is_buy = side.upper() in {"LONG", "BUY"}
    avail_depth = snapshot.top5_ask_value if is_buy else snapshot.top5_bid_value
    coverage = round(avail_depth / required_val, 2) if required_val > 0 else None

    if max_spread_bps > 0 and snapshot.spread_bps > max_spread_bps:
        return LiquidityVerdict(
            allowed=False,
            spread_bps=snapshot.spread_bps,
            available_depth_value=avail_depth,
            required_value=required_val,
            depth_coverage_ratio=coverage,
            reason=(
                f"Order-book spread gate: live spread {snapshot.spread_bps:.1f} bps "
                f"(bid ₹{snapshot.best_bid:.2f} / ask ₹{snapshot.best_ask:.2f}) exceeds {max_spread_bps:.1f} bps"
            ),
        )

    if min_depth_multiple > 0 and required_val > 0 and avail_depth < required_val * min_depth_multiple:
        return LiquidityVerdict(
            allowed=False,
            spread_bps=snapshot.spread_bps,
            available_depth_value=avail_depth,
            required_value=required_val,
            depth_coverage_ratio=coverage,
            reason=(
                f"Order-book depth gate: top-5 {'ask' if is_buy else 'bid'} depth ₹{avail_depth:,.0f} "
                f"({coverage:.1f}x order) is below {min_depth_multiple:.1f}x minimum"
            ),
        )

    return LiquidityVerdict(
        allowed=True,
        spread_bps=snapshot.spread_bps,
        available_depth_value=avail_depth,
        required_value=required_val,
        depth_coverage_ratio=coverage,
        reason=None,
    )


async def load_orderbook(redis: Redis, instrument_token: str) -> OrderBookSnapshot | None:
    """Best-effort fetch of latest top-5 depth snapshot for one instrument."""
    with contextlib.suppress(Exception):
        raw = await redis.get(f"{MARKET_DEPTH_PREFIX}{instrument_token}")
        if raw:
            return OrderBookSnapshot.from_dict(json.loads(raw))
    return None


async def summarise_live_spreads(redis: Redis | None, top_widest: int = 10) -> dict[str, Any]:
    """Aggregate live bid-ask spreads across all instruments streaming depth."""
    if redis is None:
        return {"available": False, "instruments": 0, "widest": []}
    snapshots: list[OrderBookSnapshot] = []
    with contextlib.suppress(Exception):
        async for key in redis.scan_iter(match=f"{MARKET_DEPTH_PREFIX}*", count=200):
            raw = await redis.get(key)
            if not raw:
                continue
            with contextlib.suppress(json.JSONDecodeError, TypeError):
                snap = OrderBookSnapshot.from_dict(json.loads(raw))
                if snap is not None:
                    snapshots.append(snap)
    if not snapshots:
        return {"available": False, "instruments": 0, "widest": []}
    spreads = sorted(s.spread_bps for s in snapshots)
    n = len(spreads)
    median_bps = spreads[n // 2] if n % 2 == 1 else (spreads[n // 2 - 1] + spreads[n // 2]) / 2.0
    widest = sorted(snapshots, key=lambda s: s.spread_bps, reverse=True)[:top_widest]
    return {
        "available": True,
        "instruments": n,
        "avg_spread_bps": round(sum(spreads) / n, 2),
        "median_spread_bps": round(median_bps, 2),
        "max_spread_bps": round(spreads[-1], 2),
        "above_20bps_count": sum(1 for s in spreads if s > 20.0),
        "widest": [s.as_dict() for s in widest],
    }
