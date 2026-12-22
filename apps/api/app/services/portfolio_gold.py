"""V3G 70/30: V3 Risk-Adjusted Momentum 20 plus an always-held GOLDBEES sleeve. PAPER ONLY.

A forward paper test asked for by Shamseer on 22 Dec 2026. The rules are fixed
and are not tuned here. They come from ``docs/research/v3g-c12-prereg-2026-12-22.md``
and ``apps/api/scripts/v3g_c12_study.py`` (branch ``research/v3g-c12-study``,
25b0e68, not merged). In that study V3G-70 FAILED one pre-registered gate:
validation drawdown was -27.42% against a 24% limit. This book exists to watch
the rule forward on paper. It is not evidence that it works.

* **Stock sleeve, 70%.** ``V3_SHARPE_MOM20`` exactly as the paper desk runs it
  (``portfolio_desk``). Score = 12-1 momentum over annual volatility on the
  NIFTY 200. Buy from the top 20, at most 4 a mapped sector and 1 per unmapped
  symbol. Keep a holding while it ranks in the top 40. Decided at the last
  close of a month, filled at the next session's open.
* **Gold sleeve, 30%.** GOLDBEES, always held, with no trend rule.
* **Rebalance.** At a month-end, only if the gold sleeve is more than 7 points
  off 30% (so the stock sleeve is more than 7 points off 70%). Both then go back
  to target at the next open:
  - an overweight stock sleeve sells pro rata, whole shares, at least ₹1,000 a sale;
  - an overweight gold sleeve sells GOLDBEES units.
* **Costs.** Shares use the desk's delivery charges plus 10 bps slippage a side.
  GOLDBEES uses the same charges without STT (a gold ETF pays none), plus 5 bps
  a side.
* **Tax.** Paid each April from cash. If cash is short, GOLDBEES is sold first,
  then shares pro rata, as in the study.

Idle cash belongs to the stock sleeve, which is how V3 tops up toward equal
weight. The gold sleeve is its units only.

Pure: no database, no broker, nothing that can place an order.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from pydantic import BaseModel, Field

from app.services.swing_backtest import CostModel

BOOK_ID = "V3G_70_30"
NAME = "V3G 70/30: Risk-Adjusted Momentum 20 + GOLDBEES (paper)"
STOCK_VARIANT = "V3_SHARPE_MOM20"
GOLD_SYMBOL = "GOLDBEES"
GOLD_TOKEN = "NSE_EQ|INF204KB17I5"  # Nippon India ETF Gold BeES
STOCK_WEIGHT = Decimal("0.70")
GOLD_WEIGHT = Decimal("0.30")
BAND = Decimal("0.07")
ETF_SLIPPAGE = Decimal("0.0005")
MIN_PART = Decimal("1000")  # smallest partial sale (study's MIN_PART)
SETTINGS_KEY = "portfolio_v3g"
EVIDENCE = "PAPER TEST"
NOTE = (
    "Forward paper test of V3G-70 (research/v3g-c12-study, 25b0e68). In the study V3G-70 FAILED one "
    "pre-registered gate: validation max DD -27.42% against a 24% limit. Selection 2009-19: 15.98% "
    "after-tax CAGR, max DD -23.77% (NIFTY 13.72%). Gold rose strongly in later years and need not repeat."
)
PAISA = Decimal("0.01")


class V3GSettings(BaseModel):
    """Settings > Portfolio desk > V3G 70/30. Off by default; paper only whatever is chosen."""

    enabled: bool = False
    capital: float = Field(default=500_000, ge=50_000, le=10_000_000)


def etf_costs(costs: CostModel) -> CostModel:
    """The desk's delivery charges for a gold ETF: the same, without STT."""
    return replace(costs, stt_rate=Decimal("0"))


def gold_weight(stock_value: Decimal, cash: Decimal, gold_value: Decimal) -> Decimal | None:
    nav = stock_value + cash + gold_value
    return gold_value / nav if nav > 0 else None


def needs_rebalance(stock_value: Decimal, cash: Decimal, gold_value: Decimal, *, first: bool) -> bool:
    """True on the first month (the book is built) or when gold is more than 7 points off 30%."""
    if first:
        return True
    w = gold_weight(stock_value, cash, gold_value)
    return w is not None and abs(w - GOLD_WEIGHT) > BAND


def _floor(x: Decimal) -> int:
    return int(x.to_integral_value(rounding=ROUND_FLOOR))


def _ceil(x: Decimal) -> int:
    return int(x.to_integral_value(rounding=ROUND_CEILING))


@dataclass(frozen=True)
class Fill:
    quantity: int
    price: Decimal  # slippage included
    charges: Decimal

    @property
    def value(self) -> Decimal:
        return (self.price * self.quantity).quantize(PAISA)

    @property
    def net_sale(self) -> Decimal:
        return self.value - self.charges

    @property
    def cost_of_buy(self) -> Decimal:
        return self.value + self.charges


def gold_buy(budget: Decimal, open_price: Decimal, costs: CostModel) -> Fill | None:
    """Whole GOLDBEES units for at most ``budget``, charges included."""
    if budget <= 0 or open_price <= 0:
        return None
    ec = etf_costs(costs)
    px = open_price * (1 + ETF_SLIPPAGE)
    qty = _floor((budget - ec.buy(budget)) / px)
    while qty > 0:
        ch = ec.buy(px * qty).quantize(PAISA)
        if (px * qty).quantize(PAISA) + ch <= budget:
            return Fill(qty, px, ch)
        qty -= 1
    return None


def gold_sell(quantity: int, open_price: Decimal, costs: CostModel) -> Fill | None:
    if quantity <= 0 or open_price <= 0:
        return None
    px = open_price * (1 - ETF_SLIPPAGE)
    return Fill(quantity, px, etf_costs(costs).sell(px * quantity).quantize(PAISA))


def gold_units_for(amount: Decimal, open_price: Decimal) -> int:
    """GOLDBEES units to sell to raise about ``amount`` (rounded up), before charges."""
    if amount <= 0 or open_price <= 0:
        return 0
    return _ceil(amount / (open_price * (1 - ETF_SLIPPAGE)))


def stock_sell(quantity: int, open_price: Decimal, costs: CostModel, slippage: Decimal) -> Fill | None:
    if quantity <= 0 or open_price <= 0:
        return None
    px = open_price * (1 - slippage)
    return Fill(quantity, px, costs.sell(px * quantity).quantize(PAISA))


def trim_quantities(
    held: dict[str, int],
    opens: dict[str, Decimal],
    fraction: float,
    *,
    minimum: Decimal = MIN_PART,
    round_up: bool = False,
) -> dict[str, int]:
    """Pro-rata whole-share sales: ``fraction`` of each holding.

    Rounded down by default, and a sale under ``minimum`` is skipped (the study's
    rebalance). With ``round_up`` (tax shortfall), each sale rounds up and has no
    minimum.
    """
    out: dict[str, int] = {}
    if fraction <= 0:
        return out
    for token in sorted(held):
        qty, px = held[token], opens.get(token)
        if qty <= 0 or px is None or px <= 0:
            continue
        if fraction >= 0.999:
            out[token] = qty
            continue
        raw = qty * fraction
        n = min(qty, math.ceil(raw - 1e-9) if round_up else math.floor(raw + 1e-9))
        if n <= 0 or (not round_up and px * n < minimum):
            continue
        out[token] = n
    return out


def rebalance_amounts(stock_value: Decimal, cash: Decimal, gold_value: Decimal) -> tuple[Decimal, Decimal]:
    """(gold target value, gold gap). A positive gap means buy gold; negative, sell gold.

    Values at the fill day's open, after the month's exits and any tax.
    """
    nav = stock_value + cash + gold_value
    target = (nav * GOLD_WEIGHT).quantize(PAISA)
    return target, target - gold_value
