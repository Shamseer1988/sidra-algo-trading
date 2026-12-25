"""Cost-aware minimum risk-to-cost gate and capital scaling math.

Why this exists (Part 4.4 & Part 12):
On NSE intraday equities below ₹66,667 notional, statutory charges (~10.6 bps)
plus realistic round-trip slippage (~4 bps) scale proportionally with trade
value. When a tight stop (e.g. 0.5% or 0.8%) is used to size a fixed-rupee risk
budget, notional explodes and round-trip cost eats 18%–30% of 1R on every trade,
turning marginal gross edges negative after charges.

This module is pure and broker-independent:
- Evaluates estimated round-trip statutory charges + modeled slippage as a
  percentage of planned trade risk (1R).
- Enforced on the paper risk path when ``max_cost_to_risk_percent > 0``.
- Never modifies or replaces protected live risk gates.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.services.charges import SwingChargeSettings, intraday_round_trip, swing_round_trip
from app.services.paper_execution import PaperExecutionControls

PAISA = Decimal("0.01")


def _paisa(value: Decimal) -> Decimal:
    return value.quantize(PAISA, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class CostGateEstimate:
    """Estimated round-trip friction relative to a trade's planned 1R risk."""

    trade_value: Decimal
    statutory_charges: Decimal
    slippage_cost: Decimal
    total_cost: Decimal
    risk_amount: Decimal
    cost_to_risk_percent: Decimal
    max_allowed_percent: Decimal
    allowed: bool
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "trade_value": float(self.trade_value),
            "statutory_charges": float(self.statutory_charges),
            "slippage_cost": float(self.slippage_cost),
            "total_cost": float(self.total_cost),
            "risk_amount": float(self.risk_amount),
            "cost_to_risk_percent": float(self.cost_to_risk_percent),
            "max_allowed_percent": float(self.max_allowed_percent),
            "allowed": self.allowed,
            "reason": self.reason,
        }


def position_risk(budget: Decimal, quantity: int, entry: Decimal | float, stop: Decimal | float | None) -> Decimal:
    """What these shares can lose at their stop, never more than the budget.

    A signal's ``risk_amount`` is the budget. A position cap or exposure limit
    buys fewer shares than the budget would, and costs measured against the
    budget then look smaller than they are.
    """
    budget = Decimal(str(budget))
    if stop is None:
        return budget
    loss = Decimal(int(quantity)) * abs(Decimal(str(entry)) - Decimal(str(stop)))
    return min(budget, loss) if loss > 0 else budget


def evaluate_cost_gate(
    entry_price: Decimal | float | int,
    quantity: int,
    risk_amount: Decimal | float | int,
    execution_controls: PaperExecutionControls,
    max_cost_to_risk_percent: float,
) -> CostGateEstimate:
    """Estimate round-trip charges + slippage vs. planned risk (1R).

    ``max_cost_to_risk_percent <= 0`` disables rejection while still returning
    the full cost breakdown for diagnostics.
    """
    price = Decimal(str(entry_price))
    qty = max(int(quantity), 0)
    risk = Decimal(str(risk_amount))
    trade_value = _paisa(price * qty)
    cap = Decimal(str(max(max_cost_to_risk_percent, 0.0))).quantize(PAISA, rounding=ROUND_HALF_UP)

    if trade_value <= 0 or risk <= 0:
        return CostGateEstimate(
            trade_value=trade_value,
            statutory_charges=Decimal("0.00"),
            slippage_cost=Decimal("0.00"),
            total_cost=Decimal("0.00"),
            risk_amount=_paisa(max(risk, Decimal("0"))),
            cost_to_risk_percent=Decimal("0.00"),
            max_allowed_percent=cap,
            allowed=True,
            reason=None,
        )

    statutory = intraday_round_trip(execution_controls, trade_value).total
    slippage_bps = Decimal(str(max(execution_controls.slippage_bps, 0.0)))
    # Both entry and exit legs incur slippage.
    slippage_cost = _paisa(trade_value * slippage_bps * Decimal("2") / Decimal("10000"))
    total_cost = _paisa(statutory + slippage_cost)
    ratio_pct = ((total_cost / risk) * Decimal("100")).quantize(PAISA, rounding=ROUND_HALF_UP)

    if cap > 0 and ratio_pct > cap:
        return CostGateEstimate(
            trade_value=trade_value,
            statutory_charges=statutory,
            slippage_cost=slippage_cost,
            total_cost=total_cost,
            risk_amount=_paisa(risk),
            cost_to_risk_percent=ratio_pct,
            max_allowed_percent=cap,
            allowed=False,
            reason=(
                f"Cost-to-risk gate: estimated round-trip cost ₹{total_cost:.2f} "
                f"(charges ₹{statutory:.2f} + slippage ₹{slippage_cost:.2f}) is {ratio_pct:.1f}% "
                f"of planned risk ₹{risk:.2f}, above the {cap:.1f}% limit"
            ),
        )

    return CostGateEstimate(
        trade_value=trade_value,
        statutory_charges=statutory,
        slippage_cost=slippage_cost,
        total_cost=total_cost,
        risk_amount=_paisa(risk),
        cost_to_risk_percent=ratio_pct,
        max_allowed_percent=cap,
        allowed=True,
        reason=None,
    )


def capital_scaling_matrix(
    intraday_controls: PaperExecutionControls,
    swing_settings: SwingChargeSettings,
    *,
    capitals: tuple[int, ...] = (50_000, 100_000, 200_000, 500_000),
    risk_percents: tuple[float, ...] = (0.25, 0.50),
    intraday_stop_percents: tuple[float, ...] = (0.5, 0.8, 1.5, 2.0),
    swing_stop_percent: float = 3.0,
) -> dict[str, Any]:
    """Deterministic Part 12 capital & risk scaling table across ₹50k to ₹5L.

    Shows how statutory charges + slippage scale as a percentage of 1R across
    capital tiers, 0.25% vs 0.50% risk budgets, and stop distances, highlighting
    where Upstox's ₹20/order brokerage cap begins to lower friction.
    """
    intraday_rows: list[dict[str, Any]] = []
    for capital in capitals:
        for risk_pct in risk_percents:
            risk_inr = Decimal(capital) * Decimal(str(risk_pct)) / Decimal("100")
            for stop_pct in intraday_stop_percents:
                notional = _paisa(risk_inr / (Decimal(str(stop_pct)) / Decimal("100")))
                # Cap exposure at 5x capital to mirror NSE intraday leverage ceiling.
                max_notional = Decimal(capital) * Decimal("5")
                effective_notional = min(notional, max_notional)
                effective_risk = _paisa(effective_notional * Decimal(str(stop_pct)) / Decimal("100"))
                est = evaluate_cost_gate(
                    entry_price=Decimal("1"),
                    quantity=int(effective_notional),
                    risk_amount=effective_risk,
                    execution_controls=intraday_controls,
                    max_cost_to_risk_percent=12.0,
                )
                intraday_rows.append(
                    {
                        "capital": capital,
                        "risk_percent": risk_pct,
                        "risk_inr": float(effective_risk),
                        "stop_percent": stop_pct,
                        "notional_inr": float(effective_notional),
                        "leverage_capped": notional > max_notional,
                        "statutory_charges_inr": float(est.statutory_charges),
                        "slippage_inr": float(est.slippage_cost),
                        "total_cost_inr": float(est.total_cost),
                        "cost_to_risk_percent": float(est.cost_to_risk_percent),
                        "passes_12pct_gate": est.allowed,
                    }
                )

    swing_rows: list[dict[str, Any]] = []
    for capital in capitals:
        for risk_pct in risk_percents:
            risk_inr = Decimal(capital) * Decimal(str(risk_pct)) / Decimal("100")
            notional = min(_paisa(risk_inr / (Decimal(str(swing_stop_percent)) / Decimal("100"))), Decimal(capital))
            effective_risk = _paisa(notional * Decimal(str(swing_stop_percent)) / Decimal("100"))
            rt = swing_round_trip(swing_settings, notional)
            slippage = _paisa(notional * Decimal("20") / Decimal("10000"))  # 10 bps each side for delivery
            total_cost = _paisa(rt.total + slippage)
            cost_r_pct = (
                ((total_cost / effective_risk) * Decimal("100")).quantize(PAISA, rounding=ROUND_HALF_UP)
                if effective_risk > 0
                else Decimal("0.00")
            )
            swing_rows.append(
                {
                    "capital": capital,
                    "risk_percent": risk_pct,
                    "risk_inr": float(effective_risk),
                    "stop_percent": swing_stop_percent,
                    "notional_inr": float(notional),
                    "statutory_charges_inr": float(rt.total),
                    "slippage_inr": float(slippage),
                    "total_cost_inr": float(total_cost),
                    "cost_to_risk_percent": float(cost_r_pct),
                }
            )

    return {
        "intraday_rate_card": {
            "brokerage_percent": intraday_controls.brokerage_percent,
            "brokerage_cap_inr": intraday_controls.brokerage_cap,
            "slippage_bps_per_side": intraday_controls.slippage_bps,
        },
        "swing_rate_card": {
            "brokerage_per_order_inr": swing_settings.brokerage_per_order,
            "dp_charge_per_sale_inr": swing_settings.dp_charge_per_sale,
            "stt_percent_each_side": swing_settings.stt_percent,
        },
        "intraday": intraday_rows,
        "swing_delivery": swing_rows,
    }
