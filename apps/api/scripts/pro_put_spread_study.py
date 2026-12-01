"""Fresh-system Phase 3, candidate C6: NIFTY weekly put credit spread on real option closes.

RESEARCH ONLY. Reads the NSE F&O bhavcopy extract (NIFTY options), NIFTY and India
VIX daily closes, prints a report. Imports nothing from the application and cannot
place an order. Pre-registration: docs/research/pro-system-prereg-2026-12-01.md (C6).

Rule: at the close 4 trading days before each weekly expiry, sell the put whose
strike is nearest to spot * (1 - VIX/100 * sqrt(5/252)) and buy the put 100 points
lower, 1 lot, held to expiry and settled at the NIFTY close. The call-side mirror is
reported for information.

    python -I pro_put_spread_study.py --fo-dir /fo_data
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pro_swing_study as ps  # noqa: E402

END = date(2025, 6, 30)
LOT = 75  # NIFTY lot in most of the selection data; results scale with the lot
SLIP = 0.75  # index points a leg, one way (held to expiry)
WING = 100
ENTRY_BEFORE = 4
YEARS = tuple(str(y) for y in range(2019, 2025))
SUBPERIODS = (
    (date(2019, 1, 1), date(2020, 12, 31), "2019-20"),
    (date(2021, 1, 1), date(2022, 12, 31), "2021-22"),
    (date(2023, 1, 1), END, "2023-Jun25"),
)


def load_day(path: Path) -> dict:
    rows = {}
    with gzip.open(path, "rt", newline="") as fh:
        for r in csv.DictReader(fh):
            try:
                rows[(r["expiry"], float(r["strike"]), r["type"])] = (float(r["close"]), float(r["volume"] or 0))
            except ValueError:
                pass
    return rows


def fees(legs: list[tuple[float, bool]]) -> float:
    """legs: (premium, sold). One lot, opening trades only (as fo_f1.py)."""
    brok = 20.0 * len(legs)
    turnover = sum(p * LOT for p, _ in legs)
    exch = 0.0003503 * turnover
    stt = 0.001 * sum(p * LOT for p, s in legs if s)
    stamp = 0.00003 * sum(p * LOT for p, s in legs if not s)
    return brok + exch + stt + stamp + 0.18 * (brok + exch)


def nearest(strikes: list[float], x: float) -> float:
    return min(strikes, key=lambda k: (abs(k - x), k))


def spread_trade(rows: dict, expiry: str, spot: float, vix: float, settle: float, side: str, mult: float = 1.0):
    """side 'PE': short put near spot*(1-s), long put WING lower. 'CE': mirror above. Rupees per lot or None."""
    s = vix / 100 * math.sqrt(5 / 252)
    strikes = sorted({k[1] for k in rows if k[0] == expiry and k[2] == side})
    if not strikes:
        return None
    if side == "PE":
        ks = nearest(strikes, spot * (1 - s))
        kl = ks - WING
    else:
        ks = nearest(strikes, spot * (1 + s))
        kl = ks + WING
    short, long_ = rows.get((expiry, ks, side)), rows.get((expiry, kl, side))
    if short is None or long_ is None or short[0] <= 0 or long_[0] <= 0 or short[1] <= 0:
        return None
    credit = short[0] - long_[0]
    if credit <= 0:
        return None
    if side == "PE":
        payoff = max(0.0, ks - settle) - max(0.0, kl - settle)
        long_itm = max(0.0, kl - settle)
    else:
        payoff = max(0.0, settle - ks) - max(0.0, settle - kl)
        long_itm = max(0.0, settle - kl)
    cost = fees([(short[0], True), (long_[0], False)]) + 0.00125 * LOT * long_itm
    pnl = (credit - payoff - 2 * SLIP * mult) * LOT - cost * mult
    return {"short": ks, "long": kl, "credit": credit, "pnl": pnl, "max_loss": (WING - credit) * LOT}


def run(fo_dir: Path) -> dict:
    nifty = {date.fromisoformat(r[0]): r[4] for r in json.loads((fo_dir / "NIFTY_day.json").read_text())}
    vix = {date.fromisoformat(r[0]): r[4] for r in json.loads((fo_dir / "VIX_day.json").read_text())}
    files = {date.fromisoformat(p.name[:10]): p for p in (fo_dir / "opt").glob("*.csv.gz")}
    assert max(files) <= END, "data after the selection end"
    tdays = sorted(d for d in nifty if min(files) <= d <= END)
    pos = {d: i for i, d in enumerate(tdays)}
    expiries: set[date] = set()
    for d in sorted(files)[::5]:
        expiries |= {date.fromisoformat(k[0]) for k in load_day(files[d])}
    expiries_l = sorted(e for e in expiries if e in pos)
    out: dict[str, list] = {"PE": [], "CE": []}
    skipped = 0
    for n, e in enumerate(expiries_l):
        i = pos[e] - ENTRY_BEFORE
        if i < 0:
            continue
        d0 = tdays[i]
        if n and d0 < expiries_l[n - 1]:
            continue  # a short week: fewer sessions than the rule needs
        if d0 not in files or d0 not in vix:
            skipped += 1
            continue
        rows = load_day(files[d0])
        for side in ("PE", "CE"):
            t = spread_trade(rows, e.isoformat(), nifty[d0], vix[d0], nifty[e], side)
            if t is None:
                skipped += side == "PE"
                continue
            t15 = spread_trade(rows, e.isoformat(), nifty[d0], vix[d0], nifty[e], side, mult=1.5)
            t.update(entry=d0, expiry=e, pnl15=t15["pnl"])
            out[side].append(t)
    return {"trades": out, "expiries": len(expiries_l), "skipped": skipped}


def evaluate(trades: list[dict]) -> dict:
    rows = [(t["entry"], t["pnl"]) for t in trades]
    m, lo, hi = ps.month_block_ci(rows, ps.CI_LEVEL, ps.SEED)
    pos = sum(v for _, v in rows if v > 0)
    neg = -sum(v for _, v in rows if v < 0)
    pf = pos / neg if neg else math.inf
    m15 = sum(t["pnl15"] for t in trades) / len(trades) if trades else math.nan
    years = {y: sum(t["pnl"] for t in trades if str(t["expiry"].year) == y) for y in YEARS}
    periods = {}
    for a, b, name in SUBPERIODS:
        xs = [t["pnl"] for t in trades if a <= t["entry"] <= b]
        periods[name] = (len(xs), sum(xs) / len(xs) if xs else math.nan)
    eq = peak = dd = 0.0
    for t in sorted(trades, key=lambda t: t["expiry"]):
        eq += t["pnl"]
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    checks = {
        "n >= 100": len(trades) >= 100,
        "mean > 0, CI low > 0": m > 0 and lo > 0,
        "positive in >= 4 of 6 years (2019-24)": sum(1 for v in years.values() if v > 0) >= 4,
        "PF >= 1.1": pf >= 1.1,
        "mean > 0 at 1.5x costs": m15 > 0,
        "positive in >= 2 of 3 periods": sum(1 for n, v in periods.values() if n and v > 0) >= 2,
    }
    n = len(trades) or 1
    return {
        "n": len(trades), "mean_rs": m, "ci_rs": [lo, hi], "pf": pf, "mean_1p5x_rs": m15,
        "years_rs": years, "periods_rs": periods, "checks": checks, "pass": all(checks.values()),
        "avg_credit_pts": sum(t["credit"] for t in trades) / n, "worst_rs": min((t["pnl"] for t in trades), default=math.nan),
        "avg_max_loss_rs": sum(t["max_loss"] for t in trades) / n, "max_drawdown_rs": dd,
        "win_rate": sum(1 for t in trades if t["pnl"] > 0) / n,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fo-dir", type=Path, required=True)
    ap.add_argument("--json", type=Path)
    a = ap.parse_args(argv)
    r = run(a.fo_dir)
    rule = "=" * 100
    print(rule)
    print(f"C6 NIFTY WEEKLY PUT CREDIT SPREAD  selection ..{END}  CI {ps.CI_LEVEL:.0%}  lot {LOT}  wing {WING}"
          f"  expiries {r['expiries']}  skipped {r['skipped']}")
    print(rule)
    res = {}
    for side, label in (("PE", "C6 PUT SPREAD (judged)"), ("CE", "CALL SPREAD (information)")):
        ev = evaluate(r["trades"][side])
        res[side] = ev
        print(f"{label}\n  n {ev['n']}  mean Rs {ev['mean_rs']:+.0f} [{ev['ci_rs'][0]:+.0f}, {ev['ci_rs'][1]:+.0f}]  PF {ev['pf']:.2f}"
              f"  at 1.5x Rs {ev['mean_1p5x_rs']:+.0f}  win {ev['win_rate']:.2f}")
        print(f"  credit {ev['avg_credit_pts']:.1f} pts  max loss Rs {ev['avg_max_loss_rs']:,.0f}  worst Rs {ev['worst_rs']:,.0f}"
              f"  maxDD Rs {ev['max_drawdown_rs']:,.0f}")
        print("  years " + "  ".join(f"{y} {v:+,.0f}" for y, v in ev["years_rs"].items()))
        print("  periods " + "  ".join(f"{k} n{n} {v:+.0f}" for k, (n, v) in ev["periods_rs"].items()))
        print("  " + "  ".join(f"[{'x' if v else ' '}] {k}" for k, v in ev["checks"].items()))
        if side == "PE":
            print(f"  VERDICT C6: {'PASS' if ev['pass'] else 'FAIL'}")
    print(rule)
    if a.json:
        a.json.write_text(json.dumps(res, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
