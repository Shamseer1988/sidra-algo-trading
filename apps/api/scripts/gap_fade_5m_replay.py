"""Replay the app's own gap-fade-5m-v1 evaluator over 1-minute files. Research only; no database, no broker.

    python gap_fade_5m_replay.py --data DIR --nifty500 nifty500.csv
"""

import argparse
import csv
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from multiprocessing import Pool

# The lab modules and the app are found through PYTHONPATH when run in the research image.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.environ.get("LAB", "/lab"))

import lab_report as R  # noqa: E402
import numpy as np  # noqa: E402
import strategy_lab as L  # noqa: E402

from app.api.routes.strategy_builder import TEMPLATE_OVERRIDES  # noqa: E402
from app.services.extra_strategies import evaluate_gap_fade_5m  # noqa: E402
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle, opening_5m_candle  # noqa: E402
from app.services.paper_strategy import AWAITING, SIGNALLED  # noqa: E402

DATA = None
CONTROLS = {
    "account_capital": 100_000,
    "risk_per_trade_percent": 0.75,
    "minimum_rr": 2.0,
    "maximum_open_exposure_percent": 100,
    "stop_atr_multiple": 2.1,
    "min_stop_distance_percent": 0.8,
    # Pinned to the 2R this study was run at; the template moved to 1.5R later.
    "exit_rules": {**TEMPLATE_OVERRIDES["gap-fade-5m-v1"]["exit_rules"], "target_rr": 2.0},
}
BASELINE_SESSIONS = 10  # the app's rvol_baseline_sessions


def proc(isin):
    data = L.load_share(os.path.join(DATA, "NSE_EQ_" + isin), "2022-12", "2026-05")
    if data is None:
        return isin, [], []
    days, mins, o, h, lo, c, v = data
    dates, starts, ends = L.day_bounds(days)
    value, values, trades = [], [], []
    history = []  # per session: {minute index: volume} for the first five minutes
    prev = None
    for s, e in zip(starts, ends, strict=True):
        dt = int(dates[len(value)])
        mm = mins[s:e]
        mean20 = float(np.mean(value[-20:])) if len(value) >= 20 else None
        if mean20 is not None and prev and prev >= 50:
            values.append((dt, mean20))
        if (prev and prev >= 50 and mean20 is not None and dt >= 20230101 and len(history) >= BASELINE_SESSIONS
                and mm[0] == 0 and o[s] >= prev * 1.01):
            day = datetime(dt // 10000, dt // 100 % 100, dt % 100, 9, 15, tzinfo=MARKET_TIMEZONE)

            def make(i, day=day):
                opened = day + timedelta(minutes=int(mins[i]))
                return CompletedCandle(
                    instrument_token=isin, timeframe_seconds=60, opened_at=opened,
                    closed_at=opened + timedelta(minutes=1), open=Decimal(str(o[i])), high=Decimal(str(h[i])),
                    low=Decimal(str(lo[i])), close=Decimal(str(c[i])), volume=int(v[i]), tick_count=1)

            baseline = {}
            for m in range(5):
                seen = [x[m] for x in history[-BASELINE_SESSIONS:] if m in x]
                if seen:
                    baseline[f"09:{15 + m}"] = sum(seen) / len(seen)
            head = [make(i) for i in range(s, e) if mins[i] < 5]
            state, first = AWAITING, None
            for i in range(s, e):
                if mins[i] < 4:
                    continue
                if mins[i] > 180:
                    break
                candle = make(i)
                if first is None:
                    first = opening_5m_candle(head + ([] if mins[i] == 4 else [candle]), baseline)
                indicators = {"opening_5m": first, "prior_day": {"close": prev}, "atr": None}
                decision = evaluate_gap_fade_5m(candle, indicators, {}, CONTROLS, state)
                state = decision.next_state
                if state == SIGNALLED:
                    stop, target = float(decision.stop_price), float(decision.target_price)
                    if i + 1 < e and o[i + 1] < stop:
                        entry = float(o[i + 1])
                        target = entry - 2.0 * (stop - entry)
                        xp, reason = L.run_exit(-1, entry, stop, target, 0.0, i + 1 - s, L.M_1500, mm, h[s:e], lo[s:e],
                                                c[s:e], o[s:e], e - s)[:2]
                        trades.append((dt, int(mins[i]), float(decision.details["rank"]), entry, stop, float(xp), int(reason)))
                    break
                if state.endswith("DONE"):
                    break
        value.append(float((c[s:e] * v[s:e]).sum()))
        history.append({int(m): float(q) for m, q in zip(mm, v[s:e], strict=False) if m < 5})
        prev = float(c[e - 1])
    return isin, values, trades


def main():
    global DATA
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--nifty500", required=True)
    a = ap.parse_args()
    DATA = a.data
    R.RISK, R.EXPOSURE_CAP = 750.0, 100_000.0
    n500 = {x["ISIN Code"].strip() for x in csv.DictReader(open(a.nifty500))}
    isins = sorted(d[7:] for d in os.listdir(DATA) if d.startswith("NSE_EQ_"))
    ranks, rows = defaultdict(list), []
    with Pool(7) as pool:
        for isin, values, trades in pool.imap_unordered(proc, isins, chunksize=4):
            for dt, m in values:
                ranks[dt].append((m, isin))
            rows += [(isin, *t) for t in trades]
    top = {dt: {i for _, i in sorted(v, reverse=True)[:500]} for dt, v in ranks.items()}
    for label, member in (("top 500 by value", lambda i, d: i in top.get(d, ())), ("Nifty 500 (today)", lambda i, d: i in n500)):
        R.section(f"App evaluator gap-fade-5m-v1, {label}, next-minute fill, 2R, 3 a day, out 15:00")
        by_day = defaultdict(list)
        for isin, dt, minute, rank, entry, stop, exit_price, reason in rows:
            if member(isin, dt):
                by_day[dt].append((minute, -rank, isin, entry, stop, exit_price, reason))
        trades = [R.T(x[2], R.ymd(dt), -1, x[3], x[4], x[5], x[6], {}) for dt, v in by_day.items() for x in sorted(v)[:3]]
        print(R.line("all", R.stats(trades)))
        print(R.line("price<=2000 (account band)", R.stats([t for t in trades if t.entry <= 2000])))
        R.SLIP = 0.0008
        print(R.line("slip 8bps", R.stats([R.T(t.isin, t.d, -1, t.entry, t.stop, t.exitp, t.reason, {}) for t in trades])))
        R.SLIP = 0.0002
        print(R.line("max 5/day", R.stats([R.T(x[2], R.ymd(dt), -1, x[3], x[4], x[5], x[6], {}) for dt, v in by_day.items() for x in sorted(v)[:5]])))


if __name__ == "__main__":
    main()
