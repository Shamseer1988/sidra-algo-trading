"""Shadow/paper bounded adaptive limit-chase execution simulator (Part 6.2 & 6.4).

Evaluates controlled limit-order repricing against legacy static single-shot
limit entries using recorded quote snapshots.

Hard safety invariants:
- NEVER falls back automatically to a MARKET order when a limit is unfilled
  (``allow_market_fallback`` is structurally forbidden).
- Price drift is strictly bounded by the tighter of ``max_drift_bps`` and
  ``max_drift_r * stop_distance``.
- Chase duration is bounded by ``max_chase_seconds`` and ``max_reprices``.
- Supports partial fills cleanly and abandons any unfilled remainder on expiry.
- Measures implementation shortfall (bps & R) against the original signal price.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Any

TICK_SIZE = Decimal("0.05")
BPS = Decimal("10000")


def _tick_round(price: Decimal, *, round_down: bool) -> Decimal:
    steps = (price / TICK_SIZE).to_integral_value(rounding=ROUND_FLOOR if round_down else ROUND_HALF_UP)
    return (steps * TICK_SIZE).quantize(Decimal("0.01"))


@dataclass(frozen=True)
class AdaptiveChaseConfig:
    """Bounded parameters for adaptive limit-order chase experiments."""

    initial_offset_bps: float = 2.0
    step_bps: float = 3.0
    max_reprices: int = 3
    reprice_interval_seconds: float = 5.0
    max_chase_seconds: float = 20.0
    max_drift_bps: float = 15.0
    max_drift_r: float = 0.12
    allow_market_fallback: bool = False

    def __post_init__(self) -> None:
        if self.allow_market_fallback:
            raise ValueError("Automatic market-order fallback is prohibited; abandon unfilled remainder instead.")
        if self.max_reprices < 0 or self.max_chase_seconds <= 0:
            raise ValueError("Chase window must be positive and max_reprices non-negative.")
        if self.max_drift_bps < 0 or self.max_drift_r < 0:
            raise ValueError("Drift ceilings must be non-negative.")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class QuoteTick:
    """Top-of-book quote snapshot at ``offset_seconds`` after signal arrival."""

    offset_seconds: float
    bid: Decimal
    ask: Decimal
    bid_qty: int
    ask_qty: int
    ltp: Decimal | None = None


@dataclass(frozen=True)
class ChaseStep:
    offset_seconds: float
    action: str  # PLACE | PARTIAL_FILL | FILL | REPRICE | ABANDON
    limit_price: float
    filled_delta: int
    fill_price: float | None = None
    note: str = ""


@dataclass(frozen=True)
class ChaseOutcome:
    status: str  # FILLED | PARTIALLY_FILLED_ABANDONED | ABANDONED
    requested_quantity: int
    filled_quantity: int
    remaining_quantity: int
    average_fill_price: float | None
    signal_price: float
    hard_limit_cap: float
    implementation_shortfall_bps: float | None
    implementation_shortfall_r: float | None
    reprices_used: int
    elapsed_seconds: float
    abandoned_reason: str | None = None
    steps: list[ChaseStep] = field(default_factory=list)

    @property
    def fill_rate_percent(self) -> float:
        if self.requested_quantity <= 0:
            return 0.0
        return round((self.filled_quantity / self.requested_quantity) * 100.0, 2)

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "requested_quantity": self.requested_quantity,
            "filled_quantity": self.filled_quantity,
            "remaining_quantity": self.remaining_quantity,
            "fill_rate_percent": self.fill_rate_percent,
            "average_fill_price": self.average_fill_price,
            "signal_price": self.signal_price,
            "hard_limit_cap": self.hard_limit_cap,
            "implementation_shortfall_bps": self.implementation_shortfall_bps,
            "implementation_shortfall_r": self.implementation_shortfall_r,
            "reprices_used": self.reprices_used,
            "elapsed_seconds": self.elapsed_seconds,
            "abandoned_reason": self.abandoned_reason,
            "steps": [asdict(s) for s in self.steps],
        }


def _hard_cap_price(
    side: str,
    signal_price: Decimal,
    stop_price: Decimal,
    max_drift_bps: float,
    max_drift_r: float,
) -> Decimal:
    """Tighter of bps drift ceiling and R-fraction drift ceiling."""
    stop_dist = abs(signal_price - stop_price)
    bps_drift = signal_price * Decimal(str(max_drift_bps)) / BPS
    r_drift = stop_dist * Decimal(str(max_drift_r)) if stop_dist > 0 and max_drift_r > 0 else bps_drift
    if max_drift_bps > 0 and max_drift_r > 0:
        allowed = min(bps_drift, r_drift)
    elif max_drift_bps > 0:
        allowed = bps_drift
    else:
        allowed = r_drift
    if side.upper() in {"LONG", "BUY"}:
        return _tick_round(signal_price + allowed, round_down=True)
    return _tick_round(max(signal_price - allowed, TICK_SIZE), round_down=False)


def _clamp_limit(side: str, candidate: Decimal, hard_cap: Decimal) -> Decimal:
    if side.upper() in {"LONG", "BUY"}:
        return min(_tick_round(candidate, round_down=True), hard_cap)
    return max(_tick_round(candidate, round_down=False), hard_cap)


def simulate_adaptive_limit_chase(
    *,
    side: str,
    quantity: int,
    signal_price: Decimal | float,
    stop_price: Decimal | float,
    quotes: Sequence[QuoteTick],
    config: AdaptiveChaseConfig | None = None,
) -> ChaseOutcome:
    """Deterministically simulate bounded adaptive limit-chase over quote ticks."""
    cfg = config or AdaptiveChaseConfig()
    sig_px = Decimal(str(signal_price))
    stp_px = Decimal(str(stop_price))
    stop_dist = abs(sig_px - stp_px)
    is_buy = side.upper() in {"LONG", "BUY"}
    hard_cap = _hard_cap_price(side, sig_px, stp_px, cfg.max_drift_bps, cfg.max_drift_r)

    init_delta = sig_px * Decimal(str(cfg.initial_offset_bps)) / BPS
    current_limit = _clamp_limit(side, sig_px + init_delta if is_buy else sig_px - init_delta, hard_cap)

    steps: list[ChaseStep] = [
        ChaseStep(
            offset_seconds=0.0,
            action="PLACE",
            limit_price=float(current_limit),
            filled_delta=0,
            note=f"Initial bounded LIMIT (hard cap ₹{hard_cap:.2f})",
        )
    ]

    remaining = max(int(quantity), 0)
    filled_total = 0
    notional_filled = Decimal("0")
    reprices_used = 0
    next_reprice_at = cfg.reprice_interval_seconds
    last_elapsed = 0.0

    for tick in sorted(quotes, key=lambda q: q.offset_seconds):
        if remaining <= 0:
            break
        if tick.offset_seconds > cfg.max_chase_seconds:
            break
        last_elapsed = max(last_elapsed, float(tick.offset_seconds))

        # Controlled reprice if interval elapsed and still unfilled
        while (
            remaining > 0
            and reprices_used < cfg.max_reprices
            and cfg.reprice_interval_seconds > 0
            and tick.offset_seconds >= next_reprice_at
        ):
            step_delta = sig_px * Decimal(str(cfg.step_bps)) / BPS
            candidate = current_limit + step_delta if is_buy else current_limit - step_delta
            next_limit = _clamp_limit(side, candidate, hard_cap)
            next_reprice_at += cfg.reprice_interval_seconds
            if next_limit == current_limit:
                # Already sitting at the hard drift ceiling; stop burning reprices.
                break
            reprices_used += 1
            current_limit = next_limit
            steps.append(
                ChaseStep(
                    offset_seconds=float(tick.offset_seconds),
                    action="REPRICE",
                    limit_price=float(current_limit),
                    filled_delta=0,
                    note=f"Reprice #{reprices_used}/{cfg.max_reprices} within cap",
                )
            )

        # Match against resting opposite-side top-of-book liquidity
        touch_price = tick.ask if is_buy else tick.bid
        touch_qty = max(int(tick.ask_qty if is_buy else tick.bid_qty), 0)
        marketable = (touch_price > 0 and touch_price <= current_limit) if is_buy else (touch_price >= current_limit)
        if marketable and touch_qty > 0:
            take = min(remaining, touch_qty)
            fill_px = touch_price
            remaining -= take
            filled_total += take
            notional_filled += fill_px * take
            steps.append(
                ChaseStep(
                    offset_seconds=float(tick.offset_seconds),
                    action="FILL" if remaining == 0 else "PARTIAL_FILL",
                    limit_price=float(current_limit),
                    filled_delta=take,
                    fill_price=float(fill_px),
                    note=f"Filled {take} @ ₹{fill_px:.2f} (rem {remaining})",
                )
            )

    avg_px: Decimal | None = (notional_filled / filled_total).quantize(Decimal("0.0001")) if filled_total > 0 else None
    shortfall_bps: float | None = None
    shortfall_r: float | None = None
    if avg_px is not None and sig_px > 0:
        # Positive shortfall = worse fill than signal price; negative = price improvement.
        adverse = (avg_px - sig_px) if is_buy else (sig_px - avg_px)
        shortfall_bps = round(float((adverse / sig_px) * BPS), 2)
        if stop_dist > 0:
            shortfall_r = round(float(adverse / stop_dist), 4)

    abandoned_reason: str | None = None
    if remaining == 0 and filled_total > 0:
        status = "FILLED"
    else:
        status = "PARTIALLY_FILLED_ABANDONED" if filled_total > 0 else "ABANDONED"
        abandoned_reason = (
            f"Abandoned {remaining} unfilled shares after {cfg.max_chase_seconds:.0f}s "
            f"(hard cap ₹{hard_cap:.2f}; market-order fallback disabled)"
        )
        steps.append(
            ChaseStep(
                offset_seconds=min(last_elapsed, cfg.max_chase_seconds),
                action="ABANDON",
                limit_price=float(current_limit),
                filled_delta=0,
                note=abandoned_reason,
            )
        )

    return ChaseOutcome(
        status=status,
        requested_quantity=quantity,
        filled_quantity=filled_total,
        remaining_quantity=remaining,
        average_fill_price=round(float(avg_px), 4) if avg_px is not None else None,
        signal_price=float(sig_px),
        hard_limit_cap=float(hard_cap),
        implementation_shortfall_bps=shortfall_bps,
        implementation_shortfall_r=shortfall_r,
        reprices_used=reprices_used,
        elapsed_seconds=round(last_elapsed, 2),
        abandoned_reason=abandoned_reason,
        steps=steps,
    )


def simulate_static_limit(
    *,
    side: str,
    quantity: int,
    signal_price: Decimal | float,
    stop_price: Decimal | float,
    quotes: Sequence[QuoteTick],
    cap_bps: float = 25.0,
    cap_r: float = 0.10,
    window_seconds: float = 9.0,
) -> ChaseOutcome:
    """Baseline single-shot static LIMIT entry (no repricing, 9s cancel window)."""
    cfg = AdaptiveChaseConfig(
        initial_offset_bps=cap_bps,
        step_bps=0.0,
        max_reprices=0,
        reprice_interval_seconds=window_seconds,
        max_chase_seconds=window_seconds,
        max_drift_bps=cap_bps,
        max_drift_r=cap_r,
        allow_market_fallback=False,
    )
    return simulate_adaptive_limit_chase(
        side=side,
        quantity=quantity,
        signal_price=signal_price,
        stop_price=stop_price,
        quotes=quotes,
        config=cfg,
    )
