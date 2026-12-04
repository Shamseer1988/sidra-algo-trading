"""Gap-Up Fade forward paper desk: the backtested rule, applied each evening to the session just traded.

RESEARCH ONLY, PAPER ONLY. Runs on the research VM, never on the NAS. It sends no credentials:
NSE's public bhavcopy archive and Upstox's public candle endpoints only. It imports nothing from
the application, touches no database and cannot place an order.

The rule is exactly the one tested in gap_fade_study.py (docs/research/gap-fade-prereg-2026-12-04.md,
amendments A1-A3), whose functions it calls: top 500 by 20-day traded value, gap up 1%+, red first
5-minute candle on 5x its usual volume, the 5 strongest by relative volume get a sell-stop below the
first candle's low valid till 12:15, stop at its high, 2R target, out at 15:15, Rs 750 risk.

Every session from FORWARD_START that has not been processed is processed once and appended to
the ledger; a missed evening is caught up from the historical endpoint the next time it runs.

    python -I gap_fade_forward.py --root /fwd            # process what is due, print the summary
    python -I gap_fade_forward.py --root /fwd --summary  # summary only

Decision rule, fixed before the first forward day: after 100 forward trades of variant A, the
rule earns a real-time build only if mean net R - 2 standard errors > 0.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gap_fade_study as gf  # noqa: E402
import recovery_study as rs  # noqa: E402

FORWARD_START = date(2026, 12, 4)  # the first session not in any backtest window
PRIMARY = "A_FADE_2R"  # Trade Talks' Gap-Up Fade basket
DECISION_TRADES = 100
HISTORY_DAYS = 45  # calendar days of candles kept behind a session: 20 first bars and the previous close
IST = timezone(timedelta(hours=5, minutes=30))
PROBE_ISIN = "INE002A01018"  # RELIANCE: its candles say which days were sessions

UA = {"User-Agent": "Mozilla/5.0 research-client", "Accept": "application/json"}
HIST_URL = "https://api.upstox.com/v3/historical-candle/{key}/minutes/5/{to}/{frm}"
INTRADAY_URL = "https://api.upstox.com/v3/historical-candle/intraday/{key}/minutes/5"
BHAV_URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
BHAV_KEEP = {"EQ", "BE", "BZ"}

LEDGER_FIELDS = [
    "day", "variant", "symbol", "isin", "rank", "entry_time", "entry", "stop", "exit", "reason",
    "stop_pct", "gross_r", "cost_r", "net_r", "pnl_rs",
]  # fmt: skip
SETUP_FIELDS = [
    "day", "direction", "position", "placed", "symbol", "isin", "rank", "gap_pct", "rel_vol",
    "sell_below", "stop", "triggered", "entry_time",
]  # fmt: skip


# ---------------------------------------------------------------- pure parts (tested)


def bar_time(index: int) -> str:
    minutes = 555 + index * rs.BAR
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def fetch_ranges(last_held: date | None, day: date, today: date) -> list[tuple[str, date, date]]:
    """What to download so a share's file covers day - HISTORY_DAYS .. day.

    ("hist", from, to) ranges of at most 28 days for completed days, and ("intraday", day, day)
    when day is today (the historical endpoint has today's candles only from tomorrow).
    """
    start = day - timedelta(days=HISTORY_DAYS)
    if last_held is not None and last_held >= start:
        start = last_held + timedelta(days=1)
    hist_end = day - timedelta(days=1) if day == today else day
    out: list[tuple[str, date, date]] = []
    lo = start
    while lo <= hist_end:
        hi = min(hist_end, lo + timedelta(days=27))
        out.append(("hist", lo, hi))
        lo = hi + timedelta(days=1)
    if day == today and (last_held is None or last_held < day):
        out.append(("intraday", day, day))
    return out


def candle_lines(payload: dict) -> list[str]:
    """Upstox candles -> 'YYYY-MM-DDTHH:MM,o,h,l,c,v' lines, oldest first, inside 09:15-15:25."""
    rows = (payload.get("data") or {}).get("candles") or []
    out = []
    for r in sorted(rows, key=lambda r: r[0]):
        hhmm = r[0][11:16]
        if "09:15" <= hhmm <= "15:25":
            out.append(f"{r[0][:16]},{r[1]},{r[2]},{r[3]},{r[4]},{r[5]}")
    return out


def day_obs(
    day: date,
    members: dict[str, tuple[int, float]],
    candles: dict[str, dict[date, rs.Bars]],
    prev_session: dict[date, date],
) -> tuple[list[gf.Obs], dict[str, int]]:
    """gap_fade_study.scan_share for one session across every universe share."""
    obs: list[gf.Obs] = []
    why: dict[str, int] = {}

    def note(k: str) -> None:
        why[k] = why.get(k, 0) + 1

    for isin, (rank, _bhav_prev) in sorted(members.items()):
        by_day = candles.get(isin) or {}
        bars = by_day.get(day)
        if bars is None:
            note("no_candles")
            continue
        prev = gf.candle_prev_close(by_day, day, prev_session)
        if prev is None:
            note("no_prev_candle_close")
            continue
        history = [by_day[d][4][0] for d in sorted(by_day) if d < day and by_day[d][4][0] is not None]
        first = gf.first_bar(bars, prev, history)
        if first is None:
            note("no_first_bar")
            continue
        if not first.direction:
            continue
        note("signal" if first.signal else f"gap_{first.direction}")
        if first.near_band:
            note(f"gap_{first.direction}_near_price_band")  # kept out by the backtest's band filter
        if first.signal or first.control_eligible:
            fills = {v: gf.simulate_short(bars, k) for v, (side, k) in gf.VARIANTS.items() if side == first.direction}
            obs.append(gf.Obs(day, isin, rank, first, fills))
    return obs, why


def day_rows(day: date, obs: list[gf.Obs], symbols: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """The day's paper trades (rule only, every variant) and its setups (every signal, ranked)."""
    rule, _control, _counts = gf.pick(obs, gf.ALL_VARIANTS)
    fills = {(o.key, v): f for o in obs for v, f in o.fills.items()}
    trades = []
    for variant, ts in rule.items():
        for t in ts:
            part = variant
            if variant == gf.COMBO:
                part = next(p for p in gf.COMBO_PARTS if (t.key, p) in fills)
            f = fills[(t.key, part)]
            trades.append(
                {
                    "day": day.isoformat(),
                    "variant": variant,
                    "symbol": symbols.get(t.key, t.key),
                    "isin": t.key,
                    "rank": t.rank,
                    "entry_time": bar_time(f.entry_bar),
                    "entry": round(f.entry, 2),
                    "stop": round(f.stop, 2),
                    "exit": round(f.exit, 2),
                    "reason": f.reason,
                    "stop_pct": round(t.stop_pct * 100, 3),
                    "gross_r": round(t.gross_r, 4),
                    "cost_r": round(t.cost_r, 4),
                    "net_r": round(t.net(), 4),
                    "pnl_rs": round(t.pnl_rs, 2),
                }
            )
    setups = []
    for direction, variant in (("up", PRIMARY), ("down", "C_DOWN_2R")):
        signals = sorted(
            (o for o in obs if o.first.signal and o.first.direction == direction),
            key=lambda o: (-(o.first.vol_ratio or 0.0), o.key),
        )
        for n, o in enumerate(signals, 1):
            f = o.fills.get(variant)  # None: the sell-stop never triggered (levels then unknown here)
            setups.append(
                {
                    "day": day.isoformat(),
                    "direction": direction,
                    "position": n,
                    "placed": n <= gf.TOP_N,
                    "symbol": symbols.get(o.key, o.key),
                    "isin": o.key,
                    "rank": o.rank,
                    "gap_pct": round(o.first.gap * 100, 2),
                    "rel_vol": round(o.first.vol_ratio or 0.0, 1),
                    "sell_below": "" if f is None else round(f.entry, 2),
                    "stop": "" if f is None else round(f.stop, 2),
                    "triggered": f is not None,
                    "entry_time": "" if f is None else bar_time(f.entry_bar),
                }
            )
    return trades, setups


def summarise(ledger: list[dict]) -> dict:
    """Per variant: trades, mean net R, its standard error, mean - 2 SE, rupees, and the decision."""
    out = {}
    for variant in gf.ALL_VARIANTS:
        xs = [float(r["net_r"]) for r in ledger if r["variant"] == variant]
        n = len(xs)
        mean = sum(xs) / n if n else None
        se = math.sqrt(sum((x - mean) ** 2 for x in xs) / (n - 1) / n) if n > 1 else None
        lower = mean - 2 * se if mean is not None and se is not None else None
        decision = "COLLECTING"
        if variant == PRIMARY and n >= DECISION_TRADES:
            decision = "PASS: build real-time" if lower is not None and lower > 0 else "FAIL: close it"
        out[variant] = {
            "trades": n,
            "mean_net_r": mean,
            "se": se,
            "mean_minus_2se": lower,
            "win_rate": sum(1 for x in xs if x > 0) / n if n else None,
            "rupees": sum(float(r["pnl_rs"]) for r in ledger if r["variant"] == variant),
            "days": len({r["day"] for r in ledger if r["variant"] == variant}),
            "decision": decision,
        }
    return out


# ---------------------------------------------------------------- network and files


def get(url: str, tries: int = 5) -> bytes | None:
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):
                return None
            time.sleep(4 * (k + 1))
        except Exception:
            time.sleep(4 * (k + 1))
    return None


def fetch_bhav(folder: str, day: date) -> bool:
    path = os.path.join(folder, f"{day.isoformat()}.csv.gz")
    if os.path.exists(path):
        return True
    body = get(BHAV_URL.format(ymd=day.strftime("%Y%m%d")))
    if not body:
        return False
    z = zipfile.ZipFile(io.BytesIO(body))
    text = z.open(z.namelist()[0]).read().decode("utf-8", "replace")
    rows = [
        [r["TckrSymb"], r["SctySrs"], r["ISIN"], r["OpnPric"], r["HghPric"], r["LwPric"], r["ClsPric"]]
        + [r["PrvsClsgPric"], r["TtlTrfVal"]]
        for r in csv.DictReader(io.StringIO(text))
        if r.get("SctySrs") in BHAV_KEEP
    ]
    with gzip.open(path + ".tmp", "wt") as f:
        w = csv.writer(f)
        w.writerow(["symbol", "series", "isin", "open", "high", "low", "close", "prevclose", "value"])
        w.writerows(rows)
    os.replace(path + ".tmp", path)
    time.sleep(1.2)
    return True


def download(isin: str, kind: str, frm: date, to: date) -> list[str]:
    key = urllib.parse.quote("NSE_EQ|" + isin)
    url = INTRADAY_URL.format(key=key) if kind == "intraday" else HIST_URL.format(key=key, to=to, frm=frm)
    body = get(url)
    time.sleep(0.25)
    return candle_lines(json.loads(body)) if body else []


def session_over(now: datetime) -> bool:
    """Today is processed only once its 15:15 exit bar and the close are in (15:35 IST)."""
    return now.astimezone(IST).strftime("%H:%M") >= "15:35"


def held_until(index: dict, isin: str) -> date | None:
    return date.fromisoformat(index[isin]) if isin in index else None


def ensure_candles(root: str, index: dict, isin: str, day: date, today: date) -> None:
    lines: list[str] = []
    for kind, frm, to in fetch_ranges(held_until(index, isin), day, today):
        lines += download(isin, kind, frm, to)
    last = held_until(index, isin)
    lines = sorted({x for x in lines if last is None or x[:10] > last.isoformat()})
    if lines:
        with gzip.open(os.path.join(root, "5m", f"{isin}.csv.gz"), "at") as f:  # one more gzip member
            f.write("\n".join(lines) + "\n")
    index[isin] = max(day, last or day).isoformat()


def sessions_since(start: date, today: date) -> list[date]:
    """Trading days from start to today, from the probe share's own candles."""
    seen: set[str] = set()
    lo = start
    while lo < today:
        hi = min(today - timedelta(days=1), lo + timedelta(days=27))
        seen.update(x[:10] for x in download(PROBE_ISIN, "hist", lo, hi))
        lo = hi + timedelta(days=1)
    seen.update(x[:10] for x in download(PROBE_ISIN, "intraday", today, today))
    return sorted(date.fromisoformat(d) for d in seen if date.fromisoformat(d) >= start)


def read_rows(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def append_rows(path: str, fields: list[str], rows: list[dict]) -> None:
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------- run


def process(root: str, today: date, now: datetime | None = None) -> list[str]:
    bhav = os.path.join(root, "bhav")
    os.makedirs(os.path.join(root, "5m"), exist_ok=True)
    index_path = os.path.join(root, "5m_index.json")
    index = json.load(open(index_path)) if os.path.exists(index_path) else {}
    done_path = os.path.join(root, "done.txt")
    done = set(open(done_path).read().split()) if os.path.exists(done_path) else set()
    log = []

    for k in range(10, -1, -1):  # the last two weeks of bhavcopies, today's once NSE publishes it
        d = today - timedelta(days=k)
        if d.weekday() < 5:
            fetch_bhav(bhav, d)
    due = [d for d in sessions_since(FORWARD_START, today) if d.isoformat() not in done]
    if today in due and not session_over(now or datetime.now(IST)):
        due.remove(today)
        log.append(f"{today}: not processed yet, the session is still open (runs after 15:35 IST)")
    for day in due:
        files = rs.bhav_files(bhav, None, day - timedelta(days=1))
        if not files or files[-1][0] < day - timedelta(days=5):
            log.append(f"{day}: deferred, the bhavcopy before it is missing")
            continue
        universe, symbol_isin = gf.build_universe(files, files[-1][0], files[-1][0])
        members = universe.members[universe.days[-1]]  # ranked to the day before `day`
        symbols = {i: s for s, i in symbol_isin.items()}
        candles = {}
        for isin in members:
            ensure_candles(root, index, isin, day, today)
            path = os.path.join(root, "5m", f"{isin}.csv.gz")
            if os.path.exists(path):
                candles[isin] = rs.read_candles(path, day - timedelta(days=HISTORY_DAYS), day)
        json.dump(index, open(index_path, "w"))
        sessions = sorted({d for d, _ in files} | {day})
        prev_session = dict(zip(sessions[1:], sessions[:-1], strict=True))
        obs, why = day_obs(day, members, candles, prev_session)
        trades, setups = day_rows(day, obs, symbols)
        append_rows(os.path.join(root, "ledger.csv"), LEDGER_FIELDS, trades)
        append_rows(os.path.join(root, "setups.csv"), SETUP_FIELDS, setups)
        with open(done_path, "a") as f:
            f.write(day.isoformat() + "\n")
        a = [t for t in trades if t["variant"] == PRIMARY]
        log.append(
            f"{day}: universe {len(members)}, {why}, {PRIMARY} trades {len(a)}"
            + "".join(f"\n    {t['symbol']} {t['entry_time']} {t['entry']} -> {t['exit']} {t['reason']} {t['net_r']:+.2f}R"
                      for t in a)
        )  # fmt: skip
    return log


def report(root: str) -> str:
    s = summarise(read_rows(os.path.join(root, "ledger.csv")))
    lines = [f"GAP-UP FADE FORWARD PAPER (from {FORWARD_START}; decision after {DECISION_TRADES} {PRIMARY} trades)"]
    for v, x in s.items():
        f = gf.fmt
        lines.append(
            f"  {v:<12} trades {x['trades']:>4}  days {x['days']:>3}  mean {f(x['mean_net_r'])}R  "
            f"SE {f(x['se'], '.3f')}  mean-2SE {f(x['mean_minus_2se'])}R  win {f(x['win_rate'], '.0%')}  "
            f"Rs {x['rupees']:+,.0f}  {x['decision']}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", required=True, help="the desk's folder: bhav/, 5m/, ledger.csv, setups.csv")
    ap.add_argument("--summary", action="store_true", help="print the summary only")
    ap.add_argument("--today", help="override today's date (YYYY-MM-DD), for a catch-up")
    args = ap.parse_args(argv)
    today = date.fromisoformat(args.today) if args.today else datetime.now(IST).date()
    if not args.summary:
        for line in process(args.root, today):
            print(line, flush=True)
    print(report(args.root))
    with open(os.path.join(args.root, "summary.txt"), "w") as f:
        f.write(report(args.root) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
