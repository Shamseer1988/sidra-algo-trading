"""Fresh-system Phase 3, candidate C2: the results-day ORB (E1) mechanics on block-deal days.

RESEARCH ONLY. Reads NSE block-deal CSVs and NIFTY 200 5-minute candles, prints a
report. Imports nothing from the application, touches no database and cannot
place an order. Pre-registration: docs/research/pro-system-prereg-2026-12-01.md
(C2, narrowed to block deals by amendment A1/A2).

Event: a block deal in the share on session d. Trade: E1 on the next session
(opening range 09:15-09:30, first close beyond it 09:30-11:30, stop at the other
side floored at 0.8% and skipped above 4%, flat at 15:00), unchanged. Control: the
same mechanics on 5 random non-event sessions of the same share within +-60.

    python -I pro_block_deals_study.py --deals-dir /deals --universe universe.json --data-dir /data5m
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import edge_scan as es  # noqa: E402
import results_day_study as rds  # noqa: E402
from setup_study import HOLDOUT_START  # noqa: E402

CI_LEVEL = 1 - 0.05 / 5  # Bonferroni over the five backtested candidates C2-C6
AFTER_CLOSE = time(16, 0)  # deals are known after the session; the next session is the event day


def load_deals(deals_dir: Path, start: date, end: date) -> tuple[dict[str, list[datetime]], dict]:
    days: dict[str, set[date]] = defaultdict(set)
    rows = 0
    for p in sorted(deals_dir.glob("*.csv")):
        with p.open(newline="", encoding="utf-8-sig") as fh:
            rd = csv.reader(fh)
            header = [h.strip().upper() for h in next(rd)]
            col = {h: i for i, h in enumerate(header)}
            for row in rd:
                rows += 1
                try:
                    d = datetime.strptime(row[col["DATE"]].strip(), "%d-%b-%Y").date()
                except (ValueError, IndexError, KeyError):
                    continue
                # a deal shortly before `start` can still have its event session in range
                if d < start - timedelta(days=10) or d > end:
                    continue
                days[row[col["SYMBOL"]].strip()].add(d)
    events = {s: [datetime.combine(d, AFTER_CLOSE) for d in sorted(ds)] for s, ds in days.items()}
    return events, {"rows": rows, "symbols": len(events), "deal_days": sum(len(v) for v in events.values())}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--deals-dir", type=Path, required=True)
    ap.add_argument("--universe", type=Path, required=True)
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--from", dest="start", type=date.fromisoformat, default=es.DEFAULT_FROM)
    ap.add_argument("--to", dest="end", type=date.fromisoformat, default=es.DEFAULT_TO)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--json", type=Path)
    a = ap.parse_args(argv)
    if a.end >= HOLDOUT_START:
        print("refusing: --to reaches the validation period (2025-07-01 onwards)", file=sys.stderr)
        return 2
    es.CI_LEVEL = CI_LEVEL
    universe = {row[1] for row in json.loads(a.universe.read_text())}
    events, meta = load_deals(a.deals_dir, a.start, a.end)
    tasks = []
    for sym, times in events.items():
        p = a.data_dir / f"{es.file_symbol(sym)}.csv.gz"
        if sym in universe and p.exists():
            tasks.append((str(p), sym, times, a.start, a.end, False))
    meta["nifty200_symbols_with_deals"] = len(tasks)
    trades: list = []
    reactions = 0
    with ProcessPoolExecutor(max_workers=a.jobs) as ex:
        for res in ex.map(rds.scan, tasks, chunksize=2):
            reactions += res["reactions"]
            trades.extend(res["out"].get("E1_RESULTS_ORB", []))
    meta["event_sessions"] = reactions
    ev = rds.evaluate_r(trades)
    rule = "=" * 100
    print(rule)
    print(f"C2 BLOCK-DEAL DAY ORB  {a.start} .. {a.end}  intervals {CI_LEVEL:.0%}  validation data NOT used")
    print(f"deal rows {meta['rows']}, deal days {meta['deal_days']} on {meta['symbols']} symbols;"
          f" NIFTY 200 with prices {len(tasks)}; event sessions in range {reactions}")
    print(rule)
    dg = ev["diag"]
    print(f"  net        {es.fmt(ev['summary'], 'R')}")
    print(f"  vs control {es.fmt(ev['lead'], 'R')}")
    print(f"  1.5x cost  {es.fmt(ev['stressed'], 'R')}")
    print(f"  gross {dg['gross_bps']:+.1f} bps - cost {dg['cost_bps']:.1f} bps; median stop {dg['median_stop_pct']:.2f}%;"
          f" long {dg['long_share']:.0%}")
    print(f"  same rule on ordinary days {es.fmt(dg['baseline'], 'R')}")
    print("  periods    " + "   ".join(f"{k} n={v['n']} {v['mean']:+.3f}" for k, v in ev["periods"].items()))
    for name, ok in ev["checks"].items():
        print(f"    {'PASS' if ok else 'fail'}  {name}")
    print(f"  VERDICT C2: {'PASS' if ev['pass'] else 'FAIL'}")
    print(rule)
    if a.json:
        a.json.write_text(json.dumps(es._clean({"meta": meta, "C2": ev}), default=es._json_default, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
