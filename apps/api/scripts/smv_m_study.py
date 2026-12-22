"""Candidate C (SMV-M): monthly vol-scaled momentum with a weekly gold/liquid switch. RESEARCH ONLY.

Rules, periods and gates: docs/research/smv-m-prereg-2026-12-22.md (committed before this file).
Reads the nse-bhavcopy-19y Parquet lake through DuckDB, read-only; no database, no broker, no
orders. Reuses alpha_discovery_19y's loaders (corporate-action back-adjustment), delivery charges
and tax code unchanged.

    python scripts/smv_m_study.py --parquet-dir /app/parquet_lake \
        --nifty-json /app/research_events/NIFTY_day.json --out /out/smv_m.json
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import random
import sys
from array import array
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alpha_discovery_19y as A  # noqa: E402

from app.services import research_statistics as rstats  # noqa: E402
from app.services.sectors import SECTORS  # noqa: E402

PERIODS = {
    "selection": (date(2009, 1, 1), date(2019, 12, 31)),
    "validation": (date(2020, 1, 1), date(2025, 6, 30)),
    "report": (date(2025, 7, 1), date(2026, 11, 30)),
}
DATA_END = date(2026, 11, 30)
UNIVERSE_SIZE = 500
MIN_MEDIAN_VALUE = 5e7  # Rs 5 crore
MIN_RAW_CLOSE = 50.0
SLIP_TOP = 0.0010
SLIP_REST = 0.0020
SLIP_ETF = 0.0005
LIQ_YIELD = 0.06
SUBPERIODS = ((2009, 2012), (2013, 2016), (2017, 2019))
TRIALS = 10
SEED = 20261222


@dataclass(frozen=True)
class Params:
    name: str
    switch: bool = True
    top_n: int = 15
    hold_rank: int = 45
    vol_target: float = 0.18
    max_per_sector: int = 3
    n_min: int = 5


C1 = Params("C1")
C2 = Params("C2", switch=False)
NEIGHBOURS = (
    Params("C1_top12", top_n=12), Params("C1_top18", top_n=18),
    Params("C1_hold30", hold_rank=30), Params("C1_hold60", hold_rank=60),
    Params("C1_vol15", vol_target=0.15), Params("C1_vol21", vol_target=0.21),
)


# --------------------------------------------------------------------------- pure rules


def target_count(top_n: int, vol_target: float, vol21: float, vol63: float, n_min: int = 5) -> int:
    vol = max(vol21, vol63)
    if vol <= 0:
        return top_n
    return max(n_min, min(top_n, round(top_n * vol_target / vol)))


def calendar_flags(dates: list[date]) -> tuple[set[int], set[int]]:
    """(month-end indices, week-end indices): the last session of each calendar month / ISO week."""
    month_end, week_end = set(), set()
    for i, d in enumerate(dates):
        nxt = dates[i + 1] if i + 1 < len(dates) else None
        if nxt is None or (nxt.year, nxt.month) != (d.year, d.month):
            month_end.add(i)
        if nxt is None or nxt.isocalendar()[:2] != d.isocalendar()[:2]:
            week_end.add(i)
    return month_end, week_end


class Series:
    """Adjusted closes with prefix sums: SMA, volatility and returns in O(1)."""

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
        var = (s2 - s1 * s1 / n) / (n - 1)
        return math.sqrt(max(var, 0.0) * 252.0)

    def score(self, i: int) -> float | None:
        """mean(r63, r126, r252), each skipping the last 21 sessions, divided by 252-session volatility."""
        if i < 252:
            return None
        ac = self.ac
        base = ac[i - 21]
        rets = [base / ac[i - n] - 1.0 for n in (63, 126, 252) if ac[i - n] > 0]
        vol = self.vol(i, 252)
        if len(rets) < 3 or not vol or vol < 1e-4:
            return None
        return (sum(rets) / 3.0) / vol

    def passes_filters(self, i: int) -> bool:
        if i < 252:
            return False
        ac = self.ac
        sma200 = self.sma(i, 200)
        return (sma200 is not None and ac[i] > sma200 and ac[i] >= 0.75 * max(ac[i - 251 : i + 1])
                and ac[i - 252] > 0 and ac[i] / ac[i - 252] - 1.0 >= 0.10)

    def above_sma200(self, i: int) -> bool:
        sma200 = self.sma(i, 200)
        return sma200 is not None and self.ac[i] > sma200


class Switch:
    """OFF when NIFTY < 40-week SMA and breadth < 40%; back ON after 2 week-end closes above the SMA."""

    def __init__(self) -> None:
        self.on = True
        self.above_streak = 0

    def update(self, nifty_close: float, sma40: float, breadth: float) -> str | None:
        if self.on:
            if nifty_close < sma40 and breadth < 0.40:
                self.on = False
                self.above_streak = 0
                return "OFF"
            return None
        self.above_streak = self.above_streak + 1 if nifty_close > sma40 else 0
        if self.above_streak >= 2:
            self.on = True
            self.above_streak = 0
            return "ON"
        return None


def sector_of(symbol: str) -> str:
    return SECTORS.get(symbol.upper(), f"UNMAPPED_{symbol.upper()}")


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


# --------------------------------------------------------------------------- instrument identity


def stitch(runs: dict[tuple[str, str], tuple[str, str]], gap_days: int = 15) -> dict[tuple[str, str], str]:
    """Join (symbol, ISIN) runs into instruments (prereg amendment 1).

    ``runs`` maps (symbol, isin) -> (first session, last session) as ISO dates. Runs share an
    instrument when they share a non-empty ISIN, or when the same symbol continues within
    ``gap_days`` calendar days after the previous run ends without overlapping it. The key is
    the instrument's latest non-empty ISIN, else ``SYM:<symbol>``.
    """
    keys = list(runs)
    parent = list(range(len(keys)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_isin: dict[str, int] = {}
    by_symbol: dict[str, list[int]] = defaultdict(list)
    for i, (sym, isin) in enumerate(keys):
        if isin:
            if isin in by_isin:
                union(by_isin[isin], i)
            else:
                by_isin[isin] = i
        by_symbol[sym].append(i)
    for idxs in by_symbol.values():
        idxs.sort(key=lambda i: runs[keys[i]][0])
        for a, b in zip(idxs, idxs[1:], strict=False):
            gap = (date.fromisoformat(runs[keys[b]][0]) - date.fromisoformat(runs[keys[a]][1])).days
            if 0 < gap <= gap_days:
                union(a, b)
    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(len(keys)):
        groups[find(i)].append(i)
    out = {}
    for members in groups.values():
        latest = sorted(members, key=lambda i: runs[keys[i]][1])
        named = [i for i in latest if keys[i][1]]
        name = keys[named[-1]][1] if named else f"SYM:{keys[latest[-1]][0]}"
        for i in members:
            out[keys[i]] = name
    return out


class StitchedEngine:
    """The lake engine, with bhavcopy rows re-keyed to stitched instruments before the loader sees them."""

    def __init__(self, engine) -> None:  # noqa: ANN001
        self._e = engine
        self.root = engine.root
        self.joined = 0

    def __getattr__(self, name: str):  # noqa: ANN204
        return getattr(self._e, name)

    def query_bhavcopy(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
        rows = self._e.query_bhavcopy(*args, **kwargs)
        runs: dict[tuple[str, str], list[str]] = {}
        for r in rows:
            k = (r[1], r[2] or "")
            span = runs.get(k)
            if span is None:
                runs[k] = [r[0], r[0]]
            elif r[0] > span[1]:
                span[1] = r[0]
        mapping = stitch({k: (v[0], v[1]) for k, v in runs.items()})
        self.joined = len(runs) - len(set(mapping.values()))
        best: dict[tuple[str, str], tuple] = {}
        for r in rows:
            key = mapping[(r[1], r[2] or "")]
            row = (r[0], r[1], key, *r[3:])
            seen = best.get((r[0], key))
            if seen is None or (row[8] or 0) > (seen[8] or 0):
                best[(r[0], key)] = row
        del rows
        return sorted(best.values(), key=lambda x: (x[0], x[2]))


# --------------------------------------------------------------------------- market


@dataclass
class Ranked:
    order: list[str]  # universe keys by score, best first
    rank: dict[str, int]
    score: dict[str, float]
    passes: dict[str, bool]
    above200: dict[str, bool]


@dataclass
class Market:
    dates: list[date]
    px: dict[str, A.StockPx]
    series: dict[str, Series]
    nclose: list[float]
    month_end: set[int]
    week_end: set[int]
    universe: dict[int, dict[str, int]] = field(default_factory=dict)  # month-end -> key -> liquidity rank
    ranked: dict[int, Ranked] = field(default_factory=dict)
    gold: str = ""

    def idx(self, key: str, t: int) -> int | None:
        return self.px[key].last_on_or_before(t)

    def build_universe(self, t: int) -> dict[str, int]:
        cands = []
        for key, p in self.px.items():
            if key.startswith("INF"):
                continue
            i = p.at(t)
            if i is None or i < 252 or p.c[i] < MIN_RAW_CLOSE:
                continue
            if i - bisect.bisect_left(p.di, t - 251) + 1 < 230:
                continue
            vals = sorted(p.v[i - 125 : i + 1])
            med = 0.5 * (vals[62] + vals[63])
            if med >= MIN_MEDIAN_VALUE:
                cands.append((-med, key))
        cands.sort()
        return {key: r for r, (_m, key) in enumerate(cands[:UNIVERSE_SIZE], start=1)}

    def rank_at(self, t: int, members: dict[str, int]) -> Ranked:
        score, passes, above = {}, {}, {}
        for key in members:
            i = self.idx(key, t)
            if i is None:
                continue
            s = self.series[key].score(i)
            if s is None:
                continue
            score[key] = s
            passes[key] = self.series[key].passes_filters(i)
            above[key] = self.series[key].above_sma200(i)
        order = sorted(score, key=lambda k: (-score[k], k))
        return Ranked(order, {k: r for r, k in enumerate(order, start=1)}, score, passes, above)

    def last_universe(self, t: int) -> tuple[int, dict[str, int]]:
        ends = [m for m in self.universe if m <= t]
        m = max(ends)
        return m, self.universe[m]

    def breadth(self, t: int) -> float:
        _m, members = self.last_universe(t)
        n = above = 0
        for key in members:
            i = self.idx(key, t)
            if i is None or self.series[key].sma(i, 200) is None:
                continue
            n += 1
            above += self.series[key].above_sma200(i)
        return above / n if n else 0.5

    def nifty_vol(self, t: int, n: int) -> float:
        rets = [self.nclose[k] / self.nclose[k - 1] - 1.0 for k in range(t - n + 1, t + 1) if self.nclose[k - 1] > 0]
        if len(rets) < 2:
            return 0.0
        mu = sum(rets) / len(rets)
        return math.sqrt(sum((r - mu) ** 2 for r in rets) / (len(rets) - 1) * 252.0)

    def sma40w(self, t: int) -> float | None:
        weeks = sorted(w for w in self.week_end if w <= t)[-40:]
        if len(weeks) < 40:
            return None
        return sum(self.nclose[w] for w in weeks) / 40.0


def load_market(parquet_dir: Path, nifty_json: Path, data_dir: Path) -> Market:
    with A.DuckDBResearchEngine(parquet_dir, memory_limit="3GB", threads=4) as raw_engine:
        engine = StitchedEngine(raw_engine)
        dates, px = A.load_19y_market(engine, DATA_END)
        nifty_by_day, _ = A.load_nifty_19y(nifty_json, engine, data_dir, DATA_END)
    print(f"instrument stitching: {engine.joined} (symbol, ISIN) runs joined into longer histories", flush=True)
    nd = sorted(nifty_by_day)
    nclose = []
    for d in dates:
        k = bisect.bisect_right(nd, d) - 1
        nclose.append(nifty_by_day[nd[k]][1] if k >= 0 else 0.0)
    month_end, week_end = calendar_flags(dates)
    series = {key: Series(p.ac) for key, p in px.items()}
    golds = [k for k, p in px.items() if p.symbol == "GOLDBEES"]
    liq = [k for k, p in px.items() if p.symbol == "LIQUIDBEES"]
    if not golds or not liq:
        raise SystemExit("GOLDBEES or LIQUIDBEES missing from the lake: stopping, as pre-registered")
    gold = max(golds, key=lambda k: len(px[k].di))
    if dates[px[gold].di[0]] > date(2008, 1, 31):
        raise SystemExit(f"GOLDBEES starts {dates[px[gold].di[0]]}, not 2008: stopping, as pre-registered")
    m = Market(dates, px, series, nclose, month_end, week_end, gold=gold)
    first = bisect.bisect_left(dates, date(2008, 12, 1))
    for t in sorted(month_end):
        if t >= first:
            m.universe[t] = m.build_universe(t)
            m.ranked[t] = m.rank_at(t, m.universe[t])
    return m


# --------------------------------------------------------------------------- book


@dataclass
class Lot:
    units: float
    basis: float
    bought: date


@dataclass
class Book:
    cash: float
    cm: float
    lots: dict[str, list[Lot]] = field(default_factory=dict)
    etf: str | None = None  # "GOLD" or "LIQ"
    etf_lots: list[Lot] = field(default_factory=list)
    liq_value: float = 0.0
    realized: dict[int, list[float]] = field(default_factory=dict)
    fees: float = 0.0
    tax: float = 0.0
    trades: list[float] = field(default_factory=list)
    etf_switches: int = 0

    def _realize(self, when: date, lots: list[Lot], units: float, proceeds: float, record: bool) -> list[Lot]:
        bucket = self.realized.setdefault(A.fy_of(when), [0.0, 0.0])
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
        if record:
            self.trades.append(gain_sum)
        return keep

    def buy(self, key: str, budget: float, raw: float, adj: float, slip: float, when: date) -> None:
        if budget <= 0 or raw <= 0 or adj <= 0:
            return
        fill = raw * (1 + slip * self.cm)
        est = A.delivery_leg_charges(budget, is_buy=True) * self.cm
        shares = int((min(budget, self.cash) - est) // fill)
        if shares <= 0:
            return
        gross = shares * fill
        ch = A.delivery_leg_charges(gross, is_buy=True) * self.cm
        if gross + ch > self.cash:
            return
        self.cash -= gross + ch
        self.fees += ch
        units = gross / (adj * (1 + slip * self.cm))
        self.lots.setdefault(key, []).append(Lot(units, gross + ch, when))

    def sell(self, key: str, frac: float, adj: float, slip: float, when: date, record: bool = True) -> None:
        lots = self.lots.get(key)
        if not lots or frac <= 0:
            return
        total = sum(lt.units for lt in lots)
        units = total if frac >= 0.999 else total * frac
        gross = units * adj * (1 - slip * self.cm)
        ch = A.delivery_leg_charges(gross, is_buy=False) * self.cm
        proceeds = gross - ch
        self.cash += proceeds
        self.fees += ch
        keep = self._realize(when, lots, units, proceeds, record)
        if keep and frac < 0.999:
            self.lots[key] = keep
        else:
            self.lots.pop(key, None)

    def buy_etf(self, kind: str, raw: float, adj: float, when: date) -> None:
        budget = self.cash
        if budget <= 100:
            return
        self.etf_switches += 1
        if kind == "LIQ":
            ch = A.delivery_leg_charges(budget, is_buy=True) * self.cm
            value = (budget - ch) * (1 - SLIP_ETF * self.cm)
            self.cash -= budget
            self.fees += ch
            self.liq_value = value
            self.etf_lots = [Lot(value, budget, when)]
        else:
            if raw <= 0 or adj <= 0:
                return
            fill = raw * (1 + SLIP_ETF * self.cm)
            est = A.delivery_leg_charges(budget, is_buy=True) * self.cm
            n = int((budget - est) // fill)
            if n <= 0:
                return
            gross = n * fill
            ch = A.delivery_leg_charges(gross, is_buy=True) * self.cm
            self.cash -= gross + ch
            self.fees += ch
            self.etf_lots = [Lot(gross / (adj * (1 + SLIP_ETF * self.cm)), gross + ch, when)]
        self.etf = kind

    def sell_etf(self, adj: float, when: date, frac: float = 1.0) -> None:
        if not self.etf or not self.etf_lots:
            return
        total = sum(lt.units for lt in self.etf_lots)
        units = total * min(frac, 1.0)
        value = (self.liq_value * units / total) if self.etf == "LIQ" else units * adj
        gross = value * (1 - SLIP_ETF * self.cm)
        ch = A.delivery_leg_charges(gross, is_buy=False) * self.cm
        proceeds = gross - ch
        self.cash += proceeds
        self.fees += ch
        keep = self._realize(when, self.etf_lots, units, proceeds, record=False)
        if frac >= 0.999 or not keep:
            self.etf, self.etf_lots, self.liq_value = None, [], 0.0
        else:
            self.etf_lots = keep
            if self.etf == "LIQ":
                self.liq_value *= 1 - frac

    def nav(self, m: Market, t: int) -> float:
        eq = 0.0
        for key, lots in self.lots.items():
            k = m.idx(key, t)
            if k is not None:
                eq += sum(lt.units for lt in lots) * m.px[key].ac[k]
        etf = 0.0
        if self.etf == "LIQ":
            etf = self.liq_value
        elif self.etf == "GOLD":
            k = m.idx(m.gold, t)
            etf = sum(lt.units for lt in self.etf_lots) * m.px[m.gold].ac[k] if k is not None else 0.0
        return self.cash + eq + etf


# --------------------------------------------------------------------------- simulation


def slip_for(m: Market, key: str, t: int) -> float:
    _me, members = m.last_universe(t)
    return SLIP_TOP if members.get(key, 10_000) <= 200 else SLIP_REST


def exec_price(m: Market, key: str, t: int) -> tuple[float, float] | None:
    """(raw open, adjusted open) at session t; None when the share has no bar that day."""
    p = m.px[key]
    k = p.at(t)
    return (p.o[k], p.ao[k]) if k is not None else None


def gold_px(m: Market, t: int) -> tuple[float, float]:
    """GOLDBEES (raw, adjusted) at today's open, or its last close when it has no bar today."""
    px = exec_price(m, m.gold, t)
    if px:
        return px
    k = m.idx(m.gold, t)
    p = m.px[m.gold]
    return (p.c[k], p.ac[k]) if k is not None else (0.0, 0.0)


def sell_key(book: Book, m: Market, key: str, t: int, frac: float = 1.0) -> None:
    px = exec_price(m, key, t)
    if px is None:  # suspended or delisted: the last close on or before
        k = m.idx(key, t)
        if k is None:
            return
        adj = m.px[key].ac[k]
    else:
        adj = px[1]
    book.sell(key, frac, adj, slip_for(m, key, t), m.dates[t])


def simulate(m: Market, prm: Params, period: str, capital: float, cm: float = 1.0) -> dict:
    start, end = PERIODS[period]
    s = bisect.bisect_left(m.dates, start)
    e = bisect.bisect_right(m.dates, end) - 1
    book = Book(cash=capital, cm=cm)
    switch = Switch()
    pending: list[tuple] = []
    navs: list[tuple[date, float]] = []
    prev_fy = None
    off_weeks = 0
    for t in range(s, e + 1):
        d = m.dates[t]
        if t > s and book.etf == "LIQ":
            book.liq_value *= 1 + LIQ_YIELD * (d - m.dates[t - 1]).days / 365.0
        # 1. orders from yesterday's close, at today's open: sells first, then buys
        for act in pending:
            kind = act[0]
            if kind == "sell":
                sell_key(book, m, act[1], t)
            elif kind == "to_etf":
                for key in list(book.lots):
                    sell_key(book, m, key, t)
                if book.etf and book.etf != act[1]:
                    book.sell_etf(gold_px(m, t)[1], d)
                if book.etf != act[1]:
                    gp = gold_px(m, t)
                    book.buy_etf(act[1], gp[0], gp[1], d)
            elif kind == "from_etf":
                book.sell_etf(gold_px(m, t)[1], d)
        for act in pending:
            if act[0] == "buy":
                _k, key, slot = act
                px = exec_price(m, key, t)
                if px and key not in book.lots:
                    book.buy(key, min(slot, book.cash), px[0], px[1], slip_for(m, key, t), d)
        pending = []
        # 2. last financial year's tax, at the first open of a new one
        fy = A.fy_of(d)
        if prev_fy is not None and fy > prev_fy:
            st, lt = book.realized.pop(prev_fy, [0.0, 0.0])
            due = A.fy_tax(st, lt)
            if due > 0:
                book.tax += due
                if book.cash < due and book.etf:
                    total = book.nav(m, t) - book.cash
                    book.sell_etf(gold_px(m, t)[1], d, frac=min(1.0, (due - book.cash) * 1.03 / max(total, 1)))
                if book.cash < due and book.lots:
                    eq = book.nav(m, t) - book.cash
                    frac = min(1.0, (due - book.cash) * 1.03 / max(eq, 1.0))
                    for key in list(book.lots):
                        sell_key(book, m, key, t, frac)
                book.cash -= due
        prev_fy = fy
        navs.append((d, book.nav(m, t)))
        if t == e:
            break
        # 3. signals on today's close
        is_week, is_month = t in m.week_end, t in m.month_end
        if prm.switch and is_week:
            sma40 = m.sma40w(t)
            event = switch.update(m.nclose[t], sma40, m.breadth(t)) if sma40 else None
            if event == "OFF":
                pending.append(("to_etf", gold_or_liquid(m, t)))
                off_weeks = 0
                continue
            if event == "ON":
                pending.append(("from_etf",))
                pending += build_orders(book, m, prm, t, m.rank_at(t, m.last_universe(t)[1]), rebuild=True)
                continue
            if not switch.on:
                off_weeks += 1
                want = gold_or_liquid(m, t)
                if want != book.etf:
                    pending.append(("to_etf", want))
                continue
        if not switch.on:
            continue
        if is_month and t in m.ranked:
            pending += build_orders(book, m, prm, t, m.ranked[t], rebuild=False)
        elif is_week and book.lots:
            pending += trim_orders(book, m, prm, t)
    # final: liquidate at the last close, pay the tax due
    last = m.dates[e]
    for key in list(book.lots):
        k = m.idx(key, e)
        if k is not None:
            book.sell(key, 1.0, m.px[key].ac[k], slip_for(m, key, e), last)
    if book.etf:
        k = m.idx(m.gold, e)
        book.sell_etf(m.px[m.gold].ac[k] if k is not None else 0.0, last)
    due = sum(A.fy_tax(st, lt) for st, lt in book.realized.values())
    book.tax += due
    final = book.cash - due
    return summarise(m, prm, period, capital, cm, navs, final, book, s, e)


def gold_or_liquid(m: Market, t: int) -> str:
    k = m.idx(m.gold, t)
    return "GOLD" if k is not None and m.series[m.gold].above_sma200(k) else "LIQ"


def n_star(m: Market, prm: Params, t: int) -> int:
    return target_count(prm.top_n, prm.vol_target, m.nifty_vol(t, 21), m.nifty_vol(t, 63), prm.n_min)


def trim_orders(book: Book, m: Market, prm: Params, t: int, keep: list[str] | None = None) -> list[tuple]:
    held = keep if keep is not None else list(book.lots)
    target = n_star(m, prm, t)
    if len(held) < target + 2:
        return []
    scores = {}
    for key in held:
        k = m.idx(key, t)
        scores[key] = m.series[key].score(k) if k is not None else None
    ordered = sorted(held, key=lambda key: (scores[key] is not None, scores[key] or 0.0))
    return [("sell", key) for key in ordered[: len(held) - target]]


def build_orders(book: Book, m: Market, prm: Params, t: int, ranked: Ranked, *, rebuild: bool) -> list[tuple]:
    orders = []
    held = list(book.lots)
    keep = []
    for key in held:
        r = ranked.rank.get(key)
        if rebuild or r is None or r > prm.hold_rank or not ranked.above200.get(key, False):
            orders.append(("sell", key))
        else:
            keep.append(key)
    trims = trim_orders(book, m, prm, t, keep)
    orders += trims
    keep = [k for k in keep if ("sell", k) not in trims]
    target = n_star(m, prm, t)
    sectors = defaultdict(int)
    for key in keep:
        sectors[sector_of(m.px[key].symbol)] += 1
    slot = book.nav(m, t) / prm.top_n
    count = len(keep)
    for key in ranked.order:
        if count >= target:
            break
        if key in keep or not ranked.passes.get(key):
            continue
        sec = sector_of(m.px[key].symbol)
        if not sec.startswith("UNMAPPED_") and sectors[sec] >= prm.max_per_sector:
            continue
        sectors[sec] += 1
        orders.append(("buy", key, slot))
        count += 1
    return orders


def summarise(m: Market, prm: Params, period: str, capital: float, cm: float, navs, final: float, book: Book,
              s: int, e: int) -> dict:
    d0, d1 = m.dates[s], m.dates[e]
    days = (d1 - d0).days
    values = [v for _d, v in navs]
    n0 = m.nclose[s - 1] if s > 0 else m.nclose[s]
    nifty_cagr = cagr(n0, m.nclose[e], days)
    month_navs = [v for (d, v), t in zip(navs, range(s, e + 1), strict=True) if t in m.month_end]
    month_rets = [b / a - 1.0 for a, b in zip([capital, *month_navs], month_navs, strict=False) if a > 0]
    daily_rets = [b / a - 1.0 for a, b in zip(values, values[1:], strict=False) if a > 0]
    out = {
        "variant": prm.name, "period": period, "capital": capital, "cost_mult": cm,
        "from": d0.isoformat(), "to": d1.isoformat(),
        "cagr_after_tax": cagr(capital, final, days), "nifty_cagr": nifty_cagr,
        "max_dd": max_drawdown(values), "final": final,
        "trades": len(book.trades), "win_pct": 100.0 * sum(g > 0 for g in book.trades) / max(1, len(book.trades)),
        "fees": book.fees, "tax": book.tax, "etf_switches": book.etf_switches,
        "monthly_rets": month_rets, "daily_rets": daily_rets,
    }
    out["mar"] = out["cagr_after_tax"] / abs(out["max_dd"]) if out["max_dd"] < 0 else None
    by_year = defaultdict(list)
    for (d, v), t in zip(navs, range(s, e + 1), strict=True):
        by_year[d.year].append((t, v))
    out["year_dd"] = {y: max_drawdown([v for _t, v in rows]) for y, rows in by_year.items()}
    subs = {}
    for y0, y1 in SUBPERIODS:
        rows = [(t, v) for (d, v), t in zip(navs, range(s, e + 1), strict=True) if y0 <= d.year <= y1]
        if len(rows) > 20:
            (ta, va), (tb, vb) = rows[0], rows[-1]
            dd = (m.dates[tb] - m.dates[ta]).days
            subs[f"{y0}-{y1 % 100:02d}"] = (cagr(va, vb, dd), cagr(m.nclose[ta], m.nclose[tb], dd))
    out["subperiods"] = subs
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


# --------------------------------------------------------------------------- report


def pct(x: float | None) -> str:
    return "   n/a" if x is None else f"{100 * x:6.2f}%"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet-dir", default="/app/parquet_lake")
    ap.add_argument("--nifty-json", default="/app/research_events/NIFTY_day.json")
    ap.add_argument("--data-dir", default="/app/research_data")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)

    m = load_market(Path(a.parquet_dir), Path(a.nifty_json), Path(a.data_dir))
    print(f"loaded {len(m.px)} instruments, {len(m.dates)} sessions {m.dates[0]}..{m.dates[-1]}; "
          f"GOLDBEES {m.gold}; month-end universes {len(m.universe)} "
          f"(median size {sorted(len(u) for u in m.universe.values())[len(m.universe) // 2]})", flush=True)

    runs: list[dict] = []
    for prm in (C1, C2):
        for period in PERIODS:
            for capital in (500_000.0, 200_000.0, 50_000.0):
                runs.append(simulate(m, prm, period, capital))
            for cm in (1.5, 2.0):
                runs.append(simulate(m, prm, period, 500_000.0, cm))
    family = [next(r for r in runs if r["variant"] == v and r["period"] == "selection" and r["capital"] == 500_000
                   and r["cost_mult"] == 1.0) for v in ("C1", "C2")]
    family += [simulate(m, prm, "selection", 500_000.0) for prm in NEIGHBOURS]

    def get(v, p, c=500_000.0, cm=1.0):
        return next(r for r in runs if r["variant"] == v and r["period"] == p and r["capital"] == c
                    and r["cost_mult"] == cm)

    sel, val = get("C1", "selection"), get("C1", "validation")
    dsr = rstats.deflated_sharpe(sel["monthly_rets"], trials=TRIALS)
    pbo = rstats.combinatorial_purged_cv([blocks(r["monthly_rets"]) for r in family], n_test_groups=5,
                                         embargo_groups=1)
    mc = mc_p95_dd(sel["daily_rets"])
    dd2020 = val["year_dd"].get(2020, 0.0)
    gates = [
        ("1 sel CAGR >= NIFTY+4", sel["cagr_after_tax"] >= sel["nifty_cagr"] + 0.04),
        ("2 sel CAGR >= 14%", sel["cagr_after_tax"] >= 0.14),
        ("3 sel DD <= 20%", sel["max_dd"] >= -0.20),
        ("4 sel MAR >= 0.8", (sel["mar"] or 0) >= 0.8),
        ("5 2020 DD <= 20%", dd2020 >= -0.20),
        ("6 beat NIFTY each sub-period", bool(sel["subperiods"]) and all(a > b for a, b in sel["subperiods"].values())),
        ("7 MC p95 DD <= 25%", mc >= -0.25),
        ("8 DSR >= 0.90", (dsr.get("dsr") or 0) >= 0.90),
        ("9 PBO < 0.35", pbo.get("available") and pbo["pbo"] < 0.35),
        ("10 val CAGR > NIFTY", val["cagr_after_tax"] > val["nifty_cagr"]),
        ("11 val CAGR >= 60% of sel", val["cagr_after_tax"] >= 0.6 * sel["cagr_after_tax"]),
        ("12 val DD <= 22%", val["max_dd"] >= -0.22),
    ]

    print("=" * 112)
    print("CANDIDATE C (SMV-M)  research only  after costs and tax  NIFTY = price index")
    print("=" * 112)
    print(f"{'variant':8s} {'period':11s} {'capital':>9s} {'cost':>5s} {'CAGR':>8s} {'NIFTY':>8s} {'maxDD':>8s} "
          f"{'MAR':>6s} {'trades':>7s} {'win%':>6s} {'fees':>10s} {'tax':>10s} {'ETF sw':>6s}")
    for r in runs + family[2:]:
        print(f"{r['variant']:8s} {r['period']:11s} {r['capital']:>9,.0f} {r['cost_mult']:>5.1f} "
              f"{pct(r['cagr_after_tax'])} {pct(r['nifty_cagr'])} {pct(r['max_dd'])} "
              f"{(r['mar'] or 0):6.2f} {r['trades']:7d} {r['win_pct']:6.1f} {r['fees']:>10,.0f} {r['tax']:>10,.0f} "
              f"{r['etf_switches']:6d}")
    print("-" * 112)
    print("C1 selection sub-periods (strategy vs NIFTY): " + "; ".join(
        f"{k} {pct(a)} vs {pct(b)}" for k, (a, b) in sel["subperiods"].items()))
    print(f"C1 2020 DD {pct(dd2020)}; MC p95 DD {pct(mc)}; DSR {dsr.get('dsr')} (Sharpe {dsr.get('sharpe')}/month, "
          f"threshold {dsr.get('threshold')}, trials {TRIALS}); PBO {pbo.get('pbo')} over {len(family)} variants, "
          f"{pbo.get('n_splits')} splits")
    print("C1 year DD (selection): " + ", ".join(f"{y}:{pct(v).strip()}" for y, v in sorted(sel["year_dd"].items())))
    print("Gates (C1, Rs 5L): " + "  ".join(f"[{'x' if ok else ' '}] {name}" for name, ok in gates))
    print(f"=> {'PASS' if all(ok for _n, ok in gates) else 'FAIL'}")
    print("=" * 112)
    for r in runs + family:
        r.pop("daily_rets", None)
    Path(a.out).write_text(json.dumps({"runs": runs, "neighbours": family[2:], "dsr": dsr, "pbo": pbo,
                                       "mc_p95_dd": mc, "gates": gates}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
