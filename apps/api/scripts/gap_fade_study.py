"""Gap Fade study: short a weak gap on the break of the first 5-minute candle's low.

RESEARCH ONLY. Tests the intraday gap baskets Trade Talks advertises, with the defaults
fixed in docs/research/gap-fade-prereg-2026-12-04.md. Reads the same survivorship-free
bhavcopy universe and Upstox 5-minute candles as recovery_study.py (whose data helpers,
costs and bootstrap it reuses), simulates the rule with costs, a control and a month-block
bootstrap, and prints a report. Imports nothing from the application, touches no database
and cannot place an order.

    python -I gap_fade_study.py --cm-day /cm/day --candles /old5m --candles /new5m \
        --universe-json universe_wide.json --phase selection --json selection.json

The validation phase runs once, only for variants that passed selection:

    ... --phase validation --cm-val /cm/val --selection-json selection.json --json validation.json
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
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import recovery_study as rs  # noqa: E402  (data helpers, costs and bootstrap only)

SEL_START, SEL_END = rs.SEL_START, rs.SEL_END
VAL_START, VAL_END = rs.VAL_START, rs.VAL_END
SUB_PERIODS = rs.SUB_PERIODS

# Variant -> (gap direction, target in R). D pools the A and C signals.
VARIANTS = {"A_FADE_2R": ("up", 2.0), "B_FADE_1_5R": ("up", 1.5), "C_DOWN_2R": ("down", 2.0)}
COMBO = "D_COMBO_2R"
COMBO_PARTS = ("A_FADE_2R", "C_DOWN_2R")
ALL_VARIANTS = (*VARIANTS, COMBO)
CI_LEVEL = 1 - 0.05 / 4  # Bonferroni over the four variants
BOOT = rs.BOOT

GAP_MIN = 0.01
VOL_MULT, VOL_HISTORY = 5.0, 20  # amendment A2: "first-candle volume 5x+ normal"
LAST_ENTRY_BAR = rs.end_bar((12, 15))  # A3: the sell-stop is valid till 12:15
EXIT_BAR = rs.bar_index(15, 15)  # amendment A2: "square off 15:15"
TOP_N, CONTROL_DRAWS = 5, 20  # A3: the 5 strongest by relative volume
RISK_RS, MAX_NOTIONAL = 750.0, 100_000.0  # A3: Rs 750 risk, Rs 1 lakh a position
CAPITAL = 100_000.0
MIN_TRADES = 300


# ---------------------------------------------------------------- the first bar


@dataclass(frozen=True)
class First:
    gap: float
    direction: str  # "up", "down" or ""
    red: bool
    vol_ratio: float | None  # first-bar volume / mean of the previous 20 first bars
    near_band: bool

    @property
    def signal(self) -> bool:
        return (
            self.direction != ""
            and self.red
            and self.vol_ratio is not None
            and self.vol_ratio >= VOL_MULT
            and not self.near_band
        )

    @property
    def control_eligible(self) -> bool:
        """Same gap, tradeable, but not the rule's red candle on heavy volume."""
        return self.direction != "" and self.vol_ratio is not None and not self.near_band and not self.signal


def first_bar(bars: rs.Bars, prev_close: float, history: list[float]) -> First | None:
    """The first 09:15-09:20 bar against the previous close and the share's earlier first bars."""
    o, h, lo, c, v = (series[0] for series in bars)
    if None in (o, h, lo, c) or not prev_close or prev_close <= 0:
        return None
    gap = o / prev_close - 1
    direction = "up" if gap >= GAP_MIN else "down" if gap <= -GAP_MIN else ""
    vol_ratio = None
    if len(history) >= VOL_HISTORY:
        base = sum(history[-VOL_HISTORY:]) / VOL_HISTORY
        vol_ratio = (v or 0.0) / base if base > 0 else None
    near_band = any(
        abs(x - prev_close * (1 + s * b)) <= rs.BAND_NEAR * prev_close * (1 + s * b)
        for x in (h, lo)
        for b in rs.BANDS
        for s in (1, -1)
    )
    return First(gap, direction, c < o, vol_ratio, near_band)


# ---------------------------------------------------------------- the short


@dataclass(frozen=True)
class Short:
    entry_bar: int
    entry: float
    stop: float
    exit: float
    reason: str  # STOP, TARGET or TIME


def simulate_short(bars: rs.Bars, target_r: float) -> Short | None:
    """Sell the break of the first bar's low; stop at its high; target entry - k*R; out at 15:15.

    Returns None when the low is never broken by 12:15 (the sell-stop expires), else the Short. No
    maximum stop distance (amendment A3: their rule has none; a wide stop just means a small quantity).
    Pessimistic: a bar that reaches both the stop and the target is a stop, and in the entry bar a
    high at or above the stop is a stop.
    """
    o, h, lo, c, _v = bars
    trigger, stop = lo[0], h[0]
    if trigger is None or stop is None:
        return None
    k0 = next((k for k in range(1, LAST_ENTRY_BAR + 1) if lo[k] is not None and lo[k] < trigger), None)
    if k0 is None:
        return None
    entry = min(trigger, o[k0]) if o[k0] is not None else trigger
    risk = stop - entry
    if risk <= 0:
        return None
    target = entry - target_r * risk
    if h[k0] is not None and h[k0] >= stop:
        return Short(k0, entry, stop, stop, "STOP")
    if lo[k0] <= target:
        return Short(k0, entry, stop, target, "TARGET")
    for k in range(k0 + 1, EXIT_BAR):
        if h[k] is None or lo[k] is None:
            continue
        if h[k] >= stop:
            return Short(k0, entry, stop, max(stop, o[k] or stop), "STOP")
        if lo[k] <= target:
            return Short(k0, entry, stop, min(target, o[k] or target), "TARGET")
    k = next((k for k in range(EXIT_BAR, rs.NBARS) if o[k] is not None), None)
    if k is not None:
        return Short(k0, entry, stop, o[k], "TIME")
    last = next((c[k] for k in range(EXIT_BAR - 1, k0 - 1, -1) if c[k] is not None), entry)
    return Short(k0, entry, stop, last, "TIME")


def price_short(s: Short, rank: int, day: date, variant: str, key: str) -> rs.Trade | None:
    risk = s.stop - s.entry
    qty = min(math.floor(RISK_RS / risk), math.floor(MAX_NOTIONAL / s.entry))
    if qty < 1:
        return None
    cost = rs.fees(s.exit * qty, s.entry * qty) + rs.slippage_rate(rank) * (s.entry + s.exit) * qty
    return rs.Trade(
        day,
        variant,
        key,
        rank,
        (s.entry - s.exit) / risk,
        cost / (risk * qty),
        (s.entry - s.exit) * qty - cost,
        cost,
        risk / s.entry,
        s.reason,
    )


# ---------------------------------------------------------------- universe (amendment A3)

UNIVERSE_DAYS = 20


def build_universe(files: list[tuple[date, str]], start: date, end: date) -> tuple[rs.Universe, dict[str, str]]:
    """Top 500 by MEAN traded value over the previous 20 sessions, close the day before >= Rs 50.

    Their rule 1: "top 500 NSE stocks by 20-day traded value, price Rs 50+". Survivorship-free,
    measured to the day before; otherwise as recovery_study.build_universe.
    """
    hist: dict[str, deque] = defaultdict(lambda: deque(maxlen=UNIVERSE_DAYS))
    last_close: dict[str, float] = {}
    symbol_isin: dict[str, str] = {}
    members: dict[date, dict[str, tuple[int, float]]] = {}
    days = []
    for d, path in files:
        rows = [r for r in csv.DictReader(gzip.open(path, "rt")) if r["series"] == "EQ"]
        if start <= d <= end:
            ranked = sorted(
                (
                    (sum(h) / len(h), isin)
                    for isin, h in hist.items()
                    if len(h) >= UNIVERSE_DAYS and last_close.get(isin, 0) >= rs.MIN_PRICE
                ),
                reverse=True,
            )[: rs.UNIVERSE_SIZE]
            today = {r["isin"]: float(r["prevclose"] or 0) for r in rows}
            members[d] = {isin: (n, today[isin]) for n, (_, isin) in enumerate(ranked, 1) if today.get(isin, 0) > 0}
            days.append(d)
        for r in rows:
            isin = r["isin"]
            symbol_isin[r["symbol"]] = isin
            hist[isin].append(float(r["value"] or 0))
            last_close[isin] = float(r["close"] or 0)
    return rs.Universe(days, members), symbol_isin


# ---------------------------------------------------------------- one share, all days (runs in a worker)

_JOB: dict = {}


@dataclass(frozen=True)
class Obs:
    day: date
    key: str
    rank: int
    first: First
    fills: dict  # variant -> Short, or None when the sell-stop never triggered


def last_close(bars: rs.Bars) -> float | None:
    return next((x for x in reversed(bars[3]) if x is not None), None)


def candle_prev_close(candles: dict[date, rs.Bars], d: date, prev_session: dict[date, date]) -> float | None:
    """The previous session's last 5-minute close from the same candle file (amendment A1).

    Upstox candles for some shares are adjusted for a later split or bonus while the bhavcopy's
    previous close is not, which manufactures gaps; prices from one file share one basis. None when
    the share has no candles on the session immediately before d.
    """
    prev_day = prev_session.get(d)
    bars = candles.get(prev_day) if prev_day else None
    return last_close(bars) if bars else None


def scan_share(key: str) -> tuple[list[Obs], list[date], dict[str, int]]:
    """Every universe day of one share with a gap of 1% or more either way."""
    path, days = _JOB["files"][key], set(_JOB["days_by_key"][key])
    universe, start, end = _JOB["universe"], _JOB["start"], _JOB["end"]
    candles = rs.read_candles(path, start - timedelta(days=50), end)  # history for the volume base
    obs: list[Obs] = []
    reasons: dict[str, int] = defaultdict(int)
    history: list[float] = []
    seen: list[date] = []
    for d in sorted(candles):
        bars = candles[d]
        if d in days:
            seen.append(d)
            rank, bhav_prev = universe.members[d][key]
            prev = candle_prev_close(candles, d, _JOB["prev_session"])
            if prev is None:
                reasons["no_prev_candle_close"] += 1
                first = None
            else:
                if abs(prev / bhav_prev - 1) > 0.02:
                    reasons["basis_differs_from_bhavcopy"] += 1
                first = first_bar(bars, prev, history)
            if first is None:
                reasons["no_first_bar"] += 1
            elif first.direction:
                reasons[f"gap_{first.direction}"] += 1
                reasons["signal" if first.signal else "no_signal"] += 1
                if first.near_band:
                    reasons["price_band"] += 1
                if first.vol_ratio is None:
                    reasons["short_history"] += 1
                if first.signal or first.control_eligible:
                    fills = {v: simulate_short(bars, k) for v, (side, k) in VARIANTS.items() if side == first.direction}
                    obs.append(Obs(d, key, rank, first, fills))
        if bars[4][0] is not None:
            history.append(bars[4][0])
    return obs, seen, dict(reasons)


# ---------------------------------------------------------------- the rule and the control, across days


def _candidates(day_obs: list[Obs], variant: str, signal: bool) -> list[tuple[Obs, Short | None]]:
    """(observation, its fill for this variant); the fill is None when the sell-stop never triggered."""
    parts = COMBO_PARTS if variant == COMBO else (variant,)
    return [(o, o.fills[p]) for o in day_obs if o.first.signal == signal for p in parts if p in o.fills]


def pick(obs: list[Obs], variants=ALL_VARIANTS, seed: int = 20261204):
    """At 09:20 the 5 strongest signals by relative volume get a sell-stop (amendment A3); those
    that trigger by 12:15 are the trades. Then the random control draws from triggered non-signals.
    """
    rng = random.Random(seed)
    by_day: dict[date, list[Obs]] = defaultdict(list)
    for o in obs:
        by_day[o.day].append(o)
    rule: dict[str, list[rs.Trade]] = defaultdict(list)
    control: dict[str, list[rs.Trade]] = defaultdict(list)
    counts: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    for variant in variants:
        for d in sorted(by_day):
            day_obs = sorted(by_day[d], key=lambda o: o.key)
            signals = _candidates(day_obs, variant, True)
            counts[variant]["signals"] += len(signals)
            signals.sort(key=lambda of: (-(of[0].first.vol_ratio or 0.0), of[0].key))
            taken = 0
            for o, fill in signals[:TOP_N]:
                if fill is None:
                    counts[variant]["not_triggered"] += 1
                    continue
                trade = price_short(fill, o.rank, d, variant, o.key)
                if trade is None:
                    counts[variant]["skipped_qty"] += 1
                    continue
                rule[variant].append(trade)
                taken += 1
            if not taken:
                continue
            counts[variant]["signal_days"] += 1
            pool = [(o, f) for o, f in _candidates(day_obs, variant, False) if f is not None]
            for _ in range(CONTROL_DRAWS):
                for o, fill in rng.sample(pool, min(taken, len(pool))):
                    trade = price_short(fill, o.rank, d, variant, o.key)
                    if trade is not None:
                        control[variant].append(trade)
    return rule, control, counts


# ---------------------------------------------------------------- statistics


def equity_stats(trades: list[rs.Trade], start: date, end: date) -> dict:
    """Rupees on Rs 1 lakh, not compounded: CAGR-equivalent and the worst fall from a peak."""
    by_day: dict[date, float] = defaultdict(float)
    for t in trades:
        by_day[t.day] += t.pnl_rs
    equity = peak = CAPITAL
    worst = 0.0
    for d in sorted(by_day):
        equity += by_day[d]
        peak = max(peak, equity)
        worst = min(worst, equity / peak - 1)
    years = (end - start).days / 365.25
    cagr = (equity / CAPITAL) ** (1 / years) - 1 if equity > 0 and years > 0 else None
    return {"final": equity, "cagr": cagr, "max_drawdown": worst, "trades_per_year": len(trades) / years}


def summarise(variant: str, rule, control, periods, start: date, end: date) -> dict:
    net = rs.mean(t.net() for t in rule)
    _point, lo, hi = rs.bootstrap(rule, None, lambda t: t.net(), level=CI_LEVEL)
    lead, lead_lo, lead_hi = rs.bootstrap(rule, control, lambda t: t.net(), level=CI_LEVEL)
    glead, glead_lo, glead_hi = rs.bootstrap(rule, control, lambda t: t.gross_r, level=CI_LEVEL)
    subs = [rs.mean(t.net() for t in rule if a <= t.day <= b) for a, b in periods]
    net15 = rs.mean(t.net(1.5) for t in rule)
    years: dict[str, list[float]] = defaultdict(list)
    for t in rule:
        years[str(t.day.year)].append(t.net())
    checks = {
        "1_trades": len(rule) >= MIN_TRADES,
        "2_mean_ci": net is not None and net > 0 and lo is not None and lo > 0,
        "3_lead_ci": lead_lo is not None and lead_lo > 0,
        "4_subperiods": sum(1 for s in subs if s is not None and s > 0) >= min(2, len(subs)),
        "5_costs_1_5x": net15 is not None and net15 > 0,
    }
    reasons = defaultdict(int)
    for t in rule:
        reasons[t.reason] += 1
    return {
        "variant": variant,
        "trades": len(rule),
        "mean_net_r": net,
        "mean_gross_r": rs.mean(t.gross_r for t in rule),
        "mean_cost_r": rs.mean(t.cost_r for t in rule),
        "ci": [lo, hi],
        "win_rate": rs.mean(1.0 if t.net() > 0 else 0.0 for t in rule),
        "exits": dict(reasons),
        "median_stop_pct": statistics.median(t.stop_pct for t in rule) * 100 if rule else None,
        "rupees_total": sum(t.pnl_rs for t in rule),
        "rupees_per_trade": rs.mean(t.pnl_rs for t in rule),
        "rank_201_500_share": rs.mean(1.0 if t.rank > 200 else 0.0 for t in rule),
        "equity": equity_stats(rule, start, end),
        "control_trades": len(control),
        "control_mean_net_r": rs.mean(t.net() for t in control),
        "control_mean_gross_r": rs.mean(t.gross_r for t in control),
        "lead_net": [lead, lead_lo, lead_hi],
        "lead_gross": [glead, glead_lo, glead_hi],
        "sub_periods": subs,
        "mean_net_r_1_5x": net15,
        "years": {y: [len(v), sum(v) / len(v)] for y, v in sorted(years.items())},
        "checks": checks,
        "verdict": rs.verdict(checks, net, lead),
    }


# ---------------------------------------------------------------- run


def run(args) -> dict:
    if args.phase == "validation":
        chosen = json.load(open(args.selection_json))
        variants = [v for v, s in chosen["results"].items() if s["verdict"] == "PASS"]
        if not variants:
            raise SystemExit("No variant passed selection: the validation period stays unopened.")
        start, end = VAL_START, VAL_END
    else:
        variants = list(ALL_VARIANTS)
        start, end = SEL_START, SEL_END

    files = rs.bhav_files(args.cm_day, args.cm_val if args.phase == "validation" else None, end)
    universe, symbol_isin = build_universe(files, start, end)
    wide = json.load(open(args.universe_json)) if args.universe_json else {"isin": {}}
    paths = rs.candle_files(args.candles, symbol_isin, wide.get("isin", {}))

    days_by_key: dict[str, list[date]] = defaultdict(list)
    share_days = 0
    for d in universe.days:
        for key in universe.members[d]:
            share_days += 1
            if key in paths:
                days_by_key[key].append(d)
    sessions = [d for d, _ in files]
    prev_session = dict(zip(sessions[1:], sessions[:-1], strict=True))
    _JOB.update(
        files=paths, days_by_key=days_by_key, universe=universe, start=start, end=end, prev_session=prev_session
    )

    keys = sorted(days_by_key)
    obs: list[Obs] = []
    with_data = 0
    reasons: dict[str, int] = defaultdict(int)

    def take(result):
        nonlocal with_data
        o, seen, why = result
        obs.extend(o)
        with_data += len(seen)
        for k, x in why.items():
            reasons[k] += x

    if args.workers > 1:
        import multiprocessing as mp

        with mp.get_context("fork").Pool(args.workers) as pool:
            for n, result in enumerate(pool.imap_unordered(scan_share, keys, chunksize=4), 1):
                take(result)
                if n % 100 == 0:
                    print(f"  scanned {n}/{len(keys)} shares", flush=True)
    else:
        for key in keys:
            take(scan_share(key))
    assert all(start <= o.day <= end for o in obs), "an observation outside the study window"

    rule, control, counts = pick(obs, variants)
    periods = SUB_PERIODS if args.phase == "selection" else ((VAL_START, VAL_END),)
    results = {v: summarise(v, rule.get(v, []), control.get(v, []), periods, start, end) for v in variants}
    return {
        "phase": args.phase,
        "window": [start.isoformat(), end.isoformat()],
        "sessions": len(universe.days),
        "universe_share_days": share_days,
        "share_days_with_candles": with_data,
        "share_days_missing_candles": share_days - with_data,
        "shares_with_candles": len(keys),
        "first_bar_reasons": dict(sorted(reasons.items())),
        "counts": {v: dict(c) for v, c in counts.items()},
        "results": results,
    }


def fmt(x, spec="+.3f") -> str:
    return "—" if x is None else format(x, spec)


def report(out: dict) -> str:
    lines = [
        f"GAP FADE STUDY: {out['phase'].upper()} {out['window'][0]} .. {out['window'][1]}",
        f"sessions {out['sessions']}, universe share-days {out['universe_share_days']}, "
        f"with candles {out['share_days_with_candles']}, missing {out['share_days_missing_candles']} "
        f"({out['share_days_missing_candles'] / max(1, out['universe_share_days']) * 100:.1f}%)",
        f"first bars: {out['first_bar_reasons']}",
        f"CI level {CI_LEVEL * 100:.2f}% (month-block bootstrap, {BOOT} draws)",
        "",
    ]
    for v, s in out["results"].items():
        c = out["counts"].get(v, {})
        e = s["equity"]
        lines += [
            f"== {v}: {s['verdict']}",
            f"  signals {c.get('signals', 0)}, signal days {c.get('signal_days', 0)}, "
            f"not triggered by 12:15 {c.get('not_triggered', 0)}",
            f"  trades {s['trades']}  mean net {fmt(s['mean_net_r'])}R  CI [{fmt(s['ci'][0])}, {fmt(s['ci'][1])}]  "
            f"gross {fmt(s['mean_gross_r'])}R  cost {fmt(s['mean_cost_r'], '.3f')}R",
            f"  win {fmt(s['win_rate'], '.1%')}  exits {s['exits']}  median stop {fmt(s['median_stop_pct'], '.2f')}%  "
            f"ranks 201-500 {fmt(s['rank_201_500_share'], '.0%')}",
            f"  rupees at Rs 750 risk: total {fmt(s['rupees_total'], ',.0f')}  per trade {fmt(s['rupees_per_trade'], '+,.0f')}",
            f"  on Rs 1 lakh, not compounded: CAGR {fmt(e['cagr'], '+.1%')}  max DD {fmt(e['max_drawdown'], '.1%')}  "
            f"trades/year {e['trades_per_year']:.0f}",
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
