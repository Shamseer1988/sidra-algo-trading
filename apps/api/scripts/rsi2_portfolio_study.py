"""RSI(2) pullback (C5 rules) as a Rs 5 lakh portfolio, T6, on survivorship-free NSE data.

RESEARCH ONLY. Imports nothing from the application, touches no database, cannot place an order.
Rules and pass criteria: docs/research/rsi2-portfolio-swing-prereg-2026-12-18.md.

    python -I rsi2_portfolio_study.py --cm-dir /cm/day --nifty NIFTY_day.json
"""

from __future__ import annotations

import argparse
import bisect
import csv
import math
import os
import random
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pro_swing_study as ps  # noqa: E402,F401  (tss imports it)
import trend_swing_study as tss  # noqa: E402

CAND = "T6_RSI2_PORTFOLIO"
CI = 1 - 0.05 / 8
CAPITAL = 500_000.0
SLOT, MAX_POS, MAX_NEW, COOLDOWN = 0.125, 8, 3, 5
RANK_MAX, RSI_MAX, DISASTER, MAX_HOLD = 200, 5.0, 0.12, 10


def signals(dates, series, uni, up) -> dict[int, list[tss.Signal]]:
    out: dict[int, list[tss.Signal]] = {}
    for di in range(len(dates)):
        if not up[di]:
            continue
        day = []
        for sym, i, r in uni[di]:
            if r > RANK_MAX:
                continue
            s = series[sym]
            if i < 200 or not tss._ok(s.sma200[i], s.rsi2[i]) or not (s.ac[i] > s.sma200[i]) or not (s.rsi2[i] < RSI_MAX):
                continue
            day.append(tss.Signal(sym, i, -s.rsi2[i], r))
        if day:
            day.sort(key=lambda g: (-g.score, g.sym))
            out[di] = day
    return out


def pool_of(dates, series, uni) -> dict[int, list[tuple[str, int, int]]]:
    return {
        di: [
            (sym, i, r)
            for sym, i, r in uni[di]
            if r <= RANK_MAX and tss._ok(series[sym].sma200[i]) and series[sym].ac[i] > series[sym].sma200[i]
        ]
        for di in range(len(dates))
    }


@dataclass
class Pos:
    sym: str
    units: float
    entry_date: date
    entry_di: int
    stop: float
    basis: float
    slip: float
    held: int = 0
    exit_next: str | None = None


def simulate(dates, series, sigs, *, start, capital=CAPITAL, cost_mult=1.0, tax=True, forced=None, pool=None, rng=None):
    run = tss.Run()
    cash = capital
    held: dict[str, Pos] = {}
    sold_on: dict[str, int] = {}
    realized: dict[int, list[float]] = {}
    unpaid: set[int] = set()
    first = bisect.bisect_left(dates, start)
    prev_equity = capital

    def sell(p: Pos, adj_price: float, di: int, reason: str) -> None:
        nonlocal cash
        gross = p.units * adj_price * (1 - p.slip * cost_mult)
        ch = tss.leg_charges(gross, False) * cost_mult
        proceeds = gross - ch
        cash += proceeds
        run.costs += ch + p.units * adj_price * p.slip * cost_mult
        gain = proceeds - p.basis
        rec = realized.setdefault(tss.fy(dates[di]), [0.0, 0.0])
        rec[0 if (dates[di] - p.entry_date).days <= 365 else 1] += gain
        unpaid.add(tss.fy(dates[di]))
        run.trades.append(tss.TradeRec(p.sym, p.entry_date, dates[di], di - p.entry_di + 1, gain / p.basis, gain, reason))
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
                todo = (tss.Signal(sym, i, 0.0, r) for sym, i, r in choices)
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
                if i is None or s.al[i] <= 0:
                    continue
                slip = tss.SLIP_LIQUID if g.rank <= tss.LIQUID_N else tss.SLIP_REST
                fill_raw = s.o[i] * (1 + slip * cost_mult)
                fill_adj = s.ao[i] * (1 + slip * cost_mult)
                qty = math.floor(min(SLOT * prev_equity, cash) / fill_raw)
                if qty <= 0:
                    continue
                spend = qty * fill_raw
                ch = tss.leg_charges(spend, True) * cost_mult
                while qty > 0 and cash - spend - ch < 0:
                    qty -= 1
                    spend = qty * fill_raw
                    ch = tss.leg_charges(spend, True) * cost_mult
                if qty <= 0:
                    continue
                cash -= spend + ch
                run.costs += ch + qty * s.o[i] * slip * cost_mult
                held[g.sym] = Pos(g.sym, qty * fill_raw / fill_adj, today, di, (1 - DISASTER) * fill_adj, spend + ch, slip)
                n_new += 1
            if n_new:
                run.entries_by_di[di] = n_new
        for p in list(held.values()):
            s = series[p.sym]
            i = s.own_index(di)
            if i is None:
                continue
            if s.al[i] <= p.stop:
                sell(p, p.stop if di == p.entry_di else min(s.ao[i], p.stop), di, "disaster stop")
                continue
            p.held += 1
            if tss._ok(s.sma5[i]) and s.ac[i] > s.sma5[i]:
                p.exit_next = "close above SMA5"
            elif p.held >= MAX_HOLD:
                p.exit_next = "10 sessions"
        pos_value = 0.0
        for p in held.values():
            s = series[p.sym]
            pos_value += p.units * s.ac[tss._close_on_or_before(s, di)]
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
        gross = p.units * s.ac[tss._close_on_or_before(s, last)] * (1 - p.slip * cost_mult)
        proceeds = gross - tss.leg_charges(gross, False) * cost_mult
        liq += proceeds
        rec = pend.setdefault(tss.fy(dates[last]), [0.0, 0.0])
        rec[0 if (dates[last] - p.entry_date).days <= 365 else 1] += proceeds - p.basis
    run.final_after_tax = liq - (sum(tss.fy_tax(*v) for v in pend.values()) if tax else 0.0)
    return run


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cm-dir", type=Path, required=True)
    ap.add_argument("--nifty", type=Path, required=True)
    ap.add_argument("--trades-csv", type=Path)
    ap.add_argument("--controls", type=int, default=tss.N_CONTROL_SEEDS)
    a = ap.parse_args(argv)
    start, end = tss.SEL_START, tss.SEL_END
    tss.ci_level = lambda _c: CI
    dates, series = ps.load_market(a.cm_dir, end)
    assert dates[-1] <= end, "data after the period end was loaded"
    for s in series.values():
        tss.prepare(s)
    index = tss.load_index(a.nifty, dates, end)
    uni = tss.build_universe(dates, series)
    pool = pool_of(dates, series, uni)
    sigs = signals(dates, series, uni, index.up)
    print(f"sessions {len(dates)} {dates[0]}..{dates[-1]}, shares {len(series)}", flush=True)
    nifty_curve, nifty_after_tax = tss.nifty_run(index, dates, start, CAPITAL)
    main_run = simulate(dates, series, sigs, start=start)
    r15 = simulate(dates, series, sigs, start=start, cost_mult=1.5)
    gross = simulate(dates, series, sigs, start=start, cost_mult=0.0, tax=False)
    controls = [
        simulate(dates, series, sigs, start=start, forced=main_run.entries_by_di, pool=pool, rng=random.Random(tss.SEED + k))
        for k in range(a.controls)
    ]
    ev = tss.evaluate(CAND, main_run, r15, controls, nifty_curve, nifty_after_tax, CAPITAL)
    rule = "=" * 110
    print(rule)
    print(f"T6 RSI(2) PORTFOLIO  Rs {CAPITAL:,.0f}  {start}..{end}  intervals {CI:.3%}  (report line 'Rs 10L' = this capital)")
    print(rule)
    print(tss.report(ev))
    g = [t.net_pct for t in gross.trades]
    n = [t.net_pct for t in main_run.trades]
    print(f"  per trade: gross (no costs, no tax) {sum(g) / len(g):+.3%} over {len(g)}; after costs {sum(n) / len(n):+.3%}")
    print(f"  info: no costs, no tax  CAGR {tss.stats(gross, CAPITAL, {})['cagr_held']:.2%}")
    n_dd, n_trough, _ = tss.drawdown(nifty_curve)
    print(
        f"NIFTY 50 buy-and-hold: after-tax CAGR"
        f" {tss.cagr(CAPITAL, nifty_after_tax, nifty_curve[0][0], nifty_curve[-1][0]):.2%}  max DD {n_dd:.1%} on {n_trough}"
    )
    print(rule)
    if a.trades_csv:
        with open(a.trades_csv, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["symbol", "entry", "exit", "sessions", "net_pct", "net_rs", "reason"])
            for t in main_run.trades:
                w.writerow([t.sym, t.entry, t.exit, t.days, f"{t.net_pct:.5f}", f"{t.net_rs:.2f}", t.reason])
    return 0


if __name__ == "__main__":
    sys.exit(main())
