"""Turn-of-month one-time holdout check (docs/research/holdout-prereg-2026-12-01.md, H2).

RESEARCH ONLY. Rule unchanged from /opt/sidra-lab/r1b_niftybees.py: long from the
close of the 4th-last trading day of a month to the close of the 3rd trading day
of the next. NIFTY 50 index closes from the 5-minute file stand in for NIFTYBEES;
costs are the r1b delivery cost at a NIFTYBEES price of index / 92.5.

    python -I tom_holdout.py --nifty /data5m/NIFTY50.csv.gz
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import edge_scan as es  # noqa: E402
from setup_study import HOLDOUT_START  # noqa: E402

NOTIONAL = 50_000.0
ETF_RATIO = 92.5
SELECTION = {"n": 173, "net_bp": 49.2, "sd_bp": None, "t": 2.73}


def round_trip_cost(price_in: float, price_out: float) -> float:
    """r1b_niftybees.round_trip_cost, unchanged (stt_both=False)."""
    qty = math.floor(NOTIONAL / price_in)
    buy, sell = qty * price_in, qty * price_out
    brokerage = 40.0
    exchange = 0.0000297 * (buy + sell)
    sebi = 0.000001 * (buy + sell)
    gst = 0.18 * (brokerage + exchange + sebi)
    stamp = 0.00015 * buy
    dp = 21.83
    stt = 0.00001 * sell
    slippage = 0.01 * qty * 2
    return (brokerage + exchange + sebi + gst + stamp + dp + stt + slippage) / buy


def trades(closes: list[tuple[date, float]]) -> list[dict]:
    by_month: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, (d, _c) in enumerate(closes):
        by_month[(d.year, d.month)].append(i)
    months = sorted(by_month)
    out = []
    for a, b in zip(months, months[1:], strict=False):
        cur, nxt = by_month[a], by_month[b]
        if len(cur) < 5 or len(nxt) < 3:
            continue
        i0, i1 = cur[-4], nxt[2]
        (d0, p0), (d1, p1) = closes[i0], closes[i1]
        cost = round_trip_cost(p0 / ETF_RATIO, p1 / ETF_RATIO)
        out.append(
            {
                "entry": d0,
                "exit": d1,
                "gross_bp": (p1 / p0 - 1) * 1e4,
                "cost_bp": cost * 1e4,
                "net_bp": (p1 / p0 - 1 - cost) * 1e4,
            }
        )
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--nifty", type=Path, required=True)
    a = ap.parse_args(argv)
    days = es.load_file(a.nifty, date(2025, 6, 1), date(2026, 11, 30), unsealed=True)
    closes = [(d.session, d.last_close()) for d in days if not math.isnan(d.last_close())]
    last = closes[-1][0]
    # a month whose 3rd trading day of the next month is not in the data is incomplete
    ts = [t for t in trades(closes) if t["entry"] >= HOLDOUT_START and t["exit"] <= last]
    nets = [t["net_bp"] for t in ts]
    n = len(nets)
    mean = sum(nets) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in nets) / (n - 1))
    pos = sum(1 for x in nets if x > 0)
    print("=" * 80)
    print(f"TURN OF MONTH HOLDOUT  entries {HOLDOUT_START} .. {last}  (NIFTY 50 closes, NIFTYBEES costs)")
    print("=" * 80)
    for t in ts:
        print(
            f"  {t['entry']} -> {t['exit']}  gross {t['gross_bp']:+7.1f}  cost {t['cost_bp']:5.1f}  net {t['net_bp']:+7.1f} bp"
        )
    print(f"\n  n {n}  mean net {mean:+.1f} bp  sd {sd:.1f}  t {mean / (sd / math.sqrt(n)):+.2f}  positive {pos}/{n}")
    print(
        f"  mean gross {sum(t['gross_bp'] for t in ts) / n:+.1f} bp  mean cost {sum(t['cost_bp'] for t in ts) / n:.1f} bp"
    )
    print(f"  rupees at Rs 50,000: {mean / 1e4 * NOTIONAL:+.0f} a trade, {sum(nets) / 1e4 * NOTIONAL:+.0f} in total")
    verdict = "CONSISTENT" if mean > 0 and pos >= n / 2 else "FAIL"
    print(f"\n  selection period (r1b): n {SELECTION['n']}, net {SELECTION['net_bp']:+.1f} bp, t {SELECTION['t']}")
    print(f"  HOLDOUT VERDICT (H2): {verdict}")
    print("=" * 80)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
