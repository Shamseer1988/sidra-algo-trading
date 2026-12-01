"""Fresh-system Phase 3: swing candidates C3, C4 and C5 on survivorship-free NSE daily data.

RESEARCH ONLY. Reads NSE cash bhavcopies (every share, delisted ones included),
the NIFTY 50 daily closes and the NSE results calendar, and prints a report.
Imports nothing from the application, touches no database and cannot place an
order. Rules and pass criteria: docs/research/pro-system-prereg-2026-12-01.md.

    python -I pro_swing_study.py --cm-dir /cm --nifty NIFTY_day.json \
        --results-dir /res --names EQUITY_L.csv --names nifty200.csv --json out.json
"""

from __future__ import annotations

import argparse
import bisect
import csv
import gzip
import json
import math
import random
import re
import sys
from array import array
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

SEL_START = date(2010, 1, 1)
SEL_END = date(2025, 6, 30)  # selection period; validation data lives elsewhere and is never read here
CI_LEVEL = 1 - 0.05 / 5  # Bonferroni over the five backtested candidates C2-C6
SLOTS, SLOT_RS, MAX_NEW = 4, 12_500.0, 2
UNIVERSE_N, LIQUID_N = 500, 200
MIN_PRICE = 50.0
SLIP_LIQUID, SLIP_REST = 0.0005, 0.0015
CA_LO, CA_HI = 0.72, 1.6  # an unadjusted opening gap outside this band is a corporate action
N_CONTROLS = 5
BOOT = 4000
SEED = 20261201
MAX_FILING_LAG_DAYS = 75
MARKET_OPEN, MARKET_CLOSE = time(9, 15), time(15, 30)
SUBPERIODS = (
    (date(2010, 1, 1), date(2014, 12, 31), "2010-14"),
    (date(2015, 1, 1), date(2019, 12, 31), "2015-19"),
    (date(2020, 1, 1), SEL_END, "2020-Jun25"),
)
CANDIDATES = ("C3_MOMENTUM_BREAKOUT", "C4_POST_RESULTS_DRIFT", "C5_RSI2_PULLBACK")


# ---------------------------------------------------------------- data


class Series:
    """One share's EQ-series sessions. Raw prices plus back-adjusted prices and indicators."""

    def __init__(self, sym: str):
        self.sym = sym
        self.di = array("i")  # market-day index of each own session
        self.o, self.h, self.l, self.c, self.pv, self.v = (array("d") for _ in range(6))

    def __len__(self) -> int:
        return len(self.c)

    def own_index(self, di: int) -> int | None:
        k = bisect.bisect_left(self.di, di)
        return k if k < len(self.di) and self.di[k] == di else None


def load_market(cm_dir: Path, end: date) -> tuple[list[date], dict[str, Series]]:
    dates: list[date] = []
    series: dict[str, Series] = {}
    for p in sorted(cm_dir.iterdir()):
        if not p.name.endswith(".csv.gz"):
            continue
        d = date.fromisoformat(p.name[:10])
        if d > end:
            continue
        di = len(dates)
        dates.append(d)
        with gzip.open(p, "rt", newline="") as fh:
            rd = csv.reader(fh)
            next(rd, None)
            for row in rd:
                if len(row) < 9 or row[1] != "EQ":
                    continue
                try:
                    o, h, lo, c, pv, v = (float(x) for x in row[3:9])
                except ValueError:
                    continue
                if o <= 0 or c <= 0 or h <= 0 or lo <= 0:
                    continue
                s = series.get(row[0])
                if s is None:
                    s = series[row[0]] = Series(row[0])
                s.di.append(di)
                s.o.append(o)
                s.h.append(h)
                s.l.append(lo)
                s.c.append(c)
                s.pv.append(pv)
                s.v.append(v)
    assert dates and dates[-1] <= end, "data after the selection end was loaded"
    return dates, series


def adjustment_multipliers(o, c, pv) -> array:
    """Back-adjustment multiplier per session: adjusted = raw * m[i].

    A session whose NSE previous close differs from our previous close (NSE adjusted it
    for a split/bonus), or whose open gaps outside CA_LO..CA_HI, is a corporate action;
    the level change it carries is removed from every earlier session.
    """
    n = len(c)
    f = [1.0] * n
    for i in range(1, n):
        if pv[i] > 0 and abs(pv[i] / c[i - 1] - 1) > 0.005:
            f[i] = pv[i] / c[i - 1]
        else:
            g = o[i] / c[i - 1]
            if g < CA_LO or g > CA_HI:
                f[i] = g
    m = array("d", [1.0] * n)
    acc = 1.0
    for i in range(n - 1, -1, -1):
        m[i] = acc
        acc *= f[i]
    return m


def rolling_mean(x, n: int, lag: int = 0) -> array:
    """Mean of x[i-lag-n+1 .. i-lag]; NaN until enough history."""
    out = array("d", [math.nan] * len(x))
    s = 0.0
    for i in range(len(x)):
        j = i - lag
        if j >= 0:
            s += x[j]
            if j - n >= 0:
                s -= x[j - n]
            if j >= n - 1:
                out[i] = s / n
    return out


def rolling_median(x, n: int) -> array:
    out = array("d", [math.nan] * len(x))
    win: list[float] = []
    for i, v in enumerate(x):
        bisect.insort(win, v)
        if i >= n:
            win.pop(bisect.bisect_left(win, x[i - n]))
        if i >= n - 1:
            k = len(win)
            out[i] = win[k // 2] if k % 2 else 0.5 * (win[k // 2 - 1] + win[k // 2])
    return out


def rolling_max(x, n: int) -> array:
    out = array("d", [math.nan] * len(x))
    q: deque[int] = deque()
    for i, v in enumerate(x):
        while q and x[q[-1]] <= v:
            q.pop()
        q.append(i)
        if q[0] <= i - n:
            q.popleft()
        if i >= n - 1:
            out[i] = x[q[0]]
    return out


def wilder_rsi(c, n: int = 2) -> array:
    out = array("d", [math.nan] * len(c))
    au = ad = 0.0
    for i in range(1, len(c)):
        ch = c[i] - c[i - 1]
        up, dn = max(ch, 0.0), max(-ch, 0.0)
        if i <= n:
            au += up / n
            ad += dn / n
        else:
            au = (au * (n - 1) + up) / n
            ad = (ad * (n - 1) + dn) / n
        if i >= n:
            out[i] = 100.0 if ad == 0 else 100 - 100 / (1 + au / ad)
    return out


def prepare(s: Series) -> None:
    """Adjusted prices and every indicator, each using data up to and including its own session."""
    m = adjustment_multipliers(s.o, s.c, s.pv)
    s.ao = array("d", (a * b for a, b in zip(s.o, m, strict=True)))
    s.ah = array("d", (a * b for a, b in zip(s.h, m, strict=True)))
    s.al = array("d", (a * b for a, b in zip(s.l, m, strict=True)))
    s.ac = array("d", (a * b for a, b in zip(s.c, m, strict=True)))
    n = len(s)
    tr = array("d", [math.nan] * n)
    for i in range(n):
        h, lo = s.ah[i], s.al[i]
        tr[i] = h - lo if i == 0 else max(h - lo, abs(h - s.ac[i - 1]), abs(lo - s.ac[i - 1]))
    s.atr20 = rolling_mean(tr, 20)
    s.sma5 = rolling_mean(s.ac, 5)
    s.sma50 = rolling_mean(s.ac, 50)
    s.sma200 = rolling_mean(s.ac, 200)
    s.hi252 = rolling_max(s.ac, 252)
    s.rsi2 = wilder_rsi(s.ac, 2)
    s.vavg50 = rolling_mean(s.v, 50, lag=1)  # previous 50 sessions, today excluded
    s.ret126 = array("d", [s.ac[i] / s.ac[i - 126] - 1 if i >= 126 else math.nan for i in range(n)])


def nifty_regime(path: Path, dates: list[date]) -> list[bool]:
    rows = json.loads(path.read_text())
    closes = [(date.fromisoformat(r[0]), float(r[4])) for r in rows if date.fromisoformat(r[0]) <= SEL_END]
    sma = rolling_mean(array("d", (c for _, c in closes)), 200)
    up = {d: (not math.isnan(sma[i])) and c > sma[i] for i, (d, c) in enumerate(closes)}
    return [up.get(d, False) for d in dates]


@dataclass
class Universe:
    members: list[list[tuple[str, int, int]]]  # per market day: (symbol, own index, liquidity rank 1..500)
    rank: dict[str, array]  # per symbol, per own session: rank (0 = not in the universe)


def build_universe(dates: list[date], series: dict[str, Series]) -> Universe:
    day_med: list[array] = [array("d") for _ in dates]
    day_sym: list[list[str]] = [[] for _ in dates]
    day_own: list[array] = [array("i") for _ in dates]
    for s in series.values():
        med = rolling_median(s.v, 60)
        for i in range(59, len(s)):
            if s.c[i] >= MIN_PRICE:
                di = s.di[i]
                day_med[di].append(med[i])
                day_sym[di].append(s.sym)
                day_own[di].append(i)
    rank = {sym: array("i", [0] * len(s)) for sym, s in series.items()}
    members: list[list[tuple[str, int, int]]] = []
    for di in range(len(dates)):
        order = sorted(range(len(day_med[di])), key=day_med[di].__getitem__, reverse=True)[:UNIVERSE_N]
        mem = []
        for r, k in enumerate(order, start=1):
            sym, i = day_sym[di][k], day_own[di][k]
            rank[sym][i] = r
            mem.append((sym, i, r))
        members.append(mem)
    return Universe(members, rank)


# ---------------------------------------------------------------- results calendar (C4)


def norm(name: str) -> str:
    s = name.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(w for w in s.split() if w not in {"limited", "ltd", "the", "co", "company"})


def load_names(paths: list[Path]) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in paths:
        with p.open(newline="", encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                r = {k.strip().upper(): (v or "").strip() for k, v in r.items() if k}
                name = r.get("NAME OF COMPANY") or r.get("COMPANY NAME")
                if name and r.get("SYMBOL"):
                    out.setdefault(norm(name), r["SYMBOL"])
    return out


def _dt(s: str) -> datetime | None:
    try:
        return datetime.strptime(s.strip(), "%d-%b-%Y %H:%M:%S")
    except ValueError:
        return None


def load_results(results_dir: Path, names: dict[str, str]) -> tuple[dict[str, list[datetime]], dict]:
    """Earliest dissemination per (symbol, period ended), released before the validation period."""
    first: dict[tuple[str, date], datetime] = {}
    unmatched: set[str] = set()
    rows = late = 0

    def add(sym: str, t: datetime | None, period: date) -> None:
        nonlocal late
        if t is None or t.date() > SEL_END:
            return
        if (t.date() - period).days > MAX_FILING_LAG_DAYS:
            late += 1
            return
        key = (sym, period)
        if key not in first or t < first[key]:
            first[key] = t

    for p in sorted(results_dir.glob("*.csv")):
        with p.open(newline="", encoding="utf-8-sig") as fh:
            rd = csv.reader(fh)
            header = [h.strip().upper() for h in next(rd)]
            col = {h: i for i, h in enumerate(header)}
            integrated = "QUARTER END DATE" in col
            for row in rd:
                rows += 1
                rec = {h: (row[i].strip() if i < len(row) else "") for h, i in col.items()}
                if integrated:
                    if rec.get("TYPE OF SUBMISSION", "").lower() != "original":
                        continue
                    sym, pkey = rec.get("SYMBOL", ""), rec.get("QUARTER END DATE", "").title()
                    t = _dt(rec.get("EXCHANGE DISSEMINATION TIME", ""))
                else:
                    sym = names.get(norm(rec.get("COMPANY NAME", "")))
                    if sym is None:
                        unmatched.add(rec.get("COMPANY NAME", ""))
                        continue
                    pkey, t = rec.get("PERIOD ENDED", ""), _dt(rec.get("EXCHANGE DISSEMINATION TIME", ""))
                try:
                    period = datetime.strptime(pkey, "%d-%b-%Y").date()
                except ValueError:
                    continue
                if sym:
                    add(sym, t, period)
    out: dict[str, list[datetime]] = defaultdict(list)
    for (sym, _p), t in first.items():
        out[sym].append(t)
    meta = {"rows": rows, "events": len(first), "symbols": len(out), "late_dropped": late, "unmatched_names": len(unmatched)}
    return {k: sorted(v) for k, v in out.items()}, meta


def reaction_day(dates: list[date], t: datetime) -> int | None:
    """Market-day index of the reaction session: same day if released by 15:30 on a session, else the next."""
    d = t.date()
    k = bisect.bisect_left(dates, d)
    if k < len(dates) and dates[k] == d and t.time() <= MARKET_CLOSE:
        return k
    k = bisect.bisect_right(dates, d)
    return k if k < len(dates) else None


# ---------------------------------------------------------------- trades


def charges(buy_value: float, sell_value: float) -> float:
    """Equity delivery round trip in rupees (live schedule: Rs 20 an order, STT 0.1% each side)."""

    def leg(value: float, is_buy: bool) -> float:
        brokerage = 20.0
        stt = value * 0.001
        exchange = value * (0.00297 + 0.0001) / 100
        sebi = value * 0.0001 / 100
        gst = 0.18 * (brokerage + exchange + sebi)
        stamp = value * 0.00015 if is_buy else 0.0
        dp = 0.0 if is_buy else 21.83
        return brokerage + stt + exchange + sebi + gst + stamp + dp

    return leg(buy_value, True) + leg(sell_value, False)


@dataclass
class Trade:
    cand: str
    sym: str
    signal: date
    entry: date
    exit: date
    gross: float  # price return including slippage
    net: float  # minus charges at SLOT_RS
    net15: float  # slippage and charges at 1.5x
    hold: int
    controls: list[float]
    rank: int
    score: float

    @property
    def lead(self) -> float | None:
        return self.net - sum(self.controls) / len(self.controls) if self.controls else None


def simulate(s: Series, e: int, stop_fn, exit_fn, max_hold: int, slip: float):
    """Enter at the open of own session e; return (exit own index, raw return before slippage on exit)
    with slippage on both sides applied by the caller. None if the trade had not finished in the data.

    stop_fn(entry) -> stop price or None, checked against each session's low (a gap through it fills at
    the open). exit_fn(k) is a signal on session k's close that exits at the next open. max_hold counts
    the entry session as 1 and exits at that session's close.
    """
    if e >= len(s):
        return None
    entry = s.ao[e] * (1 + slip)
    stop = stop_fn(entry)
    for k in range(e, len(s)):
        if stop is not None and s.al[k] <= stop:
            px = s.ao[k] if s.ao[k] < stop else stop
            return k, px * (1 - slip) / entry - 1
        if k - e + 1 >= max_hold:
            return k, s.ac[k] * (1 - slip) / entry - 1
        if exit_fn(k):
            if k + 1 < len(s):
                return k + 1, s.ao[k + 1] * (1 - slip) / entry - 1
            return None
    return None


def slip_for(rank: int) -> float:
    return SLIP_LIQUID if rank <= LIQUID_N else SLIP_REST


RULES = {
    # (stop as a function of (series, signal own index, entry price), exit signal, max hold)
    "C3_MOMENTUM_BREAKOUT": (
        lambda s, i, entry: entry - 2 * s.atr20[i],
        lambda s, k: s.ac[k] < s.sma50[k],
        60,
    ),
    "C4_POST_RESULTS_DRIFT": (
        lambda s, i, entry: s.al[i],
        lambda s, k: False,
        21,  # exit at the close of the 20th session after the entry session
    ),
    "C5_RSI2_PULLBACK": (
        lambda s, i, entry: entry * 0.88,
        lambda s, k: s.ac[k] > s.sma5[k],
        10,
    ),
}


def run_one(cand: str, s: Series, i: int, rank: int, cost_mult: float = 1.0):
    """Trade signalled on own session i's close. Returns (exit own idx, gross, net) or None."""
    stop_rule, exit_rule, max_hold = RULES[cand]
    e = i + 1
    if e >= len(s) or s.o[e] > SLOT_RS:  # one share must fit the slot
        return None
    slip = slip_for(rank) * cost_mult
    r = simulate(s, e, lambda entry: stop_rule(s, i, entry), lambda k: exit_rule(s, k), max_hold, slip)
    if r is None:
        return None
    k, gross = r
    net = gross - cost_mult * charges(SLOT_RS, SLOT_RS * (1 + gross)) / SLOT_RS
    return k, gross, net


# ---------------------------------------------------------------- signals


def signals_c3(dates, series, uni: Universe, regime) -> dict[int, list]:
    out: dict[int, list] = defaultdict(list)
    for di, mem in enumerate(uni.members):
        if not regime[di] or dates[di] < SEL_START:
            continue
        rets = sorted(series[sym].ret126[i] for sym, i, _ in mem if not math.isnan(series[sym].ret126[i]))
        if len(rets) < 20:
            continue
        cut = rets[int(0.8 * (len(rets) - 1))]
        for sym, i, rank in mem:
            s = series[sym]
            if i < 252 or math.isnan(s.ret126[i]) or s.ret126[i] < cut:
                continue
            if s.ac[i] < s.hi252[i] or not (s.ac[i] > s.sma50[i] > s.sma200[i]):
                continue
            if math.isnan(s.vavg50[i]) or s.v[i] < 1.5 * s.vavg50[i]:
                continue
            out[di].append((s.ret126[i], sym, i, rank))
    return out


def signals_c5(dates, series, uni: Universe, regime) -> dict[int, list]:
    out: dict[int, list] = defaultdict(list)
    for di, mem in enumerate(uni.members):
        if not regime[di] or dates[di] < SEL_START:
            continue
        for sym, i, rank in mem:
            if rank > LIQUID_N:
                continue
            s = series[sym]
            if i < 200 or not (s.ac[i] > s.sma200[i]) or not (s.rsi2[i] < 5):
                continue
            out[di].append((-s.rsi2[i], sym, i, rank))
    return out


def c4_conditions(s: Series, i: int) -> float | None:
    if i < 51:
        return None
    ret = s.ac[i] / s.ac[i - 1] - 1
    rng = s.h[i] - s.l[i]
    if ret < 0.04 or rng <= 0 or (s.c[i] - s.l[i]) / rng < 0.75:
        return None
    if math.isnan(s.vavg50[i]) or s.v[i] < 2 * s.vavg50[i]:
        return None
    return ret


def signals_c4(dates, series, uni: Universe, events: dict[str, list[datetime]]):
    out: dict[int, list] = defaultdict(list)
    reaction: dict[str, set[int]] = defaultdict(set)  # own indices of reaction sessions
    n_react = 0
    for sym, times in events.items():
        s = series.get(sym)
        if s is None:
            continue
        for t in times:
            di = reaction_day(dates, t)
            if di is None:
                continue
            i = s.own_index(di)
            if i is None:
                continue
            reaction[sym].add(i)
    for sym, idxs in reaction.items():
        s = series[sym]
        for i in idxs:
            if dates[s.di[i]] < SEL_START:
                continue
            n_react += 1
            rank = uni.rank[sym][i]
            if rank == 0:
                continue
            ret = c4_conditions(s, i)
            if ret is not None:
                out[s.di[i]].append((ret, sym, i, rank))
    return out, reaction, n_react


# ---------------------------------------------------------------- portfolio and controls


def control_c3_c5(cand, series, uni: Universe, di: int, exclude: str, rng: random.Random) -> list[float]:
    pool = [
        (sym, i, rank)
        for sym, i, rank in uni.members[di]
        if sym != exclude
        and (cand != "C5_RSI2_PULLBACK" or rank <= LIQUID_N)
        and series[sym].ac[i] > series[sym].sma200[i]
    ]
    out: list[float] = []
    tries = 0
    while pool and len(out) < N_CONTROLS and tries < 4 * N_CONTROLS:
        tries += 1
        sym, i, rank = rng.choice(pool)
        r = run_one(cand, series[sym], i, rank)
        if r is not None:
            out.append(r[2])
    return out


def control_c4(series, sym: str, i: int, reaction: set[int], rank: int, rng: random.Random) -> list[float]:
    s = series[sym]
    pool = [j for j in range(max(51, i - 60), min(len(s) - 1, i + 61)) if j not in reaction and j != i]
    out: list[float] = []
    tries = 0
    while pool and len(out) < N_CONTROLS and tries < 4 * N_CONTROLS:
        tries += 1
        r = run_one("C4_POST_RESULTS_DRIFT", s, rng.choice(pool), rank)
        if r is not None:
            out.append(r[2])
    return out


def portfolio(cand, dates, series, uni, sigs: dict[int, list], control_fn) -> list[Trade]:
    rng = random.Random(f"{SEED}:{cand}")
    open_pos: list[tuple[int, str]] = []  # (exit market-day index, symbol)
    trades: list[Trade] = []
    for di in sorted(sigs):
        cands = sorted(sigs[di], key=lambda x: (-x[0], x[1]))
        new = 0
        for score, sym, i, rank in cands:
            if new >= MAX_NEW:
                break
            s = series[sym]
            if i + 1 >= len(s):
                continue
            entry_di = s.di[i + 1]
            open_pos = [(x, y) for x, y in open_pos if x >= entry_di]
            if len(open_pos) >= SLOTS or any(y == sym for _, y in open_pos):
                continue
            r = run_one(cand, s, i, rank)
            if r is None:
                continue
            k, gross, net = r
            r15 = run_one(cand, s, i, rank, cost_mult=1.5)
            open_pos.append((s.di[k], sym))
            new += 1
            trades.append(
                Trade(
                    cand,
                    sym,
                    dates[di],
                    dates[entry_di],
                    dates[s.di[k]],
                    gross,
                    net,
                    r15[2] if r15 else net,
                    k - i,
                    control_fn(sym, i, di, rank, rng),
                    rank,
                    score,
                )
            )
    return trades


# ---------------------------------------------------------------- statistics


def month_block_ci(rows: list[tuple[date, float]], level: float, seed: int) -> tuple[float, float, float]:
    """Mean and a month-block bootstrap percentile interval."""
    if not rows:
        return math.nan, math.nan, math.nan
    by: dict[tuple[int, int], list[float]] = defaultdict(list)
    for d, v in rows:
        by[(d.year, d.month)].append(v)
    blocks = list(by.values())
    mean = sum(v for _, v in rows) / len(rows)
    if len(blocks) < 2:
        return mean, math.nan, math.nan
    rng = random.Random(seed)
    means = []
    for _ in range(BOOT):
        tot = cnt = 0
        for _b in blocks:
            blk = blocks[rng.randrange(len(blocks))]
            tot += sum(blk)
            cnt += len(blk)
        means.append(tot / cnt)
    means.sort()
    a = (1 - level) / 2
    return mean, means[int(a * (BOOT - 1))], means[int((1 - a) * (BOOT - 1))]


def max_drawdown_rs(trades: list[Trade]) -> float:
    eq = peak = dd = 0.0
    for t in sorted(trades, key=lambda t: t.exit):
        eq += t.net * SLOT_RS
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return dd


def evaluate(trades: list[Trade], subperiods=SUBPERIODS, level: float = CI_LEVEL, seed: int = SEED) -> dict:
    main = [(t.entry, t.net) for t in trades]
    lead = [(t.entry, t.lead) for t in trades if t.lead is not None]
    m, lo, hi = month_block_ci(main, level, seed)
    lm, llo, lhi = month_block_ci(lead, level, seed + 1)
    pos = sum(t.net for t in trades if t.net > 0)
    neg = -sum(t.net for t in trades if t.net < 0)
    pf = pos / neg if neg > 0 else math.inf
    m15 = sum(t.net15 for t in trades) / len(trades) if trades else math.nan
    periods = {}
    for a, b, name in subperiods:
        xs = [t.net for t in trades if a <= t.entry <= b]
        periods[name] = (len(xs), sum(xs) / len(xs) if xs else math.nan)
    pos_periods = sum(1 for n, v in periods.values() if n and v > 0)
    checks = {
        "n >= 100": len(trades) >= 100,
        "mean > 0, CI low > 0": m > 0 and lo > 0,
        "lead CI low > 0": (not math.isnan(llo)) and llo > 0,
        "PF >= 1.1": pf >= 1.1,
        "mean > 0 at 1.5x costs": m15 > 0,
        "positive in >= 2 of 3 periods": pos_periods >= 2,
    }
    n = len(trades) or 1
    months = {(t.entry.year, t.entry.month) for t in trades}
    return {
        "n": len(trades),
        "mean_net_pct": m * 100,
        "ci_pct": [lo * 100, hi * 100],
        "lead_pct": lm * 100,
        "lead_ci_pct": [llo * 100, lhi * 100],
        "pf": pf,
        "mean_1p5x_pct": m15 * 100,
        "periods_pct": {k: [c, v * 100] for k, (c, v) in periods.items()},
        "checks": checks,
        "pass": all(checks.values()),
        "diag": {
            "gross_pct": sum(t.gross for t in trades) / n * 100,
            "win_rate": sum(1 for t in trades if t.net > 0) / n,
            "avg_hold_sessions": sum(t.hold for t in trades) / n,
            "worst_pct": min((t.net for t in trades), default=math.nan) * 100,
            "max_drawdown_rs": max_drawdown_rs(trades),
            "trades_per_month": len(trades) / max(1, len(months)),
            "control_mean_pct": (
                sum(sum(t.controls) / len(t.controls) for t in trades if t.controls)
                / max(1, sum(1 for t in trades if t.controls))
                * 100
            ),
        },
    }


# ---------------------------------------------------------------- main


def fmt(name: str, ev: dict) -> str:
    c = ev["checks"]
    marks = "  ".join(f"[{'x' if v else ' '}] {k}" for k, v in c.items())
    d = ev["diag"]
    per = "  ".join(f"{k} n{n} {v:+.2f}%" for k, (n, v) in ev["periods_pct"].items())
    return (
        f"{name}\n"
        f"  n {ev['n']}  net {ev['mean_net_pct']:+.3f}% [{ev['ci_pct'][0]:+.3f}, {ev['ci_pct'][1]:+.3f}]  "
        f"lead vs control {ev['lead_pct']:+.3f}% [{ev['lead_ci_pct'][0]:+.3f}, {ev['lead_ci_pct'][1]:+.3f}]  "
        f"PF {ev['pf']:.2f}  at 1.5x {ev['mean_1p5x_pct']:+.3f}%\n"
        f"  gross {d['gross_pct']:+.3f}%  control {d['control_mean_pct']:+.3f}%  win {d['win_rate']:.2f}  "
        f"hold {d['avg_hold_sessions']:.1f}  worst {d['worst_pct']:+.1f}%  maxDD Rs {d['max_drawdown_rs']:,.0f}  "
        f"trades/month {d['trades_per_month']:.1f}\n"
        f"  periods: {per}\n  {marks}\n  => {'PASS' if ev['pass'] else 'FAIL'}"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cm-dir", type=Path, required=True)
    ap.add_argument("--nifty", type=Path, required=True)
    ap.add_argument("--results-dir", type=Path, required=True)
    ap.add_argument("--names", type=Path, action="append", default=[])
    ap.add_argument("--json", type=Path)
    ap.add_argument("--trades-csv", type=Path)
    a = ap.parse_args(argv)

    dates, series = load_market(a.cm_dir, SEL_END)
    print(f"sessions {len(dates)} {dates[0]}..{dates[-1]}  shares {len(series)}", flush=True)
    uni = build_universe(dates, series)
    used = {sym for mem in uni.members for sym, _, _ in mem}
    for sym in list(series):
        if sym in used:
            prepare(series[sym])
        else:
            del series[sym]
    print(f"shares ever in the top {UNIVERSE_N}: {len(series)}", flush=True)
    regime = nifty_regime(a.nifty, dates)

    names = load_names(a.names)
    events, emeta = load_results(a.results_dir, names)
    s4, reaction, n_react = signals_c4(dates, series, uni, events)
    emeta["reaction_sessions_in_period"] = n_react
    emeta["c4_signals"] = sum(len(v) for v in s4.values())
    print(f"results calendar: {emeta}", flush=True)

    sig = {
        "C3_MOMENTUM_BREAKOUT": signals_c3(dates, series, uni, regime),
        "C4_POST_RESULTS_DRIFT": s4,
        "C5_RSI2_PULLBACK": signals_c5(dates, series, uni, regime),
    }
    ctl = {
        "C3_MOMENTUM_BREAKOUT": lambda sym, i, di, rank, rng: control_c3_c5(
            "C3_MOMENTUM_BREAKOUT", series, uni, di, sym, rng
        ),
        "C4_POST_RESULTS_DRIFT": lambda sym, i, di, rank, rng: control_c4(series, sym, i, reaction[sym], rank, rng),
        "C5_RSI2_PULLBACK": lambda sym, i, di, rank, rng: control_c3_c5("C5_RSI2_PULLBACK", series, uni, di, sym, rng),
    }
    res: dict = {"meta": {"sessions": len(dates), "results": emeta}, "candidates": {}}
    all_trades: list[Trade] = []
    print("=" * 100)
    print(f"PRO SWING STUDY  selection {SEL_START}..{SEL_END}  CI {CI_LEVEL:.0%}  validation data NOT used")
    print("=" * 100)
    for cand in CANDIDATES:
        ts = portfolio(cand, dates, series, uni, sig[cand], ctl[cand])
        subs = SUBPERIODS
        ev = evaluate(ts, subs)
        ev["signals"] = sum(len(v) for v in sig[cand].values())
        res["candidates"][cand] = ev
        all_trades += ts
        print(fmt(f"{cand}  (signals {ev['signals']})", ev), flush=True)

    # C4 control (b): every non-results day in the universe that meets the same conditions
    b_nets = []
    for sym, s in series.items():
        rs = reaction.get(sym, set())
        for i in range(51, len(s) - 1):
            if i in rs or dates[s.di[i]] < date(2015, 1, 1):
                continue
            rank = uni.rank[sym][i]
            if rank and c4_conditions(s, i) is not None:
                r = run_one("C4_POST_RESULTS_DRIFT", s, i, rank)
                if r is not None:
                    b_nets.append((dates[s.di[i]], r[2]))
    bm, blo, bhi = month_block_ci(b_nets, CI_LEVEL, SEED + 9)
    res["c4_control_b"] = {"n": len(b_nets), "mean_pct": bm * 100, "ci_pct": [blo * 100, bhi * 100]}
    print(
        f"C4 control (b), big up-days without results, all of them: n {len(b_nets)}  "
        f"net {bm * 100:+.3f}% [{blo * 100:+.3f}, {bhi * 100:+.3f}]  (information)"
    )
    passed = [c for c in CANDIDATES if res["candidates"][c]["pass"]]
    print(f"\nPASSED: {', '.join(passed) if passed else 'none'}")
    print("=" * 100)
    if a.json:
        a.json.write_text(json.dumps(res, indent=1, default=str))
    if a.trades_csv:
        with a.trades_csv.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["cand", "sym", "signal", "entry", "exit", "gross", "net", "net15", "hold", "control_mean", "rank"])
            for t in all_trades:
                cm = sum(t.controls) / len(t.controls) if t.controls else ""
                w.writerow([t.cand, t.sym, t.signal, t.entry, t.exit, t.gross, t.net, t.net15, t.hold, cm, t.rank])
    return 0


if __name__ == "__main__":
    sys.exit(main())
