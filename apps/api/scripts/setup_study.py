"""Does any candidate intraday setup beat chance, after costs, out of sample?

An event study, not a backtest of the live system. Each setup below is a rule
that names a moment, a share and a direction. For every such event this
measures what price did next -- at +15, +30 and +60 minutes and at the 15:00
square-off -- and what four exit rules would have made of it, net of the same
charges the account pays. Then it asks the two questions a result has to
survive before it means anything:

  * **Is it better than chance?** Every event is paired with random entries in
    the same share, at the same clock time, on the same side, with the same
    stop, target and square-off, on nearby sessions where the setup did not
    fire. A setup earns its place only by the distance between itself and that
    baseline. A bull market makes every long look clever; the baseline is
    long in the same bull market.
  * **Does it hold on data it was not chosen on?** Walk-forward: in each fold
    the exit rule is picked on the training months and scored on the next,
    unseen months. Only the stitched out-of-sample result is a verdict.

Setups (all pre-registered here, before any result was seen):

  GAP_RVOL      |gap| >= 1.5% and first-15-minute volume >= 2x its 20-session
                norm, first 15 minutes closed in the gap's direction. Enter
                09:30 with the gap; stop beyond the first-15-minute range.
  ORB_RVOL      first-15-minute RVOL >= 2; first 1-minute close beyond the
                15-minute opening range, 09:30-11:30. Stop: the other side.
  SECTOR_LEADER at 10:15, the strongest sector's strongest share long (and the
                weakest sector's weakest share short), relative to NIFTY, if it
                is >= 0.5% ahead and on the right side of VWAP. Stop 0.5x
                daily ATR.
  RS_PULLBACK   an approximation of the live RS Pullback: 09:45-11:30, >= 0.3%
                ahead of NIFTY, above VWAP, EMA9 > EMA21, a touch of EMA21 in
                the last five bars, then a close above the prior bar's high.
                Stop 2.1x one-minute ATR. (The exact live logic was already
                walk-forward tested on 29 Nov 2026; this is the comparable
                version, built from the same inputs as the other three.)

Every stop is floored at 0.8% (the live floor) and a stop wider than 3% skips
the event. Exit variants: 2R target; a target of 0.5x daily ATR; hold to the
close; and a 30-minute time stop. All four keep the stop and the 15:00
square-off. A bar that touches both stop and target counts as the stop, and a
bar that opens beyond the stop fills at its open.

Pass rule, stated before running: stitched out-of-sample, the chosen variant
needs 100+ trades, a mean net R above zero with the 95% interval above zero, a
lead over the random baseline whose interval is above zero, profit factor >=
1.1, and a positive mean at 1.5x costs. Intervals are bootstrapped over whole
sessions, because trades on one day share one market.

THE HOLDOUT IS SEALED. Data from 1 July 2025 onward has not been looked at by
any study and is kept for one final, untuned test. ``--to`` refuses a date in
it unless ``--unseal-holdout`` is passed, and the loader drops any bar after
``--to`` so the period is never even read into memory.

Read-only. It reads candles from CSV files or from a database it is pointed at
explicitly, in a READ ONLY transaction, and writes only the report files it is
asked for. It imports nothing from the application -- not order placement, not
the risk gates, not the exit manager -- so it cannot reach a broker.

Runs anywhere Python 3.11+ runs; asyncpg only for ``--database-url``:

    python scripts/setup_study.py --data-dir /data/watchlist33-1m-2022 \\
        --universe /data/universe.json --json out.json --trades-csv trades.csv
    python scripts/setup_study.py --database-url postgresql://user@host/research_db

The CSV layout is the research dataset's: one directory per instrument
(``NSE_EQ_INE002A01018``, ``NSE_INDEX_Nifty_50``) holding ``YYYY-MM.csv.gz``
files with the header ``at,open,high,low,close,volume``.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import gzip
import json
import math
import os
import random
import sys
from array import array
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
NIFTY_TOKEN = "NSE_INDEX|Nifty 50"
HOLDOUT_START = date(2025, 7, 1)
DEFAULT_FROM = date(2022, 4, 1)
DEFAULT_TO = date(2025, 6, 30)
WARMUP_CALENDAR_DAYS = 70

SESSION_OPEN_MINUTE = 9 * 60 + 15
BARS_PER_SESSION = 375  # 09:15 .. 15:29
MIN_BARS_FOR_A_DAY = 300
NAN = float("nan")


def bar_index(hour: int, minute: int) -> int:
    return hour * 60 + minute - SESSION_OPEN_MINUTE


IDX_0930 = bar_index(9, 30)
IDX_0945 = bar_index(9, 45)
IDX_1015 = bar_index(10, 15)
IDX_1130 = bar_index(11, 30)
IDX_SQUARE_OFF = bar_index(14, 59)  # exit at this bar's close: flat by 15:00

SETUPS = ("GAP_RVOL", "ORB_RVOL", "SECTOR_LEADER", "RS_PULLBACK")
VARIANTS = ("2R", "ATR", "CLOSE", "TIME30")
HORIZONS = (("+15m", 15), ("+30m", 30), ("+60m", 60), ("close", None))


# ---------------------------------------------------------------- parameters


@dataclass(frozen=True)
class Params:
    gap_min: float = 0.015
    rvol_min: float = 2.0
    rvol_history: int = 20
    rvol_min_history: int = 10
    sector_rs_min: float = 0.005
    sector_stop_atr: float = 0.5
    rs_min: float = 0.003
    rs_stop_atr_1m: float = 2.1
    min_stop_pct: float = 0.008
    max_stop_pct: float = 0.03
    target_r: float = 2.0
    atr_target: float = 0.5
    time_stop_minutes: int = 30
    risk_rupees: float = 250.0
    slippage_bps: float = 2.0  # a side, the app's default; measured live ~1 bps
    baseline_draws: int = 5
    baseline_window: int = 60  # sessions either side
    seed: int = 20261201


# ---------------------------------------------------------------- costs


def round_trip_charges(buy_value: float, sell_value: float) -> float:
    """Indian intraday cash-equity charges for one buy and one sell, in rupees.

    The same schedule as ``PaperExecutionControls``' defaults (brokerage 0.03%
    capped at Rs 20 an order, STT 0.025% on the sell, exchange 0.00297% + IPFT
    0.0001%, SEBI 0.0001%, GST 18% on brokerage+exchange+SEBI, stamp 0.003% on
    the buy). Written out here rather than imported, so this script depends on
    nothing in the application; a test holds the two equal.
    """

    def leg(value: float, side: str) -> float:
        brokerage = min(value * 0.03 / 100, 20.0)
        stt = value * 0.025 / 100 if side == "SELL" else 0.0
        exchange = value * (0.00297 + 0.0001) / 100
        sebi = value * 0.0001 / 100
        gst = (brokerage + exchange + sebi) * 0.18
        stamp = value * 0.003 / 100 if side == "BUY" else 0.0
        return brokerage + stt + exchange + sebi + gst + stamp

    return leg(buy_value, "BUY") + leg(sell_value, "SELL")


def cost_fraction(side: int, entry: float, exit_price: float, stop_pct: float, params: Params) -> float:
    """Charges plus slippage as a fraction of the position's entry value.

    The position is sized as the account sizes it: risk_rupees / stop distance.
    Charges are mostly a percentage of value, so the fraction barely depends on
    the size; the brokerage cap is the exception, and is why size is modelled.
    """
    notional = params.risk_rupees / stop_pct
    exit_value = notional * exit_price / entry
    buy_value, sell_value = (notional, exit_value) if side > 0 else (exit_value, notional)
    return round_trip_charges(buy_value, sell_value) / notional + 2 * params.slippage_bps / 10_000


# ---------------------------------------------------------------- data


@dataclass
class Day:
    token: str
    session: date
    o: array
    h: array
    low: array
    c: array
    v: array
    bars: int = 0

    @classmethod
    def empty(cls, token: str, session: date) -> Day:
        def blank() -> array:
            return array("d", [NAN]) * BARS_PER_SESSION

        return cls(token, session, blank(), blank(), blank(), blank(), blank())

    def put(self, index: int, o: float, h: float, low: float, c: float, v: float) -> None:
        if not 0 <= index < BARS_PER_SESSION:
            return
        if math.isnan(self.c[index]):
            self.bars += 1
        self.o[index], self.h[index], self.low[index], self.c[index], self.v[index] = o, h, low, c, v

    def first_open(self) -> float:
        for value in self.o:
            if not math.isnan(value):
                return value
        return NAN

    def close_at(self, index: int) -> float:
        """The close of ``index``, or of the nearest earlier bar that traded."""
        for i in range(min(index, BARS_PER_SESSION - 1), -1, -1):
            if not math.isnan(self.c[i]):
                return self.c[i]
        return NAN

    def last_close(self) -> float:
        return self.close_at(BARS_PER_SESSION - 1)

    def range_of(self, start: int, stop: int) -> tuple[float, float]:
        highs = [x for x in self.h[start:stop] if not math.isnan(x)]
        lows = [x for x in self.low[start:stop] if not math.isnan(x)]
        return (max(highs) if highs else NAN, min(lows) if lows else NAN)

    def volume_of(self, start: int, stop: int) -> float:
        return sum(x for x in self.v[start:stop] if not math.isnan(x))


def dir_to_token(name: str) -> str:
    for prefix in ("NSE_EQ", "NSE_INDEX", "BSE_EQ", "NSE_FO"):
        if name.startswith(prefix + "_"):
            rest = name[len(prefix) + 1 :]
            return f"{prefix}|{rest.replace('_', ' ') if prefix == 'NSE_INDEX' else rest}"
    return name


def _month_range(start: date, end: date) -> list[tuple[int, int]]:
    months, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        months.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return months


def _ingest(days: dict[date, Day], token: str, at: datetime, row: tuple, start: date, end: date) -> None:
    local = at.astimezone(IST)
    session = local.date()
    if not start <= session <= end:
        return
    day = days.get(session)
    if day is None:
        day = days[session] = Day.empty(token, session)
    day.put(local.hour * 60 + local.minute - SESSION_OPEN_MINUTE, *row)


def load_csv(data_dir: Path, start: date, end: date, tokens: set[str] | None = None) -> dict[str, list[Day]]:
    out: dict[str, list[Day]] = {}
    for folder in sorted(p for p in data_dir.iterdir() if p.is_dir()):
        token = dir_to_token(folder.name)
        if tokens and token not in tokens and token != NIFTY_TOKEN:
            continue
        days: dict[date, Day] = {}
        for y, m in _month_range(start, end):
            path = folder / f"{y:04d}-{m:02d}.csv.gz"
            if not path.exists():
                continue
            with gzip.open(path, "rt", newline="") as handle:
                for record in csv.DictReader(handle):
                    at = datetime.fromisoformat(record["at"])
                    row = tuple(float(record[k]) for k in ("open", "high", "low", "close", "volume"))
                    _ingest(days, token, at, row, start, end)
        kept = [d for d in sorted(days.values(), key=lambda d: d.session) if d.bars >= MIN_BARS_FOR_A_DAY]
        if kept:
            out[token] = kept
    return out


async def _load_db_async(url: str, start: date, end: date, tokens: set[str] | None) -> dict[str, list[Day]]:
    import asyncpg  # only needed for this source

    dsn = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(dsn)
    out: dict[str, list[Day]] = {}
    try:
        async with conn.transaction(readonly=True):
            names = (
                sorted(tokens | {NIFTY_TOKEN})
                if tokens
                else [
                    r[0]
                    for r in await conn.fetch(
                        "select distinct instrument_token from market_candles "
                        "where timeframe_seconds = 60 and session_date between $1 and $2",
                        start,
                        end,
                    )
                ]
            )
            for token in names:
                rows = await conn.fetch(
                    "select opened_at, open, high, low, close, volume from market_candles "
                    "where instrument_token = $1 and timeframe_seconds = 60 "
                    "and session_date between $2 and $3 order by opened_at",
                    token,
                    start,
                    end,
                )
                days: dict[date, Day] = {}
                for r in rows:
                    values = (
                        float(r["open"]),
                        float(r["high"]),
                        float(r["low"]),
                        float(r["close"]),
                        float(r["volume"]),
                    )
                    _ingest(days, token, r["opened_at"], values, start, end)
                kept = [d for d in sorted(days.values(), key=lambda d: d.session) if d.bars >= MIN_BARS_FOR_A_DAY]
                if kept:
                    out[token] = kept
    finally:
        await conn.close()
    return out


def load_db(url: str, start: date, end: date, tokens: set[str] | None = None) -> dict[str, list[Day]]:
    return asyncio.run(_load_db_async(url, start, end, tokens))


def load_universe(path: Path | None) -> dict[str, tuple[str, str]]:
    """token -> (symbol, sector), from [[token, symbol, sector], ...] or {token: {symbol, sector}}."""
    if path is None:
        return {}
    raw = json.loads(path.read_text())
    if isinstance(raw, dict):
        return {t: (v.get("symbol", t), v.get("sector", "")) for t, v in raw.items()}
    return {row[0]: (row[1], row[2] if len(row) > 2 else "") for row in raw}


# ---------------------------------------------------------------- features (prior sessions only)


@dataclass
class Features:
    prev_close: float = NAN
    atr_pct: float = NAN  # daily ATR14 through the previous session, as a fraction of prev close
    rvol15: float = NAN  # first 15 minutes' volume against the prior sessions' norm


def compute_features(days: list[Day], params: Params) -> dict[date, Features]:
    """Everything a setup may know before the session starts, plus today's opening RVOL.

    Nothing here reads a bar of the day it describes except the first fifteen
    minutes' volume, and only setups that enter at or after 09:30 use that.
    """
    out: dict[date, Features] = {}
    atr: float | None = None
    seed: list[float] = []
    prev_close = NAN
    opening_volumes: deque[float] = deque(maxlen=params.rvol_history)
    for day in days:
        feat = Features(prev_close=prev_close)
        if atr is not None and prev_close > 0:
            feat.atr_pct = atr / prev_close
        v15 = day.volume_of(0, IDX_0930)
        if len(opening_volumes) >= params.rvol_min_history:
            norm = sum(opening_volumes) / len(opening_volumes)
            feat.rvol15 = v15 / norm if norm > 0 else NAN
        out[day.session] = feat
        # update state with today, for tomorrow
        high, low = day.range_of(0, BARS_PER_SESSION)
        close = day.last_close()
        if not math.isnan(high):
            tr = (
                high - low if math.isnan(prev_close) else max(high - low, abs(high - prev_close), abs(low - prev_close))
            )
            if atr is None:
                seed.append(tr)
                if len(seed) == 14:
                    atr = sum(seed) / 14
            else:
                atr = (atr * 13 + tr) / 14
        if v15 > 0:
            opening_volumes.append(v15)
        prev_close = close
    return out


# ---------------------------------------------------------------- events


@dataclass
class Event:
    setup: str
    token: str
    symbol: str
    session: date
    entry_idx: int
    side: int  # +1 long, -1 short
    entry: float
    stop_pct: float
    atr_pct: float
    detail: str = ""


def _stop(raw_pct: float, params: Params) -> float | None:
    if math.isnan(raw_pct) or raw_pct <= 0:
        raw_pct = params.min_stop_pct
    pct = max(raw_pct, params.min_stop_pct)
    return None if pct > params.max_stop_pct else pct


def _event(setup, day, symbol, entry_idx, side, raw_stop_pct, feat, params, detail="") -> Event | None:
    if entry_idx >= IDX_SQUARE_OFF:
        return None
    entry = day.o[entry_idx]
    if math.isnan(entry) or entry <= 0:
        return None
    stop_pct = _stop(raw_stop_pct, params)
    if stop_pct is None:
        return None
    return Event(setup, day.token, symbol, day.session, entry_idx, side, entry, stop_pct, feat.atr_pct, detail)


def detect_gap_rvol(day: Day, feat: Features, symbol: str, params: Params) -> list[Event]:
    if math.isnan(feat.prev_close) or math.isnan(feat.rvol15) or feat.rvol15 < params.rvol_min:
        return []
    first = day.first_open()
    if math.isnan(first):
        return []
    gap = first / feat.prev_close - 1
    if abs(gap) < params.gap_min:
        return []
    side = 1 if gap > 0 else -1
    close15 = day.close_at(IDX_0930 - 1)
    if math.isnan(close15) or (close15 - first) * side <= 0:
        return []
    high, low = day.range_of(0, IDX_0930)
    entry = day.o[IDX_0930]
    if math.isnan(entry):
        return []
    raw = (entry - low) / entry if side > 0 else (high - entry) / entry
    e = _event("GAP_RVOL", day, symbol, IDX_0930, side, raw, feat, params, f"gap {gap:+.2%} rvol {feat.rvol15:.1f}")
    return [e] if e else []


def detect_orb_rvol(day: Day, feat: Features, symbol: str, params: Params) -> list[Event]:
    if math.isnan(feat.rvol15) or feat.rvol15 < params.rvol_min:
        return []
    high, low = day.range_of(0, IDX_0930)
    if math.isnan(high):
        return []
    for i in range(IDX_0930, IDX_1130 + 1):
        close = day.c[i]
        if math.isnan(close):
            continue
        side = 1 if close > high else -1 if close < low else 0
        if side:
            entry = day.o[i + 1] if i + 1 < BARS_PER_SESSION else NAN
            if math.isnan(entry):
                return []
            raw = (entry - low) / entry if side > 0 else (high - entry) / entry
            e = _event("ORB_RVOL", day, symbol, i + 1, side, raw, feat, params, f"rvol {feat.rvol15:.1f}")
            return [e] if e else []
    return []


def _vwap_at(day: Day, index: int) -> float:
    pv = vol = 0.0
    for i in range(index + 1):
        if math.isnan(day.c[i]):
            continue
        typical = (day.h[i] + day.low[i] + day.c[i]) / 3
        pv += typical * day.v[i]
        vol += day.v[i]
    return pv / vol if vol > 0 else NAN


def detect_sector_leaders(
    days: dict[str, Day],
    feats: dict[str, Features],
    nifty: Day | None,
    universe: dict[str, tuple[str, str]],
    params: Params,
) -> list[Event]:
    """Cross-sectional, at 10:15, using bars up to 10:14 only."""
    if nifty is None or not universe:
        return []
    signal_idx = IDX_1015 - 1
    n_open, n_now = nifty.first_open(), nifty.close_at(signal_idx)
    if math.isnan(n_open) or math.isnan(n_now):
        return []
    nifty_ret = n_now / n_open - 1
    by_sector: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for token, day in days.items():
        symbol, sector = universe.get(token, (token, ""))
        if not sector or token == NIFTY_TOKEN:
            continue
        first, now = day.first_open(), day.close_at(signal_idx)
        if math.isnan(first) or math.isnan(now):
            continue
        by_sector[sector].append((now / first - 1 - nifty_ret, token))
    scored = [
        (sum(r for r, _ in rows) / len(rows), sector, rows) for sector, rows in by_sector.items() if len(rows) >= 2
    ]
    if not scored:
        return []
    scored.sort()
    events: list[Event] = []
    for side, (mean_rs, sector, rows) in ((1, scored[-1]), (-1, scored[0])):
        if mean_rs * side <= 0:
            continue
        rs, token = max(rows) if side > 0 else min(rows)
        if rs * side < params.sector_rs_min:
            continue
        day, feat = days[token], feats[token]
        vwap = _vwap_at(day, signal_idx)
        now = day.close_at(signal_idx)
        if math.isnan(vwap) or (now - vwap) * side <= 0:
            continue
        raw = params.sector_stop_atr * feat.atr_pct
        detail = f"{sector} sector {mean_rs:+.2%}, share {rs:+.2%} vs NIFTY"
        e = _event("SECTOR_LEADER", day, universe[token][0], IDX_1015, side, raw, feat, params, detail)
        if e:
            events.append(e)
    return events


def detect_rs_pullback(day: Day, feat: Features, nifty: Day | None, symbol: str, params: Params) -> list[Event]:
    if nifty is None:
        return []
    first, n_first = day.first_open(), nifty.first_open()
    if math.isnan(first) or math.isnan(n_first):
        return []
    k9, k21 = 2 / 10, 2 / 22
    ema9 = ema21 = atr = NAN
    pv = vol = 0.0
    prev_close = NAN
    recent_touch: deque[tuple[bool, bool]] = deque(maxlen=5)  # (touched for a long, for a short)
    prev_high = prev_low = NAN
    for i in range(IDX_1130 + 1):
        c = day.c[i]
        if math.isnan(c):
            continue
        h, low, v = day.h[i], day.low[i], day.v[i]
        ema9 = c if math.isnan(ema9) else ema9 + k9 * (c - ema9)
        ema21 = c if math.isnan(ema21) else ema21 + k21 * (c - ema21)
        tr = h - low if math.isnan(prev_close) else max(h - low, abs(h - prev_close), abs(low - prev_close))
        atr = tr if math.isnan(atr) else (atr * 13 + tr) / 14
        pv += (h + low + c) / 3 * v
        vol += v
        vwap = pv / vol if vol > 0 else NAN
        n_now = nifty.close_at(i)
        rs = (c / first - 1) - (n_now / n_first - 1) if not math.isnan(n_now) else NAN
        touched_long = low <= ema21
        touched_short = h >= ema21
        if i >= IDX_0945 and not math.isnan(rs) and not math.isnan(vwap) and not math.isnan(prev_high):
            hist = list(recent_touch) + [(touched_long, touched_short)]
            for side in (1, -1):
                trend = (ema9 - ema21) * side > 0 and (c - vwap) * side > 0 and rs * side >= params.rs_min
                if not trend:
                    continue
                touched = any(t[0 if side > 0 else 1] for t in hist)
                trigger = c > prev_high if side > 0 else c < prev_low
                if touched and trigger and i + 1 < BARS_PER_SESSION:
                    raw = params.rs_stop_atr_1m * atr / c
                    e = _event("RS_PULLBACK", day, symbol, i + 1, side, raw, feat, params, f"rs {rs:+.2%}")
                    return [e] if e else []
        recent_touch.append((touched_long, touched_short))
        prev_close, prev_high, prev_low = c, h, low
    return []


# ---------------------------------------------------------------- exits


@dataclass
class Fill:
    exit_price: float
    exit_idx: int
    reason: str


def simulate_exit(
    day: Day, entry_idx: int, side: int, entry: float, stop_pct: float, atr_pct: float, variant: str, params: Params
) -> Fill:
    stop = entry * (1 - side * stop_pct)
    target = None
    if variant == "2R":
        target = entry * (1 + side * params.target_r * stop_pct)
    elif variant == "ATR" and not math.isnan(atr_pct):
        target = entry * (1 + side * params.atr_target * atr_pct)
    last_idx = IDX_SQUARE_OFF
    reason_at_last = "SQUARE_OFF"
    if variant == "TIME30":
        time_idx = entry_idx + params.time_stop_minutes - 1
        if time_idx < last_idx:
            last_idx, reason_at_last = time_idx, "TIME"
    last_close = entry
    for i in range(entry_idx, last_idx + 1):
        o, h, low, c = day.o[i], day.h[i], day.low[i], day.c[i]
        if math.isnan(c):
            continue
        if side > 0:
            if low <= stop:
                return Fill(min(o, stop) if not math.isnan(o) else stop, i, "STOP")
            if target is not None and h >= target:
                return Fill(max(o, target) if not math.isnan(o) else target, i, "TARGET")
        else:
            if h >= stop:
                return Fill(max(o, stop) if not math.isnan(o) else stop, i, "STOP")
            if target is not None and low <= target:
                return Fill(min(o, target) if not math.isnan(o) else target, i, "TARGET")
        last_close = c
    return Fill(last_close, last_idx, reason_at_last)


@dataclass
class Trade:
    setup: str
    variant: str
    token: str
    symbol: str
    session: date
    entry_idx: int
    side: int
    entry: float
    stop_pct: float
    exit_price: float
    reason: str
    gross_r: float
    cost_r: float
    baseline_r: float = NAN  # mean net R of the random draws, same variant
    baseline_gross_r: float = NAN

    @property
    def net_r(self) -> float:
        return self.gross_r - self.cost_r

    def net_r_at(self, cost_multiple: float) -> float:
        return self.gross_r - cost_multiple * self.cost_r


def run_trade(
    day: Day, event: Event, variant: str, params: Params, entry_idx: int | None = None
) -> tuple[float, float, Fill]:
    idx = event.entry_idx if entry_idx is None else entry_idx
    entry = day.o[idx]
    fill = simulate_exit(day, idx, event.side, entry, event.stop_pct, event.atr_pct, variant, params)
    gross = event.side * (fill.exit_price / entry - 1)
    cost = cost_fraction(event.side, entry, fill.exit_price, event.stop_pct, params)
    return gross / event.stop_pct, cost / event.stop_pct, fill


# ---------------------------------------------------------------- statistics


@dataclass
class Summary:
    n: int = 0
    days: int = 0
    mean: float = NAN
    ci_low: float = NAN
    ci_high: float = NAN
    win_rate: float = NAN
    profit_factor: float = NAN
    total: float = 0.0

    def row(self) -> str:
        if not self.n:
            return f"{0:>6}"
        pf = "inf" if math.isinf(self.profit_factor) else f"{self.profit_factor:.2f}"
        return (
            f"{self.n:>6}{self.mean:>+9.3f}  [{self.ci_low:+.3f}, {self.ci_high:+.3f}]"
            f"{self.win_rate:>7.0%}{pf:>7}{self.total:>+9.1f}"
        )


SUMMARY_HEAD = f"{'n':>6}{'mean R':>9}  {'95% CI (by session)':<18}{'win%':>7}{'PF':>7}{'sum R':>9}"


def day_block_ci(values: list[tuple[date, float]], seed: int, resamples: int = 1000) -> tuple[float, float]:
    """95% interval of the mean, resampling whole sessions: trades on one day are not independent."""
    by_day: dict[date, list[float]] = defaultdict(list)
    for session, value in values:
        by_day[session].append(value)
    blocks = [(sum(v), len(v)) for v in by_day.values()]
    if len(blocks) < 2:
        return (NAN, NAN)
    rng = random.Random(seed)
    k = len(blocks)
    means = []
    for _ in range(resamples):
        s = n = 0.0
        for _ in range(k):
            bs, bn = blocks[rng.randrange(k)]
            s += bs
            n += bn
        means.append(s / n)
    means.sort()
    return (means[int(0.025 * resamples)], means[int(0.975 * resamples) - 1])


def summarise(values: list[tuple[date, float]], seed: int) -> Summary:
    if not values:
        return Summary()
    xs = [v for _, v in values]
    wins = sum(x for x in xs if x > 0)
    losses = -sum(x for x in xs if x < 0)
    low, high = day_block_ci(values, seed)
    return Summary(
        n=len(xs),
        days=len({d for d, _ in values}),
        mean=sum(xs) / len(xs),
        ci_low=low,
        ci_high=high,
        win_rate=sum(1 for x in xs if x > 0) / len(xs),
        profit_factor=(wins / losses) if losses > 0 else math.inf,
        total=sum(xs),
    )


# ---------------------------------------------------------------- walk-forward


def folds(months: list[tuple[int, int]], train: int, test: int) -> list[tuple[list, list]]:
    out = []
    i = 0
    while i + train < len(months):
        out.append((months[i : i + train], months[i + train : i + train + test]))
        i += test
    return out


def month_of(d: date) -> tuple[int, int]:
    return (d.year, d.month)


@dataclass
class WalkForward:
    chosen: list[tuple[str, str, str]] = field(default_factory=list)  # (train span, test span, variant)
    oos: list[Trade] = field(default_factory=list)


def walk_forward(
    trades_by_variant: dict[str, list[Trade]], months, train: int, test: int, min_train_trades: int = 20
) -> WalkForward:
    result = WalkForward()
    for train_months, test_months in folds(months, train, test):
        tr, te = set(train_months), set(test_months)
        best, best_mean = "2R", -math.inf
        for variant, trades in trades_by_variant.items():
            xs = [t.net_r for t in trades if month_of(t.session) in tr]
            if len(xs) >= min_train_trades and sum(xs) / len(xs) > best_mean:
                best, best_mean = variant, sum(xs) / len(xs)
        span = lambda ms: f"{ms[0][0]}-{ms[0][1]:02d}..{ms[-1][0]}-{ms[-1][1]:02d}"  # noqa: E731
        result.chosen.append((span(train_months), span(test_months), best))
        result.oos.extend(t for t in trades_by_variant.get(best, []) if month_of(t.session) in te)
    return result


# ---------------------------------------------------------------- the study


@dataclass
class StudyResult:
    events: dict[str, list[Event]]
    trades: dict[str, dict[str, list[Trade]]]  # setup -> variant -> trades
    forward: dict[str, dict[str, list[tuple[date, float, float]]]]  # setup -> horizon -> (day, gross, cost)
    sessions: list[date]
    data_note: str


def detect_all(data: dict[str, list[Day]], universe, params: Params, start: date, setups: Iterable[str]):
    setups = set(setups)
    feats = {token: compute_features(days, params) for token, days in data.items()}
    nifty_days = {d.session: d for d in data.get(NIFTY_TOKEN, [])}
    by_session: dict[date, dict[str, Day]] = defaultdict(dict)
    for token, days in data.items():
        if token == NIFTY_TOKEN:
            continue
        for d in days:
            if d.session >= start:
                by_session[d.session][token] = d
    events: dict[str, list[Event]] = {s: [] for s in SETUPS if s in setups}
    for session in sorted(by_session):
        days = by_session[session]
        nifty = nifty_days.get(session)
        for token, day in days.items():
            feat = feats[token][session]
            symbol = universe.get(token, (token, ""))[0]
            if "GAP_RVOL" in setups:
                events["GAP_RVOL"] += detect_gap_rvol(day, feat, symbol, params)
            if "ORB_RVOL" in setups:
                events["ORB_RVOL"] += detect_orb_rvol(day, feat, symbol, params)
            if "RS_PULLBACK" in setups:
                events["RS_PULLBACK"] += detect_rs_pullback(day, feat, nifty, symbol, params)
        if "SECTOR_LEADER" in setups:
            day_feats = {t: feats[t][session] for t in days}
            events["SECTOR_LEADER"] += detect_sector_leaders(days, day_feats, nifty, universe, params)
    return events, sorted(by_session)


def run_study(data: dict[str, list[Day]], universe, params: Params, start: date, setups: Iterable[str]) -> StudyResult:
    events, sessions = detect_all(data, universe, params, start, setups)
    day_index = {token: {d.session: i for i, d in enumerate(days)} for token, days in data.items()}
    rng = random.Random(params.seed)
    trades: dict[str, dict[str, list[Trade]]] = {}
    forward: dict[str, dict[str, list]] = {}
    for setup, evs in events.items():
        trades[setup] = {v: [] for v in VARIANTS}
        forward[setup] = {name: [] for name, _ in HORIZONS}
        for ev in evs:
            days = data[ev.token]
            here = day_index[ev.token][ev.session]
            day = days[here]
            # forward returns, net of a round trip at the entry price
            cost = cost_fraction(ev.side, ev.entry, ev.entry, ev.stop_pct, params)
            for name, minutes in HORIZONS:
                idx = IDX_SQUARE_OFF if minutes is None else min(ev.entry_idx + minutes - 1, IDX_SQUARE_OFF)
                px = day.close_at(idx)
                if not math.isnan(px):
                    forward[setup][name].append((ev.session, ev.side * (px / ev.entry - 1), cost))
            # random baseline: same share, clock time, side, stop, target, square-off; nearby other sessions
            lo, hi = max(0, here - params.baseline_window), min(len(days) - 1, here + params.baseline_window)
            pool = [j for j in range(lo, hi + 1) if j != here and not math.isnan(days[j].o[ev.entry_idx])]
            draws = [days[rng.choice(pool)] for _ in range(params.baseline_draws)] if pool else []
            for variant in VARIANTS:
                gross_r, cost_r, fill = run_trade(day, ev, variant, params)
                t = Trade(
                    ev.setup,
                    variant,
                    ev.token,
                    ev.symbol,
                    ev.session,
                    ev.entry_idx,
                    ev.side,
                    ev.entry,
                    ev.stop_pct,
                    fill.exit_price,
                    fill.reason,
                    gross_r,
                    cost_r,
                )
                if draws:
                    results = [run_trade(d, ev, variant, params) for d in draws]
                    t.baseline_r = sum(g - c for g, c, _ in results) / len(results)
                    t.baseline_gross_r = sum(g for g, _, _ in results) / len(results)
                trades[setup][variant].append(t)
    covered = sorted(t for t in data if t != NIFTY_TOKEN)
    note = (
        f"{len(covered)} shares, NIFTY {'present' if NIFTY_TOKEN in data else 'MISSING'}, "
        f"{len(sessions)} sessions {sessions[0] if sessions else '-'} .. {sessions[-1] if sessions else '-'}"
    )
    return StudyResult(events, trades, forward, sessions, note)


# ---------------------------------------------------------------- report


RULE = "=" * 100


def verdict(oos: list[Trade], seed: int) -> tuple[bool, list[str], dict]:
    net = summarise([(t.session, t.net_r) for t in oos], seed)
    diff = summarise([(t.session, t.net_r - t.baseline_r) for t in oos if not math.isnan(t.baseline_r)], seed + 1)
    stressed = summarise([(t.session, t.net_r_at(1.5)) for t in oos], seed + 2)
    checks = [
        (net.n >= 100, f"trades {net.n} >= 100"),
        (net.n > 0 and net.mean > 0 and net.ci_low > 0, f"mean net R {net.mean:+.3f}, CI low {net.ci_low:+.3f} > 0"),
        (diff.n > 0 and diff.ci_low > 0, f"lead over random {diff.mean:+.3f}R, CI low {diff.ci_low:+.3f} > 0"),
        (net.n > 0 and net.profit_factor >= 1.1, f"profit factor {net.profit_factor:.2f} >= 1.1"),
        (stressed.n > 0 and stressed.mean > 0, f"mean at 1.5x costs {stressed.mean:+.3f} > 0"),
    ]
    failed = [text for ok, text in checks if not ok]
    detail = {"net": asdict(net), "vs_random": asdict(diff), "at_1_5x_costs": asdict(stressed)}
    return (not failed, [("PASS  " if ok else "fail  ") + text for ok, text in checks], detail)


def report(result: StudyResult, params: Params, start: date, end: date, train: int, test: int) -> dict:
    out: dict = {"params": asdict(params), "from": str(start), "to": str(end), "data": result.data_note, "setups": {}}
    months = _month_range(start, end)
    print(RULE)
    print(f"SETUP STUDY  {start} .. {end}   (holdout from {HOLDOUT_START} {'NOT ' if end < HOLDOUT_START else ''}used)")
    print(RULE)
    print(f"  data: {result.data_note}")
    print(
        f"  costs: live charge schedule at Rs {params.risk_rupees:.0f} risk + {params.slippage_bps:g} bps slippage a side"
    )
    print(f"  walk-forward: {train} months to choose the exit, {test} months to score it, rolled forward")
    print("  R is net of costs unless labelled gross. Every interval is 95%, bootstrapped by session.")
    for setup, by_variant in result.trades.items():
        n_events = len(result.events[setup])
        print()
        print(RULE)
        print(f"{setup}   {n_events} events")
        print(RULE)
        entry: dict = {"events": n_events}
        if not n_events:
            print("  no event in range")
            out["setups"][setup] = entry
            continue
        print("  (a) forward return from entry, in basis points (cost = one round trip at that size)")
        print(f"  {'horizon':<8}{'n':>6}{'gross bps':>11}{'net bps':>10}{'t (net)':>9}{'net > 0':>9}")
        fwd = {}
        for name, _ in HORIZONS:
            rows = result.forward[setup][name]
            if not rows:
                continue
            gross = [g * 1e4 for _, g, _ in rows]
            net = [(g - c) * 1e4 for _, g, c in rows]
            mean_g, mean_n = sum(gross) / len(gross), sum(net) / len(net)
            sd = math.sqrt(sum((x - mean_n) ** 2 for x in net) / (len(net) - 1)) if len(net) > 1 else NAN
            t = mean_n / (sd / math.sqrt(len(net))) if sd and not math.isnan(sd) else NAN
            pos = sum(1 for x in net if x > 0) / len(net)
            print(f"  {name:<8}{len(rows):>6}{mean_g:>+11.1f}{mean_n:>+10.1f}{t:>+9.2f}{pos:>9.0%}")
            fwd[name] = {"n": len(rows), "gross_bps": mean_g, "net_bps": mean_n, "t": t, "positive": pos}
        entry["forward"] = fwd
        cost_r = [t.cost_r for t in by_variant["2R"]]
        stops = [t.stop_pct for t in by_variant["2R"]]
        print(f"  median stop {sorted(stops)[len(stops) // 2]:.2%}; mean cost {sum(cost_r) / len(cost_r):.3f}R a trade")

        print()
        print("  (b)+(c) every exit variant over the whole range (this is in-sample: nothing chose it yet)")
        print(f"  {'variant':<8}{SUMMARY_HEAD}{'gross R':>9}{'random R':>10}{'lead':>8}")
        entry["variants"] = {}
        for k, (variant, trades) in enumerate(by_variant.items()):
            s = summarise([(t.session, t.net_r) for t in trades], params.seed + k)
            g = sum(t.gross_r for t in trades) / len(trades)
            base = [t.baseline_r for t in trades if not math.isnan(t.baseline_r)]
            b = sum(base) / len(base) if base else NAN
            print(f"  {variant:<8}{s.row()}{g:>+9.3f}{b:>+10.3f}{s.mean - b:>+8.3f}")
            entry["variants"][variant] = {**asdict(s), "gross_mean": g, "random_mean": b}

        wf = walk_forward(by_variant, months, train, test)
        print()
        print("  (d) walk-forward, out-of-sample only")
        chosen = defaultdict(int)
        for _, _, v in wf.chosen:
            chosen[v] += 1
        print("  exit chosen per fold: " + ", ".join(f"{v} x{n}" for v, n in sorted(chosen.items())))
        print(f"  {'':<8}{SUMMARY_HEAD}")
        oos_net = summarise([(t.session, t.net_r) for t in wf.oos], params.seed + 10)
        oos_base = summarise(
            [(t.session, t.baseline_r) for t in wf.oos if not math.isnan(t.baseline_r)], params.seed + 11
        )
        print(f"  {'setup':<8}{oos_net.row()}")
        print(f"  {'random':<8}{oos_base.row()}")
        by_month: dict[tuple[int, int], list[float]] = defaultdict(list)
        for t in wf.oos:
            by_month[month_of(t.session)].append(t.net_r)
        print()
        print("  per month, out-of-sample:")
        line = []
        for (y, m), xs in sorted(by_month.items()):
            line.append(f"{y}-{m:02d} {len(xs):>3} {sum(xs) / len(xs):+.2f}")
        for i in range(0, len(line), 4):
            print("    " + "   ".join(line[i : i + 4]))
        positive_months = sum(1 for xs in by_month.values() if sum(xs) > 0)
        print(f"    {positive_months} of {len(by_month)} months positive")

        passed, checks, detail = verdict(wf.oos, params.seed + 20)
        print()
        print(f"  VERDICT: {'PASS' if passed else 'FAIL'}")
        for c in checks:
            print(f"    {c}")
        entry["walk_forward"] = {
            "chosen": wf.chosen,
            "oos": detail,
            "per_month": {f"{y}-{m:02d}": {"n": len(xs), "mean": sum(xs) / len(xs)} for (y, m), xs in by_month.items()},
            "passed": passed,
            "checks": checks,
        }
        out["setups"][setup] = entry
    print()
    print(RULE)
    passed = [s for s, e in out["setups"].items() if e.get("walk_forward", {}).get("passed")]
    print(f"PASSED: {', '.join(passed) if passed else 'none'}")
    print("A pass here earns a paper trial and the sealed holdout, once, untuned. It is not yet a reason to trade.")
    print("Read-only: nothing was written to any database and no order can be placed from this script.")
    print(RULE)
    out["passed"] = passed
    return out


def write_trades_csv(path: Path, result: StudyResult) -> None:
    with path.open("w", newline="") as handle:
        w = csv.writer(handle)
        w.writerow(
            [
                "setup",
                "variant",
                "session",
                "symbol",
                "token",
                "entry_time",
                "side",
                "entry",
                "stop_pct",
                "exit",
                "reason",
                "gross_r",
                "cost_r",
                "net_r",
                "baseline_net_r",
            ]
        )
        for setup, by_variant in result.trades.items():
            for variant, trades in by_variant.items():
                for t in trades:
                    minute = SESSION_OPEN_MINUTE + t.entry_idx
                    w.writerow(
                        [
                            setup,
                            variant,
                            t.session,
                            t.symbol,
                            t.token,
                            f"{minute // 60:02d}:{minute % 60:02d}",
                            "LONG" if t.side > 0 else "SHORT",
                            f"{t.entry:.2f}",
                            f"{t.stop_pct:.4f}",
                            f"{t.exit_price:.2f}",
                            t.reason,
                            f"{t.gross_r:.4f}",
                            f"{t.cost_r:.4f}",
                            f"{t.net_r:.4f}",
                            "" if math.isnan(t.baseline_r) else f"{t.baseline_r:.4f}",
                        ]
                    )


# ---------------------------------------------------------------- entry point


def parse_day(value: str) -> date:
    return date.fromisoformat(value)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter
    )
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--data-dir", type=Path, help="Research CSV dataset (one directory per instrument).")
    src.add_argument("--database-url", help="A research database. Read in a READ ONLY transaction. Never printed.")
    p.add_argument(
        "--allow-app-database",
        action="store_true",
        help="Permit --database-url to equal this environment's DATABASE_URL (the app's own database).",
    )
    p.add_argument("--universe", type=Path, help="JSON [[token, symbol, sector], ...]; needed for SECTOR_LEADER.")
    p.add_argument("--from", dest="from_date", type=parse_day, default=DEFAULT_FROM)
    p.add_argument("--to", dest="to_date", type=parse_day, default=DEFAULT_TO)
    p.add_argument("--unseal-holdout", action="store_true", help="Allow --to on or after 2025-07-01. Once, untuned.")
    p.add_argument("--setups", default=",".join(SETUPS), help=f"Comma list from {', '.join(SETUPS)}.")
    p.add_argument("--train-months", type=int, default=12)
    p.add_argument("--test-months", type=int, default=3)
    p.add_argument("--risk", type=float, default=Params.risk_rupees, help="Rupees risked a trade (sizes the charges).")
    p.add_argument("--slippage-bps", type=float, default=Params.slippage_bps)
    p.add_argument("--baseline-draws", type=int, default=Params.baseline_draws)
    p.add_argument("--json", type=Path, help="Write the summary here.")
    p.add_argument("--trades-csv", type=Path, help="Write every simulated trade here.")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.to_date >= HOLDOUT_START and not args.unseal_holdout:
        print(
            f"Refusing: --to {args.to_date} reaches the sealed holdout (from {HOLDOUT_START}). "
            "Pass --unseal-holdout only for the one final, untuned test.",
            file=sys.stderr,
        )
        return 2
    if args.from_date > args.to_date:
        print("Refusing: --from is after --to.", file=sys.stderr)
        return 2
    setups = [s.strip().upper() for s in args.setups.split(",") if s.strip()]
    unknown = [s for s in setups if s not in SETUPS]
    if unknown:
        print(f"Unknown setup(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    params = Params(risk_rupees=args.risk, slippage_bps=args.slippage_bps, baseline_draws=args.baseline_draws)
    load_from = args.from_date - timedelta(days=WARMUP_CALENDAR_DAYS)
    universe = load_universe(args.universe)
    if args.data_dir:
        data = load_csv(args.data_dir, load_from, args.to_date)
    else:
        app_url = os.environ.get("DATABASE_URL", "")
        same = app_url and app_url.split("://", 1)[-1] == args.database_url.split("://", 1)[-1]
        if same and not args.allow_app_database:
            print(
                "Refusing: --database-url is this environment's application database. Point it at a research "
                "copy, or pass --allow-app-database if that is really meant.",
                file=sys.stderr,
            )
            return 2
        try:
            data = load_db(args.database_url, load_from, args.to_date)
        except Exception as exc:  # never echo the URL, which may carry a password
            print(f"Could not read the database: {type(exc).__name__}", file=sys.stderr)
            return 1
    latest = max((d[-1].session for d in data.values() if d), default=None)
    assert latest is None or latest <= args.to_date, "a bar past --to was loaded"
    if not data:
        print("No candles found in range.", file=sys.stderr)
        return 1
    if "SECTOR_LEADER" in setups and not universe:
        print("note: no --universe given, so SECTOR_LEADER has no sectors and will find nothing.", file=sys.stderr)
    result = run_study(data, universe, params, args.from_date, setups)
    summary = report(result, params, args.from_date, args.to_date, args.train_months, args.test_months)
    if args.json:
        args.json.write_text(json.dumps(summary, indent=2, default=str))
    if args.trades_csv:
        write_trades_csv(args.trades_csv, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
