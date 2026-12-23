"""Read-only analytics for the Monthly portfolio screens and the dashboard hero.

Everything here is arithmetic on figures the desk already stores; nothing is
written, planned or sent. Three things the screen needs and the stored rows do
not say directly:

**A growth curve that contributions do not distort.** A SIP book's value rises
every month because money is added, so its peak-to-trough on raw value
understates every drawdown. The curve is unitised: each month the index moves by
``(value_after - contribution) / previous value_after``, the time-weighted
return a fund NAV reports. The NIFTY SIP is unitised the same way so the two
lines are comparable.

**The holding-period tag a tax decision needs.** A lot held more than 365 days
is long-term (``portfolio_desk.is_short_term``); the screen shows the tag and how
many days a short-term lot still has to wait.

**Sleeve allocations, as a planner.** A sleeve plan (e.g. 60% V3 + 40% V2) is
saved and previewed here. It does not change what the live desk plans: the live
desk keeps running the single rule in its own settings until the planner is
wired into ``portfolio_live.propose`` -- a change to order planning that needs
its own approval.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from pydantic import BaseModel, Field, field_validator, model_validator

from app.services import portfolio_desk as pd
from app.services.sectors import is_mapped, normalise, sector_of

SLEEVES_KEY = "portfolio_sleeve_plan"
UNMAPPED_GROUP = "Other (unmapped)"

PRESETS: dict[str, list[dict]] = {
    "V3_100": [{"variant": "V3_SHARPE_MOM20", "weight": 100}],
    "V3_60_V2_40": [
        {"variant": "V3_SHARPE_MOM20", "weight": 60},
        {"variant": "V2_MOMLV20", "weight": 40},
    ],
}
PRESET_LABELS = {
    "V3_100": "100% V3_SHARPE_MOM20",
    "V3_60_V2_40": "60% V3_SHARPE_MOM20 + 40% V2_MOMLV20",
}


# ---------------------------------------------------------------- sleeve plan


class Sleeve(BaseModel):
    variant: str
    weight: int = Field(ge=1, le=100)

    @field_validator("variant")
    @classmethod
    def known_variant(cls, value: str) -> str:
        if value not in pd.VARIANTS:
            raise ValueError(f"Unknown portfolio rule: {value}")
        return value


class SleevePlan(BaseModel):
    """The saved sleeve split. Default: all of it in V3_SHARPE_MOM20, the live choice."""

    sleeves: list[Sleeve] = Field(default_factory=lambda: [Sleeve(**s) for s in PRESETS["V3_100"]])
    rebalance_day: int = Field(default=1, ge=1, le=28)

    @model_validator(mode="after")
    def weights_add_up(self) -> SleevePlan:
        if not self.sleeves:
            raise ValueError("Add at least one sleeve.")
        if len({s.variant for s in self.sleeves}) != len(self.sleeves):
            raise ValueError("Each rule can appear in only one sleeve.")
        if sum(s.weight for s in self.sleeves) != 100:
            raise ValueError("Sleeve weights must add up to 100%.")
        return self

    def preset(self) -> str | None:
        mine = sorted((s.variant, s.weight) for s in self.sleeves)
        for key, sleeves in PRESETS.items():
            if mine == sorted((s["variant"], s["weight"]) for s in sleeves):
                return key
        return None


def blend_targets(plan: SleevePlan, picks: dict[str, list[str]]) -> list[dict]:
    """Combined target weight per share: each sleeve split equally over its rule's picks.

    ``picks`` maps a rule to the symbols it would hold. A share two sleeves both
    pick carries both shares of weight. Weights are percent of the book.
    """
    out: dict[str, dict] = {}
    for sleeve in plan.sleeves:
        symbols = picks.get(sleeve.variant) or []
        if not symbols:
            continue
        each = sleeve.weight / len(symbols)
        for symbol in symbols:
            row = out.setdefault(symbol, {"symbol": symbol, "weight_pct": 0.0, "sleeves": []})
            row["weight_pct"] += each
            row["sleeves"].append(sleeve.variant)
    rows = sorted(out.values(), key=lambda r: (-r["weight_pct"], r["symbol"]))
    for row in rows:
        row["weight_pct"] = round(row["weight_pct"], 2)
    return rows


# ---------------------------------------------------------------- curve


@dataclass(frozen=True)
class MonthPoint:
    month: date
    contribution: float
    value_after: float
    benchmark_value_after: float


def growth_curve(points: list[MonthPoint]) -> list[dict]:
    """Unitised NAV and NIFTY-SIP index (start 100) with drawdowns, oldest month first."""
    rows: list[dict] = []
    nav = bench = 100.0
    nav_peak = bench_peak = 100.0
    contributed = 0.0
    previous: MonthPoint | None = None
    for point in sorted(points, key=lambda p: p.month):
        contributed += point.contribution
        if previous is not None:
            if previous.value_after > 0:
                nav *= (point.value_after - point.contribution) / previous.value_after
            if previous.benchmark_value_after > 0:
                bench *= (point.benchmark_value_after - point.contribution) / previous.benchmark_value_after
        nav_peak, bench_peak = max(nav_peak, nav), max(bench_peak, bench)
        rows.append(
            {
                "month": point.month.isoformat(),
                "contributed": round(contributed, 2),
                "value": round(point.value_after, 2),
                "benchmark_value": round(point.benchmark_value_after, 2),
                "nav_index": round(nav, 4),
                "benchmark_index": round(bench, 4),
                "drawdown_pct": round((nav / nav_peak - 1) * 100, 2),
                "benchmark_drawdown_pct": round((bench / bench_peak - 1) * 100, 2),
            }
        )
        previous = point
    return rows


def max_drawdown_pct(curve: list[dict]) -> float | None:
    return min((row["drawdown_pct"] for row in curve), default=None)


# ---------------------------------------------------------------- holdings


def holding_period(buy_date: date, today: date) -> dict:
    days = (today - buy_date).days
    short = pd.is_short_term(buy_date, today)
    return {
        "days_held": days,
        "term": "STCG" if short else "LTCG",
        "days_to_ltcg": max(pd.SHORT_TERM_DAYS + 1 - days, 0) if short else 0,
    }


def live_holdings(
    lots: list[dict],
    closes: dict[str, float | None],
    today: date,
    close_dates: dict[str, date] | None = None,
) -> list[dict]:
    """One row per lot, with cost, value, P&L and the STCG/LTCG tag. Weight is filled by ``with_weights``.

    A lot bought after its last daily close (``close_dates``) is valued at its
    buying price until that day's close is in, and marked ``at_cost``: the close
    before the purchase is not a price the desk ever held the share at, and
    valuing at it showed a loss or gain that had not happened.
    """
    rows = []
    for lot in lots:
        quantity = int(lot["quantity"])
        price = float(lot["price"])
        bought = date.fromisoformat(lot["buy_date"])
        close = closes.get(lot["token"])
        cost = price * quantity
        closed_on = (close_dates or {}).get(lot["token"])
        at_cost = close is not None and closed_on is not None and closed_on < bought
        value = cost if at_cost else close * quantity if close is not None else None
        rows.append(
            {
                "token": lot["token"],
                "symbol": lot["symbol"],
                "sector": sector_label(lot["symbol"]),
                "quantity": quantity,
                "buy_date": bought.isoformat(),
                "buy_price": round(price, 2),
                "cost": round(cost, 2),
                "last_close": close,
                "at_cost": at_cost,
                "value": round(value, 2) if value is not None else None,
                "pnl": round(value - cost, 2) if value is not None else None,
                "pnl_pct": round((value / cost - 1) * 100, 2) if value is not None and cost else None,
                **holding_period(bought, today),
            }
        )
    return rows


def with_weights(rows: list[dict], cash: float) -> float:
    """Set ``weight_pct`` on each row; returns the book value (the rows' values + cash)."""
    total = cash + sum(row["value"] or 0 for row in rows)
    for row in rows:
        row["weight_pct"] = round(row["value"] / total * 100, 2) if row["value"] is not None and total else None
    return total


def sector_label(symbol: str) -> str:
    return sector_of(symbol) if is_mapped(symbol) else UNMAPPED_GROUP


def sector_allocation(rows: list[dict], cash: float) -> list[dict]:
    """Value per sector group, plus cash, as percent of the book. Largest first, cash last."""
    groups: dict[str, dict] = {}
    for row in rows:
        group = row.get("sector") or sector_label(row["symbol"])
        slot = groups.setdefault(group, {"sector": group, "value": 0.0, "symbols": []})
        slot["value"] += row.get("value") or 0.0
        name = normalise(row["symbol"])
        if name not in slot["symbols"]:
            slot["symbols"].append(name)
    total = cash + sum(g["value"] for g in groups.values())
    out = sorted(groups.values(), key=lambda g: (-g["value"], g["sector"]))
    if cash:
        out.append({"sector": "Cash", "value": cash, "symbols": []})
    for slot in out:
        slot["value"] = round(slot["value"], 2)
        slot["weight_pct"] = round(slot["value"] / total * 100, 2) if total else 0.0
    return out
