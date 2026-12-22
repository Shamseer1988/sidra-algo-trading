"""MEGA-15 VWAP-stretch fade study: replays app.services.mega15 over 1-minute files. Research only.

No database, no broker, no orders. Reads the 1-minute folders and the bhavcopies, writes
only the files named. Rules and gates: docs/research/mega15-prereg-2026-12-22.md.

    python3 -I mega15_study.py --data /opt/sidra/research_data/nifty200-1m-2022 \
        --bhav /opt/sidra-lab/cm_data/day --json out/mega15.json --trades-csv out/mega15_trades.csv
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import random
import statistics
import sys
from collections import Counter, defaultdict
from multiprocessing import Pool

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import mega15 as M  # noqa: E402

PERIODS = {"selection": (20220101, 20250630), "holdout": (20250701, 20261130)}
VARIANTS = (0.35, 0.5, 0.75)
PRIMARY = 0.5
SIZINGS = {"Rs375": (375.0, 250_000.0), "Rs1000": (1000.0, 666_667.0)}
SLIP = 0.0002
STOP_SLIP = 0.0005
BOOT = 2000
INDEX_DIR = "NSE_INDEX_Nifty_50"

BARS: dict[str, dict[int, dict[int, M.Bar]]] = {}
INDEX: dict[int, dict[int, float]] = {}
ATR: dict[str, dict[int, float]] = {}
DATES: list[int] = []


def load_bars(path: str) -> dict[int, dict[int, M.Bar]]:
    days: dict[int, dict[int, M.Bar]] = defaultdict(dict)
    for f in sorted(os.listdir(path)):
        if not f.endswith(".csv.gz") or not "2022-01" <= f[:7] <= "2026-11":
            continue
        with gzip.open(os.path.join(path, f), "rt") as fh:
            next(fh)
            for line in fh:
                p = line.rstrip("\n").split(",")
                ts = p[0]
                d = int(ts[0:4] + ts[5:7] + ts[8:10])
                m = int(ts[11:13]) * 60 + int(ts[14:16]) - 555
                if 0 <= m <= 374:
                    days[d][m] = M.Bar(m, float(p[1]), float(p[2]), float(p[3]), float(p[4]), float(p[5] or 0))
    return dict(days)


def build(data: str) -> None:
    global BARS, INDEX, ATR, DATES
    for sym, isin in M.UNIVERSE.items():
        BARS[sym] = load_bars(os.path.join(data, "NSE_EQ_" + isin))
    INDEX = {d: {m: b.close for m, b in bars.items()} for d, bars in load_bars(os.path.join(data, INDEX_DIR)).items()}
    for sym, days in BARS.items():
        ranges, atr = [], {}
        for d in sorted(days):
            value = M.range_atr_percent(ranges)
            if value:
                atr[d] = value
            bars = days[d]
            ranges.append((max(b.high for b in bars.values()), min(b.low for b in bars.values()),
                           bars[max(bars)].close))
        ATR[sym] = atr
    DATES = sorted(INDEX)


def close_trade(pos: dict, price: float, reason: str, minute: int, cost_mult: float) -> dict:
    side, entry, qty = pos["side"], pos["entry"], pos["qty"]
    gross = side * (price - entry) * qty
    slip = (SLIP * entry + SLIP * price + (STOP_SLIP * price if reason == "stop" else 0.0)) * qty
    ch = M.charges(side, entry, price, qty)
    cost = (ch + slip) * cost_mult
    risk = qty * abs(entry - pos["stop"])
    return {**pos, "exit": price, "reason": reason, "exit_min": minute, "gross": gross, "cost": cost,
            "net": gross - cost, "risk_rs": risk, "R": (gross - cost) / risk, "gross_R": gross / risk}


def simulate(args: tuple) -> tuple:
    period, k, sizing, cost_mult = args
    first, last = PERIODS[period]
    risk, ceiling = SIZINGS[sizing]
    trades = []
    days_seen = 0
    for d in DATES:
        if not first <= d <= last:
            continue
        days_seen += 1
        book = M.DayBook()
        shares = {s: M.ShareDay(ATR[s][d], k) for s in BARS if d in BARS[s] and d in ATR[s]}
        open_pos, pending, exposure, last_idx, last_close = [], [], 0.0, None, {}
        for m in range(375):
            idx = INDEX[d].get(m, last_idx)
            last_idx = idx
            # 1. fill the signals of the previous bar at this bar's open
            still = []
            for sym, sig in pending:
                bar = BARS[sym][d].get(m)
                if bar is None:
                    if m <= M.LAST_SIGNAL_MIN + 5:
                        still.append((sym, sig))
                    else:
                        book.cancelled()
                        shares[sym].done = False
                    continue
                entry = bar.open
                target = M.target_for(sig.side, entry, sig.stop)
                qty = M.quantity(risk, entry, sig.stop, ceiling - exposure) if target else 0
                if not qty:
                    book.cancelled()
                    shares[sym].done = False
                    continue
                exposure += qty * entry
                open_pos.append({"date": d, "sym": sym, "side": sig.side, "signal_min": sig.minute, "entry_min": m,
                                 "entry": entry, "stop": sig.stop, "target": target, "qty": qty, "z": round(sig.z, 3)})
            pending = still
            # 2. exits: time square-off first, then stop / target on this bar
            keep = []
            for pos in open_pos:
                bar = BARS[pos["sym"]][d].get(m)
                done = None
                if bar is not None:
                    if m >= M.SQUARE_OFF_MIN:
                        done = (bar.open, "time")
                    else:
                        done = M.exit_on_bar(pos["side"], pos["stop"], pos["target"], bar)
                if done:
                    t = close_trade(pos, done[0], done[1], m, cost_mult)
                    trades.append(t)
                    book.closed(t["net"])
                    exposure -= pos["qty"] * pos["entry"]
                else:
                    keep.append(pos)
            open_pos = keep
            # 3. feed the bar; new signals in order of |z|
            if idx is None:
                continue
            new = []
            for sym, sd in shares.items():
                bar = BARS[sym][d].get(m)
                if bar is None:
                    continue
                last_close[sym] = bar.close
                sig = sd.on_bar(bar, idx)
                if sig:
                    new.append((sym, sig))
            for sym, sig in sorted(new, key=lambda x: -abs(x[1].z)):
                if book.can_open():
                    book.opened()
                    shares[sym].mark_traded()
                    pending.append((sym, sig))
        for pos in open_pos:  # no bar at or after 15:00: the day's last close
            t = close_trade(pos, last_close[pos["sym"]], "time", 374, cost_mult)
            trades.append(t)
        for _ in pending:
            book.cancelled()
    return (period, k, sizing, cost_mult), trades, days_seen


def bootstrap(trades: list[dict], conf: float, seed: int = 7) -> tuple[float, float]:
    by_day: dict[int, list[float]] = defaultdict(list)
    for t in trades:
        by_day[t["date"]].append(t["R"])
    days = list(by_day.values())
    if not days:
        return 0.0, 0.0
    rng = random.Random(seed)
    means = []
    for _ in range(BOOT):
        pick = [days[rng.randrange(len(days))] for _ in days]
        n = sum(len(x) for x in pick)
        means.append(sum(sum(x) for x in pick) / n if n else 0.0)
    means.sort()
    lo = means[int((1 - conf) / 2 * BOOT)]
    hi = means[int((1 + conf) / 2 * BOOT) - 1]
    return lo, hi


def summary(trades: list[dict], days_seen: int) -> dict:
    n = len(trades)
    if not n:
        return {"trades": 0}
    daily: dict[int, float] = defaultdict(float)
    for t in trades:
        daily[t["date"]] += t["net"]
    equity = peak = dd = 0.0
    for d in sorted(daily):
        equity += daily[d]
        peak = max(peak, equity)
        dd = min(dd, equity - peak)
    blocks: dict[str, float] = defaultdict(float)
    for t in trades:
        y = t["date"] // 10000
        blocks["2025H1" if y == 2025 and t["date"] < 20250701 else str(y)] += t["net"]
    worst = min(daily.items(), key=lambda x: x[1])
    return {
        "trades": n, "days": days_seen, "trade_days": len(daily),
        "win_pct": 100.0 * sum(t["net"] > 0 for t in trades) / n,
        "net_rs": sum(t["net"] for t in trades), "gross_rs": sum(t["gross"] for t in trades),
        "cost_rs": sum(t["cost"] for t in trades), "avg_rs": sum(t["net"] for t in trades) / n,
        "gross_R": statistics.fmean(t["gross_R"] for t in trades), "net_R": statistics.fmean(t["R"] for t in trades),
        "max_dd_rs": dd, "worst_day": [worst[0], worst[1]], "blocks": dict(blocks),
        "exits": dict(Counter(t["reason"] for t in trades)),
        "longs": sum(t["side"] == 1 for t in trades),
    }


def universe_check(bhav: str, data: str) -> list[tuple[str, float]]:
    isins = {f[7:] for f in os.listdir(data) if f.startswith("NSE_EQ_")}
    values: dict[str, list[float]] = defaultdict(list)
    names: dict[str, str] = {}
    for f in sorted(os.listdir(bhav)):
        if not "2022-01-01" <= f[:10] <= "2025-06-30":
            continue
        with gzip.open(os.path.join(bhav, f), "rt") as fh:
            for r in csv.DictReader(fh):
                if r["series"] == "EQ" and r["isin"] in isins:
                    values[r["isin"]].append(float(r["value"] or 0))
                    names[r["isin"]] = r["symbol"]
    ranked = sorted(((names[i], statistics.median(v)) for i, v in values.items()), key=lambda x: -x[1])
    return ranked


def line(tag: str, s: dict, ci: tuple[float, float] | None = None) -> str:
    if not s.get("trades"):
        return f"  {tag:30s} no trades"
    out = (f"  {tag:30s} n={s['trades']:4d} win={s['win_pct']:5.1f}% net=Rs{s['net_rs']:>10,.0f} "
           f"avg=Rs{s['avg_rs']:>7,.1f} grossR={s['gross_R']:+.3f} netR={s['net_R']:+.3f} "
           f"maxDD=Rs{s['max_dd_rs']:>9,.0f} worst={s['worst_day'][0]} Rs{s['worst_day'][1]:,.0f}")
    if ci:
        out += f" CI[{ci[0]:+.3f},{ci[1]:+.3f}]"
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--bhav", required=True)
    ap.add_argument("--json")
    ap.add_argument("--trades-csv")
    ap.add_argument("--workers", type=int, default=3)
    a = ap.parse_args(argv)

    ranked = universe_check(a.bhav, a.data)
    build(a.data)
    jobs = [(p, k, sz, cm) for p in PERIODS for k in VARIANTS
            for sz, cm in (("Rs375", 1.0), ("Rs375", 1.5), ("Rs1000", 1.0))]
    with Pool(a.workers) as pool:  # fork: workers share the loaded bars
        results = pool.map(simulate, jobs)
    res = {key: (trades, days) for key, trades, days in results}

    bonf = 1 - 0.05 / len(VARIANTS)
    print("=" * 118)
    print(f"MEGA-15 VWAP-stretch fade ({M.VERSION})  15 shares  1-minute  research only  costs: Upstox intraday + slippage")
    print("=" * 118)
    top = [s for s, _ in ranked[:15]]
    print("Universe check, median daily traded value 2022-01..2025-06 among the 200 Nifty-200 folders:")
    rank = {s: i + 1 for i, (s, _) in enumerate(ranked)}
    print("  plan's 15 ranks: " + ", ".join(f"{s} #{rank.get(s, '-')}" for s in M.UNIVERSE))
    print("  actual top 15  : " + ", ".join(top))
    out = {"universe_ranks": {s: rank.get(s) for s in M.UNIVERSE}, "top15": top, "runs": {}}
    verdicts = {}
    for k in VARIANTS:
        print("-" * 118)
        print(f"K = {k}{'  (primary)' if k == PRIMARY else ''}")
        sel, sel_days = res[("selection", k, "Rs375", 1.0)]
        s = summary(sel, sel_days)
        ci = bootstrap(sel, bonf)
        s15 = summary(*res[("selection", k, "Rs375", 1.5)])
        blocks_pos = sum(1 for b in ("2022", "2023", "2024", "2025H1") if s.get("blocks", {}).get(b, 0) > 0)
        gates = [s.get("trades", 0) >= 200, s.get("net_R", -1) > 0 and ci[0] > 0, blocks_pos >= 3,
                 s15.get("net_R", -1) > 0]
        verdicts[k] = (all(gates), s.get("net_R", -1))
        print(line("selection  Rs375", s, ci))
        print(line("selection  Rs375 x1.5 costs", s15))
        print(line("selection  Rs1000", summary(*res[("selection", k, "Rs1000", 1.0)])))
        if s.get("trades"):
            print(f"    blocks {', '.join(f'{b} Rs{v:,.0f}' for b, v in sorted(s['blocks'].items()))};"
                  f" exits {s['exits']}; longs {s['longs']}; costs Rs{s['cost_rs']:,.0f} on gross Rs{s['gross_rs']:,.0f}")
        print("    gates: " + "  ".join(f"[{'x' if g else ' '}] {name}" for g, name in zip(
            gates, ("trades>=200", "netR CI low>0", ">=3 of 4 blocks +", "1.5x costs netR>0"), strict=True))
              + f"  => {'PASS' if all(gates) else 'FAIL'}")
        hol, hol_days = res[("holdout", k, "Rs375", 1.0)]
        h = summary(hol, hol_days)
        hci = bootstrap(hol, 0.95)
        print(line("holdout    Rs375", h, hci))
        print(line("holdout    Rs1000", summary(*res[("holdout", k, "Rs1000", 1.0)])))
        if h.get("trades"):
            print(f"    exits {h['exits']}; costs Rs{h['cost_rs']:,.0f} on gross Rs{h['gross_rs']:,.0f}")
        for key, (trades, days) in res.items():
            if key[1] == k:
                out["runs"]["|".join(map(str, key))] = summary(trades, days)
        out["runs"][f"selection|{k}|ci"] = ci
        out["runs"][f"holdout|{k}|ci95"] = hci
    print("=" * 118)
    passing = [(r, k) for k, (ok, r) in verdicts.items() if ok]
    if passing:
        chosen = max(passing)[1]
        sel_dd = summary(*res[("selection", chosen, "Rs375", 1.0)])["max_dd_rs"]
        h = summary(*res[("holdout", chosen, "Rs375", 1.0)])
        hci = bootstrap(res[("holdout", chosen, "Rs375", 1.0)][0], 0.95)
        ok = h.get("net_rs", -1) > 0 and h.get("net_R", -1) > 0 and h.get("max_dd_rs", -1e9) >= 1.5 * sel_dd
        print(f"Chosen K = {chosen}. Holdout: {'PASS' if ok else 'FAIL'}. Beats doing nothing: "
              f"{'YES' if h.get('net_rs', -1) > 0 and hci[0] > 0 else 'NO'}")
    else:
        print("No variant passes the selection gates => FAIL. Holdout above is information only.")
    print("=" * 118)
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(out, fh, indent=1, default=str)
    if a.trades_csv:
        cols = ["date", "sym", "side", "signal_min", "entry_min", "entry", "stop", "target", "qty", "z", "exit",
                "reason", "exit_min", "gross", "cost", "net", "R"]
        with open(a.trades_csv, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["period", "K", *cols])
            for (p, k, sz, cm), (trades, _) in res.items():
                if sz == "Rs375" and cm == 1.0:
                    for t in trades:
                        w.writerow([p, k, *(t[c] for c in cols)])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
