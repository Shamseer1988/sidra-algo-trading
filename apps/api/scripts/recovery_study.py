"""Intraday Recovery study: buy shares that have recovered strongly from the day's low, stop at the low.

RESEARCH ONLY. Reads NSE cash bhavcopies (survivorship-free, for the daily universe and the
previous close) and Upstox public 5-minute candles, simulates the pre-registered rule with
costs, a random control and a month-block bootstrap, and prints a report (and a JSON file).
Imports nothing from the application, touches no database and cannot place an order.
Rules and pass criteria: docs/research/intraday-recovery-prereg-2026-12-03.md.

    python -I recovery_study.py --cm-day /cm/day --cm-val /cm/val \
        --candles /old5m --candles /new5m --universe-json universe_wide.json \
        --phase selection --json selection.json

The validation phase runs once, only for variants that passed selection:

    ... --phase validation --selection-json selection.json --json validation.json
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import os
import random
import statistics
import sys
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date

SEL_START, SEL_END = date(2022, 4, 1), date(2025, 6, 30)
VAL_START, VAL_END = date(2025, 7, 1), date(2026, 11, 26)
SUB_PERIODS = (
    (date(2022, 4, 1), date(2023, 6, 30)),
    (date(2023, 7, 1), date(2024, 6, 30)),
    (date(2024, 7, 1), date(2025, 6, 30)),
)
# Check time T is the END of the 5-minute bar whose close is read.
CHECK_TIMES = {"T1030": (10, 30), "T1100": (11, 0), "T1130": (11, 30)}
CI_LEVEL = 1 - 0.05 / 3  # Bonferroni over the three check times
BOOT = 4000

UNIVERSE_SIZE, MIN_PRICE, HISTORY = 500, 50.0, 60
RECOVERY_MIN, CHANGE_MIN = 0.03, 0.01
LOW_AGE_MINUTES = 30
BANDS, BAND_NEAR = (0.05, 0.10, 0.20), 0.01
STOP_BUFFER, MAX_STOP = 0.001, 0.05
TOP_N, CONTROL_DRAWS = 3, 20
RISK_RS, CAPITAL = 500.0, 100_000.0
SLIP_TOP200, SLIP_REST = 0.0002, 0.0008  # each side
MIN_TRADES = 300

BAR, NBARS = 5, 75  # 09:15 .. 15:25 bar starts


def bar_index(hh: int, mm: int) -> int:
    """Index of the 5-minute bar that STARTS at hh:mm (09:15 is 0)."""
    return (hh * 60 + mm - 555) // BAR


EXIT_BAR = bar_index(15, 0)
LOW_AGE_BARS = LOW_AGE_MINUTES // BAR


def end_bar(t: tuple[int, int]) -> int:
    """Index of the bar that ENDS at check time t."""
    return bar_index(*t) - 1


# ---------------------------------------------------------------- costs


def fees(buy_val: float, sell_val: float) -> float:
    """Intraday equity charges (as in the earlier studies; ~14 bps a round trip measured live)."""
    brok = min(20.0, 0.0003 * buy_val) + min(20.0, 0.0003 * sell_val)
    exch = 0.0000307 * (buy_val + sell_val)
    sebi = 0.000001 * (buy_val + sell_val)
    return brok + 0.00025 * sell_val + exch + sebi + 0.18 * (brok + exch + sebi) + 0.00003 * buy_val


def slippage_rate(rank: int) -> float:
    return SLIP_TOP200 if rank <= 200 else SLIP_REST


# ---------------------------------------------------------------- the rule on one share-day


Bars = tuple[list, list, list, list, list]  # open, high, low, close, volume; None where missing


def empty_bars() -> Bars:
    return tuple([None] * NBARS for _ in range(5))  # type: ignore[return-value]


@dataclass(frozen=True)
class Look:
    change: float
    recovery: float
    low: float
    signal: bool
    why: str


def look_at(bars: Bars, prev_close: float, t_end: int) -> Look | None:
    """What the share looks like on the close of bar t_end. None when that bar is missing."""
    o, h, lo, c, v = bars
    if not prev_close or prev_close <= 0 or c[t_end] is None:
        return None
    lows = [(x, k) for k, x in enumerate(lo[: t_end + 1]) if x is not None]
    highs = [x for x in h[: t_end + 1] if x is not None]
    if not lows or not highs:
        return None
    low = min(x for x, _ in lows)
    low_at = max(k for x, k in lows if x == low)  # the latest bar that made the low
    close = c[t_end]
    change = close / prev_close - 1
    recovery = close / low - 1
    pv = vol = 0.0
    for k in range(t_end + 1):
        if c[k] is None or h[k] is None or lo[k] is None or not v[k]:
            continue
        pv += (h[k] + lo[k] + c[k]) / 3 * v[k]
        vol += v[k]
    vwap = pv / vol if vol > 0 else None
    high = max(highs)
    near_band = any(
        abs(high - prev_close * (1 + s * b)) <= BAND_NEAR * prev_close * (1 + s * b) for b in BANDS for s in (1, -1)
    )
    if recovery < RECOVERY_MIN:
        why = "recovery"
    elif change < CHANGE_MIN:
        why = "change"
    elif vwap is None or close <= vwap:
        why = "vwap"
    elif t_end - low_at < LOW_AGE_BARS:
        why = "low_too_recent"
    elif near_band:
        why = "price_band"
    else:
        why = ""
    return Look(change, recovery, low, why == "", why)


@dataclass(frozen=True)
class Fill:
    entry: float
    stop: float
    exit: float
    reason: str  # STOP or TIME


def simulate(bars: Bars, t_end: int, low: float) -> Fill | None:
    """Enter at the next bar's open, stop at the low - 0.1%, exit at the 15:00 open. None = skipped."""
    o, h, lo, c, _v = bars
    k0 = next((k for k in range(t_end + 1, EXIT_BAR) if o[k] is not None), None)
    if k0 is None:
        return None
    entry = o[k0]
    stop = low * (1 - STOP_BUFFER)
    if entry <= stop or (entry - stop) / entry > MAX_STOP:
        return None
    for k in range(k0, EXIT_BAR):
        if lo[k] is None:
            continue
        if lo[k] <= stop:
            return Fill(entry, stop, stop if k == k0 else min(stop, o[k]), "STOP")
    k = next((k for k in range(EXIT_BAR, NBARS) if o[k] is not None), None)
    if k is not None:
        return Fill(entry, stop, o[k], "TIME")
    last = next((c[k] for k in range(EXIT_BAR - 1, k0 - 1, -1) if c[k] is not None), entry)
    return Fill(entry, stop, last, "TIME")


@dataclass(frozen=True)
class Trade:
    day: date
    variant: str
    key: str
    rank: int
    gross_r: float
    cost_r: float
    pnl_rs: float  # net rupees at RISK_RS a trade
    cost_rs: float
    stop_pct: float
    reason: str

    def net(self, cost_mult: float = 1.0) -> float:
        return self.gross_r - cost_mult * self.cost_r


def price(fill: Fill, rank: int, day: date, variant: str, key: str) -> Trade | None:
    risk = fill.entry - fill.stop
    qty = min(math.floor(RISK_RS / risk), math.floor(CAPITAL / fill.entry))
    if qty < 1:
        return None
    cost = fees(fill.entry * qty, fill.exit * qty) + slippage_rate(rank) * (fill.entry + fill.exit) * qty
    gross = (fill.exit - fill.entry) / risk
    return Trade(
        day,
        variant,
        key,
        rank,
        gross,
        cost / (risk * qty),
        (fill.exit - fill.entry) * qty - cost,
        cost,
        risk / fill.entry,
        fill.reason,
    )


# ---------------------------------------------------------------- data


def read_candles(path: str, start: date, end: date, wanted: set[date] | None = None) -> dict[date, Bars]:
    out: dict[date, Bars] = {}
    lo_s, hi_s = start.isoformat(), end.isoformat()
    with gzip.open(path, "rt") as f:
        for line in f:
            at, o, h, lo, c, v = line.rstrip().split(",")
            ds = at[:10]
            if ds < lo_s or ds > hi_s:
                continue
            d = date.fromisoformat(ds)
            if wanted is not None and d not in wanted:
                continue
            m = (int(at[11:13]) * 60 + int(at[14:16]) - 555) // BAR
            if not 0 <= m < NBARS:
                continue
            bars = out.get(d)
            if bars is None:
                bars = out[d] = empty_bars()
            for series, x in zip(bars, (o, h, lo, c, v), strict=True):
                series[m] = float(x)
    return out


@dataclass
class Universe:
    """For each session: share key (ISIN) -> (rank by 60-session median traded value, previous close)."""

    days: list[date]
    members: dict[date, dict[str, tuple[int, float]]]


def bhav_files(cm_day: str, cm_val: str | None, end: date) -> list[tuple[date, str]]:
    out = []
    for folder in (cm_day, cm_val):
        if not folder:
            continue
        for name in os.listdir(folder):
            d = date.fromisoformat(name[:10])
            if date(2021, 6, 1) <= d <= end:
                out.append((d, os.path.join(folder, name)))
    return sorted(set(out))


def build_universe(files: list[tuple[date, str]], start: date, end: date) -> tuple[Universe, dict[str, str]]:
    """Top 500 by 60-session median traded value, measured to the day before; close the day before >= Rs 50.

    The previous close is the bhavcopy's own `prevclose` (adjusted on an ex-date).
    """
    hist: dict[str, deque] = defaultdict(lambda: deque(maxlen=HISTORY))
    last_close: dict[str, float] = {}
    symbol_isin: dict[str, str] = {}
    members: dict[date, dict[str, tuple[int, float]]] = {}
    days = []
    for d, path in files:
        rows = [r for r in csv.DictReader(gzip.open(path, "rt")) if r["series"] == "EQ"]
        if start <= d <= end:
            ranked = sorted(
                (
                    (statistics.median(h), isin)
                    for isin, h in hist.items()
                    if len(h) >= HISTORY and last_close.get(isin, 0) >= MIN_PRICE
                ),
                reverse=True,
            )[:UNIVERSE_SIZE]
            today = {r["isin"]: float(r["prevclose"] or 0) for r in rows}
            members[d] = {isin: (n, today[isin]) for n, (_, isin) in enumerate(ranked, 1) if today.get(isin, 0) > 0}
            days.append(d)
        for r in rows:
            isin = r["isin"]
            symbol_isin[r["symbol"]] = isin
            hist[isin].append(float(r["value"] or 0))
            last_close[isin] = float(r["close"] or 0)
    return Universe(days, members), symbol_isin


def candle_files(dirs: list[str], symbol_isin: dict[str, str], universe_isin: dict[str, str]) -> dict[str, str]:
    """ISIN -> candle file. Files are named by symbol with '&' as '_'."""
    by_name = {s.replace("&", "_"): i for s, i in symbol_isin.items()}
    by_name.update({s.replace("&", "_"): i for s, i in universe_isin.items()})
    out: dict[str, str] = {}
    for folder in dirs:
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".csv.gz"):
                continue
            isin = by_name.get(name[:-7])
            if isin and isin not in out:
                out[isin] = os.path.join(folder, name)
    return out


# ---------------------------------------------------------------- one share, all days (runs in a worker)

_JOB: dict = {}


@dataclass(frozen=True)
class Obs:
    day: date
    variant: str
    key: str
    rank: int
    recovery: float
    signal: bool
    fill: Fill | None


def scan_share(key: str) -> tuple[list[Obs], list[date], dict[str, int]]:
    """Every universe day of one share: an observation per check time where it is up on the day."""
    path, days = _JOB["files"][key], _JOB["days_by_key"][key]
    universe, start, end = _JOB["universe"], _JOB["start"], _JOB["end"]
    candles = read_candles(path, start, end, set(days))
    obs: list[Obs] = []
    reasons: dict[str, int] = defaultdict(int)
    for d in days:
        bars = candles.get(d)
        if bars is None:
            continue
        rank, prev = universe.members[d][key]
        for variant, t in CHECK_TIMES.items():
            t_end = end_bar(t)
            look = look_at(bars, prev, t_end)
            if look is None:
                reasons[f"{variant}:no_bar"] += 1
                continue
            reasons[f"{variant}:{look.why or 'signal'}"] += 1
            if look.change <= 0:
                continue
            fill = simulate(bars, t_end, look.low)
            obs.append(Obs(d, variant, key, rank, look.recovery, look.signal, fill))
    return obs, sorted(candles), dict(reasons)


# ---------------------------------------------------------------- the rule and the control, across days


def pick(
    obs: list[Obs], seed: int = 20261203
) -> tuple[dict[str, list[Trade]], dict[str, list[Trade]], dict[str, dict]]:
    """Top 3 signals a day per check time, then 20 random non-signal draws of the same count."""
    rng = random.Random(seed)
    by_day: dict[tuple[str, date], list[Obs]] = defaultdict(list)
    for o in obs:
        by_day[(o.variant, o.day)].append(o)
    rule: dict[str, list[Trade]] = defaultdict(list)
    control: dict[str, list[Trade]] = defaultdict(list)
    counts: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    for (variant, d), day_obs in sorted(by_day.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        day_obs.sort(key=lambda o: o.key)  # deterministic before random draws
        signals = sorted((o for o in day_obs if o.signal), key=lambda o: (-o.recovery, o.key))
        counts[variant]["signals"] += len(signals)
        taken = 0
        for o in signals[:TOP_N]:
            trade = price(o.fill, o.rank, d, variant, o.key) if o.fill else None
            if trade is None:
                counts[variant]["skipped"] += 1
                continue
            rule[variant].append(trade)
            taken += 1
        if not taken:
            continue
        counts[variant]["signal_days"] += 1
        pool = [o for o in day_obs if not o.signal and o.fill is not None]
        for _ in range(CONTROL_DRAWS):
            for o in rng.sample(pool, min(taken, len(pool))):
                trade = price(o.fill, o.rank, d, variant, o.key)  # type: ignore[arg-type]
                if trade is not None:
                    control[variant].append(trade)
    return rule, control, counts


# ---------------------------------------------------------------- statistics


def month_key(d: date) -> str:
    return f"{d.year}-{d.month:02d}"


def _month_sums(trades: list[Trade], value) -> dict[str, list[float]]:
    out: dict[str, list[float]] = defaultdict(lambda: [0.0, 0])
    for t in trades:
        cell = out[month_key(t.day)]
        cell[0] += value(t)
        cell[1] += 1
    return out


def bootstrap(
    rule: list[Trade], control: list[Trade] | None, value, level: float = CI_LEVEL, boot: int = BOOT, seed: int = 7
):
    """Month-block bootstrap of the mean (or of rule mean - control mean). Returns (point, low, high)."""
    a = _month_sums(rule, value)
    b = _month_sums(control, value) if control is not None else {}
    months = sorted(set(a) | set(b))
    if not months:
        return None, None, None

    def stat(ms):
        rs = sum(a[m][0] for m in ms if m in a)
        rn = sum(a[m][1] for m in ms if m in a)
        if not rn:
            return None
        if control is None:
            return rs / rn
        cs = sum(b[m][0] for m in ms if m in b)
        cn = sum(b[m][1] for m in ms if m in b)
        return None if not cn else rs / rn - cs / cn

    point = stat(months)
    rng = random.Random(seed)
    draws = sorted(x for x in (stat([rng.choice(months) for _ in months]) for _ in range(boot)) if x is not None)
    if not draws:
        return point, None, None
    tail = (1 - level) / 2
    lo = draws[max(0, int(math.floor(tail * len(draws))))]
    hi = draws[min(len(draws) - 1, int(math.ceil((1 - tail) * len(draws))) - 1)]
    return point, lo, hi


def mean(xs) -> float | None:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else None


def summarise(variant: str, rule: list[Trade], control: list[Trade], periods=SUB_PERIODS) -> dict:
    net = mean(t.net() for t in rule)
    point, lo, hi = bootstrap(rule, None, lambda t: t.net())
    lead, lead_lo, lead_hi = bootstrap(rule, control, lambda t: t.net())
    glead, glead_lo, glead_hi = bootstrap(rule, control, lambda t: t.gross_r)
    subs = [mean(t.net() for t in rule if a <= t.day <= b) for a, b in periods]
    net15 = mean(t.net(1.5) for t in rule)
    years: dict[str, list[float]] = defaultdict(list)
    for t in rule:
        years[str(t.day.year)].append(t.net())
    checks = {
        "1_trades": len(rule) >= MIN_TRADES,
        "2_mean_ci": net is not None and net > 0 and lo is not None and lo > 0,
        "3_lead_ci": lead_lo is not None and lead_lo > 0,
        "4_subperiods": sum(1 for s in subs if s is not None and s > 0) >= 2,
        "5_costs_1_5x": net15 is not None and net15 > 0,
    }
    return {
        "variant": variant,
        "trades": len(rule),
        "mean_net_r": net,
        "mean_gross_r": mean(t.gross_r for t in rule),
        "mean_cost_r": mean(t.cost_r for t in rule),
        "ci": [lo, hi],
        "win_rate": mean(1.0 if t.net() > 0 else 0.0 for t in rule),
        "stopped": mean(1.0 if t.reason == "STOP" else 0.0 for t in rule),
        "median_stop_pct": statistics.median(t.stop_pct for t in rule) * 100 if rule else None,
        "rupees_total": sum(t.pnl_rs for t in rule),
        "rupees_per_trade": mean(t.pnl_rs for t in rule),
        "rank_201_500_share": mean(1.0 if t.rank > 200 else 0.0 for t in rule),
        "control_trades": len(control),
        "control_mean_net_r": mean(t.net() for t in control),
        "control_mean_gross_r": mean(t.gross_r for t in control),
        "lead_net": [lead, lead_lo, lead_hi],
        "lead_gross": [glead, glead_lo, glead_hi],
        "sub_periods": subs,
        "mean_net_r_1_5x": net15,
        "years": {y: [len(v), sum(v) / len(v)] for y, v in sorted(years.items())},
        "checks": checks,
        "verdict": verdict(checks, net, lead),
    }


def verdict(checks: dict[str, bool], net: float | None, lead: float | None) -> str:
    failed = [k for k, ok in checks.items() if not ok]
    if not failed:
        return "PASS"
    if len(failed) == 1 and (
        (failed[0] == "2_mean_ci" and net is not None and net > 0)
        or (failed[0] == "3_lead_ci" and lead is not None and lead > 0)
    ):
        return "PROMISING"
    return "FAIL"


# ---------------------------------------------------------------- run


def run(args) -> dict:
    if args.phase == "validation":
        chosen = json.load(open(args.selection_json))
        variants = [v for v, s in chosen["results"].items() if s["verdict"] == "PASS"]
        if not variants:
            raise SystemExit("No variant passed selection: the validation period stays unopened.")
        start, end = VAL_START, VAL_END
    else:
        variants = list(CHECK_TIMES)
        start, end = SEL_START, SEL_END

    files = bhav_files(args.cm_day, args.cm_val if args.phase == "validation" else None, end)
    universe, symbol_isin = build_universe(files, start, end)
    wide = json.load(open(args.universe_json)) if args.universe_json else {"isin": {}}
    paths = candle_files(args.candles, symbol_isin, wide.get("isin", {}))

    days_by_key: dict[str, list[date]] = defaultdict(list)
    share_days = 0
    for d in universe.days:
        for key in universe.members[d]:
            share_days += 1
            if key in paths:
                days_by_key[key].append(d)
    _JOB.update(files=paths, days_by_key=days_by_key, universe=universe, start=start, end=end)

    keys = sorted(days_by_key)
    obs: list[Obs] = []
    with_data = 0
    reasons: dict[str, int] = defaultdict(int)
    if args.workers > 1:
        import multiprocessing as mp

        with mp.get_context("fork").Pool(args.workers) as pool:
            results = pool.imap_unordered(scan_share, keys, chunksize=4)
            for n, (o, seen, why) in enumerate(results, 1):
                obs.extend(o)
                with_data += len(seen)
                for k, x in why.items():
                    reasons[k] += x
                if n % 100 == 0:
                    print(f"  scanned {n}/{len(keys)} shares", flush=True)
    else:
        for key in keys:
            o, seen, why = scan_share(key)
            obs.extend(o)
            with_data += len(seen)
            for k, x in why.items():
                reasons[k] += x
    assert all(start <= o.day <= end for o in obs), "an observation outside the study window"

    obs = [o for o in obs if o.variant in variants]
    rule, control, counts = pick(obs)
    periods = SUB_PERIODS if args.phase == "selection" else ((VAL_START, VAL_END),)
    results = {v: summarise(v, rule.get(v, []), control.get(v, []), periods) for v in variants}
    return {
        "phase": args.phase,
        "window": [start.isoformat(), end.isoformat()],
        "sessions": len(universe.days),
        "universe_share_days": share_days,
        "share_days_with_candles": with_data,
        "share_days_missing_candles": share_days - with_data,
        "shares_with_candles": len(keys),
        "look_reasons": dict(sorted(reasons.items())),
        "counts": {v: dict(c) for v, c in counts.items()},
        "results": results,
    }


def fmt(x, spec="+.3f") -> str:
    return "—" if x is None else format(x, spec)


def report(out: dict) -> str:
    lines = [
        f"INTRADAY RECOVERY STUDY: {out['phase'].upper()} {out['window'][0]} .. {out['window'][1]}",
        f"sessions {out['sessions']}, universe share-days {out['universe_share_days']}, "
        f"with candles {out['share_days_with_candles']}, missing {out['share_days_missing_candles']} "
        f"({out['share_days_missing_candles'] / max(1, out['universe_share_days']) * 100:.1f}%)",
        f"CI level {CI_LEVEL * 100:.2f}% (month-block bootstrap, {BOOT} draws)",
        "",
    ]
    for v, s in out["results"].items():
        c = out["counts"].get(v, {})
        lines += [
            f"== {v}: {s['verdict']}",
            f"  signals {c.get('signals', 0)}, signal days {c.get('signal_days', 0)}, skipped (stop > 5% or gap) {c.get('skipped', 0)}",
            f"  trades {s['trades']}  mean net {fmt(s['mean_net_r'])}R  CI [{fmt(s['ci'][0])}, {fmt(s['ci'][1])}]  "
            f"gross {fmt(s['mean_gross_r'])}R  cost {fmt(s['mean_cost_r'], '.3f')}R",
            f"  win {fmt(s['win_rate'], '.1%')}  stopped {fmt(s['stopped'], '.1%')}  median stop {fmt(s['median_stop_pct'], '.2f')}%  "
            f"ranks 201-500 {fmt(s['rank_201_500_share'], '.0%')}",
            f"  rupees at Rs 500 risk: total {fmt(s['rupees_total'], ',.0f')}  per trade {fmt(s['rupees_per_trade'], '+,.0f')}",
            f"  control: {s['control_trades']} trades, net {fmt(s['control_mean_net_r'])}R, gross {fmt(s['control_mean_gross_r'])}R",
            f"  lead net {fmt(s['lead_net'][0])}R [{fmt(s['lead_net'][1])}, {fmt(s['lead_net'][2])}]  "
            f"lead gross {fmt(s['lead_gross'][0])}R [{fmt(s['lead_gross'][1])}, {fmt(s['lead_gross'][2])}]",
            f"  sub-periods {', '.join(fmt(x) for x in s['sub_periods'])}  at 1.5x costs {fmt(s['mean_net_r_1_5x'])}R",
            f"  years {', '.join(f'{y}: {n} @ {m:+.3f}' for y, (n, m) in s['years'].items())}",
            "  checks " + ", ".join(k + "=" + ("ok" if ok else "FAIL") for k, ok in s["checks"].items()),
            "",
        ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cm-day", required=True, help="bhavcopy folder up to 2025-06-30")
    ap.add_argument("--cm-val", help="bhavcopy folder from 2025-07-01 (validation phase only)")
    ap.add_argument("--candles", action="append", required=True, help="5-minute candle folder (repeatable)")
    ap.add_argument("--universe-json", help="universe_wide.json from the fetch (symbol -> ISIN)")
    ap.add_argument("--phase", choices=("selection", "validation"), default="selection")
    ap.add_argument("--selection-json", help="selection output (validation phase)")
    ap.add_argument("--json", help="write the results here")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    args = ap.parse_args(argv)
    if args.phase == "validation" and not (args.selection_json and args.cm_val):
        ap.error("validation needs --selection-json and --cm-val")
    out = run(args)
    print(report(out))
    if args.json:
        with open(args.json, "w") as f:
            json.dump(out, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
