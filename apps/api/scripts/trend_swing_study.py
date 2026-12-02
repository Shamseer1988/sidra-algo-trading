"""Trend-following swing desk S2/S3: three long-only portfolio candidates on survivorship-free NSE data.

RESEARCH ONLY. Reads NSE cash bhavcopies (every share, delisted ones included) and the
NIFTY 50 daily file, simulates a Rs 10 lakh portfolio day by day with delivery costs and
capital-gains tax, and prints a report (and a JSON file for the S5 report). Imports
nothing from the application, touches no database and cannot place an order.
Rules and pass criteria: docs/research/trend-swing-prereg-2026-12-03.md (and its
amendments).

    python -I trend_swing_study.py --cm-dir /cm --nifty NIFTY_day.json --json out.json
"""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
import os
import random
import statistics
import sys
from array import array
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pro_swing_study as ps  # noqa: E402

SEL_START, SEL_END = date(2010, 1, 1), date(2025, 6, 30)
CANDIDATES = ("T1_52W_BREAKOUT", "T2_RS_LEADERS", "T3_VCP_BREAKOUT", "T4_MOM_TREND")
CI_LEVEL = 1 - 0.05 / 4  # Bonferroni over four candidates (amendment A2)
# S3b (amendment A3): drawdown-controlled versions of T2 and T4, designed after S3 was seen.
S3B = ("T2B_RS_BREADTH", "T4B_MOM_BREADTH")
ALL_CANDIDATES = CANDIDATES + S3B
BASE = {"T2B_RS_BREADTH": "T2_RS_LEADERS", "T4B_MOM_BREADTH": "T4_MOM_TREND"}
S3B_CI_LEVEL = 1 - 0.05 / 2  # Bonferroni over the two S3b candidates
B_UNIVERSE_N = 200  # S3b trades only the 200 most liquid shares
BREADTH_MIN = 0.5  # S3b: new entries only while more than half the top 500 close above their SMA200
T4_TOP = 20


def base(cand: str) -> str:
    """The rule family a candidate uses for signals and exits (S3b variants reuse T2/T4)."""
    return BASE.get(cand, cand)


def ci_level(cand: str) -> float:
    return S3B_CI_LEVEL if cand in S3B else CI_LEVEL


SUBPERIODS = ((2010, 2014, "2010-14"), (2015, 2019, "2015-19"), (2020, 2025, "2020-Jun25"))

CAPITAL = 1_000_000.0
RISK, CAP, MAX_POS, MAX_NEW, COOLDOWN = 0.01, 0.10, 12, 3, 5
UNIVERSE_N, LIQUID_N, MIN_PRICE, MIN_HISTORY = 500, 200, 50.0, 252
SLIP_LIQUID, SLIP_REST = 0.0005, 0.0015
INDEX_COST = 0.0005
STCG, LTCG, LTCG_EXEMPT = 0.20, 0.125, 125_000.0
MTF_RATE = 0.12
N_CONTROL_SEEDS = 20
SEED = 20261203


# ---------------------------------------------------------------- costs and tax


def leg_charges(value: float, is_buy: bool) -> float:
    """One delivery order in rupees: brokerage Rs 20, STT 0.1%, exchange, SEBI, GST, stamp on buys, DP on sells."""
    if value <= 0:
        return 0.0
    brokerage = 20.0
    stt = value * 0.001
    exchange = value * (0.00297 + 0.0001) / 100
    sebi = value * 0.0001 / 100
    gst = 0.18 * (brokerage + exchange + sebi)
    stamp = value * 0.00015 if is_buy else 0.0
    dp = 0.0 if is_buy else 21.83
    return brokerage + stt + exchange + sebi + gst + stamp + dp


def fy(d: date) -> int:
    return d.year if d.month >= 4 else d.year - 1


def fy_tax(st: float, lt: float) -> float:
    """Tax on one financial year's realised gains. A short-term loss offsets long-term gains, not the reverse."""
    if st < 0:
        lt += st
        st = 0.0
    return STCG * max(st, 0.0) + LTCG * max(lt - LTCG_EXEMPT, 0.0)


# ---------------------------------------------------------------- indicators


def rolling_min(x, n: int) -> array:
    return array("d", (-v for v in ps.rolling_max(array("d", (-v for v in x)), n)))


def prepare(s: ps.Series) -> None:
    """Adjusted prices and every indicator; each value uses data up to and including its own session."""
    ps.prepare(s)  # ao ah al ac, atr20 sma50 sma200 hi252 vavg50 ret126
    n = len(s)
    tr = array("d", [math.nan] * n)
    for i in range(n):
        h, lo = s.ah[i], s.al[i]
        tr[i] = h - lo if i == 0 else max(h - lo, abs(h - s.ac[i - 1]), abs(lo - s.ac[i - 1]))
    s.atr10 = ps.rolling_mean(tr, 10)
    s.atr50 = ps.rolling_mean(tr, 50)
    s.sma150 = ps.rolling_mean(s.ac, 150)
    s.lo252 = rolling_min(s.ac, 252)
    s.hh20 = ps.rolling_max(s.ah, 20)  # highest high of the 20 sessions ending i
    s.ll20 = rolling_min(s.al, 20)
    s.ret252 = array("d", [s.ac[i] / s.ac[i - 252] - 1 if i >= 252 else math.nan for i in range(n)])
    s.mom = array("d", [s.ac[i - 21] / s.ac[i - 252] - 1 if i >= 252 else math.nan for i in range(n)])  # 12-1 month


@dataclass
class Index:
    o: dict[int, float]
    c: dict[int, float]
    up: list[bool]  # close above its 200-day SMA, per market day
    ret126: list[float]


def load_index(path: Path, dates: list[date], end: date) -> Index:
    rows = [r for r in json.loads(path.read_text()) if date.fromisoformat(r[0]) <= end]
    closes = array("d", (float(r[4]) for r in rows))
    sma = ps.rolling_mean(closes, 200)
    by = {date.fromisoformat(r[0]): k for k, r in enumerate(rows)}
    o, c, up, r126 = {}, {}, [], []
    last = None
    for di, d in enumerate(dates):
        k = by.get(d, last)
        if d in by:
            last = k
            o[di], c[di] = float(rows[k][1]), float(rows[k][4])
        if k is None:
            up.append(False)
            r126.append(math.nan)
            continue
        up.append((not math.isnan(sma[k])) and closes[k] > sma[k])
        r126.append(closes[k] / closes[k - 126] - 1 if k >= 126 else math.nan)
    return Index(o, c, up, r126)


# ---------------------------------------------------------------- universe and signals


def build_universe(dates: list[date], series: dict[str, ps.Series]) -> list[list[tuple[str, int, int]]]:
    """Per market day: (symbol, own index, liquidity rank) for the top 500 by 60-session median traded value."""
    day: list[list[tuple[float, str, int]]] = [[] for _ in dates]
    for s in series.values():
        med = ps.rolling_median(s.v, 60)
        for i in range(MIN_HISTORY - 1, len(s)):
            if s.c[i] >= MIN_PRICE and not math.isnan(med[i]):
                day[s.di[i]].append((med[i], s.sym, i))
    out = []
    for rows in day:
        rows.sort(key=lambda r: (-r[0], r[1]))
        out.append([(sym, i, r) for r, (_m, sym, i) in enumerate(rows[:UNIVERSE_N], start=1)])
    return out


def is_week_end(dates: list[date], di: int) -> bool:
    return di == len(dates) - 1 or dates[di + 1].isocalendar()[:2] != dates[di].isocalendar()[:2]


def _ok(*xs: float) -> bool:
    return not any(math.isnan(x) for x in xs)


@dataclass
class Signal:
    sym: str
    i: int  # own index of the signal session
    score: float
    rank: int  # liquidity rank (slippage)
    stop_dist: float = math.nan  # T1/T2: adjusted price distance below the fill
    stop_level: float = math.nan  # T3: an adjusted price level


def t1_signal(s, i: int) -> float | None:
    if i < 252 or not _ok(s.hi252[i], s.sma50[i], s.sma200[i], s.sma200[i - 21], s.vavg50[i], s.atr20[i], s.ret126[i]):
        return None
    if s.ac[i] < s.hi252[i] or not (s.ac[i] > s.sma50[i] > s.sma200[i]) or s.sma200[i] <= s.sma200[i - 21]:
        return None
    if s.v[i] < 1.5 * s.vavg50[i]:
        return None
    return s.ret126[i]


def t3_signal(s, i: int) -> tuple[float, float] | None:
    """(score, stop level) or None."""
    if i < 253:
        return None
    need = (
        s.sma50[i],
        s.sma150[i],
        s.sma200[i],
        s.sma200[i - 21],
        s.lo252[i],
        s.hi252[i],
        s.hh20[i - 1],
        s.ll20[i - 1],
        s.atr10[i - 1],
        s.atr50[i - 1],
        s.vavg50[i],
        s.ret252[i],
    )
    if not _ok(*need):
        return None
    c = s.ac[i]
    if not (c > s.sma50[i] > s.sma150[i] > s.sma200[i]) or s.sma200[i] <= s.sma200[i - 21]:
        return None
    if c < 1.3 * s.lo252[i] or c < 0.75 * s.hi252[i]:
        return None
    hh, ll = s.hh20[i - 1], s.ll20[i - 1]
    if (hh - ll) / hh > 0.15 or s.atr10[i - 1] > 0.75 * s.atr50[i - 1]:
        return None
    if c <= hh or s.v[i] < 1.5 * s.vavg50[i] or ll < 0.9 * c:
        return None
    return s.ret252[i], ll


def rs_percentiles(members, series, index: Index, di: int) -> dict[str, float]:
    vals = {}
    for sym, i, _r in members:
        r = series[sym].ret126[i]
        if not math.isnan(r) and not math.isnan(index.ret126[di]):
            vals[sym] = r - index.ret126[di]
    order = sorted(vals, key=lambda k: (vals[k], k))
    n = max(1, len(order) - 1)
    out: dict = {k: j / n for j, k in enumerate(order)}
    out[_VALUES] = [vals[k] for k in order]
    return out


def t2_ok(s, i: int) -> bool:
    return (
        _ok(s.sma50[i], s.sma200[i], s.hi252[i], s.atr20[i])
        and s.ac[i] > s.sma50[i] > s.sma200[i]
        and (s.ac[i] >= 0.85 * s.hi252[i])
    )


def t4_signals(members, series) -> list[Signal]:
    """T4 (amendment A2): the universe's top 20 by 12-1 month momentum that close above their SMA200, best first."""
    ranked = sorted(
        ((series[sym].mom[i], sym, i, r) for sym, i, r in members if _ok(series[sym].mom[i])),
        key=lambda x: (-x[0], x[1]),
    )[:T4_TOP]
    out = []
    for m, sym, i, r in ranked:
        s = series[sym]
        if _ok(s.sma200[i], s.atr20[i]) and s.ac[i] > s.sma200[i]:
            out.append(Signal(sym, i, m, r, stop_dist=2.5 * s.atr20[i]))
    return out


def signals_for(
    cand: str, dates, series, uni, index: Index
) -> tuple[dict[int, list[Signal]], dict[int, dict[str, float]]]:
    """Signals on each market day's close (regime applied), best first; and T2's weekly RS percentiles."""
    cand = base(cand)
    sigs: dict[int, list[Signal]] = {}
    rs_weekly: dict[int, dict[str, float]] = {}
    for di in range(len(dates)):
        members = uni[di]
        if cand == "T2_RS_LEADERS" and is_week_end(dates, di):
            rs_weekly[di] = rs_percentiles(members, series, index, di)
        if not index.up[di]:
            continue
        out: list[Signal] = []
        if cand == "T4_MOM_TREND":
            if is_week_end(dates, di):
                out = t4_signals(members, series)
            if out:
                sigs[di] = out
            continue
        for sym, i, r in members:
            s = series[sym]
            if cand == "T1_52W_BREAKOUT":
                sc = t1_signal(s, i)
                if sc is not None:
                    out.append(Signal(sym, i, sc, r, stop_dist=2.5 * s.atr20[i]))
            elif cand == "T3_VCP_BREAKOUT":
                got = t3_signal(s, i)
                if got is not None:
                    out.append(Signal(sym, i, got[0], r, stop_level=got[1]))
            elif di in rs_weekly:
                p = rs_weekly[di].get(sym)
                if p is not None and p >= 0.9 and t2_ok(s, i):
                    out.append(Signal(sym, i, s.ret126[i] - index.ret126[di], r, stop_dist=2.5 * s.atr20[i]))
        if out:
            out.sort(key=lambda g: (-g.score, g.sym))
            sigs[di] = out
    return sigs, rs_weekly


def breadth(series, uni) -> list[float]:
    """Per market day: the share of the top-500 universe closing above its 200-day SMA (those with one)."""
    out = []
    for members in uni:
        known = [series[sym].ac[i] > series[sym].sma200[i] for sym, i, _r in members if _ok(series[sym].sma200[i])]
        out.append(sum(known) / len(known) if known else 0.0)
    return out


def s3b_inputs(series, uni, index: Index):
    """S3b: the top-200 universe, and the NIFTY regime with the breadth filter added."""
    br = breadth(series, uni)
    small = [[m for m in members if m[2] <= B_UNIVERSE_N] for members in uni]
    gated = Index(index.o, index.c, [u and b > BREADTH_MIN for u, b in zip(index.up, br, strict=True)], index.ret126)
    return small, gated, br


def control_pool(dates, series, uni) -> dict[int, list[tuple[str, int, int]]]:
    """Per market day: universe shares above their 200-day SMA (the random-entry control's choice set)."""
    out = {}
    for di in range(len(dates)):
        out[di] = [
            (sym, i, r)
            for sym, i, r in uni[di]
            if _ok(series[sym].sma200[i]) and series[sym].ac[i] > series[sym].sma200[i]
        ]
    return out


def control_signal(cand: str, s, sym: str, i: int, r: int) -> Signal:
    if base(cand) == "T3_VCP_BREAKOUT":
        ll = s.ll20[i - 1] if i >= 1 and _ok(s.ll20[i - 1]) else s.ac[i] * 0.9
        return Signal(sym, i, 0.0, r, stop_level=max(ll, 0.9 * s.ac[i]))
    atr = s.atr20[i] if _ok(s.atr20[i]) else 0.05 * s.ac[i]
    return Signal(sym, i, 0.0, r, stop_dist=2.5 * atr)


# ---------------------------------------------------------------- the portfolio


@dataclass
class Pos:
    sym: str
    units: float  # rupee value = units * adjusted price
    qty: int
    entry_adj: float
    entry_date: date
    entry_di: int
    stop: float
    basis: float  # rupees paid including the buy's charges
    slip: float
    maxc: float
    trail: float = -math.inf
    exit_next: str | None = None


@dataclass
class TradeRec:
    sym: str
    entry: date
    exit: date
    days: int
    net_pct: float
    net_rs: float
    reason: str


@dataclass
class Run:
    equity: list[tuple[date, float]] = field(default_factory=list)
    exposure: list[float] = field(default_factory=list)
    trades: list[TradeRec] = field(default_factory=list)
    entries_by_di: dict[int, int] = field(default_factory=dict)
    costs: float = 0.0
    tax_paid: float = 0.0
    interest: float = 0.0
    final_held: float = 0.0
    final_after_tax: float = 0.0


def _close_on_or_before(s, di: int) -> int | None:
    k = bisect.bisect_right(s.di, di) - 1
    return k if k >= 0 else None


def simulate(
    cand: str,
    dates,
    series,
    uni,
    index: Index,
    sigs,
    rs_weekly,
    *,
    start: date,
    cost_mult: float = 1.0,
    capital: float = CAPITAL,
    leverage: float = 1.0,
    tax: bool = True,
    forced: dict[int, int] | None = None,
    pool=None,
    rng: random.Random | None = None,
) -> Run:
    """One portfolio, day by day. ``forced`` (control mode): entries per fill day, drawn at random from ``pool``."""
    run = Run()
    cash = capital
    held: dict[str, Pos] = {}
    sold_on: dict[str, int] = {}
    realized: dict[int, list[float]] = {}
    unpaid: set[int] = set()
    risk, cap = RISK * leverage, CAP * leverage
    first = bisect.bisect_left(dates, start)
    prev_equity = capital
    prev_day = dates[first]

    def sell(p: Pos, adj_price: float, di: int, reason: str) -> None:
        nonlocal cash
        gross = p.units * adj_price * (1 - p.slip * cost_mult)
        ch = leg_charges(gross, False) * cost_mult
        proceeds = gross - ch
        cash += proceeds
        run.costs += ch + p.units * adj_price * p.slip * cost_mult
        gain = proceeds - p.basis
        rec = realized.setdefault(fy(dates[di]), [0.0, 0.0])
        rec[0 if (dates[di] - p.entry_date).days <= 365 else 1] += gain
        unpaid.add(fy(dates[di]))
        run.trades.append(TradeRec(p.sym, p.entry_date, dates[di], di - p.entry_di + 1, gain / p.basis, gain, reason))
        del held[p.sym]
        sold_on[p.sym] = di

    for di in range(first, len(dates)):
        today = dates[di]
        # interest on borrowed money (leverage runs only)
        if cash < 0:
            charge = -cash * MTF_RATE * (today - prev_day).days / 365
            cash -= charge
            run.interest += charge
        prev_day = today
        # last year's tax, on the first session of July
        if tax and today.month >= 7:
            for y in sorted(unpaid):
                if y <= fy(today) - 1:
                    t = fy_tax(*realized.get(y, [0.0, 0.0]))
                    cash -= t
                    run.tax_paid += t
                    unpaid.discard(y)
        # delisted: no session on or after today
        for p in list(held.values()):
            s = series[p.sym]
            if bisect.bisect_left(s.di, di) >= len(s.di):
                sell(p, s.ac[len(s) - 1], di, "delisted")
        # exits decided on yesterday's close, at today's open
        for p in list(held.values()):
            s = series[p.sym]
            i = s.own_index(di)
            if p.exit_next and i is not None:
                sell(p, s.ao[i], di, p.exit_next)
        # entries from yesterday's signals, at today's open
        if di > first:
            n_new = 0
            if forced is not None:
                want = forced.get(di, 0)
                choices = list(pool.get(di - 1, [])) if want else []
                rng.shuffle(choices)
                todo = (control_signal(cand, series[sym], sym, i, r) for sym, i, r in choices)
            else:
                want = MAX_NEW
                todo = iter(sigs.get(di - 1, []))
            for g in todo:
                if n_new >= want or len(held) >= MAX_POS:
                    break
                if g.sym in held or di - sold_on.get(g.sym, -(10**9)) <= COOLDOWN:
                    continue
                s = series[g.sym]
                i = s.own_index(di)
                if i is None:
                    continue
                slip = SLIP_LIQUID if g.rank <= LIQUID_N else SLIP_REST
                fill_raw = s.o[i] * (1 + slip * cost_mult)
                fill_adj = s.ao[i] * (1 + slip * cost_mult)
                stop = fill_adj - g.stop_dist if not math.isnan(g.stop_dist) else g.stop_level
                if not (0 < stop < fill_adj) or s.al[i] <= 0:
                    continue
                units = min(risk * prev_equity / (fill_adj - stop), cap * prev_equity / fill_adj)
                qty = math.floor(units * fill_adj / fill_raw)
                if qty <= 0:
                    continue
                spend = qty * fill_raw
                ch = leg_charges(spend, True) * cost_mult
                floor_cash = -(leverage - 1) * prev_equity
                if cash - spend - ch < floor_cash:
                    qty = math.floor((cash - floor_cash - ch) / fill_raw)
                    if qty <= 0:
                        continue
                    spend = qty * fill_raw
                    ch = leg_charges(spend, True) * cost_mult
                    if cash - spend - ch < floor_cash:
                        continue
                cash -= spend + ch
                run.costs += ch + qty * s.o[i] * slip * cost_mult
                p = Pos(g.sym, qty * fill_raw / fill_adj, qty, fill_adj, today, di, stop, spend + ch, slip, fill_adj)
                held[g.sym] = p
                n_new += 1
            if n_new:
                run.entries_by_di[di] = n_new
        # the day: hard stop against the low; then the close decides tomorrow's exits
        rs = rs_weekly.get(di) if rs_weekly else None
        for p in list(held.values()):
            s = series[p.sym]
            i = s.own_index(di)
            if i is None:
                continue
            if s.al[i] <= p.stop:
                sell(p, min(s.ao[i], p.stop) if di != p.entry_di else p.stop, di, "stop")
                continue
            c = s.ac[i]
            p.maxc = max(p.maxc, c)
            if base(cand) == "T2_RS_LEADERS":
                if _ok(s.sma50[i]) and c < s.sma50[i]:
                    p.exit_next = "below SMA50"
                elif rs is not None and _rs_of(rs, series, index, p.sym, i, di) < 0.7:
                    p.exit_next = "RS rank"
            elif _ok(s.atr20[i]):
                p.trail = max(p.trail, p.maxc - 3 * s.atr20[i])
                if c < p.trail:
                    p.exit_next = "trail"
        # mark to market
        pos_value = 0.0
        for p in held.values():
            s = series[p.sym]
            k = _close_on_or_before(s, di)
            pos_value += p.units * s.ac[k]
        eq = cash + pos_value
        run.equity.append((today, eq))
        run.exposure.append(pos_value / eq if eq > 0 else 0.0)
        prev_equity = eq
    # liquidation value after tax
    last = len(dates) - 1
    run.final_held = run.equity[-1][1] if run.equity else capital
    liq = cash
    pend = {y: list(v) for y, v in realized.items() if y in unpaid}
    for p in held.values():
        s = series[p.sym]
        k = _close_on_or_before(s, last)
        gross = p.units * s.ac[k] * (1 - p.slip * cost_mult)
        proceeds = gross - leg_charges(gross, False) * cost_mult
        liq += proceeds
        rec = pend.setdefault(fy(dates[last]), [0.0, 0.0])
        rec[0 if (dates[last] - p.entry_date).days <= 365 else 1] += proceeds - p.basis
    run.final_after_tax = liq - (sum(fy_tax(*v) for v in pend.values()) if tax else 0.0)
    return run


def _rs_of(rs: dict[str, float], series, index: Index, sym: str, i: int, di: int) -> float:
    """A held share's RS percentile on a weekly day, placed among the universe's values even if it has left it."""
    if sym in rs:
        return rs[sym]
    r = series[sym].ret126[i]
    values = rs.get(_VALUES)
    if math.isnan(r) or math.isnan(index.ret126[di]) or not values:
        return 0.0
    return bisect.bisect_left(values, r - index.ret126[di]) / max(1, len(values) - 1)


_VALUES = "\x00values"  # key under which rs_percentiles keeps the sorted RS values


# ---------------------------------------------------------------- statistics


def month_ends(equity: list[tuple[date, float]]) -> list[tuple[date, float]]:
    out = []
    for k, (d, v) in enumerate(equity):
        if k == len(equity) - 1 or equity[k + 1][0].month != d.month:
            out.append((d, v))
    return out


def monthly_returns(equity: list[tuple[date, float]], start_value: float) -> list[tuple[date, float]]:
    me = month_ends(equity)
    out, prev = [], start_value
    for d, v in me:
        out.append((date(d.year, d.month, 1), v / prev - 1))
        prev = v
    return out


def cagr(start: float, end: float, d0: date, d1: date) -> float:
    years = (d1 - d0).days / 365.25
    return (end / start) ** (1 / years) - 1 if years > 0 and end > 0 else math.nan


def drawdown(equity: list[tuple[date, float]]) -> tuple[float, date | None, int]:
    """Max drawdown, its trough date, and the longest run of sessions below a previous peak."""
    peak, dd, trough, under, longest = -math.inf, 0.0, None, 0, 0
    for d, v in equity:
        if v >= peak:
            peak, under = v, 0
        else:
            under += 1
            longest = max(longest, under)
        if v / peak - 1 < dd:
            dd, trough = v / peak - 1, d
    return dd, trough, longest


def stats(run: Run, capital: float, nifty_monthly: dict[date, float]) -> dict:
    eq = run.equity
    d0, d1 = eq[0][0], eq[-1][0]
    daily = [eq[k][1] / eq[k - 1][1] - 1 for k in range(1, len(eq))]
    mu = statistics.fmean(daily) if daily else 0.0
    sd = statistics.pstdev(daily) if len(daily) > 1 else 0.0
    down = math.sqrt(sum(min(r, 0.0) ** 2 for r in daily) / len(daily)) if daily else 0.0
    dd, trough, longest = drawdown(eq)
    monthly = monthly_returns(eq, capital)
    years: dict[int, float] = {}
    for d, r in monthly:
        years[d.year] = (1 + years.get(d.year, 0.0)) * (1 + r) - 1
    wins = [t for t in run.trades if t.net_rs > 0]
    losses = [t for t in run.trades if t.net_rs <= 0]
    gw, gl = sum(t.net_rs for t in wins), -sum(t.net_rs for t in losses)
    c_held = cagr(capital, run.final_held, d0, d1)
    return {
        "start": d0.isoformat(),
        "end": d1.isoformat(),
        "cagr_after_tax": cagr(capital, run.final_after_tax, d0, d1),
        "cagr_held": c_held,
        "final_after_tax": run.final_after_tax,
        "final_held": run.final_held,
        "max_drawdown": dd,
        "max_drawdown_date": trough.isoformat() if trough else None,
        "longest_underwater_sessions": longest,
        "sharpe": mu / sd * math.sqrt(252) if sd else math.nan,
        "sortino": mu / down * math.sqrt(252) if down else math.nan,
        "volatility": sd * math.sqrt(252),
        "cagr_over_dd": c_held / -dd if dd < 0 else math.nan,
        "trades": len(run.trades),
        "win_rate": len(wins) / len(run.trades) if run.trades else math.nan,
        "profit_factor": gw / gl if gl > 0 else math.nan,
        "avg_win_pct": statistics.fmean(t.net_pct for t in wins) if wins else math.nan,
        "avg_loss_pct": statistics.fmean(t.net_pct for t in losses) if losses else math.nan,
        "avg_hold_sessions": statistics.fmean(t.days for t in run.trades) if run.trades else math.nan,
        "profitable_months": sum(1 for _, r in monthly if r > 0) / len(monthly) if monthly else math.nan,
        "avg_month": statistics.fmean(r for _, r in monthly) if monthly else math.nan,
        "best_month": max((r for _, r in monthly), default=math.nan),
        "worst_month": min((r for _, r in monthly), default=math.nan),
        "best_day": max(daily, default=math.nan),
        "worst_day": min(daily, default=math.nan),
        "positive_years": sum(1 for r in years.values() if r > 0),
        "years_count": len(years),
        "avg_exposure": statistics.fmean(run.exposure) if run.exposure else 0.0,
        "max_exposure": max(run.exposure, default=0.0),
        "costs_rs": run.costs,
        "tax_rs": run.tax_paid,
        "interest_rs": run.interest,
        "years": {str(y): r for y, r in sorted(years.items())},
        "monthly": [(d.isoformat(), r) for d, r in monthly],
        "exit_reasons": {
            k: sum(1 for t in run.trades if t.reason == k) for k in sorted({t.reason for t in run.trades})
        },
    }


def nifty_run(index: Index, dates: list[date], start: date, capital: float) -> tuple[list[tuple[date, float]], float]:
    """Buy-and-hold NIFTY 50 with the same money: the daily curve and the after-tax value at the end."""
    first = bisect.bisect_left(dates, start)
    di0 = next(di for di in range(first, len(dates)) if di in index.o)
    units = capital * (1 - INDEX_COST) / index.o[di0]
    curve, last = [], None
    for di in range(first, len(dates)):
        if di in index.c:
            last = index.c[di]
        if last is not None:
            curve.append((dates[di], units * last))
    gain = curve[-1][1] - capital
    held_long = (curve[-1][0] - dates[di0]).days > 365
    tax = (LTCG * max(gain - LTCG_EXEMPT, 0.0)) if held_long else STCG * max(gain, 0.0)
    return curve, curve[-1][1] - tax


# ---------------------------------------------------------------- evaluation


def evaluate(
    cand: str, main: Run, r15: Run, controls: list[Run], nifty_curve, nifty_after_tax: float, capital: float = CAPITAL
) -> dict:
    nm = dict(monthly_returns(nifty_curve, capital))
    st = stats(main, capital, nm)
    d0 = date.fromisoformat(st["start"])
    d1 = date.fromisoformat(st["end"])
    n_cagr = cagr(capital, nifty_after_tax, d0, d1)
    n_dd, _, _ = drawdown(nifty_curve)
    excess = [(d, r - nm[d]) for d, r in monthly_returns(main.equity, capital) if d in nm]
    m, lo, hi = ps.month_block_ci(excess, ci_level(cand), SEED)
    periods = {}
    for a, b, label in SUBPERIODS:
        xs = [v for d, v in excess if a <= d.year <= b]
        periods[label] = statistics.fmean(xs) if xs else math.nan
    # trade-level lead over the same-day random-entry control trades
    ctl_by_day: dict[date, list[float]] = {}
    for c in controls:
        for t in c.trades:
            ctl_by_day.setdefault(t.entry, []).append(t.net_pct)
    leads = [(t.entry, t.net_pct - statistics.fmean(ctl_by_day[t.entry])) for t in main.trades if t.entry in ctl_by_day]
    lm, llo, lhi = ps.month_block_ci(leads, ci_level(cand), SEED + 1)
    ctl_cagrs = sorted(cagr(capital, c.final_after_tax, d0, d1) for c in controls)
    ctl_med = statistics.median(ctl_cagrs) if ctl_cagrs else math.nan
    c15 = cagr(capital, r15.final_after_tax, d0, d1)
    checks = {
        "1 trades >= 150": st["trades"] >= 150,
        "2 after-tax CAGR >= NIFTY + 4 pts": st["cagr_after_tax"] >= n_cagr + 0.04,
        "3 max DD no worse than NIFTY and >= -30%": st["max_drawdown"] >= n_dd and st["max_drawdown"] >= -0.30,
        "4 monthly excess CI low > 0": lo > 0,
        "5 lead over random entry CI low > 0 and CAGR > control median": llo > 0 and st["cagr_after_tax"] > ctl_med,
        "6 excess > 0 in >= 2 of 3 periods": sum(1 for v in periods.values() if v > 0) >= 2,
        "7 1.5x costs: after-tax CAGR >= NIFTY + 2 pts": c15 >= n_cagr + 0.02,
    }
    ci_keys = ("4 monthly excess CI low > 0", "5 lead over random entry CI low > 0 and CAGR > control median")
    core = all(v for k, v in checks.items() if k not in ci_keys)
    failed_ci = sum(1 for k in ci_keys if not checks[k])
    verdict = "PASS" if all(checks.values()) else ("PROMISING (not proven)" if core and failed_ci == 1 else "FAIL")
    return {
        "candidate": cand,
        "stats": st,
        "nifty_cagr_after_tax": n_cagr,
        "nifty_max_drawdown": n_dd,
        "monthly_excess": [m, lo, hi],
        "periods_excess": periods,
        "lead": [lm, llo, lhi],
        "lead_n": len(leads),
        "control_cagr_median": ctl_med,
        "control_cagr_range": [ctl_cagrs[0], ctl_cagrs[-1]] if ctl_cagrs else None,
        "cagr_after_tax_1p5x": c15,
        "checks": checks,
        "verdict": verdict,
    }


def report(ev: dict) -> str:
    st = ev["stats"]
    lines = [
        f"{ev['candidate']}   {st['start']}..{st['end']}",
        (
            f"  after-tax CAGR {st['cagr_after_tax']:.2%} (pre-tax {st['cagr_held']:.2%}; 1.5x costs {ev['cagr_after_tax_1p5x']:.2%})"
            f"  vs NIFTY {ev['nifty_cagr_after_tax']:.2%}"
        ),
        (
            f"  max DD {st['max_drawdown']:.1%} on {st['max_drawdown_date']} (NIFTY {ev['nifty_max_drawdown']:.1%});"
            f" longest underwater {st['longest_underwater_sessions']} sessions"
        ),
        f"  Rs 10L -> {st['final_after_tax']:,.0f} after tax; costs Rs {st['costs_rs']:,.0f}, tax Rs {st['tax_rs']:,.0f}",
        (
            f"  trades {st['trades']}  win {st['win_rate']:.1%}  PF {st['profit_factor']:.2f}  avg win {st['avg_win_pct']:+.1%}"
            f" / loss {st['avg_loss_pct']:+.1%}  hold {st['avg_hold_sessions']:.0f} sessions  exits {st['exit_reasons']}"
        ),
        (
            f"  Sharpe {st['sharpe']:.2f} Sortino {st['sortino']:.2f} vol {st['volatility']:.1%}  exposure avg"
            f" {st['avg_exposure']:.2f}x max {st['max_exposure']:.2f}x  profitable months {st['profitable_months']:.0%}"
            f"  positive years {st['positive_years']}/{st['years_count']}"
        ),
        f"  monthly excess {ev['monthly_excess'][0]:+.3%} [{ev['monthly_excess'][1]:+.3%}, {ev['monthly_excess'][2]:+.3%}]"
        f"  periods " + "  ".join(f"{k} {v:+.3%}" for k, v in ev["periods_excess"].items()),
        (
            f"  lead over random entry {ev['lead'][0]:+.2%} [{ev['lead'][1]:+.2%}, {ev['lead'][2]:+.2%}] (n {ev['lead_n']});"
            f" control CAGR median {ev['control_cagr_median']:.2%}"
        ),
        "  years " + " ".join(f"{y}:{r:+.0%}" for y, r in st["years"].items()),
        "  " + "  ".join(f"[{'x' if ok else ' '}] {k}" for k, ok in ev["checks"].items()),
        f"  => {ev['verdict']}",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- main


def run_all(a) -> dict:
    dates, series = ps.load_market(a.cm_dir, a.end)
    assert dates[-1] <= a.end, "data after the period end was loaded"
    for s in series.values():
        prepare(s)
    index = load_index(a.nifty, dates, a.end)
    uni = build_universe(dates, series)
    pool = control_pool(dates, series, uni)
    b_uni = b_index = b_pool = None
    if any(c in S3B for c in a.candidates):
        b_uni, b_index, br = s3b_inputs(series, uni, index)
        b_pool = control_pool(dates, series, b_uni)
        sel = [b for d, b in zip(dates, br, strict=True) if d >= a.start]
        print(
            f"S3b breadth > {BREADTH_MIN:.0%} on {sum(b > BREADTH_MIN for b in sel) / len(sel):.0%} of sessions",
            flush=True,
        )
    print(f"sessions {len(dates)} {dates[0]}..{dates[-1]}, shares {len(series)}", flush=True)
    nifty_curve, nifty_after_tax = nifty_run(index, dates, a.start, CAPITAL)
    out: dict = {"nifty": {"curve": [(d.isoformat(), v) for d, v in nifty_curve], "after_tax": nifty_after_tax}}
    rule = "=" * 110
    print(rule)
    print(f"TREND SWING STUDY  Rs {CAPITAL:,.0f}  {a.start}..{a.end}  no leverage  validation data NOT used")
    print(rule)
    all_uni, all_index, all_pool = uni, index, pool
    for cand in a.candidates:
        uni, index, pool = (b_uni, b_index, b_pool) if cand in S3B else (all_uni, all_index, all_pool)
        sigs, rs_weekly = signals_for(cand, dates, series, uni, index)
        kw = {"start": a.start}
        main = simulate(cand, dates, series, uni, index, sigs, rs_weekly, **kw)
        r15 = simulate(cand, dates, series, uni, index, sigs, rs_weekly, cost_mult=1.5, **kw)
        pre = simulate(cand, dates, series, uni, index, sigs, rs_weekly, tax=False, **kw)
        controls = [
            simulate(
                cand,
                dates,
                series,
                uni,
                index,
                sigs,
                rs_weekly,
                forced=main.entries_by_di,
                pool=pool,
                rng=random.Random(SEED + k),
                **kw,
            )
            for k in range(a.controls)
        ]
        ev = evaluate(cand, main, r15, controls, nifty_curve, nifty_after_tax)
        ev["stats"]["cagr_pre_tax_run"] = stats(pre, CAPITAL, {})["cagr_held"]
        # information only, not part of the pass
        lev = simulate(cand, dates, series, uni, index, sigs, rs_weekly, leverage=1.5, **kw)
        small = simulate(cand, dates, series, uni, index, sigs, rs_weekly, capital=200_000.0, **kw)
        ev["info_leverage_1p5"] = {
            k: stats(lev, CAPITAL, {})[k] for k in ("cagr_after_tax", "max_drawdown", "interest_rs")
        }
        ev["info_capital_2l"] = {
            k: stats(small, 200_000.0, {})[k] for k in ("cagr_after_tax", "max_drawdown", "costs_rs")
        }
        ev["curve"] = [(d.isoformat(), v) for d, v in main.equity]
        out[cand] = ev
        print(report(ev))
        print(
            f"  info: 1.5x MTF leverage CAGR {ev['info_leverage_1p5']['cagr_after_tax']:.2%} DD"
            f" {ev['info_leverage_1p5']['max_drawdown']:.1%};  Rs 2L capital CAGR {ev['info_capital_2l']['cagr_after_tax']:.2%}",
            flush=True,
        )
        if a.trades_csv:
            with open(a.trades_csv.with_name(f"{a.trades_csv.stem}_{cand}.csv"), "w", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["symbol", "entry", "exit", "sessions", "net_pct", "net_rs", "reason"])
                for t in main.trades:
                    w.writerow([t.sym, t.entry, t.exit, t.days, f"{t.net_pct:.5f}", f"{t.net_rs:.2f}", t.reason])
    n_dd, n_trough, _n_under = drawdown(nifty_curve)
    print(
        f"NIFTY 50 buy-and-hold: after-tax CAGR {cagr(CAPITAL, nifty_after_tax, nifty_curve[0][0], nifty_curve[-1][0]):.2%}"
        f"  max DD {n_dd:.1%} on {n_trough}"
    )
    print(rule)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cm-dir", type=Path, required=True)
    ap.add_argument("--nifty", type=Path, required=True)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--trades-csv", type=Path)
    ap.add_argument("--candidates", nargs="+", choices=ALL_CANDIDATES, default=list(CANDIDATES))
    ap.add_argument("--controls", type=int, default=N_CONTROL_SEEDS)
    a = ap.parse_args(argv)
    a.start, a.end = SEL_START, SEL_END
    out = run_all(a)
    if a.json:
        a.json.write_text(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
