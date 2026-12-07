"""Liquid NSE universe 2023-01..2026-11: each month, top 500 EQ shares (ETFs excluded) by 20-session median traded value >= Rs 20 cr."""
import csv
import gzip
import os
import statistics
import sys
from collections import defaultdict

root = "/lab/cm_data"
files = sorted([os.path.join(root, "day", f) for f in os.listdir(root + "/day") if f >= "2022-11"] +
               [os.path.join(root, "val", f) for f in os.listdir(root + "/val")])
days, vals, sym = [], defaultdict(dict), {}
for p in files:
    d = os.path.basename(p)[:10]
    days.append(d)
    with gzip.open(p, "rt") as fh:
        for r in csv.DictReader(fh):
            if r["series"] != "EQ" or r["isin"].startswith("INF"):
                continue
            try:
                v = float(r["value"])
            except ValueError:
                continue
            vals[r["isin"]][d] = v
            sym[r["isin"]] = r["symbol"]
days.sort()
months = sorted({d[:7] for d in days if d >= "2023-01"})
info = {}
for m in months:
    first = next(i for i, d in enumerate(days) if d[:7] == m)
    window = days[max(0, first - 20):first]
    ranked = sorted(((statistics.median([dv.get(d, 0.0) for d in window]), i) for i, dv in vals.items()), reverse=True)
    top = [(med, i) for med, i in ranked if med >= 2e8][:500]
    for med, i in top:
        x = info.setdefault(i, {"first": m, "last": m, "months": 0, "peak": 0.0})
        x["last"] = m
        x["months"] += 1
        x["peak"] = max(x["peak"], med)
w = csv.writer(sys.stdout, lineterminator="\n")
w.writerow(["isin", "symbol", "first_month", "last_month", "months_in", "peak_median_value_cr"])
for i, x in sorted(info.items(), key=lambda kv: -kv[1]["peak"]):
    w.writerow([i, sym[i], x["first"], x["last"], x["months"], f"{x['peak']/1e7:.1f}"])
print(f"# {len(info)} names; months {months[0]}..{months[-1]}", file=sys.stderr)
