"""Map the liquid-NSE universe (liquid_universe_build.py output) onto Upstox's current ISINs.

Run on the research VM (public instrument list, no credentials):
    python -I liquid_universe_upstox_keys.py universe.csv liquid_nse_2023_2026.csv liquid_nse_2023_2026_unavailable.csv
A split or bonus changes a share's ISIN; Upstox answers only to the current one (by symbol, or by the
issuer code when the symbol changed too), which carries the whole adjusted history.
"""
import csv
import gzip
import json
import sys
import urllib.request

req = urllib.request.Request("https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz", headers={"User-Agent": "research-client"})
data = json.loads(gzip.decompress(urllib.request.urlopen(req, timeout=60).read()))
eq = {r["isin"]: r.get("trading_symbol") for r in data if r.get("segment") == "NSE_EQ" and r.get("isin")}
bysym = {s: i for i, s in eq.items()}
byissuer = {}
for i in eq:
    byissuer.setdefault(i[:7], []).append(i)

def issuer_match(isin):
    """Same issuer (ISIN chars 1-7), one equity line listed now: a renamed share after a split."""
    found = [i for i in byissuer.get(isin[:7], []) if i[7:9] == "01"]
    return found[0] if len(found) == 1 else None
rows = list(csv.DictReader(open(sys.argv[1])))
merged, gone = {}, []
for r in rows:
    cur = r["isin"] if r["isin"] in eq else (bysym.get(r["symbol"]) or issuer_match(r["isin"]))
    if cur is None:
        gone.append(r)
        continue
    m = merged.get(cur)
    if m is None:
        merged[cur] = {"isin": cur, "symbol": eq[cur], "first_month": r["first_month"], "last_month": r["last_month"],
                       "months_in": int(r["months_in"]), "peak_median_value_cr": float(r["peak_median_value_cr"]), "listed_isins": [r["isin"]]}
    else:
        m["first_month"] = min(m["first_month"], r["first_month"])
        m["last_month"] = max(m["last_month"], r["last_month"])
        m["months_in"] += int(r["months_in"])
        m["peak_median_value_cr"] = max(m["peak_median_value_cr"], float(r["peak_median_value_cr"]))
        m["listed_isins"].append(r["isin"])
out = csv.writer(open(sys.argv[2], "w", newline=""), lineterminator="\n")
out.writerow(["isin", "symbol", "first_month", "last_month", "months_in", "peak_median_value_cr", "listed_isins"])
for m in sorted(merged.values(), key=lambda m: -m["peak_median_value_cr"]):
    out.writerow([m["isin"], m["symbol"], m["first_month"], m["last_month"], min(m["months_in"], 47), f"{m['peak_median_value_cr']:.1f}", ";".join(m["listed_isins"])])
g = csv.writer(open(sys.argv[3], "w", newline=""), lineterminator="\n")
g.writerow(["isin", "symbol", "first_month", "last_month", "months_in", "peak_median_value_cr", "why"])
for r in gone:
    g.writerow([r["isin"], r["symbol"], r["first_month"], r["last_month"], r["months_in"], r["peak_median_value_cr"], "not in Upstox's instrument list on 7 Dec 2026 (merged or delisted)"])
print(len(merged), "fetchable;", len(gone), "unavailable")
