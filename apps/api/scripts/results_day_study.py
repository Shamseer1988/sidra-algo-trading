"""Results-day study: four pre-registered rules on NIFTY 200 quarterly-results days.

RESEARCH ONLY. Reads the NSE financial-results CSV and 5-minute candle CSVs,
prints a report. Imports nothing from the application, touches no database and
cannot place an order. Rules: docs/research/results-day-prereg-2026-12-01.md.

    python -I results_day_study.py --results CF-FR-equities-....csv \
        --names nifty200.csv --data-dir /data5m --json out.json
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import re
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import date, datetime, time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import edge_scan as es  # noqa: E402
from setup_study import HOLDOUT_START  # noqa: E402

FAMILIES = ("E1_RESULTS_ORB", "E2_GAP_AND_GO", "E3_GAP_FADE", "E4_DRIFT_5D_LONG")
TRIALS = len(FAMILIES)
es.CI_LEVEL = 1 - 0.05 / TRIALS  # Bonferroni over this study's four trials
CFG = replace(es.Cfg(), max_stop=0.04)
GAP_MIN = 0.02
DRIFT_MIN = 0.03
DRIFT_DAYS = 5
MAX_FILING_LAG_DAYS = 75  # a late filing of an old quarter is not a catalyst
OPEN, CLOSE = time(9, 15), time(15, 30)
DELIVERY_NOTIONAL = 50_000.0
HOLDOUT_END = date(2026, 11, 30)


# ---------------------------------------------------------------- calendar


def norm(name: str) -> str:
    s = name.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    words = [w for w in s.split() if w not in {"limited", "ltd", "the", "co", "company"}]
    return " ".join(words)


def load_names(path: Path) -> dict[str, str]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return {norm(r["Company Name"]): r["Symbol"] for r in csv.DictReader(fh)}


def parse_dt(s: str) -> datetime | None:
    try:
        return datetime.strptime(s.strip(), "%d-%b-%Y %H:%M:%S")
    except ValueError:
        return None


def _in_scope(t: datetime, holdout: bool) -> bool:
    return (t.date() >= HOLDOUT_START) if holdout else (t.date() < HOLDOUT_START)


def load_events(
    path: Path, names: dict[str, str], holdout: bool = False, integrated: Path | None = None
) -> tuple[dict[str, list[datetime]], dict]:
    """Earliest dissemination per (symbol, period ended).

    Selection run: only releases before the holdout. Holdout run (holdout=True):
    only releases from HOLDOUT_START on, and the Integrated Filing - Financials
    CSV (``integrated``, "Original" submissions, SYMBOL column) is joined in.
    """
    first: dict[tuple[str, str], datetime] = {}
    unmatched: set[str] = set()
    rows = late = 0

    def add(sym: str, t: datetime | None, period: date) -> None:
        nonlocal late
        if t is None or not _in_scope(t, holdout):
            return
        if (t.date() - period).days > MAX_FILING_LAG_DAYS:
            late += 1
            return
        key = (sym, period.isoformat())
        if key not in first or t < first[key]:
            first[key] = t

    with path.open(newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            rows += 1
            sym = names.get(norm(r["COMPANY NAME"]))
            if sym is None:
                unmatched.add(r["COMPANY NAME"])
                continue
            try:
                period = datetime.strptime(r["PERIOD ENDED"].strip(), "%d-%b-%Y").date()
            except ValueError:
                continue
            add(sym, parse_dt(r.get("Exchange Dissemination Time") or ""), period)
    if integrated is not None:
        wanted = set(names.values())
        with integrated.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.reader(fh)
            header = [h.strip().upper() for h in next(reader)]
            col = {h: i for i, h in enumerate(header)}
            for row in reader:
                rows += 1
                rec = {h: (row[i].strip() if i < len(row) else "") for h, i in col.items()}
                if rec.get("TYPE OF SUBMISSION", "").lower() != "original" or rec.get("SYMBOL") not in wanted:
                    continue
                try:
                    period = datetime.strptime(rec["QUARTER END DATE"].title(), "%d-%b-%Y").date()
                except ValueError:
                    continue
                add(rec["SYMBOL"], parse_dt(rec.get("EXCHANGE DISSEMINATION TIME", "")), period)
    out: dict[str, list[datetime]] = defaultdict(list)
    for (sym, _p), t in first.items():
        out[sym].append(t)
    meta = {
        "rows": rows,
        "matched_symbols": len(out),
        "events": len(first),
        "late_filings_dropped": late,
        "unmatched_names": len(unmatched),
    }
    return {k: sorted(v) for k, v in out.items()}, meta


def reaction_index(sessions: list[date], t: datetime) -> tuple[int, bool] | None:
    """(index of the reaction session, clean_open). clean_open is False for a release during market hours."""
    d = t.date()
    on_session = d in set(sessions)
    if on_session and OPEN <= t.time() <= CLOSE:
        return sessions.index(d), False
    target_after = t.time() > CLOSE or not on_session
    for i, s in enumerate(sessions):
        if (s > d) if target_after else (s >= d):
            return i, True
    return None


# ---------------------------------------------------------------- rules


def detect_e1(day: es.Day):
    return es.detect_s1(day, es.Feat(rvol15=float("inf")), CFG)


def _gap_setup(day: es.Day, prev_close: float):
    o0, c2, e = day.o[0], day.c[2], day.o[3]
    hs, ls = day.h[0:3], day.lo[0:3]
    if any(math.isnan(x) for x in (o0, c2, e, prev_close, *hs, *ls)):
        return None
    gap = o0 / prev_close - 1
    if abs(gap) < GAP_MIN:
        return None
    return gap, o0, c2, e, max(hs), min(ls)


def detect_e2(day: es.Day, prev_close: float):
    g = _gap_setup(day, prev_close)
    if g is None:
        return None
    gap, o0, c2, e, hi, lo = g
    side = 1 if gap > 0 else -1
    if side * (c2 - o0) <= 0:
        return None
    pct = es.clamp_stop((e - lo) / e if side > 0 else (hi - e) / e, CFG)
    return None if pct is None else (side, 3, e, pct, False)


def detect_e3(day: es.Day, prev_close: float):
    g = _gap_setup(day, prev_close)
    if g is None:
        return None
    gap, o0, c2, e, hi, lo = g
    side = -1 if gap > 0 else 1
    if side * (c2 - o0) <= 0:
        return None
    pct = es.clamp_stop((hi - e) / e if side < 0 else (e - lo) / e, CFG)
    return None if pct is None else (side, 3, e, pct, False)


def delivery_cost_bps(buy: float, sell: float) -> float:
    def leg(value: float, is_buy: bool) -> float:
        brokerage = 20.0
        stt = value * 0.001
        exchange = value * (0.00297 + 0.0001) / 100
        sebi = value * 0.0001 / 100
        gst = 0.18 * (brokerage + exchange + sebi)
        stamp = value * 0.00015 if is_buy else 0.0
        dp = 0.0 if is_buy else 21.83
        return brokerage + stt + exchange + sebi + gst + stamp + dp

    sell_value = DELIVERY_NOTIONAL * sell / buy
    return (leg(DELIVERY_NOTIONAL, True) + leg(sell_value, False)) / DELIVERY_NOTIONAL * 1e4 + 2 * 2.0


def drift(days: list[es.Day], k: int, side: int) -> float | None:
    """Net bps of entering at session k's close and exiting DRIFT_DAYS sessions later."""
    if k + DRIFT_DAYS >= len(days):
        return None
    a, b = days[k].last_close(), days[k + DRIFT_DAYS].last_close()
    if math.isnan(a) or math.isnan(b):
        return None
    buy, sell = (a, b) if side > 0 else (b, a)
    return side * (b / a - 1) * 1e4 - delivery_cost_bps(buy, sell)


# ---------------------------------------------------------------- worker


def _intraday_baseline(trade: es.Trade, days, k, pool_ok, rng) -> list[float]:
    lo, hi = max(1, k - CFG.baseline_window), min(len(days) - 1, k + CFG.baseline_window)
    pool = [j for j in range(lo, hi + 1) if j != k and pool_ok(j)]
    out = []
    if not pool:
        return out
    for _ in range(CFG.baseline_draws):
        j = rng.choice(pool)
        d = days[j]
        entry = d.o[trade.entry_idx]
        if math.isnan(entry):
            continue
        stop = entry * (1 - trade.side * trade.stop_pct)
        px = es.simulate(d, trade.entry_idx, trade.side, entry, stop, es.B_1455, False)
        gross = trade.side * (px - entry) / entry
        out.append((gross - es._cost(trade.side, entry, px, trade.stop_pct)) / trade.stop_pct)
    return out


def scan(args) -> dict:
    path, symbol, times, start, end, unsealed = args
    days = es.load_file(Path(path), es.WARMUP_FROM, end, unsealed=unsealed)
    sessions = [d.session for d in days]
    rng = random.Random(f"{CFG.seed}:{symbol}:results")
    reactions: dict[int, bool] = {}
    for t in times:
        r = reaction_index(sessions, t)
        if r is not None:
            k, clean = r
            reactions[k] = reactions.get(k, False) or clean
    event_set = set(reactions)
    out: dict[str, list] = defaultdict(list)
    for k, clean in sorted(reactions.items()):
        d = days[k]
        if d.session < start or k == 0:
            continue
        prev_close = days[k - 1].last_close()
        if clean:
            for fam, hit in (
                ("E1_RESULTS_ORB", detect_e1(d)),
                ("E2_GAP_AND_GO", detect_e2(d, prev_close)),
                ("E3_GAP_FADE", detect_e3(d, prev_close)),
            ):
                if hit is None:
                    continue
                side, j, entry, pct, so = hit
                t = es.make_trade(fam, symbol, d, side, j, entry, pct, es.B_1455, so)
                t.base = _intraday_baseline(t, days, k, lambda x: x not in event_set, rng)
                out[fam].append(t)
        ret = d.last_close() / prev_close - 1 if prev_close > 0 else float("nan")
        if not math.isnan(ret) and abs(ret) >= DRIFT_MIN:
            side = 1 if ret > 0 else -1
            v = drift(days, k, side)
            if v is not None:
                lo, hi = max(1, k - CFG.baseline_window), min(len(days) - 1 - DRIFT_DAYS, k + CFG.baseline_window)
                pool = [j for j in range(lo, hi + 1) if j not in event_set]
                base = (
                    [
                        b
                        for b in (drift(days, rng.choice(pool), side) for _ in range(CFG.baseline_draws))
                        if b is not None
                    ]
                    if pool
                    else []
                )
                out["E4_DRIFT_5D_LONG" if side > 0 else "E4_DRIFT_5D_SHORT_INFO"].append((d.session, v, base))
    return {"symbol": symbol, "out": out, "reactions": len([k for k in reactions if days[k].session >= start])}


# ---------------------------------------------------------------- report


def evaluate_r(ts: list[es.Trade]) -> dict:
    ev = es.evaluate(
        [(t.session, t.net_r) for t in ts],
        [(t.session, t.net_r - t.base_r) for t in ts if t.base],
        [(t.session, t.net_r_at(1.5)) for t in ts],
        CFG.seed,
    )
    n = len(ts) or 1
    ev["diag"] = {
        "gross_bps": sum(t.gross for t in ts) / n * 1e4,
        "cost_bps": sum(t.cost for t in ts) / n * 1e4,
        "median_stop_pct": sorted(t.stop_pct for t in ts)[len(ts) // 2] * 100 if ts else float("nan"),
        "long_share": sum(1 for t in ts if t.side > 0) / n,
        "baseline": es.stats([(t.session, t.base_r) for t in ts if t.base], CFG.seed + 3),
    }
    return ev


def evaluate_bps(rows: list) -> dict:
    main = [(d, v) for d, v, _ in rows]
    lead = [(d, v - sum(b) / len(b)) for d, v, b in rows if b]
    # 1.5x costs: add half a round trip of delivery cost again (approximate, at a flat price)
    half = delivery_cost_bps(1.0, 1.0) / 2
    ev = es.evaluate(main, lead, [(d, v - half) for d, v in main], CFG.seed)
    ev["diag"] = {
        "cost_bps": delivery_cost_bps(1.0, 1.0),
        "baseline": es.stats([(d, sum(b) / len(b)) for d, _, b in rows if b], CFG.seed + 3),
    }
    return ev


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--names", type=Path, required=True)
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--from", dest="start", type=date.fromisoformat, default=es.DEFAULT_FROM)
    ap.add_argument("--to", dest="end", type=date.fromisoformat, default=es.DEFAULT_TO)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--json", type=Path)
    ap.add_argument(
        "--holdout", action="store_true", help="the one-time holdout run (docs/research/holdout-prereg-2026-12-01.md)"
    )
    ap.add_argument("--integrated", type=Path, help="Integrated Filing - Financials CSV (holdout run)")
    a = ap.parse_args(argv)
    if a.holdout:
        a.start, a.end = HOLDOUT_START, HOLDOUT_END
        es.CI_LEVEL = 0.95
    elif a.end >= HOLDOUT_START:
        print("refusing: --to reaches the sealed holdout (2025-07-01 onwards)", file=sys.stderr)
        return 2
    names = load_names(a.names)
    events, meta = load_events(a.results, names, holdout=a.holdout, integrated=a.integrated if a.holdout else None)
    tasks = []
    for sym, times in events.items():
        p = a.data_dir / f"{es.file_symbol(sym)}.csv.gz"
        if p.exists():
            tasks.append((str(p), sym, times, a.start, a.end, a.holdout))
    meta["symbols_with_prices"] = len(tasks)
    meta["nifty200_names_without_events"] = sorted(set(names.values()) - set(events))
    by: dict[str, list] = defaultdict(list)
    reactions = 0
    with ProcessPoolExecutor(max_workers=a.jobs) as ex:
        for res in ex.map(scan, tasks, chunksize=4):
            reactions += res["reactions"]
            for fam, xs in res["out"].items():
                by[fam].extend(xs)
    meta["reaction_sessions_in_range"] = reactions
    results = {"meta": meta, "families": {}}
    for fam in FAMILIES[:3]:
        results["families"][fam] = evaluate_r(by.get(fam, []))
    results["families"]["E4_DRIFT_5D_LONG"] = evaluate_bps(by.get("E4_DRIFT_5D_LONG", []))
    results["families"]["E4_DRIFT_5D_SHORT_INFO"] = evaluate_bps(by.get("E4_DRIFT_5D_SHORT_INFO", []))

    rule = "=" * 100
    print(rule)
    print(f"RESULTS-DAY STUDY  {a.start} .. {a.end}  " + ("(ONE-TIME HOLDOUT RUN)" if a.holdout else f"(holdout from {HOLDOUT_START} NOT used)"))
    print(
        f"pre-registered: docs/research/results-day-prereg-2026-12-01.md   intervals {es.CI_LEVEL:.2%} (Bonferroni, {TRIALS} trials)"
    )
    print(
        f"calendar rows {meta['rows']}, events {meta['events']} on {meta['matched_symbols']} NIFTY 200 symbols"
        f" ({meta['symbols_with_prices']} with prices), late filings dropped {meta['late_filings_dropped']},"
        f" reaction sessions in range {reactions}"
    )
    print(
        f"NIFTY 200 symbols with no matched result: {len(meta['nifty200_names_without_events'])} {meta['nifty200_names_without_events'][:15]}"
    )
    print(rule)
    passed = []
    for fam, ev in results["families"].items():
        unit = "bps" if fam.startswith("E4") else "R"
        dg = ev["diag"]
        print(f"\n{fam}")
        print(f"  net        {es.fmt(ev['summary'], unit)}")
        print(f"  vs base    {es.fmt(ev['lead'], unit)}")
        print(f"  1.5x cost  {es.fmt(ev['stressed'], unit)}")
        if unit == "R":
            print(
                f"  gross {dg['gross_bps']:+.1f} bps - cost {dg['cost_bps']:.1f} bps; median stop {dg['median_stop_pct']:.2f}%; long {dg['long_share']:.0%}"
            )
        else:
            print(f"  delivery round trip {dg['cost_bps']:.1f} bps")
        print(f"  same rule on ordinary days {es.fmt(dg['baseline'], unit)}")
        print("  periods    " + "   ".join(f"{k} n={v['n']} {v['mean']:+.3f}" for k, v in ev["periods"].items()))
        for name, ok in ev["checks"].items():
            print(f"    {'PASS' if ok else 'fail'}  {name}")
        verdict = "INFO ONLY" if fam.endswith("INFO") else ("PASS" if ev["pass"] else "FAIL")
        print(f"  VERDICT: {verdict}")
        if ev["pass"] and not fam.endswith("INFO"):
            passed.append(fam)
    if a.holdout:
        ev = results["families"]["E1_RESULTS_ORB"]
        s, ld, st = ev["summary"], ev["lead"], ev["stressed"]
        ok = s.get("n", 0) > 0 and ld.get("n", 0) > 0
        strict = ok and s["n"] >= 100 and s["ci_low"] > 0 and ld["ci_low"] > 0 and s["pf"] >= 1.1 and st["mean"] > 0
        consistent = ok and s["mean"] > 0 and ld["ci_low"] > 0
        hv = "PASS" if strict else ("CONSISTENT (paper only)" if consistent else "FAIL")
        results["holdout_verdict_E1"] = hv
        print("\n" + rule)
        print(f"HOLDOUT VERDICT for E1 (docs/research/holdout-prereg-2026-12-01.md, 95% intervals): {hv}")
        print("E2-E4 above are information only in this run; the six-check verdict lines do not apply to the holdout.")
    print("\n" + rule)
    print(f"PASSED: {', '.join(passed) if passed else 'none'}")
    print("Read-only: no database, no broker.")
    print(rule)
    if a.json:
        a.json.write_text(json.dumps(es._clean(results), default=es._json_default, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
