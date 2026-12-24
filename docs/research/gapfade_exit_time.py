"""Gap fade: buy back at 3:00, 3:10 or 3:15 PM. See prereg-gapfade-exit-time-2026-12-24.md. Runs on the research VM.

    PYTHONPATH=~/lab/pylib python3 gapfade_exit_time.py            # writes the report to stdout
"""
import json
import os
import sys
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import Pool

import numpy as np

sys.path.insert(0, os.path.expanduser("~/lab"))
import lab_report as R  # noqa: E402
import strategy_lab as L  # noqa: E402

DATA = "/opt/sidra/research_data/liquid-nse-1m-2023"
EXITS = {"3:00": 345, "3:10": 355, "3:15": 360}
RISK, CAP, TARGET_R = 750.0, 100_000.0, 1.5


def trade(mm, o, h, lo, c):
    """{exit label: (entry, stop, exit, reason)} for one share-day, or None if the low never broke by 12:15."""
    head = mm < 5
    low, stop = float(lo[head].min()), float(h[head].max())
    n = len(mm)
    e = next((i for i in range(n) if 5 <= mm[i] < 180 and lo[i] < low), None)
    if e is None or stop <= low:
        return None
    entry = min(low, float(o[e]))
    target = entry - TARGET_R * (stop - entry)
    out = {}
    for label, minute in EXITS.items():
        done = (entry, stop, float(c[-1]), "TIME")
        for i in range(e + 1, n):
            if mm[i] >= minute:
                done = (entry, stop, float(o[i]), "TIME")
                break
            if h[i] >= stop:
                done = (entry, stop, max(stop, float(o[i])), "STOP")
                break
            if lo[i] <= target:
                done = (entry, stop, min(target, float(o[i])), "TARGET")
                break
        out[label] = done
    return out


def net_r(entry, stop, exit_price, reason, slip):
    risk = stop - entry
    qty = int(min(RISK / risk, CAP / entry))
    if qty < 1:
        return None
    sell = entry * (1 - slip)
    buy = exit_price * (1 + slip + (R.STOP_SLIP if reason == "STOP" else 0.0))
    return ((sell - buy) * qty - R.charges(-1, sell, buy, qty)) / (risk * qty)


def proc(isin):
    data = L.load_share(os.path.join(DATA, "NSE_EQ_" + isin), "2022-12", "2026-05")
    if data is None:
        return isin, [], []
    days, mins, o, h, lo, c, v = data
    dates, starts, ends = L.day_bounds(days)
    value, first_volume, ranks, found, prev = [], [], [], [], None
    for di, (s, e) in enumerate(zip(starts, ends)):
        dt, mm = int(dates[di]), mins[s:e]
        head = mm < 5
        volume = float(v[s:e][head].sum()) if head.any() else None
        if len(value) >= 20 and prev and prev >= 50:
            ranks.append((dt, float(np.mean(value[-20:]))))
            if dt >= 20230101 and mm[0] == 0 and len(mm) > 60 and o[s] >= prev * 1.01 and len(first_volume) >= 20:
                usual = sum(first_volume[-20:]) / 20
                red = c[s:e][head][-1] < o[s]
                if red and usual > 0 and volume >= 5 * usual:
                    found.append((dt, volume / usual, trade(mm, o[s:e], h[s:e], lo[s:e], c[s:e])))
        value.append(float((c[s:e] * v[s:e]).sum()))
        if volume is not None:
            first_volume.append(volume)
        prev = float(c[e - 1])
    return isin, ranks, found


def boot(by_month, rounds=5000):
    """95% range of the mean, months drawn with replacement."""
    rng, months = np.random.default_rng(11), list(by_month)
    sums = np.array([sum(by_month[m]) for m in months])
    counts = np.array([len(by_month[m]) for m in months])
    pick = rng.integers(0, len(months), (rounds, len(months)))
    return np.percentile(sums[pick].sum(1) / counts[pick].sum(1), [2.5, 97.5])


def report(title, trades):
    """``trades``: [(yyyymmdd, {label: (entry, stop, exit, reason)})]"""
    print(f"\n=== {title}: {len(trades)} trades")
    for slip in (0.0002, 0.0008):
        rows = [(d, {k: net_r(*x, slip) for k, x in t.items()}) for d, t in trades]
        rows = [(d, r) for d, r in rows if None not in r.values()]
        print(f"-- slippage {slip * 1e4:.0f} bps a side, n={len(rows)}")
        for label in EXITS:
            r = np.array([x[label] for _, x in rows])
            months = defaultdict(list)
            for d, x in rows:
                months[d // 100].append(x[label])
            low, high = boot(months)
            cum = np.cumsum(r)
            drawdown = float((cum - np.maximum.accumulate(np.maximum(cum, 0))).min())
            years = " ".join(
                f"{y}:{np.mean([x[label] for d, x in rows if d // 10000 == y]):+.3f}" for y in sorted({d // 10000 for d, _ in rows})
            )
            print(f"  {label}  net {r.mean():+.4f}R [{low:+.3f},{high:+.3f}] sum {r.sum():+.1f}R win {(r > 0).mean():.1%} maxDD {drawdown:.1f}R | {years}")
        for label in ("3:10", "3:15"):
            diff = [(d, x[label] - x["3:00"]) for d, x in rows]
            months = defaultdict(list)
            for d, x in diff:
                months[d // 100].append(x)
            low, high = boot(months)
            changed = [x for _, x in diff if abs(x) > 1e-9]
            years = " ".join(f"{y}:{np.mean([x for d, x in diff if d // 10000 == y]):+.4f}" for y in sorted({d // 10000 for d, _ in diff}))
            print(
                f"  {label} minus 3:00  {np.mean([x for _, x in diff]):+.4f}R [{low:+.4f},{high:+.4f}] | differs on {len(changed)},"
                f" better on {sum(x > 0 for x in changed)} | {years}"
            )
    for label in EXITS:
        reasons = [t[label][3] for _, t in trades]
        print(f"  {label} exits: " + ", ".join(f"{k} {reasons.count(k)}" for k in ("TARGET", "STOP", "TIME")))


def published(path):
    """The 97 published trades with candles, from Upstox's public history."""
    import csv
    import glob
    import gzip
    import time

    isins = {}
    for f in sorted(glob.glob(os.path.expanduser("~/gapfwd/bhav/*.csv.gz"))):
        with gzip.open(f, "rt") as fh:
            isins.update({r["symbol"]: r["isin"] for r in csv.DictReader(fh)})

    def get(row):
        url = f"https://api.upstox.com/v2/historical-candle/NSE_EQ%7C{isins[row['sym']]}/1minute/{row['day']}/{row['day']}"
        for _ in range(4):
            try:
                ask = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 research-client", "Accept": "application/json"})
                with urllib.request.urlopen(ask, timeout=15) as answer:
                    candles = sorted(json.load(answer)["data"]["candles"])
                break
            except Exception:  # noqa: BLE001 - asked again
                candles = []
                time.sleep(1.5)
        if not candles:
            return None
        mm = np.array([int(x[0][11:13]) * 60 + int(x[0][14:16]) - 555 for x in candles])
        return int(row["day"].replace("-", "")), trade(mm, *(np.array([float(x[k]) for x in candles]) for k in (1, 2, 3, 4)))

    with open(path) as fh, ThreadPoolExecutor(4) as pool:
        return sorted((x for x in pool.map(get, csv.DictReader(fh)) if x and x[1]), key=lambda x: x[0])


def main():
    isins = sorted(d[7:] for d in os.listdir(DATA) if d.startswith("NSE_EQ_"))
    ranks, signals = defaultdict(list), defaultdict(list)
    with Pool(7) as pool:
        for isin, values, found in pool.imap_unordered(proc, isins, chunksize=4):
            for dt, mean in values:
                ranks[dt].append((mean, isin))
            for dt, ratio, t in found:
                signals[dt].append((ratio, isin, t))
    trades = []
    for dt in sorted(signals):
        top = {i for _, i in sorted(ranks[dt], reverse=True)[:500]}
        day = sorted((x for x in signals[dt] if x[1] in top), key=lambda x: -x[0])[:5]  # an unbroken pick keeps its slot
        trades += [(dt, t) for _, _, t in day if t]
    report("Jan 2023 - May 2026, top 500", trades)
    if len(sys.argv) > 1:
        report("Published trades, 7 Oct - 24 Dec 2026", published(sys.argv[1]))


if __name__ == "__main__":
    main()
