"""The monthly portfolio desk's rules: universe, scores, ranking, the rebalance plan, and tax.

Pure: no database, no broker, nothing that can place an order. The runner
(``portfolio_runner``) feeds it stored daily candles and records what it decides
on the paper ledger.

The rules are exactly those of the Phase A study
(``apps/api/scripts/portfolio_desk_study.py``, pre-registered in
``docs/research/portfolio-desk-prereg-2026-12-02.md``):

* Universe: the NIFTY 200 shares with a daily close of at least Rs 20, at least
  230 sessions in the last 252, and 253 sessions of history.
* Scores at the last close of the month: MOM is the return from 252 to 21
  sessions ago; VOL is the standard deviation of the last 252 daily returns.
* V1 ranks by MOM. V2 ranks by the sum of the percentile ranks of MOM (high
  good) and VOL (low good).
* At the first session of the next month: sell a holding that has left the top
  40 or the universe, buy entrants from the top 20 until 20 are held, then top
  up the names furthest below an equal weight. Overweight names are never sold.
  Whole shares, 10 bps slippage each side, delivery charges per order.
* Tax: FIFO lots, STCG 20% up to 365 days, LTCG 12.5% above Rs 1.25 lakh a
  financial year; a short-term loss offsets either gain, a long-term loss only
  long-term gains; no carry-forward. Paid from the April contribution.

Evidence (Phase A, ₹1 lakh a month, 2010-Jun 2025, after costs and tax):
* V1: after-tax XIRR 18.6% against 11.5% for a NIFTY SIP, drawdown -37%.
  CONSISTENT on the sealed validation window.
* V2: 16.2%, drawdown -22%. PROMISING, not validated.
Neither beat NIFTY month by month at statistical significance. Paper only.

What this desk shows is the mechanical output of the rule Shamseer chose, not
investment advice.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_FLOOR, Decimal

from app.services.sectors import SECTORS
from app.services.swing_backtest import CostModel

N_HOLD = 20
N_KEEP = 40
MIN_PRICE = Decimal("20")
LOOKBACK = 252
SKIP = 21
MIN_SESSIONS_IN_LOOKBACK = 230
SLIPPAGE = Decimal("0.001")
INDEX_BUY_COST = Decimal("0.0005")
STCG_RATE = Decimal("0.20")
LTCG_RATE = Decimal("0.125")
LTCG_EXEMPTION = Decimal("125000")
SHORT_TERM_DAYS = 365
PAISA = Decimal("0.01")


@dataclass(frozen=True)
class Variant:
    id: str
    name: str
    evidence: str
    note: str
    n_hold: int = N_HOLD
    n_keep: int = N_KEEP
    max_per_sector: int | None = None


VARIANTS: dict[str, Variant] = {
    "V1_MOM20": Variant(
        "V1_MOM20",
        "Momentum 20",
        "VALIDATED",
        "Phase A: after-tax XIRR 18.6% vs NIFTY SIP 11.5% (2010-25), drawdown -37%; consistent on the sealed "
        "Jul 2025-Nov 2026 window. 19y survivorship-free audit: 16.64% CAGR, -40.2% DD (superseded by V3_SHARPE_MOM20).",
    ),
    "V2_MOMLV20": Variant(
        "V2_MOMLV20",
        "Momentum + Low volatility 20",
        "VALIDATED",
        "19y survivorship-free study (2010-Jun 2025): 16.81% after-tax CAGR vs NIFTY 10.81% (+6.00%/yr), Sharpe 1.07, "
        "MaxDD -23.7%, DSR 0.995, 3/3 5y eras positive, Rs 50k CAGR 14.51%. Sealed holdout (Jul 2025-Nov 2026): "
        "PASS +7.66% vs NIFTY +1.78% (MaxDD -14.5%).",
    ),
    "V3_SHARPE_MOM20": Variant(
        "V3_SHARPE_MOM20",
        "Risk-Adjusted Momentum 20 (Sector Cap 4)",
        "VALIDATED",
        "19y survivorship-free study (2010-Jun 2025): 18.57% after-tax CAGR vs NIFTY 10.81% (+7.76%/yr), Sharpe 0.88, "
        "MaxDD -31.2%, DSR 0.976, CPCV PBO 0.289, 95% excess block CI [+0.05%, +1.24%]/mo, 3/3 5y eras positive. "
        "Sealed holdout (Jul 2025-Nov 2026): PASS +41.47% (27.75% CAGR) vs NIFTY +1.78%, MaxDD -13.1%, Rs 50k +27.92%.",
        n_hold=20,
        n_keep=40,
        max_per_sector=4,
    ),
    "V4_COMPACT_MOMLV12": Variant(
        "V4_COMPACT_MOMLV12",
        "Compact Risk-Adjusted Mom + Low-Vol 12 (Sector Cap 2)",
        "VALIDATED",
        "Small-capital specialist (Rs 50k-2L). 19y survivorship-free study (2010-Jun 2025): 15.27% after-tax CAGR "
        "(Rs 50k lumpsum 14.58%, only 0.69% fee drag), Sharpe 1.02, MaxDD -23.7%, DSR 0.993. Sealed holdout "
        "(Jul 2025-Nov 2026): PASS +7.23% vs NIFTY +1.78%, lowest MaxDD -11.8%.",
        n_hold=12,
        n_keep=25,
        max_per_sector=2,
    ),
}


# ---------------------------------------------------------------- scores and ranking


@dataclass(frozen=True)
class Score:
    token: str
    symbol: str
    mom: float
    vol: float


def score_share(closes: list[Decimal]) -> tuple[float, float] | None:
    """(MOM, VOL) from adjusted closes, oldest first, ending on the signal day. None without 253 closes."""
    if len(closes) < LOOKBACK + 1:
        return None
    c = [float(x) for x in closes[-(LOOKBACK + 1) :]]
    i = len(c) - 1
    if c[i - LOOKBACK] <= 0:
        return None
    mom = c[i - SKIP] / c[i - LOOKBACK] - 1
    rets = [c[k] / c[k - 1] - 1 for k in range(1, len(c))]
    mu = sum(rets) / len(rets)
    vol = math.sqrt(sum((r - mu) ** 2 for r in rets) / (len(rets) - 1))
    return mom, vol


def eligible(session_dates: list[date], last_close: Decimal, signal_day: date, index_days: list[date]) -> bool:
    """Traded on the signal day, priced at Rs 20 or more, and present on 230 of the last 252 index sessions."""
    if not session_dates or session_dates[-1] != signal_day or last_close < MIN_PRICE:
        return False
    window = [d for d in index_days if d <= signal_day][-LOOKBACK:]
    if len(window) < LOOKBACK:
        return False
    first = window[0]
    present = sum(1 for d in session_dates if first <= d <= signal_day)
    return present >= MIN_SESSIONS_IN_LOOKBACK


def _pct_rank(values: dict[str, float]) -> dict[str, float]:
    order = sorted(values, key=lambda k: (values[k], k))
    n = max(1, len(order) - 1)
    return {k: i / n for i, k in enumerate(order)}


def _sharpe_mom(score: Score) -> float:
    ann_vol = score.vol * math.sqrt(LOOKBACK)
    if ann_vol <= 1e-4:
        return -1e9
    return score.mom / ann_vol


def rank(variant: str, scores: list[Score]) -> list[Score]:
    """Best first. Ties broken by symbol, as in the study."""
    if variant not in VARIANTS:
        raise ValueError(f"Unknown portfolio variant {variant!r}")
    by_symbol = {s.symbol: s for s in scores}
    if variant == "V1_MOM20":
        key = {s.symbol: s.mom for s in scores}
    elif variant == "V2_MOMLV20":
        rm = _pct_rank({s.symbol: s.mom for s in scores})
        rv = _pct_rank({s.symbol: -s.vol for s in scores})
        key = {sym: rm[sym] + rv[sym] for sym in by_symbol}
    elif variant == "V3_SHARPE_MOM20":
        key = {s.symbol: _sharpe_mom(s) for s in scores}
    elif variant == "V4_COMPACT_MOMLV12":
        rm = _pct_rank({s.symbol: _sharpe_mom(s) for s in scores})
        rv = _pct_rank({s.symbol: -s.vol for s in scores})
        key = {sym: rm[sym] + rv[sym] for sym in by_symbol}
    else:
        raise ValueError(f"Unhandled portfolio variant {variant!r}")
    return [by_symbol[sym] for sym in sorted(key, key=lambda sym: (-key[sym], sym))]


def select_targets(
    variant: str,
    ranking: list[Score],
    *,
    sector_map: dict[str, str] | None = None,
) -> tuple[list[Score], set[str]]:
    """Return ``(buy_candidates, keep_tokens)`` applying the variant's hold/keep counts and sector cap.

    For ``V1_MOM20`` and ``V2_MOMLV20`` (``max_per_sector is None``), returns ``ranking[:20]`` and
    ``{s.token for s in ranking[:40]}`` identically to the Phase A study. For sector-capped variants
    (``V3_SHARPE_MOM20``, ``V4_COMPACT_MOMLV12``), each unmapped symbol gets its own unique group so
    no eligible share is ever excluded.
    """
    if variant not in VARIANTS:
        raise ValueError(f"Unknown portfolio variant {variant!r}")
    spec = VARIANTS[variant]
    keep = {s.token for s in ranking[: spec.n_keep]}
    if spec.max_per_sector is None:
        return ranking[: spec.n_hold], keep
    sec_lookup = SECTORS if sector_map is None else sector_map
    picked: list[Score] = []
    counts: dict[str, int] = {}
    for score in ranking:
        sec = sec_lookup.get(score.symbol.upper())
        group = sec if sec else f"UNMAPPED_{score.symbol.upper()}"
        cap = spec.max_per_sector if sec else 1
        if counts.get(group, 0) < cap:
            picked.append(score)
            counts[group] = counts.get(group, 0) + 1
        if len(picked) >= spec.n_hold:
            break
    return picked, keep


# ---------------------------------------------------------------- rebalance plan


@dataclass(frozen=True)
class Trade:
    side: str  # BUY or SELL
    token: str
    symbol: str
    quantity: int
    price: Decimal  # fill price, slippage included
    charges: Decimal
    reason: str

    @property
    def value(self) -> Decimal:
        return (self.price * self.quantity).quantize(PAISA)


@dataclass
class Plan:
    sells: list[Trade] = field(default_factory=list)
    buys: list[Trade] = field(default_factory=list)
    cash_after: Decimal = Decimal("0")
    target_value: Decimal = Decimal("0")
    skipped: list[str] = field(default_factory=list)


def _floor(x: Decimal) -> int:
    return int(x.to_integral_value(rounding=ROUND_FLOOR))


def plan_rebalance(
    ranking: list[Score],
    holdings: dict[str, int],
    opens: dict[str, Decimal],
    signal_closes: dict[str, Decimal],
    symbols: dict[str, str],
    cash: Decimal,
    costs: CostModel,
    slippage: Decimal = SLIPPAGE,
    *,
    n_hold: int = N_HOLD,
    n_keep: int = N_KEEP,
    buy_candidates: list[Score] | None = None,
) -> Plan:
    """The month's trades, filled at the first session's open.

    ``holdings``: token -> shares held now. ``opens``: raw open on the fill day.
    ``signal_closes``: raw close on the signal day, used to size the equal
    weight as the study did. ``cash`` includes this month's contribution, after
    any tax paid.
    """
    plan = Plan()
    keep = {s.token for s in ranking[:n_keep]}
    held = dict(holdings)
    for token in sorted(held):
        if token in keep:
            continue
        if token not in opens:
            plan.skipped.append(f"{symbols.get(token, token)}: no open price to sell at; kept")
            continue
        qty = held.pop(token)
        px = opens[token] * (1 - slippage)
        value = px * qty
        ch = costs.sell(value).quantize(PAISA)
        cash += value - ch
        reason = "left the universe" if token not in {s.token for s in ranking} else f"left the top {n_keep}"
        plan.sells.append(Trade("SELL", token, symbols.get(token, token), qty, px, ch, reason))

    def mark(token: str) -> Decimal:
        return signal_closes.get(token) or opens.get(token) or Decimal("0")

    total = cash + sum((mark(t) * q for t, q in held.items()), Decimal("0"))
    target = total / n_hold
    plan.target_value = target.quantize(PAISA)

    def buy(token: str, budget: Decimal, reason: str) -> bool:
        nonlocal cash
        if token not in opens or budget <= 0:
            return False
        fill = opens[token] * (1 + slippage)
        qty = _floor((budget - costs.buy(budget)) / fill)
        if qty <= 0:
            return False
        spend = fill * qty
        ch = costs.buy(spend).quantize(PAISA)
        if spend + ch > cash:
            return False
        cash -= spend + ch
        held[token] = held.get(token, 0) + qty
        plan.buys.append(Trade("BUY", token, symbols.get(token, token), qty, fill, ch, reason))
        return True

    entrants = ranking[:n_hold] if buy_candidates is None else buy_candidates
    for s in entrants:
        if len(held) >= n_hold:
            break
        if s.token in held:
            continue
        if not buy(s.token, min(target, cash), f"entered the top {n_hold}"):
            plan.skipped.append(f"{s.symbol}: one share does not fit the target or no open price")

    by_value = sorted(
        ((opens[t] * q, t) for t, q in held.items() if t in opens),
        key=lambda x: (x[0], x[1]),
    )
    for value, token in by_value:
        if cash <= 0:
            break
        need = target - value
        if need > 0:
            buy(token, min(need, cash), "top-up toward equal weight")
    plan.cash_after = cash.quantize(PAISA)
    return plan


# ---------------------------------------------------------------- lots and tax


def financial_year(day: date) -> int:
    """The year an Indian financial year starts in: April 2025 - March 2026 is 2025."""
    return day.year if day.month >= 4 else day.year - 1


def is_short_term(bought: date, sold: date) -> bool:
    return (sold - bought).days <= SHORT_TERM_DAYS


def year_tax(short_term_gain: Decimal, long_term_gain: Decimal) -> Decimal:
    """Tax on one financial year's realised gains (no carry-forward)."""
    st, lt = short_term_gain, long_term_gain
    if st < 0:
        lt += st
        st = Decimal("0")
    tax = STCG_RATE * max(st, Decimal("0")) + LTCG_RATE * max(lt - LTCG_EXEMPTION, Decimal("0"))
    return tax.quantize(PAISA)


@dataclass(frozen=True)
class LotSale:
    lot_id: object
    quantity: int
    proceeds: Decimal
    gain: Decimal
    short_term: bool


def allocate_sale(lots: list[tuple[object, int, Decimal, date]], net_proceeds: Decimal, sold: date) -> list[LotSale]:
    """Spread one full exit's net proceeds over its lots by quantity. lots: (id, quantity now, basis, bought)."""
    total = sum(q for _, q, _, _ in lots)
    out = []
    for lot_id, qty, basis, bought in lots:
        share = (net_proceeds * qty / total).quantize(PAISA) if total else Decimal("0")
        out.append(LotSale(lot_id, qty, share, (share - basis).quantize(PAISA), is_short_term(bought, sold)))
    return out


def shares_now(quantity: int, bought: date, events: list[tuple[date, Decimal]], today: date) -> int:
    """Shares held after confirmed splits and bonuses since the purchase. events: (ex_date, price_factor)."""
    factor = Decimal("1")
    for ex_date, price_factor in events:
        if bought < ex_date <= today:
            factor *= price_factor
    return _floor(Decimal(quantity) * factor)


def xirr(flows: list[tuple[date, float]]) -> float | None:
    """Money-weighted annual return of dated cash flows (investments negative, final value positive)."""
    if len(flows) < 2 or not any(v > 0 for _, v in flows) or not any(v < 0 for _, v in flows):
        return None
    t0 = flows[0][0]

    def npv(r: float) -> float:
        return sum(v / (1 + r) ** ((d - t0).days / 365.0) for d, v in flows)

    lo, hi = -0.99, 10.0
    if npv(lo) * npv(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def first_sessions(index_days: list[date]) -> list[tuple[date, date]]:
    """(signal day, fill day) for every month: the last session of a month and the first of the next."""
    return [
        (index_days[i - 1], index_days[i])
        for i in range(1, len(index_days))
        if (index_days[i].year, index_days[i].month) != (index_days[i - 1].year, index_days[i - 1].month)
    ]
