"""Edge scan: five pre-registered intraday rules on NIFTY 200 5-minute candles.

RESEARCH ONLY. Reads CSV candles from a directory, writes a report to stdout and
optionally JSON / CSV files. It imports nothing from the application, touches no
database and cannot place an order.

The rules, parameters and pass criterion are fixed in
docs/research/edge-scan-prereg-2026-12-01.md, committed before the first run.
Costs and the session-block bootstrap come from setup_study.py (same directory).

Data layout: <data-dir>/<SYMBOL>.csv.gz, no header, rows
``2022-01-03T09:15,open,high,low,close,volume`` (IST). '&' in a symbol is '_'
in the file name. NIFTY50.csv.gz is the index.

The holdout (2025-07-01 onwards) is dropped at load and asserted absent.

    python -I edge_scan.py --data-dir /data5m --universe /universe.json \
        --watchlist-dir /wl33 --json out.json --trades-csv trades.csv
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import os
import random
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from setup_study import HOLDOUT_START, Params, cost_fraction, dir_to_token, round_trip_charges  # noqa: E402

NAN = float("nan")
NBARS = 75  # 09:15 .. 15:25, 5-minute
MIN_BARS = 60
WARMUP_FROM = date(2022, 1, 1)
DEFAULT_FROM = date(2022, 4, 1)
DEFAULT_TO = date(2025, 6, 30)
NIFTY_FILE = "NIFTY50"


def bar(hh: int, mm: int) -> int:
    return (hh * 60 + mm - (9 * 60 + 15)) // 5


B_0930 = bar(9, 30)  # 3
B_0940 = bar(9, 40)  # 5
B_1125 = bar(11, 25)  # last bar whose close is <= 11:30
B_1255 = bar(12, 55)
B_1300 = bar(13, 0)
B_1445 = bar(14, 45)
B_1455 = bar(14, 55)  # close of this bar = 15:00, the live flat time
B_1510 = bar(15, 10)  # close = 15:15

FAMILIES = ("S1_ORB_RVOL_CLOSE", "S2_SIP_ORB", "S3_PM_TREND", "S4_NR7_BREAKOUT", "I1_NIFTY_MOMENTUM")
TRIALS = len(FAMILIES)
CI_LEVEL = 1 - 0.05 / TRIALS  # Bonferroni: 99%
PERIODS = (
    ("FY23", date(2022, 4, 1), date(2023, 3, 31)),
    ("FY24", date(2023, 4, 1), date(2024, 3, 31)),
    ("Apr24-Jun25", date(2024, 4, 1), date(2025, 6, 30)),
)


@dataclass(frozen=True)
class Cfg:
    rvol15_min: float = 2.0
    rvol15_hist: int = 20
    rvol5_min: float = 1.0
    rvol5_hist: int = 14
    min_hist: int = 10
    sip_top: int = 20
    sip_stop_atr: float = 0.10
    sip_floor: float = 0.002
    sip_min_price: float = 50.0
    pm_top: int = 3
    pm_min_score: float = 1.0
    stop_atr: float = 0.5
    min_stop: float = 0.008
    max_stop: float = 0.03
    baseline_draws: int = 5
    baseline_window: int = 60
    index_slip_bps: float = 1.0
    seed: int = 20261201


# ---------------------------------------------------------------- data


@dataclass
class Day:
    session: date
    o: list = field(default_factory=lambda: [NAN] * NBARS)
    h: list = field(default_factory=lambda: [NAN] * NBARS)
    lo: list = field(default_factory=lambda: [NAN] * NBARS)
    c: list = field(default_factory=lambda: [NAN] * NBARS)
    v: list = field(default_factory=lambda: [0.0] * NBARS)

    def first_open(self) -> float:
        for x in self.o:
            if not math.isnan(x):
                return x
        return NAN

    def close_at_or_before(self, i: int) -> float:
        for k in range(i, -1, -1):
            if not math.isnan(self.c[k]):
                return self.c[k]
        return NAN

    def last_close(self) -> float:
        return self.close_at_or_before(NBARS - 1)

    def high(self) -> float:
        return max((x for x in self.h if not math.isnan(x)), default=NAN)

    def low(self) -> float:
        return min((x for x in self.lo if not math.isnan(x)), default=NAN)


def file_symbol(symbol: str) -> str:
    return symbol.replace("&", "_")


def load_file(path: Path, start: date, end: date, unsealed: bool = False) -> list[Day]:
    """One symbol's sessions in [start, end]; rows after ``end`` are never kept.

    The holdout (HOLDOUT_START onwards) is cut unless ``unsealed`` is passed, which
    only the one-time holdout run does (docs/research/holdout-prereg-2026-12-01.md).
    """
    if not unsealed:
        end = min(end, HOLDOUT_START - timedelta(days=1))
    days: dict[date, Day] = {}
    with gzip.open(path, "rt", newline="") as fh:
        for row in csv.reader(fh):
            if not row or row[0][:1] not in "0123456789":
                continue
            stamp = row[0]
            d = date(int(stamp[0:4]), int(stamp[5:7]), int(stamp[8:10]))
            if d < start or d > end:
                continue
            i = bar(int(stamp[11:13]), int(stamp[14:16]))
            if not 0 <= i < NBARS:
                continue
            day = days.get(d)
            if day is None:
                day = days[d] = Day(d)
            day.o[i], day.h[i], day.lo[i], day.c[i] = (float(x) for x in row[1:5])
            day.v[i] = float(row[5]) if len(row) > 5 and row[5] else 0.0
    out = [days[d] for d in sorted(days) if sum(1 for x in days[d].c if not math.isnan(x)) >= MIN_BARS]
    assert all(x.session <= end and (unsealed or x.session < HOLDOUT_START) for x in out)
    return out


# ---------------------------------------------------------------- features


@dataclass
class Feat:
    prev_close: float = NAN
    prev_high: float = NAN
    prev_low: float = NAN
    atr: float = NAN  # rupees, Wilder 14 through the previous session
    nr7: bool = False
    rvol15: float = NAN
    rvol5: float = NAN


def features(days: list[Day], cfg: Cfg) -> list[Feat]:
    out = []
    atr = NAN
    trs: list[float] = []
    ranges: list[float] = []
    v15: list[float] = []
    v5: list[float] = []
    for k, d in enumerate(days):
        f = Feat()
        if k:
            p = days[k - 1]
            f.prev_close, f.prev_high, f.prev_low = p.last_close(), p.high(), p.low()
            f.atr = atr
            f.nr7 = len(ranges) >= 7 and ranges[-1] <= min(ranges[-7:])
        first15 = sum(d.v[0:B_0930])
        if len(v15) >= cfg.min_hist:
            hist = v15[-cfg.rvol15_hist :]
            base = sum(hist) / len(hist)
            f.rvol15 = first15 / base if base > 0 else NAN
        if len(v5) >= cfg.min_hist:
            hist = v5[-cfg.rvol5_hist :]
            base = sum(hist) / len(hist)
            f.rvol5 = d.v[0] / base if base > 0 else NAN
        out.append(f)
        # update with today, for tomorrow
        hi, lo = d.high(), d.low()
        tr = hi - lo if not k else max(hi - lo, abs(hi - f.prev_close), abs(lo - f.prev_close))
        trs.append(tr)
        if len(trs) == 14:
            atr = sum(trs) / 14
        elif len(trs) > 14:
            atr = (atr * 13 + tr) / 14
        ranges.append(hi - lo)
        v15.append(first15)
        v5.append(d.v[0])
    return out


# ---------------------------------------------------------------- exits


def simulate(day: Day, entry_idx: int, side: int, entry: float, stop: float, exit_idx: int, stop_order: bool) -> float:
    """Exit price: stop first (gap-through at the open), else the close of ``exit_idx``."""
    for i in range(entry_idx, exit_idx + 1):
        o, h, lo = day.o[i], day.h[i], day.lo[i]
        if math.isnan(o):
            continue
        if side > 0:
            if i > entry_idx and o <= stop:
                return o
            if lo <= stop:
                return stop
        else:
            if i > entry_idx and o >= stop:
                return o
            if h >= stop:
                return stop
    px = day.close_at_or_before(exit_idx)
    return px if not math.isnan(px) else entry


def clamp_stop(pct: float, cfg: Cfg) -> float | None:
    if not pct > 0 or math.isnan(pct):
        return None
    pct = max(pct, cfg.min_stop)
    return None if pct > cfg.max_stop else pct


# ---------------------------------------------------------------- trades


@dataclass
class Trade:
    family: str
    symbol: str
    session: date
    side: int
    entry_idx: int
    entry: float
    exit: float
    stop_pct: float
    gross: float  # fraction of entry
    cost: float  # fraction of entry
    base: list = field(default_factory=list)  # baseline net R draws
    rank: float = 0.0

    @property
    def net_r(self) -> float:
        return (self.gross - self.cost) / self.stop_pct

    def net_r_at(self, mult: float) -> float:
        return (self.gross - mult * self.cost) / self.stop_pct

    @property
    def base_r(self) -> float:
        return sum(self.base) / len(self.base) if self.base else NAN


PARAMS = Params()


def _cost(side: int, entry: float, exit_price: float, stop_pct: float) -> float:
    return cost_fraction(side, entry, exit_price, stop_pct, PARAMS)


def make_trade(family, symbol, day, side, entry_idx, entry, stop_pct, exit_idx, stop_order, rank=0.0) -> Trade:
    stop = entry * (1 - side * stop_pct)
    px = simulate(day, entry_idx, side, entry, stop, exit_idx, stop_order)
    gross = side * (px - entry) / entry
    return Trade(
        family,
        symbol,
        day.session,
        side,
        entry_idx,
        entry,
        px,
        stop_pct,
        gross,
        _cost(side, entry, px, stop_pct),
        rank=rank,
    )


def baseline(trade: Trade, days: list[Day], k: int, exit_idx: int, cfg: Cfg, rng: random.Random) -> list[float]:
    lo, hi = max(0, k - cfg.baseline_window), min(len(days) - 1, k + cfg.baseline_window)
    pool = [j for j in range(lo, hi + 1) if j != k]
    out = []
    for _ in range(cfg.baseline_draws):
        for _attempt in range(20):
            j = rng.choice(pool)
            d = days[j]
            entry = d.o[trade.entry_idx]
            if not math.isnan(entry):
                break
        else:
            continue
        stop = entry * (1 - trade.side * trade.stop_pct)
        px = simulate(d, trade.entry_idx, trade.side, entry, stop, exit_idx, False)
        gross = trade.side * (px - entry) / entry
        out.append((gross - _cost(trade.side, entry, px, trade.stop_pct)) / trade.stop_pct)
    return out


def first_valid(day: Day, i: int) -> int | None:
    while i < NBARS and math.isnan(day.o[i]):
        i += 1
    return i if i < NBARS else None


def detect_s1(day: Day, f: Feat, cfg: Cfg):
    if math.isnan(f.rvol15) or f.rvol15 < cfg.rvol15_min:
        return None
    hs = [x for x in day.h[0:B_0930] if not math.isnan(x)]
    ls = [x for x in day.lo[0:B_0930] if not math.isnan(x)]
    if len(hs) < B_0930:
        return None
    orh, orl = max(hs), min(ls)
    for i in range(B_0930, B_1125 + 1):
        c = day.c[i]
        if math.isnan(c) or not (c > orh or c < orl):
            continue
        side = 1 if c > orh else -1
        j = first_valid(day, i + 1)
        if j is None or j > B_1455:
            return None
        entry = day.o[j]
        raw = (entry - orl) / entry if side > 0 else (orh - entry) / entry
        pct = clamp_stop(raw, cfg)
        return None if pct is None else (side, j, entry, pct, False)
    return None


def detect_s2(day: Day, f: Feat, cfg: Cfg):
    """Returns (side, entry_idx, entry, stop_pct, stop_order) if the stop-entry fills."""
    o0, c0, h0, l0 = day.o[0], day.c[0], day.h[0], day.lo[0]
    if any(math.isnan(x) for x in (o0, c0, h0, l0, f.atr)) or c0 == o0:
        return None
    side = 1 if c0 > o0 else -1
    level = h0 if side > 0 else l0
    for j in range(1, B_1455 + 1):
        o, h, lo = day.o[j], day.h[j], day.lo[j]
        if math.isnan(o):
            continue
        if side > 0 and h >= level:
            entry = max(o, level)
        elif side < 0 and lo <= level:
            entry = min(o, level)
        else:
            continue
        pct = max(cfg.sip_stop_atr * f.atr / entry, cfg.sip_floor)
        return (side, j, entry, pct, True)
    return None


def detect_s3(day: Day, f: Feat, cfg: Cfg):
    """Every day's candidate with its score; the cross-sectional pick happens later."""
    op, c = day.first_open(), day.c[B_1255]
    entry = day.o[B_1300]
    if any(math.isnan(x) for x in (op, c, entry, f.atr, f.prev_close)) or f.atr <= 0:
        return None
    score = (c / op - 1) / (f.atr / f.prev_close)
    if abs(score) < cfg.pm_min_score:
        return None
    side = 1 if score > 0 else -1
    pct = clamp_stop(cfg.stop_atr * f.atr / entry, cfg)
    return None if pct is None else (side, B_1300, entry, pct, False, score)


def detect_s4(day: Day, f: Feat, cfg: Cfg):
    if not f.nr7 or math.isnan(f.atr) or math.isnan(f.prev_high):
        return None
    for i in range(B_0930, B_1255 + 1):
        c = day.c[i]
        if math.isnan(c) or not (c > f.prev_high or c < f.prev_low):
            continue
        side = 1 if c > f.prev_high else -1
        j = first_valid(day, i + 1)
        if j is None or j > B_1455:
            return None
        entry = day.o[j]
        pct = clamp_stop(cfg.stop_atr * f.atr / entry, cfg)
        return None if pct is None else (side, j, entry, pct, False)
    return None


def scan_symbol(args) -> dict:
    """Worker: every candidate trade for one symbol, each with its baseline draws."""
    path, symbol, start, end, cfg = args
    days = load_file(Path(path), WARMUP_FROM, end)
    feats = features(days, cfg)
    rng = random.Random(f"{cfg.seed}:{symbol}")
    out: dict[str, list[Trade]] = defaultdict(list)
    for k, (d, f) in enumerate(zip(days, feats, strict=True)):
        if d.session < start:
            continue
        for family, det in (
            ("S1_ORB_RVOL_CLOSE", detect_s1),
            ("S2_SIP_ORB", detect_s2),
            ("S3_PM_TREND", detect_s3),
            ("S4_NR7_BREAKOUT", detect_s4),
        ):
            if family == "S2_SIP_ORB" and (
                math.isnan(f.rvol5) or f.rvol5 < cfg.rvol5_min or d.first_open() < cfg.sip_min_price
            ):
                continue
            hit = det(d, f, cfg)
            if hit is None:
                continue
            side, j, entry, pct, stop_order = hit[:5]
            rank = hit[5] if family == "S3_PM_TREND" else (f.rvol5 if family == "S2_SIP_ORB" else 0.0)
            t = make_trade(family, symbol, d, side, j, entry, pct, B_1455, stop_order, rank)
            t.base = baseline(t, days, k, B_1455, cfg, rng)
            out[family].append(t)
    return {"symbol": symbol, "trades": out, "sessions": len([d for d in days if d.session >= start])}


# ---------------------------------------------------------------- index family


def index_cost_bps(price: float, notional: float, slip_bps: float) -> float:
    """NIFTYBEES intraday: the equity schedule (STT 0.025% on an intraday sell applies to ETF units too)."""
    return round_trip_charges(notional, notional) / notional * 1e4 + 2 * slip_bps


def futures_cost_bps(notional: float = 1_300_000.0, slip_bps: float = 0.5) -> float:
    """NIFTY futures, one lot (information only): Rs 20 an order, STT 0.02% sell,
    NSE 0.00173%, SEBI 0.0001%, GST 18% on brokerage+exchange+SEBI, stamp 0.002% buy."""
    brokerage = 40.0
    exchange = notional * 2 * 0.00173 / 100
    sebi = notional * 2 * 0.0001 / 100
    total = (
        brokerage
        + notional * 0.02 / 100
        + exchange
        + sebi
        + 0.18 * (brokerage + exchange + sebi)
        + notional * 0.002 / 100
    )
    return total / notional * 1e4 + 2 * slip_bps


def scan_index(path: Path, start: date, end: date, cfg: Cfg) -> list[dict]:
    days = load_file(path, WARMUP_FROM, end)
    rng = random.Random(f"{cfg.seed}:index")
    out = []
    for k in range(1, len(days)):
        d, p = days[k], days[k - 1]
        if d.session < start:
            continue
        prev, c1 = p.last_close(), d.c[B_0940]
        entry, exit_px = d.o[B_1445], d.close_at_or_before(B_1510)
        if any(math.isnan(x) for x in (prev, c1, entry, exit_px)) or c1 == prev:
            continue
        side = 1 if c1 > prev else -1
        move = (exit_px / entry - 1) * 1e4
        out.append(
            {"session": d.session, "side": side, "gross_bps": side * move, "base_gross_bps": rng.choice((1, -1)) * move}
        )
    return out


# ---------------------------------------------------------------- statistics


def block_ci(values: list[tuple[date, float]], level: float, seed: int, resamples: int = 2000) -> tuple[float, float]:
    by_day: dict[date, list[float]] = defaultdict(list)
    for d, x in values:
        by_day[d].append(x)
    blocks = [(sum(v), len(v)) for v in by_day.values()]
    if len(blocks) < 2:
        return (NAN, NAN)
    rng = random.Random(seed)
    k = len(blocks)
    means = []
    for _ in range(resamples):
        s = n = 0
        for _ in range(k):
            bs, bn = blocks[rng.randrange(k)]
            s += bs
            n += bn
        means.append(s / n)
    means.sort()
    tail = (1 - level) / 2
    return (means[int(tail * resamples)], means[min(resamples - 1, int((1 - tail) * resamples))])


def stats(values: list[tuple[date, float]], seed: int) -> dict:
    if not values:
        return {"n": 0}
    xs = [x for _, x in values]
    wins, losses = sum(x for x in xs if x > 0), -sum(x for x in xs if x < 0)
    lo, hi = block_ci(values, CI_LEVEL, seed)
    return {
        "n": len(xs),
        "days": len({d for d, _ in values}),
        "mean": sum(xs) / len(xs),
        "ci_low": lo,
        "ci_high": hi,
        "win_rate": sum(1 for x in xs if x > 0) / len(xs),
        "pf": wins / losses if losses > 0 else math.inf,
        "total": sum(xs),
    }


def evaluate(
    main: list[tuple[date, float]], lead: list[tuple[date, float]], stressed: list[tuple[date, float]], seed: int
) -> dict:
    s = stats(main, seed)
    ld = stats(lead, seed + 1)
    st = stats(stressed, seed + 2)
    periods = {}
    for name, a, b in PERIODS:
        xs = [x for d, x in main if a <= d <= b]
        periods[name] = {"n": len(xs), "mean": (sum(xs) / len(xs)) if xs else NAN}
    positive_periods = sum(1 for p in periods.values() if p["n"] and p["mean"] > 0)
    checks = {
        "n >= 100": s.get("n", 0) >= 100,
        "mean > 0, 99% CI low > 0": s.get("n", 0) > 0 and s["mean"] > 0 and s["ci_low"] > 0,
        "lead over random, 99% CI low > 0": ld.get("n", 0) > 0 and ld["mean"] > 0 and ld["ci_low"] > 0,
        "PF >= 1.1": s.get("n", 0) > 0 and s["pf"] >= 1.1,
        "mean at 1.5x costs > 0": st.get("n", 0) > 0 and st["mean"] > 0,
        ">= 2 of 3 periods positive": positive_periods >= 2,
    }
    return {
        "summary": s,
        "lead": ld,
        "stressed": st,
        "periods": periods,
        "checks": checks,
        "pass": all(checks.values()),
    }


# ---------------------------------------------------------------- selection


def select(family: str, trades: list[Trade], cfg: Cfg, universe_filter: set[str] | None) -> list[Trade]:
    if family == "S1_ORB_RVOL_CLOSE":
        return [t for t in trades if universe_filter is None or t.symbol not in universe_filter]
    if family == "S2_SIP_ORB":
        by_day: dict[date, list[Trade]] = defaultdict(list)
        for t in trades:
            by_day[t.session].append(t)
        return [t for d in sorted(by_day) for t in sorted(by_day[d], key=lambda t: -t.rank)[: cfg.sip_top]]
    if family == "S3_PM_TREND":
        by_day = defaultdict(list)
        for t in trades:
            by_day[t.session].append(t)
        out = []
        for d in sorted(by_day):
            longs = sorted((t for t in by_day[d] if t.side > 0), key=lambda t: -t.rank)[: cfg.pm_top]
            shorts = sorted((t for t in by_day[d] if t.side < 0), key=lambda t: t.rank)[: cfg.pm_top]
            out += longs + shorts
        return out
    return trades


# ---------------------------------------------------------------- report


def fmt(s: dict, unit: str = "R") -> str:
    if not s.get("n"):
        return "     0"
    pf = "inf" if math.isinf(s["pf"]) else f"{s['pf']:.2f}"
    return (
        f"{s['n']:>6} {s['mean']:+8.3f}{unit} [{s['ci_low']:+.3f}, {s['ci_high']:+.3f}]"
        f" win {s['win_rate']:4.0%}  PF {pf:>5}  sum {s['total']:+.1f}"
    )


def run(data_dir: Path, universe_path: Path, watchlist_dir: Path | None, start: date, end: date, jobs: int, cfg: Cfg):
    if end >= HOLDOUT_START:
        raise SystemExit("refusing: the holdout from 2025-07-01 is sealed")
    universe = json.loads(universe_path.read_text())
    tok_to_sym = {tok: sym for tok, sym, _sector in universe}
    wl = None
    if watchlist_dir is not None:
        wl = {
            tok_to_sym[dir_to_token(p.name)]
            for p in watchlist_dir.iterdir()
            if p.is_dir() and dir_to_token(p.name) in tok_to_sym
        }
    tasks = []
    for _tok, sym, _sector in universe:
        path = data_dir / f"{file_symbol(sym)}.csv.gz"
        if path.exists():
            tasks.append((str(path), sym, start, end, cfg))
    by_family: dict[str, list[Trade]] = defaultdict(list)
    sessions = 0
    with ProcessPoolExecutor(max_workers=jobs) as ex:
        for res in ex.map(scan_symbol, tasks, chunksize=4):
            sessions = max(sessions, res["sessions"])
            for fam, ts in res["trades"].items():
                by_family[fam].extend(ts)
    results = {
        "meta": {
            "from": start.isoformat(),
            "to": end.isoformat(),
            "symbols": len(tasks),
            "watchlist_excluded_from_S1": sorted(wl) if wl else [],
            "max_sessions": sessions,
            "ci_level": CI_LEVEL,
        },
        "families": {},
    }
    selected: dict[str, list[Trade]] = {}
    for fam in FAMILIES[:4]:
        ts = select(fam, by_family.get(fam, []), cfg, wl)
        selected[fam] = ts
        main = [(t.session, t.net_r) for t in ts]
        lead = [(t.session, t.net_r - t.base_r) for t in ts if t.base]
        stressed = [(t.session, t.net_r_at(1.5)) for t in ts]
        ev = evaluate(main, lead, stressed, cfg.seed)
        n = len(ts) or 1
        ev["diag"] = {
            "gross_bps": sum(t.gross for t in ts) / n * 1e4,
            "cost_bps": sum(t.cost for t in ts) / n * 1e4,
            "gross_r": sum(t.gross / t.stop_pct for t in ts) / n,
            "cost_r": sum(t.cost / t.stop_pct for t in ts) / n,
            "median_stop_pct": sorted(t.stop_pct for t in ts)[len(ts) // 2] * 100 if ts else NAN,
            "long_share": sum(1 for t in ts if t.side > 0) / n,
            "baseline_r": stats([(t.session, t.base_r) for t in ts if t.base], cfg.seed + 3),
            "candidates_before_selection": len(by_family.get(fam, [])),
        }
        if fam == "S1_ORB_RVOL_CLOSE":
            wl_ts = [t for t in by_family.get(fam, []) if wl and t.symbol in wl]
            ev["diag"]["watchlist33_same_rule"] = stats([(t.session, t.net_r) for t in wl_ts], cfg.seed + 4)
        results["families"][fam] = ev
    idx_path = data_dir / f"{NIFTY_FILE}.csv.gz"
    idx = scan_index(idx_path, start, end, cfg) if idx_path.exists() else []
    if idx:
        cost = index_cost_bps(0, 50_000.0, cfg.index_slip_bps)
        fut = futures_cost_bps()
        main = [(r["session"], r["gross_bps"] - cost) for r in idx]
        lead = [(r["session"], r["gross_bps"] - r["base_gross_bps"]) for r in idx]
        stressed = [(r["session"], r["gross_bps"] - 1.5 * cost) for r in idx]
        ev = evaluate(main, lead, stressed, cfg.seed)
        ev["diag"] = {
            "gross_bps": sum(r["gross_bps"] for r in idx) / len(idx),
            "cost_bps": cost,
            "futures_cost_bps": fut,
            "net_bps_if_futures": stats([(r["session"], r["gross_bps"] - fut) for r in idx], cfg.seed + 5),
            "abs_move_bps": sum(abs(r["gross_bps"]) for r in idx) / len(idx),
        }
        results["families"]["I1_NIFTY_MOMENTUM"] = ev
    return results, selected


def report(results: dict) -> None:
    m = results["meta"]
    rule = "=" * 100
    print(rule)
    print(f"EDGE SCAN  {m['from']} .. {m['to']}  (holdout from {HOLDOUT_START} NOT used)  {m['symbols']} symbols")
    print(
        f"pre-registered: docs/research/edge-scan-prereg-2026-12-01.md   intervals {m['ci_level']:.0%} (Bonferroni, {TRIALS} trials)"
    )
    print(rule)
    passed = []
    for fam in FAMILIES:
        ev = results["families"].get(fam)
        if ev is None:
            print(f"\n{fam}: no data")
            continue
        unit = "bps" if fam.startswith("I1") else "R"
        dg = ev["diag"]
        print(f"\n{fam}")
        print(f"  net        {fmt(ev['summary'], unit)}")
        print(f"  vs random  {fmt(ev['lead'], unit)}")
        print(f"  1.5x cost  {fmt(ev['stressed'], unit)}")
        if unit == "R":
            print(
                f"  gross {dg['gross_bps']:+.1f} bps ({dg['gross_r']:+.3f}R) - cost {dg['cost_bps']:.1f} bps ({dg['cost_r']:.3f}R);"
                f" median stop {dg['median_stop_pct']:.2f}%; long {dg['long_share']:.0%}; candidates {dg['candidates_before_selection']}"
            )
            print(f"  random baseline alone {fmt(dg['baseline_r'])}")
            if "watchlist33_same_rule" in dg:
                print(f"  (info) same rule on watchlist 33 {fmt(dg['watchlist33_same_rule'])}")
        else:
            print(
                f"  gross {dg['gross_bps']:+.2f} bps, mean |move| {dg['abs_move_bps']:.1f} bps, NIFTYBEES cost {dg['cost_bps']:.1f} bps"
            )
            print(
                f"  (info) with futures cost {dg['futures_cost_bps']:.1f} bps: {fmt(dg['net_bps_if_futures'], 'bps')}"
            )
        print("  periods    " + "   ".join(f"{k} n={v['n']} {v['mean']:+.3f}" for k, v in ev["periods"].items()))
        for name, ok in ev["checks"].items():
            print(f"    {'PASS' if ok else 'fail'}  {name}")
        print(f"  VERDICT: {'PASS' if ev['pass'] else 'FAIL'}")
        if ev["pass"]:
            passed.append(fam)
    print("\n" + rule)
    print(f"PASSED: {', '.join(passed) if passed else 'none'}")
    print("A pass earns one untuned run on the sealed holdout, then paper. It is not a reason to trade.")
    print("Read-only: no database, no broker, nothing written except the files named on the command line.")
    print(rule)


def _json_default(o):
    if isinstance(o, date):
        return o.isoformat()
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    raise TypeError(type(o))


def _clean(o):
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean(v) for v in o]
    return o


def write_trades(path: Path, selected: dict[str, list[Trade]]) -> None:
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "family",
                "session",
                "symbol",
                "side",
                "entry_time",
                "entry",
                "exit",
                "stop_pct",
                "gross_bps",
                "cost_bps",
                "net_r",
                "baseline_r",
                "rank",
            ]
        )
        for fam, ts in selected.items():
            for t in ts:
                mins = 9 * 60 + 15 + 5 * t.entry_idx
                w.writerow(
                    [
                        fam,
                        t.session,
                        t.symbol,
                        t.side,
                        f"{mins // 60:02d}:{mins % 60:02d}",
                        f"{t.entry:.2f}",
                        f"{t.exit:.2f}",
                        f"{t.stop_pct:.4f}",
                        f"{t.gross * 1e4:.1f}",
                        f"{t.cost * 1e4:.1f}",
                        f"{t.net_r:.4f}",
                        f"{t.base_r:.4f}",
                        f"{t.rank:.3f}",
                    ]
                )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--universe", type=Path, required=True)
    ap.add_argument("--watchlist-dir", type=Path)
    ap.add_argument("--from", dest="start", type=date.fromisoformat, default=DEFAULT_FROM)
    ap.add_argument("--to", dest="end", type=date.fromisoformat, default=DEFAULT_TO)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--json", type=Path)
    ap.add_argument("--trades-csv", type=Path)
    a = ap.parse_args(argv)
    if a.end >= HOLDOUT_START:
        print("refusing: --to reaches the sealed holdout (2025-07-01 onwards)", file=sys.stderr)
        return 2
    results, selected = run(a.data_dir, a.universe, a.watchlist_dir, a.start, a.end, a.jobs, Cfg())
    report(results)
    if a.json:
        a.json.write_text(json.dumps(_clean(results), default=_json_default, indent=1))
    if a.trades_csv:
        write_trades(a.trades_csv, selected)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
