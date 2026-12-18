"""Leader swing T5 (modelled on Trade Talks' open swing trades) on survivorship-free NSE data.

RESEARCH ONLY. Reads NSE cash bhavcopies and the NIFTY 50 daily file, simulates a Rs 5 lakh
portfolio day by day with delivery costs and tax, and prints a report. Imports nothing from
the application, touches no database and cannot place an order.
Rules and pass criteria: docs/research/tt-leader-swing-prereg-2026-12-18.md.

    python -I tt_leader_swing_study.py --cm-dir /cm/day --nifty NIFTY_day.json --json out.json
"""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
import os
import random
import sys
from array import array
from dataclasses import dataclass
from datetime import date
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pro_swing_study as ps  # noqa: E402
import trend_swing_study as tss  # noqa: E402

CAND = "T5_TT_LEADER"
CI = 1 - 0.05 / 7  # seventh candidate on this selection period
CAPITAL = 500_000.0
RISK, CAP, MAX_POS, MAX_NEW, COOLDOWN = 0.01, 0.16, 8, 3, 5
NEAR_HIGH, CLOSE_LOC, MAX_STOP = 0.95, 0.70, 0.12
TARGET_R = 2.0


def ema(x, n: int) -> array:
    out = array("d", [math.nan] * len(x))
    k, e = 2 / (n + 1), math.nan
    for i, v in enumerate(x):
        e = v if math.isnan(e) else v * k + e * (1 - k)
        if i >= n - 1:
            out[i] = e
    return out


def prepare(s) -> None:
    tss.prepare(s)  # adjusted prices, atr20, sma50/200, ret126 ...
    s.ema20, s.ema50, s.ema200 = ema(s.ac, 20), ema(s.ac, 50), ema(s.ac, 200)
    s.hh252 = ps.rolling_max(s.ah, 252)
    s.ll10 = tss.rolling_min(s.al, 10)


def stop_for(s, i: int) -> float:
    return min(0.995 * s.ll10[i], s.ac[i] - s.atr20[i])


def t5_signal(s, i: int) -> tuple[float, float] | None:
    """(score, stop level) or None."""
    if i < 252 or not tss._ok(s.ema200[i], s.hh252[i], s.ll10[i], s.atr20[i], s.ret126[i]):
        return None
    c = s.ac[i]
    if not (c > s.ema20[i] > s.ema50[i] > s.ema200[i]):
        return None
    if c < NEAR_HIGH * s.hh252[i]:
        return None
    rng = s.ah[i] - s.al[i]
    if rng <= 0 or (c - s.al[i]) / rng < CLOSE_LOC:
        return None
    stop = stop_for(s, i)
    if not (0 < stop < c) or (c - stop) / c > MAX_STOP:
        return None
    return s.ret126[i], stop


def signals(dates, series, uni, up: list[bool]) -> dict[int, list[tss.Signal]]:
    out: dict[int, list[tss.Signal]] = {}
    for di in range(len(dates)):
        if not up[di]:
            continue
        day = []
        for sym, i, r in uni[di]:
            got = t5_signal(series[sym], i)
            if got is not None:
                day.append(tss.Signal(sym, i, got[0], r, stop_level=got[1]))
        if day:
            day.sort(key=lambda g: (-g.score, g.sym))
            out[di] = day
    return out


def control_signal(s, sym: str, i: int, r: int) -> tss.Signal:
    atr = s.atr20[i] if tss._ok(s.atr20[i]) else 0.05 * s.ac[i]
    ll = s.ll10[i] if tss._ok(s.ll10[i]) else s.ac[i]
    stop = max(min(0.995 * ll, s.ac[i] - atr), (1 - MAX_STOP) * s.ac[i])
    return tss.Signal(sym, i, 0.0, r, stop_level=stop)


@dataclass
class Pos:
    sym: str
    units: float  # remaining; rupee value = units * adjusted price
    qty: int
    entry_adj: float
    entry_date: date
    entry_di: int
    stop: float
    target: float
    basis: float  # remaining rupee basis including the buy's charges
    basis_total: float
    slip: float
    half_done: bool = False
    gain: float = 0.0
    exit_next: str | None = None


def simulate(
    dates,
    series,
    sigs,
    *,
    start: date,
    capital: float = CAPITAL,
    cost_mult: float = 1.0,
    tax: bool = True,
    forced: dict[int, int] | None = None,
    pool=None,
    rng: random.Random | None = None,
) -> tss.Run:
    run = tss.Run()
    cash = capital
    held: dict[str, Pos] = {}
    sold_on: dict[str, int] = {}
    realized: dict[int, list[float]] = {}
    unpaid: set[int] = set()
    first = bisect.bisect_left(dates, start)
    prev_equity = capital

    def sell(p: Pos, adj_price: float, di: int, reason: str, frac: float = 1.0) -> None:
        nonlocal cash
        units = p.units * frac
        gross = units * adj_price * (1 - p.slip * cost_mult)
        ch = tss.leg_charges(gross, False) * cost_mult
        proceeds = gross - ch
        cash += proceeds
        run.costs += ch + units * adj_price * p.slip * cost_mult
        part = p.basis * frac
        gain = proceeds - part
        rec = realized.setdefault(tss.fy(dates[di]), [0.0, 0.0])
        rec[0 if (dates[di] - p.entry_date).days <= 365 else 1] += gain
        unpaid.add(tss.fy(dates[di]))
        p.gain += gain
        p.units -= units
        p.basis -= part
        if frac >= 1.0:
            run.trades.append(
                tss.TradeRec(
                    p.sym, p.entry_date, dates[di], di - p.entry_di + 1, p.gain / p.basis_total, p.gain, reason
                )
            )
            del held[p.sym]
            sold_on[p.sym] = di

    for di in range(first, len(dates)):
        today = dates[di]
        if tax and today.month >= 7:
            for y in sorted(unpaid):
                if y <= tss.fy(today) - 1:
                    t = tss.fy_tax(*realized.get(y, [0.0, 0.0]))
                    cash -= t
                    run.tax_paid += t
                    unpaid.discard(y)
        for p in list(held.values()):
            s = series[p.sym]
            if bisect.bisect_left(s.di, di) >= len(s.di):
                sell(p, s.ac[len(s) - 1], di, "delisted")
        for p in list(held.values()):
            s = series[p.sym]
            i = s.own_index(di)
            if p.exit_next and i is not None:
                sell(p, s.ao[i], di, p.exit_next)
        if di > first:
            n_new = 0
            if forced is not None:
                want = forced.get(di, 0)
                choices = list(pool.get(di - 1, [])) if want else []
                rng.shuffle(choices)
                todo = (control_signal(series[sym], sym, i, r) for sym, i, r in choices)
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
                slip = tss.SLIP_LIQUID if g.rank <= tss.LIQUID_N else tss.SLIP_REST
                fill_raw = s.o[i] * (1 + slip * cost_mult)
                fill_adj = s.ao[i] * (1 + slip * cost_mult)
                stop = g.stop_level
                if not (0 < stop < fill_adj) or s.al[i] <= 0:
                    continue
                units = min(RISK * prev_equity / (fill_adj - stop), CAP * prev_equity / fill_adj)
                qty = math.floor(units * fill_adj / fill_raw)
                if qty <= 0:
                    continue
                spend = qty * fill_raw
                ch = tss.leg_charges(spend, True) * cost_mult
                if cash - spend - ch < 0:
                    qty = math.floor((cash - ch) / fill_raw)
                    if qty <= 0:
                        continue
                    spend = qty * fill_raw
                    ch = tss.leg_charges(spend, True) * cost_mult
                    if cash - spend - ch < 0:
                        continue
                cash -= spend + ch
                run.costs += ch + qty * s.o[i] * slip * cost_mult
                target = fill_adj + TARGET_R * (fill_adj - stop)
                held[g.sym] = Pos(
                    g.sym, qty * fill_raw / fill_adj, qty, fill_adj, today, di, stop, target, spend + ch, spend + ch, slip
                )
                n_new += 1
            if n_new:
                run.entries_by_di[di] = n_new
        for p in list(held.values()):
            s = series[p.sym]
            i = s.own_index(di)
            if i is None:
                continue
            if s.al[i] <= p.stop:
                price = p.stop if di == p.entry_di else min(s.ao[i], p.stop)
                sell(p, price, di, "breakeven" if p.half_done else "stop")
                continue
            if not p.half_done and s.ah[i] >= p.target:
                price = p.target if di == p.entry_di else max(s.ao[i], p.target)
                half = p.qty // 2
                if half == 0:
                    sell(p, price, di, "target (1 share)")
                    continue
                sell(p, price, di, "target half", frac=half / p.qty)
                p.qty -= half
                p.half_done = True
                p.stop = max(p.stop, p.entry_adj)
            if p.half_done and tss._ok(s.ema20[i]) and s.ac[i] < s.ema20[i]:
                p.exit_next = "trail EMA20"
        pos_value = 0.0
        for p in held.values():
            s = series[p.sym]
            k = tss._close_on_or_before(s, di)
            pos_value += p.units * s.ac[k]
        eq = cash + pos_value
        run.equity.append((today, eq))
        run.exposure.append(pos_value / eq if eq > 0 else 0.0)
        prev_equity = eq
    last = len(dates) - 1
    run.final_held = run.equity[-1][1] if run.equity else capital
    liq = cash
    pend = {y: list(v) for y, v in realized.items() if y in unpaid}
    for p in held.values():
        s = series[p.sym]
        k = tss._close_on_or_before(s, last)
        gross = p.units * s.ac[k] * (1 - p.slip * cost_mult)
        proceeds = gross - tss.leg_charges(gross, False) * cost_mult
        liq += proceeds
        rec = pend.setdefault(tss.fy(dates[last]), [0.0, 0.0])
        rec[0 if (dates[last] - p.entry_date).days <= 365 else 1] += proceeds - p.basis
    run.final_after_tax = liq - (sum(tss.fy_tax(*v) for v in pend.values()) if tax else 0.0)
    return run


def run_all(a) -> dict:
    tss.ci_level = lambda _c: CI  # evaluate() reads the interval level through this
    dates, series = ps.load_market(a.cm_dir, a.end)
    assert dates[-1] <= a.end, "data after the period end was loaded"
    for s in series.values():
        prepare(s)
    index = tss.load_index(a.nifty, dates, a.end)
    uni = tss.build_universe(dates, series)
    pool = tss.control_pool(dates, series, uni)
    print(f"sessions {len(dates)} {dates[0]}..{dates[-1]}, shares {len(series)}", flush=True)
    out: dict = {}
    rule = "=" * 110
    for capital in (CAPITAL,):
        nifty_curve, nifty_after_tax = tss.nifty_run(index, dates, a.start, capital)
        sigs = signals(dates, series, uni, index.up)
        kw = {"start": a.start, "capital": capital}
        main = simulate(dates, series, sigs, **kw)
        r15 = simulate(dates, series, sigs, cost_mult=1.5, **kw)
        controls = [
            simulate(dates, series, sigs, forced=main.entries_by_di, pool=pool, rng=random.Random(tss.SEED + k), **kw)
            for k in range(a.controls)
        ]
        ev = tss.evaluate(CAND, main, r15, controls, nifty_curve, nifty_after_tax, capital)
        print(rule)
        print(f"T5 LEADER SWING  Rs {capital:,.0f}  {a.start}..{a.end}  intervals {CI:.2%}  (report line 'Rs 10L' = this capital)")
        print(rule)
        print(tss.report(ev))
        out[CAND] = {k: v for k, v in ev.items()}
        out[CAND]["curve"] = [(d.isoformat(), v) for d, v in main.equity]
        if a.trades_csv:
            with open(a.trades_csv, "w", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["symbol", "entry", "exit", "sessions", "net_pct", "net_rs", "reason"])
                for t in main.trades:
                    w.writerow([t.sym, t.entry, t.exit, t.days, f"{t.net_pct:.5f}", f"{t.net_rs:.2f}", t.reason])
        # information only, not part of the pass
        all_up = [True] * len(dates)
        free = simulate(dates, series, signals(dates, series, uni, all_up), **kw)
        st = tss.stats(free, capital, {})
        print(
            f"  info: no NIFTY regime filter  CAGR after tax {st['cagr_after_tax']:.2%}  DD {st['max_drawdown']:.1%}"
            f"  trades {st['trades']}"
        )
        big = simulate(dates, series, sigs, start=a.start, capital=1_000_000.0)
        st = tss.stats(big, 1_000_000.0, {})
        print(f"  info: Rs 10 lakh  CAGR after tax {st['cagr_after_tax']:.2%}  DD {st['max_drawdown']:.1%}", flush=True)
        n_dd, n_trough, _ = tss.drawdown(nifty_curve)
        print(
            f"NIFTY 50 buy-and-hold: after-tax CAGR"
            f" {tss.cagr(capital, nifty_after_tax, nifty_curve[0][0], nifty_curve[-1][0]):.2%}  max DD {n_dd:.1%} on {n_trough}"
        )
        print(rule)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cm-dir", type=Path, required=True)
    ap.add_argument("--nifty", type=Path, required=True)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--trades-csv", type=Path)
    ap.add_argument("--controls", type=int, default=tss.N_CONTROL_SEEDS)
    a = ap.parse_args(argv)
    a.start, a.end = tss.SEL_START, tss.SEL_END
    out = run_all(a)
    if a.json:
        a.json.write_text(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
