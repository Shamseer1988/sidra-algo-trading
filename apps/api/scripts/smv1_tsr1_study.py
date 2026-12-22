"""SMV-1 / TSR-1 study and the 19y loader-fix check (B0). RESEARCH ONLY.

Rules, periods and gates: docs/research/smv1-tsr1-prereg-2026-12-22.md (committed before this
file). Reads the nse-bhavcopy-19y Parquet lake through DuckDB, read-only; no database, no broker,
no orders. Reuses alpha_discovery_19y's loader (now with instrument stitching), universe, score,
delivery charges and tax code.

    python scripts/smv1_tsr1_study.py --parquet-dir /app/parquet_lake \
        --nifty-json /app/research_events/NIFTY_day.json --out /tmp/smv1.json
"""

from __future__ import annotations

import argparse
import bisect
import gc
import json
import math
import random
import sys
import time
from array import array
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alpha_discovery_19y as A  # noqa: E402

from app.services import research_statistics as rstats  # noqa: E402

PERIODS = {
    "selection": (date(2009, 1, 1), date(2019, 12, 31)),
    "validation": (date(2020, 1, 1), date(2025, 6, 30)),
    "report": (date(2025, 7, 1), date(2026, 11, 30)),
}
DATA_END = date(2026, 11, 30)
SLIP_STOCK = 0.0010
SLIP_ETF = 0.0005
LIQ_YIELD = 0.06
SWEEP_MIN = 0.01  # sweep idle cash to LIQUIDBEES when >= 1% of NAV
SUBPERIODS = (("2009-14", "selection", 2009, 2014), ("2015-19", "selection", 2015, 2019),
              ("2020-25", "validation", 2020, 2025))
TRIALS = 13
SEED = 20261222
CAPITALS = (500_000.0, 200_000.0, 50_000.0)


@dataclass(frozen=True)
class Params:
    name: str
    top_n: int = 20
    hold_rank: int = 40
    vol_target: float = 0.15
    n_min: int = 6
    crash: bool = True
    crash_cap: int = 10
    sector_cap: int = 4
    w_a: float = 1.0  # sleeve A (SMV-1) weight; 1.0 = no sleeve B
    band: float = 0.07
    sleeve_b: str | None = None  # None | "GOLD_TEST" | "GOLD_SMA" | "LIQ"


A1 = Params("A1")
A2 = Params("A2", crash=False)
B1 = Params("B1", w_a=0.70, sleeve_b="GOLD_TEST")
B2 = Params("B2", w_a=0.70, sleeve_b="LIQ")
VARIANTS = (A1, A2, B1, B2)
NEIGHBOURS = (
    replace(A1, name="A1_pick15", top_n=15), replace(A1, name="A1_pick25", top_n=25),
    replace(A1, name="A1_hold30", hold_rank=30), replace(A1, name="A1_hold60", hold_rank=60),
    replace(A1, name="A1_vol12", vol_target=0.12), replace(A1, name="A1_vol18", vol_target=0.18),
    replace(B1, name="B1_6040", w_a=0.60), replace(B1, name="B1_8020", w_a=0.80),
    replace(B1, name="B1_goldsma", sleeve_b="GOLD_SMA"),
)


# --------------------------------------------------------------------------- pure rules


def round_half_up(x: float) -> int:
    return int(math.floor(x + 0.5))


def target_count(prm: Params, sigma: float, crash: bool) -> int:
    n = prm.top_n if sigma <= 0 else round_half_up(prm.top_n * prm.vol_target / sigma)
    n = max(prm.n_min, min(prm.top_n, n))
    if prm.crash and crash:
        n = min(n, prm.crash_cap)
    return n


def annual_vol(rets: list[float]) -> float:
    if len(rets) < 2:
        return 0.0
    mu = sum(rets) / len(rets)
    return math.sqrt(sum((r - mu) ** 2 for r in rets) / (len(rets) - 1) * 252.0)


def liq_accrual(days: int) -> float:
    return (1.0 + LIQ_YIELD) ** (days / 365.0) - 1.0


def gold_choice(prm: Params, above_sma200: bool, ret126: float | None, liq126: float) -> str:
    if prm.sleeve_b == "LIQ":
        return "LIQ"
    if prm.sleeve_b == "GOLD_SMA":
        return "GOLD" if above_sma200 else "LIQ"
    return "GOLD" if above_sma200 and ret126 is not None and ret126 > liq126 else "LIQ"


def needs_rebalance(w_now: float, prm: Params) -> bool:
    return prm.sleeve_b is not None and (w_now > prm.w_a + prm.band or w_now < prm.w_a - prm.band)


def etf_leg_charges(value: float, *, is_buy: bool) -> float:
    """Delivery charges without STT (GOLDBEES, LIQUIDBEES)."""
    if value <= 0:
        return 0.0
    return A.delivery_leg_charges(value, is_buy=is_buy) - value * 0.001


def sector_picks(order: list[str], sector: dict[str, str], cap: int, limit: int,
                 counts: dict[str, int] | None = None, skip: set[str] | frozenset = frozenset()) -> list[str]:
    counts = defaultdict(int, counts or {})
    out = []
    for key in order:
        if len(out) >= limit:
            break
        if key in skip:
            continue
        sec = sector[key]
        c = 1 if sec.startswith("UNMAPPED_") else cap
        if counts[sec] >= c:
            continue
        counts[sec] += 1
        out.append(key)
    return out


def max_drawdown(values: list[float]) -> float:
    peak, dd = -math.inf, 0.0
    for v in values:
        peak = max(peak, v)
        if peak > 0:
            dd = min(dd, v / peak - 1.0)
    return dd


def cagr(start: float, end: float, days: int) -> float:
    if start <= 0 or end <= 0 or days <= 0:
        return -1.0
    return (end / start) ** (365.25 / days) - 1.0


# --------------------------------------------------------------------------- market


class Series:
    """Adjusted closes with prefix sums: SMA and volatility in O(1) (own-session indices)."""

    def __init__(self, ac: list[float]) -> None:
        self.ac = ac
        n = len(ac)
        self.cum = array("d", [0.0]) * (n + 1)
        self.r1 = array("d", [0.0]) * (n + 1)
        self.r2 = array("d", [0.0]) * (n + 1)
        for i in range(n):
            self.cum[i + 1] = self.cum[i] + ac[i]
            r = ac[i] / ac[i - 1] - 1.0 if i > 0 and ac[i - 1] > 0 else 0.0
            self.r1[i + 1] = self.r1[i] + r
            self.r2[i + 1] = self.r2[i] + r * r

    def sma(self, i: int, n: int) -> float | None:
        return (self.cum[i + 1] - self.cum[i + 1 - n]) / n if i + 1 >= n else None

    def vol(self, i: int, n: int) -> float | None:
        if i < n:
            return None
        s1 = self.r1[i + 1] - self.r1[i + 1 - n]
        s2 = self.r2[i + 1] - self.r2[i + 1 - n]
        return math.sqrt(max((s2 - s1 * s1 / n) / (n - 1), 0.0) * 252.0)

    def sharpe_mom(self, i: int) -> float | None:
        """V3's score: (close[t-21] / close[t-252] - 1) / 252-session annualised volatility."""
        if i < 252 or self.ac[i - 252] <= 0:
            return None
        v = self.vol(i, 252)
        if not v or v <= 1e-4:
            return None
        return (self.ac[i - 21] / self.ac[i - 252] - 1.0) / v

    def above_sma200(self, i: int) -> bool | None:
        s = self.sma(i, 200)
        return None if s is None else self.ac[i] > s


@dataclass
class MonthEnd:
    order: list[str]  # universe keys by sharpe_mom, best first
    rank: dict[str, int]
    sector: dict[str, str]


@dataclass
class Market:
    dates: list[date]
    px: dict[str, A.StockPx]
    series: dict[str, Series]
    nclose: list[float]
    month_end: set[int]
    week_end: set[int]
    months: dict[int, MonthEnd] = field(default_factory=dict)
    gold: str = ""
    _rets: dict[str, array] = field(default_factory=dict)
    _breadth: dict[int, float] = field(default_factory=dict)

    def idx(self, key: str, t: int) -> int | None:
        return self.px[key].last_on_or_before(t)

    def latest_month(self, t: int) -> int | None:
        ends = [m for m in self.months if m <= t]
        return max(ends) if ends else None

    def day_rets(self, key: str) -> array:
        got = self._rets.get(key)
        if got is None:
            p = self.px[key]
            got = array("d", [0.0]) * len(self.dates)
            for k in range(1, len(p.di)):
                if p.ac[k - 1] > 0:
                    got[p.di[k]] = p.ac[k] / p.ac[k - 1] - 1.0
            self._rets[key] = got
        return got

    def basket_sigma(self, keys: list[str], t: int) -> float:
        if not keys or t < 63:
            return 0.0
        cols = [self.day_rets(k) for k in keys]
        basket = [sum(c[d] for c in cols) / len(cols) for d in range(t - 62, t + 1)]
        return max(annual_vol(basket[-21:]), annual_vol(basket))

    def breadth(self, t: int) -> float:
        got = self._breadth.get(t)
        if got is not None:
            return got
        m = self.latest_month(t)
        n = above = 0
        for key in self.months[m].order if m is not None else ():
            i = self.idx(key, t)
            flag = self.series[key].above_sma200(i) if i is not None else None
            if flag is None:
                continue
            n += 1
            above += flag
        got = above / n if n else 0.5
        self._breadth[t] = got
        return got

    def nifty_crash(self, t: int) -> bool:
        if t < 199:
            return False
        sma = sum(self.nclose[t - 199 : t + 1]) / 200.0
        return self.nclose[t] < sma and self.breadth(t) < 0.35

    def gold_signal(self, prm: Params, t: int) -> str:
        p, s = self.px[self.gold], self.series[self.gold]
        k = p.last_on_or_before(t)
        if k is None:
            return "LIQ"
        above = bool(s.above_sma200(k))
        ret126 = None
        if k >= 126 and p.ac[k - 126] > 0:
            ret126 = p.ac[k] / p.ac[k - 126] - 1.0
        days = (self.dates[p.di[k]] - self.dates[p.di[k - 126]]).days if k >= 126 else 182
        return gold_choice(prm, above, ret126, liq_accrual(days))


def load_market(parquet_dir: Path, nifty_json: Path, data_dir: Path) -> Market:
    with A.DuckDBResearchEngine(parquet_dir, memory_limit="3GB", threads=4) as engine:
        dates, px = A.load_19y_market(engine, DATA_END, stitch=True)
        nifty_by_day, _ = A.load_nifty_19y(nifty_json, engine, data_dir, DATA_END)
    nd = sorted(nifty_by_day)
    nclose = []
    for d in dates:
        k = bisect.bisect_right(nd, d) - 1
        nclose.append(nifty_by_day[nd[k]][1] if k >= 0 else 0.0)
    month_end, week_end = set(), set()
    for i, d in enumerate(dates):
        nxt = dates[i + 1] if i + 1 < len(dates) else None
        if nxt is None or (nxt.year, nxt.month) != (d.year, d.month):
            month_end.add(i)
        if nxt is None or nxt.isocalendar()[:2] != d.isocalendar()[:2]:
            week_end.add(i)
    for sym in ("GOLDBEES", "LIQUIDBEES"):
        keys = [k for k, p in px.items() if p.symbol == sym]
        if not keys:
            raise SystemExit(f"{sym} missing from the lake: stopping, as pre-registered")
        best = max(keys, key=lambda k: len(px[k].di))
        if dates[px[best].di[0]] > date(2008, 1, 31):
            raise SystemExit(f"{sym} starts {dates[px[best].di[0]]}, not 2008: stopping, as pre-registered")
        if sym == "GOLDBEES":
            gold = best
    series = {key: Series(p.ac) for key, p in px.items()}
    m = Market(dates, px, series, nclose, month_end, week_end, gold=gold)
    eq_px = {k: p for k, p in px.items() if not k.startswith("INF")}
    first = bisect.bisect_left(dates, date(2008, 12, 1))
    for t in sorted(month_end):
        if t < first:
            continue
        uni, _breadth = A.compute_monthly_universe(t, eq_px)
        if not uni:
            continue
        order = sorted(uni, key=lambda k: (-uni[k].sharpe_mom, uni[k].symbol))
        m.months[t] = MonthEnd(order, {k: r for r, k in enumerate(order, start=1)},
                               {k: uni[k].sector for k in order})
    return m


# --------------------------------------------------------------------------- book


@dataclass
class Lot:
    units: float
    basis: float
    bought: date


@dataclass
class Book:
    cm: float
    cash_a: float = 0.0
    cash_b: float = 0.0
    lots: dict[str, list[Lot]] = field(default_factory=dict)
    liq: dict[str, float] = field(default_factory=lambda: {"A": 0.0, "B": 0.0})
    liq_basis: dict[str, float] = field(default_factory=lambda: {"A": 0.0, "B": 0.0})
    gold_lots: list[Lot] = field(default_factory=list)
    b_asset: str | None = None  # "GOLD" | "LIQ" | None
    realized: dict[int, list[float]] = field(default_factory=dict)
    fees: float = 0.0
    tax: float = 0.0
    trades: list[float] = field(default_factory=list)
    etf_trades: int = 0

    # -- tax buckets
    def _bucket(self, when: date) -> list[float]:
        return self.realized.setdefault(A.fy_of(when), [0.0, 0.0])

    def _realize_fifo(self, lots: list[Lot], units: float, proceeds: float, when: date) -> tuple[list[Lot], float]:
        bucket = self._bucket(when)
        total = sum(lt.units for lt in lots)
        take_all = units >= total - 1e-9
        rem, keep, gain_sum = units, [], 0.0
        for lt in lots:
            if rem <= 1e-12:
                keep.append(lt)
                continue
            take = min(lt.units, rem)
            rem -= take
            basis = lt.basis * (take / lt.units)
            gain = proceeds * (take / units) - basis
            gain_sum += gain
            bucket[0 if (when - lt.bought).days <= 365 else 1] += gain
            if not take_all and lt.units - take > 1e-12:
                keep.append(Lot(lt.units - take, lt.basis - basis, lt.bought))
        return keep, gain_sum

    # -- shares (sleeve A)
    def buy(self, key: str, budget: float, raw: float, adj: float, when: date) -> None:
        if budget <= 0 or raw <= 0 or adj <= 0:
            return
        fill = raw * (1 + SLIP_STOCK * self.cm)
        est = A.delivery_leg_charges(budget, is_buy=True) * self.cm
        if self.cash_a < budget:
            self.redeem_liq("A", (budget - self.cash_a) * 1.01, when)
        shares = int((min(budget, self.cash_a) - est) // fill)
        if shares <= 0:
            return
        gross = shares * fill
        ch = A.delivery_leg_charges(gross, is_buy=True) * self.cm
        if gross + ch > self.cash_a:
            return
        self.cash_a -= gross + ch
        self.fees += ch
        self.lots.setdefault(key, []).append(Lot(gross / (adj * (1 + SLIP_STOCK * self.cm)), gross + ch, when))

    def sell(self, key: str, frac: float, adj: float, when: date) -> None:
        lots = self.lots.get(key)
        if not lots or frac <= 0:
            return
        total = sum(lt.units for lt in lots)
        units = total if frac >= 0.999 else total * frac
        gross = units * adj * (1 - SLIP_STOCK * self.cm)
        ch = A.delivery_leg_charges(gross, is_buy=False) * self.cm
        proceeds = gross - ch
        self.cash_a += proceeds
        self.fees += ch
        keep, gain = self._realize_fifo(lots, units, proceeds, when)
        self.trades.append(gain)
        if keep and frac < 0.999:
            self.lots[key] = keep
        else:
            self.lots.pop(key, None)

    # -- LIQUIDBEES (one holding, labelled by sleeve)
    def _cash(self, s: str) -> float:
        return self.cash_a if s == "A" else self.cash_b

    def _add_cash(self, s: str, x: float) -> None:
        if s == "A":
            self.cash_a += x
        else:
            self.cash_b += x

    def subscribe_liq(self, s: str, amount: float) -> None:
        amount = min(amount, self._cash(s))
        if amount <= 100:
            return
        ch = etf_leg_charges(amount, is_buy=True) * self.cm
        self._add_cash(s, -amount)
        self.fees += ch
        self.liq[s] += (amount - ch) * (1 - SLIP_ETF * self.cm)
        self.liq_basis[s] += amount
        self.etf_trades += 1

    def redeem_liq(self, s: str, want: float, when: date) -> None:
        have = self.liq[s]
        if have <= 1e-6 or want <= 0:
            return
        value = min(have, (want + 50.0 * self.cm) / (1 - SLIP_ETF * self.cm))
        if have - value < 100:
            value = have
        gross = value * (1 - SLIP_ETF * self.cm)
        ch = etf_leg_charges(gross, is_buy=False) * self.cm
        basis = self.liq_basis[s] * value / have
        self._bucket(when)[0] += (gross - ch) - basis  # always short-term (prereg)
        self.liq[s] -= value
        self.liq_basis[s] -= basis
        self._add_cash(s, gross - ch)
        self.fees += ch
        self.etf_trades += 1

    def relabel_liq(self, src: str, dst: str, value: float) -> float:
        value = min(value, self.liq[src])
        if value <= 0:
            return 0.0
        basis = self.liq_basis[src] * value / self.liq[src]
        self.liq[src] -= value
        self.liq_basis[src] -= basis
        self.liq[dst] += value
        self.liq_basis[dst] += basis
        return value

    def accrue(self, days: int) -> None:
        if days > 0:
            f = 1 + LIQ_YIELD * days / 365.0
            self.liq["A"] *= f
            self.liq["B"] *= f

    # -- GOLDBEES (sleeve B)
    def buy_gold(self, raw: float, adj: float, when: date) -> None:
        budget = self.cash_b
        if budget <= 100 or raw <= 0 or adj <= 0:
            return
        fill = raw * (1 + SLIP_ETF * self.cm)
        est = etf_leg_charges(budget, is_buy=True) * self.cm
        n = int((budget - est) // fill)
        if n <= 0:
            return
        gross = n * fill
        ch = etf_leg_charges(gross, is_buy=True) * self.cm
        self.cash_b -= gross + ch
        self.fees += ch
        self.gold_lots.append(Lot(gross / (adj * (1 + SLIP_ETF * self.cm)), gross + ch, when))
        self.etf_trades += 1

    def sell_gold(self, frac: float, adj: float, when: date) -> None:
        if not self.gold_lots or frac <= 0 or adj <= 0:
            return
        total = sum(lt.units for lt in self.gold_lots)
        units = total * min(frac, 1.0)
        gross = units * adj * (1 - SLIP_ETF * self.cm)
        ch = etf_leg_charges(gross, is_buy=False) * self.cm
        self.cash_b += gross - ch
        self.fees += ch
        keep, _gain = self._realize_fifo(self.gold_lots, units, gross - ch, when)
        self.gold_lots = keep if frac < 0.999 else []
        self.etf_trades += 1

    # -- values
    def stocks_value(self, m: Market, t: int, at_open: bool = False) -> float:
        eq = 0.0
        for key, lots in self.lots.items():
            p = m.px[key]
            k = p.at(t) if at_open else None
            if k is not None:
                eq += sum(lt.units for lt in lots) * p.ao[k]
                continue
            k = p.last_on_or_before(t)
            if k is not None:
                eq += sum(lt.units for lt in lots) * p.ac[k]
        return eq

    def gold_value(self, m: Market, t: int, at_open: bool = False) -> float:
        if not self.gold_lots:
            return 0.0
        return sum(lt.units for lt in self.gold_lots) * gold_px(m, t, at_open)[1]

    def sleeve_a(self, m: Market, t: int, at_open: bool = False) -> float:
        return self.cash_a + self.liq["A"] + self.stocks_value(m, t, at_open)

    def sleeve_b(self, m: Market, t: int, at_open: bool = False) -> float:
        return self.cash_b + self.liq["B"] + self.gold_value(m, t, at_open)

    def nav(self, m: Market, t: int, at_open: bool = False) -> float:
        return self.sleeve_a(m, t, at_open) + self.sleeve_b(m, t, at_open)


def gold_px(m: Market, t: int, at_open: bool = True) -> tuple[float, float]:
    """GOLDBEES (raw, adjusted): today's open if it traded (at_open), else its last close."""
    p = m.px[m.gold]
    if at_open:
        k = p.at(t)
        if k is not None and p.o[k] > 0:
            return p.o[k], p.ao[k]
    k = p.last_on_or_before(t)
    return (p.c[k], p.ac[k]) if k is not None else (0.0, 0.0)


def stock_adj(m: Market, key: str, t: int) -> float | None:
    """Adjusted open at t, or the last adjusted close when the share has no bar (suspended, delisted)."""
    p = m.px[key]
    k = p.at(t)
    if k is not None:
        return p.ao[k]
    k = p.last_on_or_before(t)
    return p.ac[k] if k is not None else None


# --------------------------------------------------------------------------- simulation


@dataclass
class Orders:
    sells: list[str] = field(default_factory=list)
    buys: list[tuple[str, float]] = field(default_factory=list)
    b_target: str | None = None
    rebalance: bool = False


def n_star(m: Market, prm: Params, book: Book, t: int) -> int:
    held = list(book.lots)
    if len(held) < 6:
        me = m.latest_month(t)
        held = picks_for(m, prm, me) if me is not None else []
    return target_count(prm, m.basket_sigma(held, t), m.nifty_crash(t))


def picks_for(m: Market, prm: Params, me: int) -> list[str]:
    mo = m.months[me]
    return sector_picks(mo.order, mo.sector, prm.sector_cap, prm.top_n)


def score_at(m: Market, key: str, t: int) -> float | None:
    k = m.idx(key, t)
    return m.series[key].sharpe_mom(k) if k is not None else None


def trims(m: Market, held: list[str], target: int, t: int) -> list[str]:
    if len(held) < target + 2:
        return []
    sc = {k: score_at(m, k, t) for k in held}
    ordered = sorted(held, key=lambda k: (sc[k] is not None, sc[k] or 0.0, k))
    return ordered[: len(held) - target]


def month_orders(m: Market, prm: Params, book: Book, t: int) -> Orders:
    o = Orders()
    mo = m.months.get(t)
    target = n_star(m, prm, book, t)
    if mo is None:
        o.sells = trims(m, list(book.lots), target, t)
        return o
    keep = []
    for key in book.lots:
        r = mo.rank.get(key)
        if r is None or r > prm.hold_rank:
            o.sells.append(key)
        else:
            keep.append(key)
    cut = trims(m, keep, target, t)
    o.sells += cut
    keep = [k for k in keep if k not in cut]
    counts: dict[str, int] = defaultdict(int)
    for k in keep:
        counts[mo.sector[k]] += 1
    nav = book.nav(m, t)
    slot = nav * prm.w_a / prm.top_n
    cands = [k for k in mo.order if mo.rank[k] <= prm.hold_rank]
    for key in sector_picks(cands, mo.sector, prm.sector_cap, max(0, target - len(keep)), counts, set(keep)):
        o.buys.append((key, slot))
    if prm.sleeve_b:
        o.b_target = m.gold_signal(prm, t)
        o.rebalance = needs_rebalance(book.sleeve_a(m, t) / nav if nav > 0 else prm.w_a, prm)
    return o


def execute(m: Market, prm: Params, book: Book, o: Orders, t: int) -> None:
    d = m.dates[t]
    # 1. share sells
    for key in o.sells:
        adj = stock_adj(m, key, t)
        if adj is not None:
            book.sell(key, 1.0, adj, d)
    # 2. sleeve B switch
    if o.b_target and o.b_target != book.b_asset:
        if book.b_asset == "GOLD":
            book.sell_gold(1.0, gold_px(m, t)[1], d)
        if o.b_target == "GOLD":
            book.redeem_liq("B", book.liq["B"] + 1e9, d)
            raw, adj = gold_px(m, t)
            book.buy_gold(raw, adj, d)
        book.b_asset = o.b_target
    # 3. rebalance to w_a / (1 - w_a)
    if o.rebalance:
        nav = book.nav(m, t, at_open=True)
        diff = book.sleeve_a(m, t, at_open=True) - prm.w_a * nav
        if diff > 0:  # A -> B
            move = min(diff, book.cash_a)
            book.cash_a -= move
            book.cash_b += move
            rest = diff - move
            if rest > 0 and book.liq["A"] > 0:
                if book.b_asset == "GOLD":
                    before = book.cash_a
                    book.redeem_liq("A", min(rest, book.liq["A"]), d)
                    got = book.cash_a - before
                    book.cash_a -= got
                    book.cash_b += got
                    rest -= min(rest, got)
                else:
                    rest -= book.relabel_liq("A", "B", rest)
            if rest > 100 and book.lots:
                eq = book.stocks_value(m, t, at_open=True)
                frac = min(1.0, rest * 1.01 / max(eq, 1.0))
                before = book.cash_a
                for key in list(book.lots):
                    adj = stock_adj(m, key, t)
                    if adj is not None:
                        book.sell(key, frac, adj, d)
                got = book.cash_a - before
                book.cash_a -= got
                book.cash_b += got
            if book.b_asset == "GOLD":
                raw, adj = gold_px(m, t)
                book.buy_gold(raw, adj, d)
        elif diff < 0:  # B -> A
            need = -diff
            move = min(need, book.cash_b)
            book.cash_b -= move
            book.cash_a += move
            need -= move
            if need > 0 and book.liq["B"] > 0:
                need -= book.relabel_liq("B", "A", need)
            if need > 100 and book.gold_lots:
                gv = book.gold_value(m, t, at_open=True)
                before = book.cash_b
                book.sell_gold(min(1.0, need / max(gv, 1.0)), gold_px(m, t)[1], d)
                got = book.cash_b - before
                book.cash_b -= got
                book.cash_a += got
    # 4. share buys
    for key, budget in o.buys:
        p = m.px[key]
        k = p.at(t)
        if k is not None and key not in book.lots:
            book.buy(key, budget, p.o[k], p.ao[k], d)
    sweep(m, book, t)


def sweep(m: Market, book: Book, t: int) -> None:
    nav = book.nav(m, t, at_open=True)
    if book.cash_a >= SWEEP_MIN * nav:
        book.subscribe_liq("A", book.cash_a)
    if book.cash_b >= SWEEP_MIN * nav and book.b_asset != "GOLD":
        book.subscribe_liq("B", book.cash_b)


def pay_tax(m: Market, book: Book, due: float, t: int) -> None:
    d = m.dates[t]
    short = due - (book.cash_a + book.cash_b)
    for s in ("A", "B"):
        if short > 0 and book.liq[s] > 0:
            before = book.cash_a + book.cash_b
            book.redeem_liq(s, short, d)
            short -= book.cash_a + book.cash_b - before
    if short > 0 and book.gold_lots:
        before = book.cash_b
        gv = book.gold_value(m, t, at_open=True)
        book.sell_gold(min(1.0, short * 1.03 / max(gv, 1.0)), gold_px(m, t)[1], d)
        short -= book.cash_b - before
    if short > 0 and book.lots:
        eq = book.stocks_value(m, t, at_open=True)
        frac = min(1.0, short * 1.03 / max(eq, 1.0))
        for key in list(book.lots):
            adj = stock_adj(m, key, t)
            if adj is not None:
                book.sell(key, frac, adj, d)
    book.tax += due
    book.cash_a -= due
    if book.cash_a < 0 and book.cash_b > 0:
        x = min(book.cash_b, -book.cash_a)
        book.cash_b -= x
        book.cash_a += x


def simulate(m: Market, prm: Params, period: str, capital: float, cm: float = 1.0) -> dict:
    start, end = PERIODS[period]
    s = bisect.bisect_left(m.dates, start)
    e = bisect.bisect_right(m.dates, end) - 1
    book = Book(cm=cm, cash_a=capital * prm.w_a, cash_b=capital * (1 - prm.w_a))
    pending: Orders | None = None
    navs: list[float] = []
    pre_liq_nav = 0.0
    prev_fy = None
    for t in range(s, e + 1):
        d = m.dates[t]
        if t > s:
            book.accrue((d - m.dates[t - 1]).days)
        if t == s:
            if prm.sleeve_b:
                book.b_asset = "LIQ"
            sweep(m, book, t)
        if pending is not None:
            execute(m, prm, book, pending, t)
            pending = None
        fy = A.fy_of(d)
        if prev_fy is not None and fy > prev_fy:
            st, lt = book.realized.pop(prev_fy, [0.0, 0.0])
            due = A.fy_tax(st, lt)
            if due > 0:
                pay_tax(m, book, due, t)
        prev_fy = fy
        navs.append(book.nav(m, t))
        if t == e:
            break
        if t in m.month_end:
            pending = month_orders(m, prm, book, t)
        elif t in m.week_end and book.lots:
            cut = trims(m, list(book.lots), n_star(m, prm, book, t), t)
            if cut:
                pending = Orders(sells=cut)
    pre_liq_nav = navs[-1]
    last = m.dates[e]
    for key in list(book.lots):
        k = m.idx(key, e)
        if k is not None:
            book.sell(key, 1.0, m.px[key].ac[k], last)
    if book.gold_lots:
        book.sell_gold(1.0, gold_px(m, e, at_open=False)[1], last)
    for sl in ("A", "B"):
        book.redeem_liq(sl, book.liq[sl] + 1e9, last)
    due = sum(A.fy_tax(st, lt) for st, lt in book.realized.values())
    book.tax += due
    final = book.cash_a + book.cash_b - due
    return summarise(m, prm, period, capital, cm, navs, final, pre_liq_nav, book, s, e)


def summarise(m: Market, prm: Params, period: str, capital: float, cm: float, navs: list[float], final: float,
              pre_liq_nav: float, book: Book, s: int, e: int) -> dict:
    d0, d1 = m.dates[s], m.dates[e]
    days = (d1 - d0).days
    n0 = m.nclose[s - 1] if s > 0 else m.nclose[s]
    month_navs = [v for v, t in zip(navs, range(s, e + 1), strict=True) if t in m.month_end]
    if not month_navs or e not in m.month_end:
        month_navs.append(navs[-1])
    out = {
        "variant": prm.name, "period": period, "capital": capital, "cost_mult": cm,
        "from": d0.isoformat(), "to": d1.isoformat(),
        "cagr_after_tax": cagr(capital, final, days), "nifty_cagr": cagr(n0, m.nclose[e], days),
        "max_dd": max_drawdown(navs), "final": final,
        "trades": len(book.trades), "win_pct": 100.0 * sum(g > 0 for g in book.trades) / max(1, len(book.trades)),
        "fees": book.fees, "tax": book.tax, "etf_trades": book.etf_trades,
        "b0basis_cagr": cagr(capital, pre_liq_nav, days), "b0basis_dd": max_drawdown([capital, *month_navs]),
        "monthly_rets": [b / a - 1.0 for a, b in zip([capital, *month_navs], month_navs, strict=False) if a > 0],
        "daily_rets": [b / a - 1.0 for a, b in zip(navs, navs[1:], strict=False) if a > 0],
    }
    out["mar"] = out["cagr_after_tax"] / abs(out["max_dd"]) if out["max_dd"] < 0 else None
    subs = {}
    for label, per, y0, y1 in SUBPERIODS:
        if per != period:
            continue
        rows = [(t, v) for v, t in zip(navs, range(s, e + 1), strict=True) if y0 <= m.dates[t].year <= y1]
        if len(rows) > 20:
            (ta, va), (tb, vb) = rows[0], rows[-1]
            va = capital if ta == s else va
            na = m.nclose[ta - 1] if ta == s and ta > 0 else m.nclose[ta]
            dd = (m.dates[tb] - m.dates[ta]).days
            subs[label] = (cagr(va, vb, dd), cagr(na, m.nclose[tb], dd))
    out["subperiods"] = subs
    covid = [v for v, t in zip(navs, range(s, e + 1), strict=True)
             if date(2020, 2, 1) <= m.dates[t] <= date(2020, 6, 30)]
    out["dd_feb_jun_2020"] = max_drawdown(covid) if covid else None
    return out


def mc_p95_dd(daily_rets: list[float], paths: int = 2000, block: int = 21, seed: int = SEED) -> float:
    rng = random.Random(seed)
    n = len(daily_rets)
    dds = []
    for _ in range(paths):
        eq, peak, dd, got = 1.0, 1.0, 0.0, 0
        while got < n:
            start = rng.randrange(0, max(1, n - block))
            for r in daily_rets[start : start + block]:
                eq *= 1 + r
                peak = max(peak, eq)
                dd = min(dd, eq / peak - 1)
                got += 1
                if got >= n:
                    break
        dds.append(dd)
    dds.sort()
    return dds[int(0.05 * paths)]


def blocks(rets: list[float], groups: int = 10) -> list[list[float]]:
    size = len(rets) / groups
    return [rets[round(g * size) : round((g + 1) * size)] for g in range(groups)]


# --------------------------------------------------------------------------- B0 (repo simulator)


def run_b0(parquet_dir: Path, nifty_json: Path, data_dir: Path, *, stitch: bool,
           windows: list[tuple[date, date]]) -> list[dict]:
    with A.DuckDBResearchEngine(parquet_dir, memory_limit="3GB", threads=4) as engine:
        dates, px = A.load_19y_market(engine, A.SEL_END, stitch=stitch)
        nifty, ab200 = A.load_nifty_19y(nifty_json, engine, data_dir, A.SEL_END)
    reb = [(i, i + 1) for i in range(len(dates) - 1) if dates[i + 1].month != dates[i].month]
    first = min(w[0] for w in windows)
    unis = {sig: A.compute_monthly_universe(sig, px) for sig, ex in reb if dates[ex] >= first}
    out = []
    for w0, w1 in windows:
        r = A.simulate_portfolio_variant("P3_SHARPE_MOM_SECCAP20", dates, px, nifty, ab200, unis, reb,
                                         start_date=w0, end_date=w1, initial_capital=500_000.0, cost_mult=1.0)
        out.append({"stitch": stitch, "from": w0.isoformat(), "to": w1.isoformat(),
                    "instruments": len(px), **{k: v for k, v in r.items() if not k.startswith("_")}})
    del px, unis
    gc.collect()
    return out


# --------------------------------------------------------------------------- report


def pct(x: float | None) -> str:
    return "   n/a" if x is None else f"{100 * x:6.2f}%"


def gates_for(name: str, get, b0sel: dict, dsr: dict, pbo: dict, mc: float) -> list[tuple[str, bool, str]]:
    sel, val = get(name, "selection"), get(name, "validation")
    s15, s2l = get(name, "selection", cm=1.5), get(name, "selection", c=200_000.0)
    b0_cagr = b0sel["portfolio"]["cagr_pct"] / 100.0
    b0_dd = b0sel["portfolio"]["max_dd_pct"] / 100.0
    subs = {**sel["subperiods"], **val["subperiods"]}

    def sub(label: str) -> tuple[bool, str]:
        if label not in subs:
            return False, "missing"
        a, b = subs[label]
        return a > b, f"{pct(a).strip()} vs {pct(b).strip()}"

    g = [
        ("1 sel CAGR >= NIFTY+4", sel["cagr_after_tax"] >= sel["nifty_cagr"] + 0.04,
         f"{pct(sel['cagr_after_tax']).strip()} vs {pct(sel['nifty_cagr'] + 0.04).strip()}"),
        ("2 sel CAGR >= 14%", sel["cagr_after_tax"] >= 0.14, pct(sel["cagr_after_tax"]).strip()),
        ("3 sel DD <= 20%", sel["max_dd"] >= -0.20, pct(sel["max_dd"]).strip()),
        ("4 sel MAR >= 0.8", (sel["mar"] or 0) >= 0.8, f"{(sel['mar'] or 0):.2f}"),
        ("5 DD >= 8 pts below B0", -sel["b0basis_dd"] <= b0_dd - 0.08,
         f"{pct(sel['b0basis_dd']).strip()} vs B0 -{100 * b0_dd:.2f}%"),
        ("6 CAGR <= 3 pts below B0", sel["b0basis_cagr"] >= b0_cagr - 0.03,
         f"{pct(sel['b0basis_cagr']).strip()} vs B0 {100 * b0_cagr:.2f}%"),
        ("7 Feb-Jun 2020 DD <= 20%", (val["dd_feb_jun_2020"] or -1) >= -0.20, pct(val["dd_feb_jun_2020"]).strip()),
        ("8 val CAGR > NIFTY", val["cagr_after_tax"] > val["nifty_cagr"],
         f"{pct(val['cagr_after_tax']).strip()} vs {pct(val['nifty_cagr']).strip()}"),
        ("9 val CAGR >= 60% sel", val["cagr_after_tax"] >= 0.6 * sel["cagr_after_tax"],
         f"{pct(val['cagr_after_tax']).strip()} vs {pct(0.6 * sel['cagr_after_tax']).strip()}"),
        ("10 val DD <= 1.3x sel DD", val["max_dd"] >= 1.3 * sel["max_dd"],
         f"{pct(val['max_dd']).strip()} vs {pct(1.3 * sel['max_dd']).strip()}"),
        ("11 val DD <= 22%", val["max_dd"] >= -0.22, pct(val["max_dd"]).strip()),
        ("12 1.5x cost >= NIFTY+3", s15["cagr_after_tax"] >= s15["nifty_cagr"] + 0.03,
         f"{pct(s15['cagr_after_tax']).strip()} vs {pct(s15['nifty_cagr'] + 0.03).strip()}"),
        ("13 beat NIFTY 2009-14", *sub("2009-14")),
        ("14 beat NIFTY 2015-19", *sub("2015-19")),
        ("15 beat NIFTY 2020-25", *sub("2020-25")),
        ("16 MC p95 DD <= 25%", mc >= -0.25, pct(mc).strip()),
        ("17 DSR >= 0.90", (dsr.get("dsr") or 0) >= 0.90, str(dsr.get("dsr"))),
        ("18 PBO < 0.35", bool(pbo.get("available")) and pbo["pbo"] < 0.35, str(pbo.get("pbo"))),
        ("19 Rs2L >= NIFTY+3", s2l["cagr_after_tax"] >= s2l["nifty_cagr"] + 0.03,
         f"{pct(s2l['cagr_after_tax']).strip()} vs {pct(s2l['nifty_cagr'] + 0.03).strip()}"),
    ]
    return g


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet-dir", default="/app/parquet_lake")
    ap.add_argument("--nifty-json", default="/app/research_events/NIFTY_day.json")
    ap.add_argument("--data-dir", default="/app/research_data")
    ap.add_argument("--out", required=True)
    ap.add_argument("--smoke", action="store_true", help="one A1 selection run only (timing check)")
    a = ap.parse_args(argv)
    pq, nj, dd = Path(a.parquet_dir), Path(a.nifty_json), Path(a.data_dir)
    t0 = time.time()
    b0 = []
    if not a.smoke:
        print("[B0] old keying (isin or symbol) ...", flush=True)
        b0 += run_b0(pq, nj, dd, stitch=False, windows=[(date(2010, 1, 1), date(2025, 6, 30))])
        print("[B0] stitched ...", flush=True)
        b0 += run_b0(pq, nj, dd, stitch=True, windows=[(date(2010, 1, 1), date(2025, 6, 30)),
                                                       (date(2009, 1, 1), date(2019, 12, 31))])
        for r in b0:
            p = r["portfolio"]
            print(f"  B0 stitch={r['stitch']!s:5s} {r['from']}..{r['to']} instruments {r['instruments']}: "
                  f"CAGR {p['cagr_pct']}% DD -{p['max_dd_pct']}% Sharpe {p['sharpe']} NIFTY "
                  f"{r['nifty50']['cagr_pct']}% final Rs {r['final_nav_rs']:,.0f} fees {r['total_fees_rs']:,.0f} "
                  f"tax {r['total_tax_rs']:,.0f}  ({time.time() - t0:.0f}s)", flush=True)

    m = load_market(pq, nj, dd)
    sizes = sorted(len(mo.order) for mo in m.months.values())
    print(f"loaded {len(m.px)} instruments, {len(m.dates)} sessions {m.dates[0]}..{m.dates[-1]}; GOLDBEES {m.gold}; "
          f"{len(m.months)} month-end universes (median {sizes[len(sizes) // 2]})  ({time.time() - t0:.0f}s)",
          flush=True)
    if a.smoke:
        r = simulate(m, A1, "selection", 500_000.0)
        print(f"smoke A1 selection: CAGR {pct(r['cagr_after_tax'])} DD {pct(r['max_dd'])} trades {r['trades']} "
              f"({time.time() - t0:.0f}s)")
        return 0

    runs: list[dict] = []
    for prm in VARIANTS:
        for period in PERIODS:
            for capital in CAPITALS:
                runs.append(simulate(m, prm, period, capital))
            for cm in (1.5, 2.0):
                runs.append(simulate(m, prm, period, 500_000.0, cm))
        print(f"  {prm.name} done ({time.time() - t0:.0f}s)", flush=True)
    neigh = [simulate(m, prm, "selection", 500_000.0) for prm in NEIGHBOURS]

    def get(v: str, p: str, c: float = 500_000.0, cm: float = 1.0) -> dict:
        return next(r for r in runs if r["variant"] == v and r["period"] == p and r["capital"] == c
                    and r["cost_mult"] == cm)

    family = [get(v.name, "selection") for v in VARIANTS] + neigh
    pbo = rstats.combinatorial_purged_cv([blocks(r["monthly_rets"]) for r in family], n_test_groups=5,
                                         embargo_groups=1)
    b0sel = next(r for r in b0 if r["stitch"] and r["from"] == "2009-01-01")
    verdicts = {}
    for name in ("A1", "B1"):
        sel = get(name, "selection")
        dsr = rstats.deflated_sharpe(sel["monthly_rets"], trials=TRIALS)
        mc = mc_p95_dd(sel["daily_rets"])
        verdicts[name] = {"dsr": dsr, "mc": mc, "gates": gates_for(name, get, b0sel, dsr, pbo, mc)}

    print("=" * 118)
    print("SMV-1 / TSR-1  research only  after costs and tax  NIFTY = price index")
    print("=" * 118)
    print(f"{'variant':10s} {'period':11s} {'capital':>9s} {'cost':>4s} {'CAGR':>8s} {'NIFTY':>8s} {'maxDD':>8s} "
          f"{'MAR':>6s} {'trades':>6s} {'win%':>5s} {'fees':>9s} {'tax':>10s} {'ETF':>4s} {'B0b CAGR':>8s} "
          f"{'B0b DD':>8s}")
    for r in runs + neigh:
        print(f"{r['variant']:10s} {r['period']:11s} {r['capital']:>9,.0f} {r['cost_mult']:>4.1f} "
              f"{pct(r['cagr_after_tax'])} {pct(r['nifty_cagr'])} {pct(r['max_dd'])} {(r['mar'] or 0):6.2f} "
              f"{r['trades']:6d} {r['win_pct']:5.1f} {r['fees']:>9,.0f} {r['tax']:>10,.0f} {r['etf_trades']:4d} "
              f"{pct(r['b0basis_cagr'])} {pct(r['b0basis_dd'])}")
    print("-" * 118)
    print(f"PBO {pbo.get('pbo')} over {len(family)} trials, {pbo.get('n_splits')} splits")
    for name, v in verdicts.items():
        sel, val = get(name, "selection"), get(name, "validation")
        print(f"{name}: sub-periods " + "; ".join(f"{k} {pct(x).strip()} vs {pct(y).strip()}"
                                                  for k, (x, y) in {**sel["subperiods"], **val["subperiods"]}.items()))
        print(f"{name}: DSR {v['dsr'].get('dsr')} (trials {TRIALS}); MC p95 DD {pct(v['mc'])}; "
              f"Feb-Jun 2020 DD {pct(val['dd_feb_jun_2020'])}")
        for gname, ok, detail in v["gates"]:
            print(f"   [{'x' if ok else ' '}] {gname:28s} {detail}")
        passed = sum(ok for _n, ok, _d in v["gates"])
        print(f"   => {name} {'PASS' if passed == len(v['gates']) else 'FAIL'} ({passed}/{len(v['gates'])})")
    print("=" * 118, flush=True)
    for r in runs + neigh:
        r.pop("daily_rets", None)
    Path(a.out).write_text(json.dumps({"b0": b0, "runs": runs, "neighbours": neigh, "pbo": pbo,
                                       "verdicts": verdicts}, indent=1, default=str))
    print(f"wrote {a.out} ({time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
