"""Daily price matrices for tt_wealth_study. RESEARCH ONLY; reads the lake, writes files under --out.

Same stitching as alpha_discovery_19y.load_19y_market, but a session missing from the lake is not taken for a
corporate action (see docs/research/tt-wealth-engine-prereg-2026-12-24.md).
"""

import argparse
import json
import sys
from array import array
from collections import defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alpha_discovery_19y as A  # noqa: E402

END = date(2026, 11, 30)
ETFS = ("GOLDBEES", "SILVERBEES", "MON100", "NIFTYBEES", "LIQUIDBEES")


def factors(o, c, pv, di, broken):
    f = [1.0] * len(c)
    for i in range(1, len(c)):
        if c[i - 1] <= 0:
            continue
        gap = o[i] / c[i - 1]
        if pv[i] > 0 and abs(pv[i] / c[i - 1] - 1) > 0.005 and di[i] not in broken:
            f[i] = pv[i] / c[i - 1]
        elif gap < A.CA_LO or gap > A.CA_HI:
            f[i] = gap
    return f


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet-dir", type=Path, default=Path("/app/parquet_lake"))
    ap.add_argument("--nifty-json", type=Path, default=Path("/app/research_events/NIFTY_day.json"))
    ap.add_argument("--data-dir", type=Path, default=Path("/app/research_data"))
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    with A.DuckDBResearchEngine(a.parquet_dir, memory_limit="3GB", threads=4) as engine:
        nifty, _ = A.load_nifty_19y(a.nifty_json, engine, a.data_dir, END)
        rows = engine.query_bhavcopy("2008-01-01", END.isoformat(), series="EQ", dataset_name="nse-bhavcopy-19y")
    rows, joined = A.stitch_rows(rows, A.load_renames())
    days, recs = [], defaultdict(list)
    for d, sym, key, o, h, lo, c, pv, val in rows:
        if not days or d != days[-1]:
            days.append(d)
        recs[key].append((len(days) - 1, sym, float(o), float(c), float(pv or 0), float(val or 0), h == lo))
    del rows
    total, off = [0] * len(days), [0] * len(days)
    for r in recs.values():
        for x, y in zip(r, r[1:], strict=False):
            if y[0] == x[0] + 1 and x[3] > 0 and y[4] > 0:
                total[y[0]] += 1
                off[y[0]] += abs(y[4] / x[3] - 1) > 0.005
    broken = {i for i in range(len(days)) if total[i] > 100 and off[i] / total[i] > 0.30}
    print(f"{joined} runs joined; sessions {len(days)}; days following a missing session: "
          + ", ".join(f"{days[i]} ({off[i] / total[i]:.0%})" for i in sorted(broken)))
    keep = {k: r for k, r in recs.items() if (r[-1][1] in ETFS and k.startswith("INF")) or (
        len(r) >= 252 and not k.startswith("INF") and not any(x in r[-1][1] for x in ("BEES", "ETF", "LIQUID")))}
    a.out.mkdir(parents=True, exist_ok=True)
    files = {n: (a.out / f"{n}.f64").open("wb") for n in ("ao", "ac", "value", "locked", "raw")}
    meta = []
    nan = float("nan")
    for key, r in keep.items():
        di = [x[0] for x in r]
        f = factors([x[2] for x in r], [x[3] for x in r], [x[4] for x in r], di, broken)
        cols = {n: array("d", [nan if n != "value" else 0.0]) * len(days) for n in files}
        mult = 1.0
        for i in range(len(r) - 1, -1, -1):
            t, _, o, c, _, val, locked = r[i]
            cols["ao"][t], cols["ac"][t], cols["raw"][t] = (o or c) * mult, c * mult, c
            cols["value"][t], cols["locked"][t] = val, float(locked)
            mult *= f[i]
        for n, fh in files.items():
            cols[n].tofile(fh)
        meta.append((key, r[-1][1]))
    for fh in files.values():
        fh.close()
    last, closes = 0.0, []
    for d in days:
        last = nifty.get(date.fromisoformat(d), (0, last))[1]
        closes.append(last)
    (a.out / "meta.json").write_text(json.dumps({"days": days, "keys": meta, "nifty": closes,
                                                 "broken": [days[i] for i in sorted(broken)]}))
    print(f"{len(meta)} instruments written; ETFs {[s for _, s in meta if s in ETFS]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
