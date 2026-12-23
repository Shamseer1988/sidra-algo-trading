"""SIDRA Gap-Up Reversal v1 backtest on 1-minute files. RESEARCH ONLY: no database, broker or orders.

Rules and gates: docs/research/gapup-reversal-v1-prereg-2026-12-23.md (committed before this file).

    LAB=~/lab GAPFADE=~/gapfwd/code python gapup_reversal_study.py --data DIR --nifty500 nifty500.csv --out out.json
"""

import argparse
import csv
import json
import math
import os
import random
import sys
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from multiprocessing import Pool
from statistics import fmean

for _var, _default in (("LAB", "~/lab"), ("GAPFADE", "~/gapfwd/code")):
    sys.path.insert(0, os.path.expanduser(os.environ.get(_var, _default)))

RISK, MAX_POSITION, VOLUME_SHARE = 750.0, 100_000.0, 0.02
SLIP, STOP_SLIP = 0.0002, 0.0005
WEIGHTS = {"rvol": 25, "candle": 20, "gap": 15, "liquidity": 15, "market": 10, "rr": 5}  # spread: no history
EXITS = ((1.5, "15:00"), (1.5, "15:10"), (2.0, "15:00"), (2.0, "15:10"))
BANDS = (0.02, 0.05, 0.10, 0.20)
DATA = ""


@dataclass
class Setup:
    """One share-day that passed the 09:20 checks. minute is None when its low never broke."""

    isin: str
    day: int
    rvol: float
    gap: float
    body: float
    width: float  # first candle range / price
    first_volume: float
    near_app: bool
    near_own: bool
    minute: int | None = None
    entry: float = 0.0
    stop: float = 0.0
    low: float = 0.0
    exits: dict = field(default_factory=dict)  # (target, out) -> (price, reason, minute)
    rank: int = 0  # by traded value, 1 is the largest
    market: float = 0.0
    score: float = 0.0


@dataclass(frozen=True)
class Rule:
    name: str
    target: float = 1.5
    out: str = "15:00"
    shortlist: int = 0  # 0: no ranking
    max_slip: float = 0.0  # 0: no cap
    pause: bool = False
    one_per_industry: bool = False
    band: str = "app"
    cap: int = 3


R0 = Rule("R0 app rule today")
V1 = Rule("V1 proposal", out="15:10", shortlist=5, max_slip=0.005, pause=True)
V1_2R = replace(V1, name="V1-2R", target=2.0)
SINGLES = (
    replace(R0, name="R0 + rank top 5", shortlist=5),
    replace(R0, name="R0 + rank top 3", shortlist=3),
    replace(R0, name="R0 + no chase 0.25%", max_slip=0.0025),
    replace(R0, name="R0 + no chase 0.5%", max_slip=0.005),
    replace(R0, name="R0 + no chase 1.0%", max_slip=0.01),
    replace(R0, name="R0 + pause after 2 losses", pause=True),
    replace(R0, name="R0 + one per industry", one_per_industry=True),
    replace(R0, name="R0 + out 15:10", out="15:10"),
    replace(R0, name="R0 + target 2R", target=2.0),
    replace(R0, name="R0 + band rule off", band="off"),
    replace(R0, name="R0 + band from own moves", band="own"),
)


def clip(x: float) -> float:
    return min(1.0, max(0.0, x))


def parts(s: Setup) -> dict[str, float]:
    w = s.width * 100
    rr = clip((w - 0.4) / 0.4) if w < 0.8 else clip((5.0 - w) / 2.5) if w > 2.5 else 1.0
    return {"rvol": clip(math.log(max(s.rvol, 1e-9) / 5) / math.log(4)), "candle": clip(s.body),
            "gap": clip((s.gap * 100 - 1) / 4), "liquidity": clip(1 - (s.rank - 1) / 499), "market": s.market, "rr": rr}


def score(s: Setup) -> float:
    p = parts(s)
    return 100 * sum(WEIGHTS[k] * p[k] for k in WEIGHTS) / sum(WEIGHTS.values())


def own_band(closes: list[float]) -> float | None:
    """Narrowest standard band the last 250 daily moves fit inside; None beyond 20%."""
    last = closes[-251:]
    biggest = max((abs(b / a - 1) for a, b in zip(last, last[1:], strict=False) if a > 0), default=0.0)
    return next((b for b in BANDS if biggest < b - 0.002), None)


def near(high: float, low: float, prev: float, band: float | None) -> bool:
    if band is None:
        return False
    levels = (prev * (1 + band), prev * (1 - band))
    return any(abs(x - lv) <= 0.01 * lv for x in (high, low) for lv in levels)


def pick(day: list[Setup], rule: Rule, industry: dict[str, str]) -> list[Setup]:
    """The day's trades, decided minute by minute with only what was known then."""
    ok = [s for s in day if not (rule.band == "app" and s.near_app) and not (rule.band == "own" and s.near_own)]
    if rule.shortlist:
        ok = sorted(ok, key=lambda s: (-s.score, s.isin))[: rule.shortlist]
        order = lambda s: (s.minute, -s.score, s.isin)  # noqa: E731
    else:
        order = lambda s: (s.minute, -s.rvol, s.isin)  # noqa: E731
    taken: list[Setup] = []
    for s in sorted((s for s in ok if s.minute is not None), key=order):
        if len(taken) >= rule.cap:
            break
        if rule.max_slip and s.entry < s.low * (1 - rule.max_slip):
            continue
        ind = industry.get(s.isin)
        if rule.one_per_industry and ind and any(industry.get(t.isin) == ind for t in taken):
            continue
        if rule.pause:
            closed = sorted((t.exits[(rule.target, rule.out)][2], t.isin, t) for t in taken
                            if t.exits[(rule.target, rule.out)][2] <= s.minute)
            if len(closed) >= 2 and all(net(t, rule)[0] < 0 for _, _, t in closed[-2:]):
                break
        taken.append(s)
    return taken


def charges(entry: float, exit_: float, qty: int) -> float:
    """Upstox intraday charges for a short, as in lab_report.charges."""
    sv, bv = entry * qty, exit_ * qty
    brokerage = min(0.0003 * bv, 20.0) + min(0.0003 * sv, 20.0)
    exchange, sebi = 0.0000307 * (bv + sv), 0.000001 * (bv + sv)
    return brokerage + 0.00025 * sv + exchange + sebi + 0.18 * (brokerage + exchange + sebi) + 0.00003 * bv


def quantity(s: Setup) -> int:
    return int(min(RISK / (s.stop - s.entry), MAX_POSITION / s.entry, VOLUME_SHARE * s.first_volume))


def net(s: Setup, rule: Rule, slip: float = SLIP, cost: float = 1.0) -> tuple[float, float, float]:
    """(net R, net rupees, gross R)."""
    price, reason, _ = s.exits[(rule.target, rule.out)]
    qty, risk = quantity(s), s.stop - s.entry
    if qty <= 0:
        return 0.0, 0.0, 0.0
    sold = s.entry * (1 - slip * cost)
    bought = price * (1 + (slip + (STOP_SLIP if reason == 1 else 0.0)) * cost)
    rupees = (sold - bought) * qty - charges(sold, bought, qty) * cost
    return rupees / (risk * qty), rupees, (s.entry - price) / risk


def block_ci(by_month: dict[int, list[float]], level: float, *, per_month: bool = False) -> tuple[float, float]:
    sums = [sum(by_month[k]) for k in sorted(by_month)]
    counts = [1 if per_month else len(by_month[k]) for k in sorted(by_month)]
    rng, blocks = random.Random(20261223), range(len(sums))
    means = []
    for _ in range(5000):
        idx = rng.choices(blocks, k=len(sums))
        means.append(sum(sums[i] for i in idx) / sum(counts[i] for i in idx))
    means.sort()
    cut = int((1 - level) / 2 * len(means))
    return means[cut], means[-1 - cut]


def measure(trades: list[Setup], rule: Rule, months: list[int], level: float = 0.95) -> dict:
    trades = sorted((t for t in trades if quantity(t) > 0), key=lambda t: (t.day, t.minute))
    rows = [net(t, rule) for t in trades]
    by_month, by_year, by_day = defaultdict(list), defaultdict(list), defaultdict(float)
    rupees = dict.fromkeys(months, 0.0)
    for t, (r, rs, _) in zip(trades, rows, strict=True):
        by_month[t.day // 100].append(r)
        by_year[t.day // 10000].append(r)
        by_day[t.day] += rs
        rupees[t.day // 100] += rs
    peak = equity = dd = 0.0
    for d in sorted(by_day):
        equity += by_day[d]
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
    mean = lambda **kw: fmean(net(t, rule, **kw)[0] for t in trades)  # noqa: E731
    return {"n": len(trades), "win": fmean(r > 0 for r, _, _ in rows) * 100,
            "gross_r": fmean(g for _, _, g in rows), "net_r": fmean(r for r, _, _ in rows),
            "ci": block_ci(by_month, level), "rupees": equity, "per_year": equity / len(months) * 12, "max_dd": dd,
            "worst_day": min(by_day.values()), "losing_months": sum(v < 0 for v in rupees.values()),
            "net_15x": mean(cost=1.5), "net_2x": mean(cost=2.0), "net_8bps": mean(slip=0.0008),
            "years": {y: (len(v), fmean(v)) for y, v in sorted(by_year.items())}, "month_rupees": rupees}


def compare(a: dict, b: dict) -> tuple[float, float, float]:
    diff = {m: [a["month_rupees"][m] - b["month_rupees"][m]] for m in a["month_rupees"]}
    return fmean(v[0] for v in diff.values()), *block_ci(diff, 0.95, per_month=True)


def gates(m: dict, diff: tuple[float, float, float]) -> list[tuple[str, bool, str]]:
    return [
        ("1 trades >= 300", m["n"] >= 300, str(m["n"])),
        ("2 net R > 0, 97.5% CI above 0", m["net_r"] > 0 and m["ci"][0] > 0,
         f"{m['net_r']:+.3f} [{m['ci'][0]:+.3f}, {m['ci'][1]:+.3f}]"),
        ("3 every year >= 0", all(x >= 0 for _, x in m["years"].values()),
         " ".join(f"{y}:{x:+.3f}" for y, (_, x) in m["years"].items())),
        ("4 net > 0 at 1.5x costs", m["net_15x"] > 0, f"{m['net_15x']:+.3f}"),
        ("5 net >= 0 at 8 bps", m["net_8bps"] >= 0, f"{m['net_8bps']:+.3f}"),
        ("6 better than R0 (Rs a month)", diff[0] > 0 and diff[1] > 0, f"{diff[0]:+,.0f} [{diff[1]:+,.0f}, {diff[2]:+,.0f}]"),
    ]


def rank_corr(x: list[float], y: list[float]) -> float:
    def ranks(v):
        places = defaultdict(list)
        for k, value in enumerate(sorted(v)):
            places[value].append(k)
        return [fmean(places[value]) for value in v]
    a, b = ranks(list(x)), ranks(list(y))
    ma, mb = fmean(a), fmean(b)
    spread = math.sqrt(sum((p - ma) ** 2 for p in a) * sum((q - mb) ** 2 for q in b))
    return sum((p - ma) * (q - mb) for p, q in zip(a, b, strict=True)) / spread if spread else 0.0


def score_report(signals: list[Setup]) -> dict:
    import numpy as np

    y = np.array([net(s, R0)[0] for s in signals])
    x = np.array([[parts(s)[k] for k in WEIGHTS] for s in signals])
    sc = np.array([s.score for s in signals])
    cuts = np.quantile(sc, [1 / 3, 2 / 3])
    thirds = [y[sc <= cuts[0]], y[(sc > cuts[0]) & (sc <= cuts[1])], y[sc > cuts[1]]]
    early = np.array([s.day < 20250101 for s in signals])
    mu, sd = x[early].mean(0), np.where(x[early].std(0) > 0, x[early].std(0), 1)
    z = (x - mu) / sd
    w = np.linalg.solve(z[early].T @ z[early] + 10 * np.eye(z.shape[1]), z[early].T @ (y[early] - y[early].mean()))
    fitted, late_y = z[~early] @ w, y[~early]
    top = fitted > np.median(fitted)
    return {"n": len(y), "two_sided_5pct_corr": 1.96 / math.sqrt(max(1, len(y))),
            "corr_score": rank_corr(sc, y), "corr_parts": {k: rank_corr(x[:, i], y) for i, k in enumerate(WEIGHTS)},
            "thirds_low_to_high": [(len(t), float(t.mean())) for t in thirds],
            "fitted_weights_2023_24": dict(zip(WEIGHTS, map(float, w), strict=True)),
            "fitted_corr_2025_26": rank_corr(fitted, late_y),
            "fitted_top_vs_bottom_half_2025_26": (float(late_y[top].mean()), float(late_y[~top].mean()))}


# ---------------------------------------------------------------- reading the files (needs the lab modules)


def scan(isin: str):
    import gap_fade_study as gf
    import numpy as np
    import strategy_lab as L
    from tt_gapup import to5

    data = L.load_share(os.path.join(DATA, "NSE_EQ_" + isin), "2022-12", "2026-05")
    if data is None:
        return isin, [], []
    days, mins, o, h, lo, c, v = data
    dates, starts, ends = L.day_bounds(days)
    first_volumes, value, closes, values, setups = [], [], [], [], []
    for di, (s, e) in enumerate(zip(starts, ends, strict=True)):
        dt = int(dates[di])
        mm, oo, hh, ll, cc, vv = mins[s:e], o[s:e], h[s:e], lo[s:e], c[s:e], v[s:e]
        prev = closes[-1] if closes else None
        mean20 = float(np.mean(value[-20:])) if len(value) >= 20 else None
        if mean20 is not None and prev and prev >= 50:
            values.append((dt, mean20))
            if mm[0] == 0 and len(mm) > 60 and dt >= 20230101 and oo[0] / prev - 1 >= gf.GAP_MIN:
                bars = to5(oo, hh, ll, cc, vv, mm)
                fb = gf.first_bar(bars, prev, first_volumes)
                if fb and fb.red and fb.vol_ratio is not None and fb.vol_ratio >= gf.VOL_MULT:
                    op, hi, low, cl, vol = (float(x[0]) for x in bars)
                    st = Setup(isin, dt, float(fb.vol_ratio), float(fb.gap), (op - cl) / (hi - low), (hi - low) / cl, vol,
                               bool(fb.near_band), near(hi, low, prev, own_band(closes)), stop=hi, low=low)
                    j = next((i for i in range(len(mm)) if 5 <= mm[i] < 180 and cc[i] < low), None)
                    if j is not None and j + 1 < len(mm) and oo[j + 1] < hi:
                        st.minute, st.entry = int(mm[j]), float(oo[j + 1])
                        for target, out in EXITS:
                            last = L.mi(*map(int, out.split(":")))
                            px, reason, at = L.run_exit(-1, st.entry, hi, st.entry - target * (hi - st.entry), 0.0, j + 1,
                                                        last, mm, hh, ll, cc, oo, len(mm))[:3]
                            st.exits[(target, out)] = (float(px), int(reason), int(at))
                    setups.append(st)
        value.append(float((cc * vv).sum()))
        if (mm < 5).any():
            first_volumes.append(float(vv[mm < 5].sum()))
        closes.append(float(cc[-1]))
    return isin, values, setups


def nifty_red() -> dict[int, float]:
    import strategy_lab as L

    days, mins, o, _, _, c, _ = L.load_share(os.path.join(DATA, L.NIFTY_DIR), "2022-12", "2026-05")
    dates, starts, ends = L.day_bounds(days)
    out = {}
    for d, s, e in zip(dates, starts, ends, strict=True):
        first = [i for i in range(s, min(e, s + 5)) if mins[i] < 5]
        out[int(d)] = float(bool(first) and c[first[-1]] < o[first[0]])
    return out


def show(name: str, m: dict) -> str:
    return (f"{name:28s} n={m['n']:5d} win={m['win']:4.1f}% gross={m['gross_r']:+.3f} net={m['net_r']:+.3f} "
            f"CI[{m['ci'][0]:+.3f},{m['ci'][1]:+.3f}] 1.5x={m['net_15x']:+.3f} 2x={m['net_2x']:+.3f} 8bps={m['net_8bps']:+.3f} "
            f"Rs/yr={m['per_year']:+8,.0f} DD={m['max_dd']:6,.0f} worstday={m['worst_day']:+6,.0f} "
            f"losemonths={m['losing_months']} | " + " ".join(f"{y % 100}:{x:+.3f}({n})" for y, (n, x) in m["years"].items()))


def main() -> int:
    global DATA
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--nifty500", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--procs", type=int, default=6)
    a = ap.parse_args()
    DATA = a.data
    with open(a.nifty500, newline="") as fh:
        industry = {r["ISIN Code"].strip(): r["Industry"].strip() for r in csv.DictReader(fh)}
    isins = sorted(d[7:] for d in os.listdir(DATA) if d.startswith("NSE_EQ_"))
    values, setups = defaultdict(list), []
    with Pool(a.procs) as pool:
        for isin, vals, found in pool.imap_unordered(scan, isins, chunksize=4):
            for dt, m in vals:
                values[dt].append((m, isin))
            setups += found
    rank = {dt: {i: k for k, (_, i) in enumerate(sorted(v, reverse=True)[:500], start=1)} for dt, v in values.items()}
    market = nifty_red()
    by_day = defaultdict(list)
    for s in setups:
        if s.isin in rank.get(s.day, {}):
            s.rank, s.market = rank[s.day][s.isin], market.get(s.day, 0.0)
            s.score = score(s)
            by_day[s.day].append(s)
    months = sorted({d // 100 for d in values if d >= 20230101})

    def trades(rule: Rule) -> list[Setup]:
        return [t for d in sorted(by_day) for t in pick(by_day[d], rule, industry)]

    base_trades = trades(R0)
    base = measure(base_trades, R0, months)
    print(show(R0.name, base))
    if base["n"] != 904 or abs(base["net_r"] - 0.069) > 0.0015:
        print("R0 does not reproduce 904 trades / +0.069R: stopping, as pre-registered")
        return 1
    signals = [s for d in by_day.values() for s in pick(d, replace(R0, cap=10**6), industry)]
    per_day = [sum(not s.near_app for s in d) for d in by_day.values()]
    print(f"months {months[0]}-{months[-1]} ({len(months)}); 09:20 setups {sum(per_day)}, signals {len(signals)}, "
          f"R0 trades {base['n']}; days with more than 5 setups {sum(x > 5 for x in per_day)}; "
          f"volume limit binds {sum(quantity(s) < int(min(RISK / (s.stop - s.entry), MAX_POSITION / s.entry)) for s in signals)}; "
          f"fill more than 0.5% below the low {sum(s.entry < s.low * 0.995 for s in signals)}")
    out = {"R0": base}
    for rule in SINGLES:
        m = out[rule.name] = measure(trades(rule), rule, months)
        d = m["vs_r0"] = compare(m, base)
        print(show(rule.name, m) + f" | vs R0 Rs/month {d[0]:+,.0f} [{d[1]:+,.0f},{d[2]:+,.0f}]")
    for rule in (V1, V1_2R):
        m = out[rule.name] = measure(trades(rule), rule, months, level=0.975)
        d = m["vs_r0"] = compare(m, base)
        g = m["gates"] = gates(m, d)
        print("\n" + show(rule.name, m))
        for name, ok, detail in g:
            print(f"   [{'x' if ok else ' '}] {name:32s} {detail}")
        print(f"   => {'PASS' if all(x[1] for x in g) else 'FAIL'} ({sum(x[1] for x in g)}/{len(g)})")
    out["score"] = score_report(signals)
    print("\nscore:", json.dumps(out["score"], indent=1))
    out["as_of"] = str(date.today())
    with open(a.out, "w") as fh:
        json.dump(out, fh, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
