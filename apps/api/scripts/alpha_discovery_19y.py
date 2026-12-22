"""Institutional Alpha Discovery Engine: 19-Year Portfolio (Track 1) + 1m Intraday (Track 2).

RESEARCH ONLY. Runs on Proxmox VM 160 against versioned Apache Parquet lakes via
read-only DuckDB. Pre-registered BEFORE execution in:
``docs/research/alpha-campaign-prereg-2026-12-08.md``.

NEVER touches operational PostgreSQL, NEVER places broker orders, and NEVER opens
the sealed holdout (2025-07-01..2026-11-30) for any candidate that fails selection.
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import os
import random
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import research_statistics as rstats  # noqa: E402
from app.services.research_parquet import DuckDBResearchEngine, parquet_root  # noqa: E402
from app.services.sectors import SECTORS  # noqa: E402

SEL_START = date(2010, 1, 1)
SEL_END = date(2025, 6, 30)
HO_START = date(2025, 7, 1)
HO_END = date(2026, 11, 30)

STCG_RATE = 0.20
LTCG_RATE = 0.125
LTCG_EXEMPT = 125_000.0
SLIP_DELIVERY = 0.0010  # 10 bps per side
LIQUIDBEES_ANNUAL_YIELD = 0.06  # 6.0% p.a. safe-harbor liquid ETF
LIQUIDBEES_SWITCH_COST = 0.0005  # 5 bps
CA_LO, CA_HI = 0.72, 1.60


def delivery_leg_charges(value: float, *, is_buy: bool) -> float:
    if value <= 0:
        return 0.0
    brokerage = 20.0
    stt = value * 0.001
    exchange = value * (0.00297 + 0.0001) / 100.0
    sebi = value * 0.0001 / 100.0
    gst = 0.18 * (brokerage + exchange + sebi)
    stamp = value * 0.00015 if is_buy else 0.0
    dp = 0.0 if is_buy else 21.83
    return brokerage + stt + exchange + sebi + gst + stamp + dp


def intraday_round_trip_cost(entry_notional: float, exit_notional: float, *, slippage_bps: float = 8.0) -> float:
    """Real Upstox NSE intraday charges + hardened per-side slippage."""
    def _leg(val: float, is_sell: bool) -> float:
        brok = min(20.0, val * 0.0003)
        stt = val * 0.00025 if is_sell else 0.0
        exch = val * (0.00297 + 0.0001) / 100.0
        sebi = val * 0.0001 / 100.0
        gst = 0.18 * (brok + exch + sebi)
        stamp = val * 0.00003 if not is_sell else 0.0
        return brok + stt + exch + sebi + gst + stamp

    slip = (entry_notional + exit_notional) * (slippage_bps / 10_000.0)
    return _leg(entry_notional, False) + _leg(exit_notional, True) + slip


def fy_of(d: date) -> int:
    return d.year if d.month >= 4 else d.year - 1


def fy_tax(st: float, lt: float) -> float:
    if st < 0:
        lt += st
        st = 0.0
    return STCG_RATE * max(st, 0.0) + LTCG_RATE * max(lt - LTCG_EXEMPT, 0.0)


# ---------------------------------------------------------------------------
# TRACK 1: 19-Year Survivorship-Free NSE Equity Portfolio Desk
# ---------------------------------------------------------------------------


@dataclass
class StockPx:
    key: str
    symbol: str
    di: list[int]
    o: list[float]
    c: list[float]
    ao: list[float]
    ac: list[float]
    v: list[float]

    def at(self, day_i: int) -> int | None:
        k = bisect.bisect_left(self.di, day_i)
        return k if k < len(self.di) and self.di[k] == day_i else None

    def last_on_or_before(self, day_i: int) -> int | None:
        k = bisect.bisect_right(self.di, day_i) - 1
        return k if k >= 0 else None


RENAME_TABLE = Path(__file__).resolve().parent / "data" / "nse_symbolchange_2026-12-22.csv"
STITCH_GAP_DAYS = 15


def load_renames(path: Path = RENAME_TABLE) -> list[tuple[str, str, date]]:
    """NSE ``symbolchange.csv``: (old symbol, new symbol, effective date)."""
    import csv as _csv

    out: list[tuple[str, str, date]] = []
    with path.open(encoding="latin-1", newline="") as fh:
        rd = _csv.reader(fh)
        next(rd, None)
        for row in rd:
            if len(row) < 4:
                continue
            try:
                eff = datetime.strptime(row[3].strip(), "%d-%b-%Y").date()
            except ValueError:
                continue
            old, new = row[1].strip().upper(), row[2].strip().upper()
            if old and new and old != new:
                out.append((old, new, eff))
    return out


def stitch_runs(
    runs: dict[tuple[str, str], tuple[date, date]],
    renames: list[tuple[str, str, date]] = (),
    gap_days: int = STITCH_GAP_DAYS,
) -> dict[tuple[str, str], str]:
    """Join (symbol, ISIN) runs into instruments; map each run to its instrument key.

    Runs are one instrument when they share a non-empty ISIN; when the same symbol continues
    1..``gap_days`` calendar days after the earlier run ends; or when a rename OLD -> NEW on day
    E has an OLD run ending and a NEW run starting within E +/- ``gap_days``, NEW after OLD.
    The key is the instrument's latest non-empty ISIN, else ``SYM:<latest symbol>``.
    (Pre-registered in docs/research/smv1-tsr1-prereg-2026-12-22.md.)
    """
    keys = list(runs)
    parent = list(range(len(keys)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_isin: dict[str, int] = {}
    by_symbol: dict[str, list[int]] = defaultdict(list)
    for i, (sym, isin) in enumerate(keys):
        if isin:
            if isin in by_isin:
                union(by_isin[isin], i)
            else:
                by_isin[isin] = i
        by_symbol[sym].append(i)
    for idxs in by_symbol.values():
        idxs.sort(key=lambda i: runs[keys[i]][0])
        for a, b in zip(idxs, idxs[1:], strict=False):
            gap = (runs[keys[b]][0] - runs[keys[a]][1]).days
            if 0 < gap <= gap_days:
                union(a, b)
    for old, new, eff in renames:
        olds = [i for i in by_symbol.get(old, ()) if abs((runs[keys[i]][1] - eff).days) <= gap_days]
        news = [i for i in by_symbol.get(new, ()) if abs((runs[keys[i]][0] - eff).days) <= gap_days]
        for a in olds:
            for b in news:
                if runs[keys[b]][0] > runs[keys[a]][1]:
                    union(a, b)
    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(len(keys)):
        groups[find(i)].append(i)
    out: dict[tuple[str, str], str] = {}
    for members in groups.values():
        latest = sorted(members, key=lambda i: runs[keys[i]][1])
        named = [i for i in latest if keys[i][1]]
        name = keys[named[-1]][1] if named else f"SYM:{keys[latest[-1]][0]}"
        for i in members:
            out[keys[i]] = name
    return out


def stitch_rows(rows: list, renames: list[tuple[str, str, date]]) -> tuple[list, int]:
    """Re-key bhavcopy rows ``(day, sym, isin, o, h, l, c, prevclose, value)`` to stitched instruments.

    Returns ``(rows, joined)``: rows with the instrument key in the ISIN slot (one row per day
    and instrument, the larger traded value kept), and how many runs were joined into others.
    """
    spans: dict[tuple[str, str], list[str]] = {}
    for r in rows:
        k = (r[1], r[2] or "")
        span = spans.get(k)
        if span is None:
            spans[k] = [r[0], r[0]]
        else:
            if r[0] < span[0]:
                span[0] = r[0]
            if r[0] > span[1]:
                span[1] = r[0]
    runs = {k: (date.fromisoformat(v[0]), date.fromisoformat(v[1])) for k, v in spans.items()}
    mapping = stitch_runs(runs, renames)
    joined = len(runs) - len(set(mapping.values()))
    best: dict[tuple[str, str], tuple] = {}
    for r in rows:
        key = mapping[(r[1], r[2] or "")]
        row = (r[0], r[1], key, *r[3:])
        seen = best.get((r[0], key))
        if seen is None or (row[8] or 0) > (seen[8] or 0):
            best[(r[0], key)] = row
    return sorted(best.values(), key=lambda x: (x[0], x[2])), joined


def load_19y_market(
    engine: DuckDBResearchEngine,
    end_date: date,
    *,
    stitch: bool = True,
    renames_path: Path = RENAME_TABLE,
) -> tuple[list[date], dict[str, StockPx]]:
    """Load survivorship-free NSE EQ bhavcopy strictly up to ``end_date``.

    ``stitch=True`` (default since 22 Dec 2026) joins each share's history across the
    22 Jun 2011 ISIN start, ISIN changes and NSE symbol renames (``stitch_runs``).
    ``stitch=False`` is the old ``isin or symbol`` keying, kept only to reproduce old results.
    """
    rows = engine.query_bhavcopy("2008-01-01", end_date.isoformat(), series="EQ", dataset_name="nse-bhavcopy-19y")
    if stitch:
        rows, joined = stitch_rows(rows, load_renames(renames_path))
        print(f"  -> instrument stitching: {joined} (symbol, ISIN) runs joined into longer histories")
    dates: list[date] = []
    date_to_di: dict[date, int] = {}
    raw: dict[str, list[tuple[int, str, float, float, float, float]]] = defaultdict(list)

    for day_s, sym, isin, o, _h, _lo, c, pv, val in rows:
        d = date.fromisoformat(day_s)
        if d > end_date:
            continue
        di = date_to_di.get(d)
        if di is None:
            di = len(dates)
            date_to_di[d] = di
            dates.append(d)
        key = isin if isin else sym
        raw[key].append((di, sym, float(o), float(c), float(pv), float(val)))

    out: dict[str, StockPx] = {}
    for key, recs in raw.items():
        recs.sort(key=lambda x: x[0])
        n = len(recs)
        if n < 20:
            continue
        dis = [r[0] for r in recs]
        os_ = [r[2] for r in recs]
        cs = [r[3] for r in recs]
        pvs = [r[4] for r in recs]
        vs = [r[5] for r in recs]
        latest_sym = recs[-1][1]

        # Back-adjust using NSE exchange prevclose + gap anomaly guard
        f = [1.0] * n
        for i in range(1, n):
            if cs[i - 1] <= 0:
                continue
            if pvs[i] > 0 and abs(pvs[i] / cs[i - 1] - 1.0) > 0.005:
                f[i] = pvs[i] / cs[i - 1]
            else:
                g = os_[i] / cs[i - 1]
                if g < CA_LO or g > CA_HI:
                    f[i] = g
        mult = [1.0] * n
        acc = 1.0
        for i in range(n - 1, -1, -1):
            mult[i] = acc
            acc *= f[i]
        ao = [a * b for a, b in zip(os_, mult, strict=True)]
        ac = [a * b for a, b in zip(cs, mult, strict=True)]
        out[key] = StockPx(key=key, symbol=latest_sym, di=dis, o=os_, c=cs, ao=ao, ac=ac, v=vs)

    assert dates and dates[-1] <= end_date
    return dates, out


def load_nifty_19y(
    nifty_json_path: Path,
    engine: DuckDBResearchEngine,
    data_dir: Path,
    end_date: date,
) -> tuple[dict[date, tuple[float, float]], dict[date, bool]]:
    """NIFTY 50 daily (open, close) and above-SMA200 flag from 2008-01-01 through ``end_date``."""
    by_day: dict[date, tuple[float, float]] = {}
    if nifty_json_path.is_file():
        for row in json.loads(nifty_json_path.read_text(encoding="utf-8")):
            d = date.fromisoformat(row[0])
            if d <= end_date:
                by_day[d] = (float(row[1]), float(row[4]))
    if end_date > date(2025, 6, 30):
        # Extend through Nov 2026 from Parquet nifty200-1m-2022 + liquid tail
        import csv as _csv
        import gzip as _gzip

        for ds in ("nifty200-1m-2022", "watchlist33-1m-2022"):
            if (engine.root / ds / "manifest.json").is_file():
                for day_s, o, _h, _l, c, _v in engine.query_daily_from_minute(
                    ds, "NSE_INDEX|Nifty 50", "2025-07-01", end_date.isoformat()
                ):
                    by_day[date.fromisoformat(day_s)] = (float(o), float(c))
                break
        liq_nifty = data_dir / "liquid-nse-1m-2023" / "NSE_INDEX_Nifty_50"
        if liq_nifty.is_dir():
            for gz in sorted(liq_nifty.glob("2026-11*.csv.gz")):
                per_day: dict[date, list[tuple[str, float, float]]] = defaultdict(list)
                with _gzip.open(gz, "rt", encoding="utf-8", newline="") as fh:
                    rd = _csv.reader(fh)
                    next(rd, None)
                    for row in rd:
                        if len(row) >= 5:
                            d = date.fromisoformat(row[0][:10])
                            if d <= end_date:
                                per_day[d].append((row[0], float(row[1]), float(row[4])))
                for d, items in per_day.items():
                    if d not in by_day and items:
                        items.sort(key=lambda x: x[0])
                        by_day[d] = (items[0][1], items[-1][2])

    ordered = sorted(by_day.items())
    closes = [c for _d, (_o, c) in ordered]
    above200: dict[date, bool] = {}
    for i, (d, (_o, c)) in enumerate(ordered):
        if i >= 199:
            sma200 = sum(closes[i - 199 : i + 1]) / 200.0
            above200[d] = c > sma200
        else:
            above200[d] = True
    return by_day, above200


@dataclass
class StockFactor:
    key: str
    symbol: str
    sector: str
    mom_12_1: float
    vol_252: float
    sharpe_mom: float
    ret_126: float
    ret_63: float
    above_sma100: bool
    above_sma200: bool
    liq_rank: int


def compute_monthly_universe(t: int, px: dict[str, StockPx]) -> tuple[dict[str, StockFactor], float]:
    """PIT Top-200 universe and market breadth (% above SMA200) on day index ``t``."""
    cands: list[tuple[float, str, StockPx, int]] = []
    for key, p in px.items():
        i = p.at(t)
        if i is None or i < 252 or p.c[i] < 20.0:
            continue
        # At least 230 own sessions in the trailing 252 market days
        if i - bisect.bisect_left(p.di, t - 251) + 1 < 230:
            continue
        vals = sorted(p.v[i - 125 : i + 1])
        med = vals[len(vals) // 2] if len(vals) % 2 == 1 else 0.5 * (vals[len(vals) // 2 - 1] + vals[len(vals) // 2])
        if med <= 0:
            continue
        cands.append((med, key, p, i))

    cands.sort(key=lambda x: (-x[0], x[1]))
    top200 = cands[:200]
    factors: dict[str, StockFactor] = {}
    above200_cnt = 0

    for rank, (_med, key, p, i) in enumerate(top200, start=1):
        ac = p.ac
        if ac[i - 252] <= 0 or ac[i - 126] <= 0 or ac[i - 63] <= 0:
            continue
        mom_12_1 = ac[i - 21] / ac[i - 252] - 1.0
        rets = [ac[k] / ac[k - 1] - 1.0 for k in range(i - 251, i + 1) if ac[k - 1] > 0]
        if len(rets) < 200:
            continue
        mu = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - mu) ** 2 for r in rets) / (len(rets) - 1)) * math.sqrt(252.0)
        if vol <= 1e-4:
            continue
        sharpe_mom = mom_12_1 / vol
        ret_126 = ac[i] / ac[i - 126] - 1.0
        ret_63 = ac[i] / ac[i - 63] - 1.0
        sma100 = sum(ac[i - 99 : i + 1]) / 100.0
        sma200 = sum(ac[i - 199 : i + 1]) / 200.0
        ab200 = ac[i] > sma200
        if ab200:
            above200_cnt += 1
        sec = SECTORS.get(p.symbol.upper(), f"UNMAPPED_{p.symbol.upper()}")
        factors[key] = StockFactor(
            key=key,
            symbol=p.symbol,
            sector=sec,
            mom_12_1=mom_12_1,
            vol_252=vol,
            sharpe_mom=sharpe_mom,
            ret_126=ret_126,
            ret_63=ret_63,
            above_sma100=ac[i] > sma100,
            above_sma200=ab200,
            liq_rank=rank,
        )

    breadth = above200_cnt / max(1, len(factors))
    return factors, breadth


def _pct_rank(vals: dict[str, float]) -> dict[str, float]:
    order = sorted(vals, key=lambda k: (vals[k], k))
    n = max(1, len(order) - 1)
    return {k: i / n for i, k in enumerate(order)}


def select_portfolio_targets(
    variant: str,
    uni: dict[str, StockFactor],
    nifty_above_200: bool,
    breadth: float,
) -> tuple[list[str], set[str], float, int]:
    """Return ``(buy_priority_keys, keep_keys, equity_allocation_fraction, n_hold)``."""
    if not uni:
        return [], set(), 0.0, 20

    if variant == "P1_MOM20_BASE":
        ordered = sorted(uni, key=lambda k: (-uni[k].mom_12_1, uni[k].symbol))
        return ordered[:20], set(ordered[:40]), 1.0, 20

    if variant == "P2_MOMLV20_BASE":
        rm = _pct_rank({k: f.mom_12_1 for k, f in uni.items()})
        rv = _pct_rank({k: -f.vol_252 for k, f in uni.items()})
        ordered = sorted(uni, key=lambda k: (-(rm[k] + rv[k]), uni[k].symbol))
        return ordered[:20], set(ordered[:40]), 1.0, 20

    if variant == "P3_SHARPE_MOM_SECCAP20":
        ordered = sorted(uni, key=lambda k: (-uni[k].sharpe_mom, uni[k].symbol))
        picked: list[str] = []
        sec_counts: dict[str, int] = defaultdict(int)
        for k in ordered:
            sec = uni[k].sector
            cap = 4 if not sec.startswith("UNMAPPED_") else 1
            if sec_counts[sec] < cap:
                picked.append(k)
                sec_counts[sec] += 1
            if len(picked) >= 20:
                break
        return picked, set(ordered[:40]), 1.0, 20

    if variant == "P4_DUAL_SHARPE_MOM20":
        ordered = sorted(uni, key=lambda k: (-uni[k].sharpe_mom, uni[k].symbol))
        if not nifty_above_200 and breadth < 0.35:
            return [], set(), 0.0, 20  # 100% defensive LIQUIDBEES
        if not nifty_above_200:
            # 50% top-10 risk-adjusted low-vol leaders + 50% LIQUIDBEES
            rm = _pct_rank({k: f.sharpe_mom for k, f in uni.items()})
            rv = _pct_rank({k: -f.vol_252 for k, f in uni.items()})
            def_ord = sorted(uni, key=lambda k: (-(rm[k] + rv[k]), uni[k].symbol))
            picked = []
            sec_counts = defaultdict(int)
            for k in def_ord:
                sec = uni[k].sector
                cap = 2 if not sec.startswith("UNMAPPED_") else 1
                if sec_counts[sec] < cap:
                    picked.append(k)
                    sec_counts[sec] += 1
                if len(picked) >= 10:
                    break
            return picked, set(def_ord[:25]), 0.50, 10
        picked = []
        sec_counts = defaultdict(int)
        for k in ordered:
            sec = uni[k].sector
            cap = 4 if not sec.startswith("UNMAPPED_") else 1
            if sec_counts[sec] < cap:
                picked.append(k)
                sec_counts[sec] += 1
            if len(picked) >= 20:
                break
        return picked, set(ordered[:40]), 1.0, 20

    if variant == "P5_SECTOR_ROTATION_15":
        by_sec: dict[str, list[StockFactor]] = defaultdict(list)
        for f in uni.values():
            if not f.sector.startswith("UNMAPPED_"):
                by_sec[f.sector].append(f)
        sec_scores: list[tuple[float, str]] = []
        for sec, members in by_sec.items():
            if len(members) < 3:
                continue
            ab = sum(1 for m in members if m.above_sma100) / len(members)
            if ab < 0.50:
                continue
            comp = sum(0.5 * m.ret_126 + 0.5 * m.ret_63 for m in members) / len(members)
            sec_scores.append((comp, sec))
        sec_scores.sort(key=lambda x: (-x[0], x[1]))
        picked = []
        keep: set[str] = set()
        for _sc, sec in sec_scores[:5]:
            ranked = sorted(by_sec[sec], key=lambda m: (-m.sharpe_mom, m.symbol))
            picked.extend(m.key for m in ranked[:3])
            keep.update(m.key for m in ranked[:5])
        return picked[:15], keep, 1.0, 15

    if variant == "P6_COMPACT_SHARPE_MOM10":
        ordered = sorted(uni, key=lambda k: (-uni[k].sharpe_mom, uni[k].symbol))
        picked = []
        sec_counts = defaultdict(int)
        for k in ordered:
            sec = uni[k].sector
            cap = 2 if not sec.startswith("UNMAPPED_") else 1
            if sec_counts[sec] < cap:
                picked.append(k)
                sec_counts[sec] += 1
            if len(picked) >= 10:
                break
        return picked, set(ordered[:25]), 1.0, 10

    if variant == "P7_COMPACT_MOMLV12":
        rm = _pct_rank({k: f.sharpe_mom for k, f in uni.items()})
        rv = _pct_rank({k: -f.vol_252 for k, f in uni.items()})
        ordered = sorted(uni, key=lambda k: (-(rm[k] + rv[k]), uni[k].symbol))
        picked = []
        sec_counts = defaultdict(int)
        for k in ordered:
            sec = uni[k].sector
            cap = 2 if not sec.startswith("UNMAPPED_") else 1
            if sec_counts[sec] < cap:
                picked.append(k)
                sec_counts[sec] += 1
            if len(picked) >= 12:
                break
        return picked, set(ordered[:25]), 1.0, 12

    raise ValueError(f"Unknown variant {variant}")


@dataclass
class Lot:
    units: float
    basis: float
    bought: date


@dataclass
class PortfolioBook:
    cash: float
    liquidbees: float = 0.0
    lots: dict[str, list[Lot]] = field(default_factory=dict)
    realized: dict[int, list[float]] = field(default_factory=dict)
    total_fees: float = 0.0
    total_tax: float = 0.0
    total_sold: float = 0.0

    def sell_all(self, key: str, adj_px: float, when: date, cost_mult: float) -> None:
        lots = self.lots.pop(key, [])
        if not lots:
            return
        units = sum(lt.units for lt in lots)
        gross = units * adj_px * (1.0 - SLIP_DELIVERY * cost_mult)
        if gross <= 0:
            return
        ch = delivery_leg_charges(gross, is_buy=False) * cost_mult
        proceeds = gross - ch
        self.cash += proceeds
        self.total_fees += ch
        self.total_sold += gross
        year = fy_of(when)
        bucket = self.realized.setdefault(year, [0.0, 0.0])
        for lt in lots:
            share = proceeds * (lt.units / units)
            gain = share - lt.basis
            if (when - lt.bought).days <= 365:
                bucket[0] += gain
            else:
                bucket[1] += gain

    def sell_fraction(self, key: str, frac: float, adj_px: float, when: date, cost_mult: float) -> None:
        if frac >= 0.99:
            self.sell_all(key, adj_px, when, cost_mult)
            return
        lots = self.lots.get(key, [])
        if not lots or frac <= 0:
            return
        total_u = sum(lt.units for lt in lots)
        to_sell = total_u * frac
        gross = to_sell * adj_px * (1.0 - SLIP_DELIVERY * cost_mult)
        ch = delivery_leg_charges(gross, is_buy=False) * cost_mult
        if gross <= ch:
            return
        proceeds = gross - ch
        self.cash += proceeds
        self.total_fees += ch
        self.total_sold += gross
        year = fy_of(when)
        bucket = self.realized.setdefault(year, [0.0, 0.0])
        rem = to_sell
        new_lots: list[Lot] = []
        for lt in lots:
            if rem <= 1e-9:
                new_lots.append(lt)
                continue
            take = min(lt.units, rem)
            rem -= take
            basis_part = lt.basis * (take / lt.units)
            share = proceeds * (take / to_sell)
            gain = share - basis_part
            if (when - lt.bought).days <= 365:
                bucket[0] += gain
            else:
                bucket[1] += gain
            if lt.units - take > 1e-9:
                new_lots.append(Lot(lt.units - take, lt.basis - basis_part, lt.bought))
        if new_lots:
            self.lots[key] = new_lots
        else:
            self.lots.pop(key, None)

    def buy(self, key: str, budget: float, raw_open: float, adj_open: float, when: date, cost_mult: float) -> None:
        if budget <= 0 or raw_open <= 0 or adj_open <= 0:
            return
        fill_raw = raw_open * (1.0 + SLIP_DELIVERY * cost_mult)
        est_ch = delivery_leg_charges(budget, is_buy=True) * cost_mult
        shares = int((budget - est_ch) // fill_raw)
        if shares <= 0:
            return
        gross = shares * fill_raw
        ch = delivery_leg_charges(gross, is_buy=True) * cost_mult
        total = gross + ch
        if total > self.cash:
            shares = int((self.cash - est_ch) // fill_raw)
            if shares <= 0:
                return
            gross = shares * fill_raw
            ch = delivery_leg_charges(gross, is_buy=True) * cost_mult
            total = gross + ch
            if total > self.cash:
                return
        self.cash -= total
        self.total_fees += ch
        adj_units = gross / (adj_open * (1.0 + SLIP_DELIVERY * cost_mult))
        self.lots.setdefault(key, []).append(Lot(adj_units, total, when))

    def nav(self, day_i: int, px: dict[str, StockPx]) -> float:
        eq = 0.0
        for key, lots in self.lots.items():
            p = px.get(key)
            if p is None:
                continue
            k = p.last_on_or_before(day_i)
            if k is not None:
                eq += sum(lt.units for lt in lots) * p.ac[k]
        return self.cash + self.liquidbees + eq


def simulate_portfolio_variant(
    variant: str,
    dates: list[date],
    px: dict[str, StockPx],
    nifty_by_day: dict[date, tuple[float, float]],
    nifty_above200: dict[date, bool],
    monthly_universes: dict[int, tuple[dict[str, StockFactor], float]],
    rebalance_pairs: list[tuple[int, int]],  # (signal_day_i, exec_day_i)
    *,
    start_date: date,
    end_date: date,
    initial_capital: float = 500_000.0,
    monthly_sip: float = 0.0,
    cost_mult: float = 1.0,
) -> dict[str, Any]:
    use_liquidbees = variant == "P4_DUAL_SHARPE_MOM20"
    book = PortfolioBook(cash=initial_capital)
    active_pairs = [(sig_i, ex_i) for sig_i, ex_i in rebalance_pairs if start_date <= dates[ex_i] <= end_date]
    if not active_pairs:
        return {"months": 0}

    monthly_dates: list[date] = []
    monthly_rets: list[float] = []
    nifty_monthly_rets: list[float] = []
    excess_monthly_rets: list[float] = []
    nav_series: list[tuple[date, float]] = []

    # True mutual-fund unit-NAV accounting: fees, slippage, and April FIFO tax all flow
    # directly into monthly_rets; fund_units only change on external monthly_sip inflows!
    fund_units = 1.0
    prev_unit_nav = initial_capital
    prev_nifty = None
    last_fy_taxed: int | None = None
    prev_exec_date: date | None = None
    total_contributed = initial_capital

    nifty_days = sorted(nifty_by_day)

    def _nifty_close_le(target: date) -> float:
        if target in nifty_by_day:
            return nifty_by_day[target][1]
        idx = bisect.bisect_right(nifty_days, target) - 1
        if idx >= 0 and (target - nifty_days[idx]).days <= 7:
            return nifty_by_day[nifty_days[idx]][1]
        return 0.0

    for sig_i, ex_i in active_pairs:
        sig_d = dates[sig_i]
        ex_d = dates[ex_i]

        # Accrue safe-harbor LIQUIDBEES yield over elapsed calendar days
        if use_liquidbees and book.liquidbees > 0 and prev_exec_date is not None:
            days_elapsed = max(0, (ex_d - prev_exec_date).days)
            book.liquidbees *= (1.0 + LIQUIDBEES_ANNUAL_YIELD * (days_elapsed / 365.0))

        # Record true after-fee, after-tax monthly return BEFORE any new external SIP inflow
        curr_nav_pre = book.nav(sig_i, px)
        n_close = _nifty_close_le(sig_d)
        if prev_exec_date is not None and prev_unit_nav > 0 and prev_nifty and n_close > 0:
            unit_nav_now = curr_nav_pre / fund_units
            p_ret = unit_nav_now / prev_unit_nav - 1.0
            n_ret = n_close / prev_nifty - 1.0
            monthly_dates.append(sig_d)
            monthly_rets.append(p_ret)
            nifty_monthly_rets.append(n_ret)
            excess_monthly_rets.append(p_ret - n_ret)
            nav_series.append((sig_d, curr_nav_pre))
            prev_unit_nav = unit_nav_now
        elif prev_exec_date is None and n_close > 0:
            prev_nifty = n_close

        # Pay prior FY tax in April (reduces NAV per unit — never changes fund_units!)
        curr_fy = fy_of(ex_d)
        if last_fy_taxed is not None and curr_fy > last_fy_taxed:
            st, lt = book.realized.pop(last_fy_taxed, [0.0, 0.0])
            tax_due = fy_tax(st, lt)
            if tax_due > 0:
                book.total_tax += tax_due
                if book.cash < tax_due and book.liquidbees > 0:
                    pull = min(book.liquidbees, tax_due - book.cash)
                    book.liquidbees -= pull
                    book.cash += pull * (1.0 - LIQUIDBEES_SWITCH_COST * cost_mult)
                book.cash -= tax_due
        last_fy_taxed = curr_fy

        # Optional external monthly SIP contribution (issues new fund_units at pre-SIP NAV)
        if monthly_sip > 0 and prev_exec_date is not None:
            nav_before_sip = max(1.0, book.nav(sig_i, px))
            unit_px_sip = nav_before_sip / fund_units
            book.cash += monthly_sip
            fund_units += monthly_sip / unit_px_sip
            total_contributed += monthly_sip

        uni, breadth = monthly_universes.get(sig_i, ({}, 0.5))
        n_ab200 = nifty_above200.get(sig_d, True)
        buy_list, keep_set, eq_alloc, n_hold = select_portfolio_targets(variant, uni, n_ab200, breadth)

        # 1. Sell holdings that left keep_set or left universe
        for key in list(book.lots):
            if eq_alloc == 0.0 or key not in keep_set or key not in uni:
                p = px.get(key)
                if p is None:
                    continue
                k_ex = p.at(ex_i)
                if k_ex is not None:
                    book.sell_all(key, p.ao[k_ex], ex_d, cost_mult)
                else:
                    k_last = p.last_on_or_before(sig_i)
                    if k_last is not None:
                        book.sell_all(key, p.ac[k_last], ex_d, cost_mult)

        # 1b. Self-funding April tax cover: if cash is still negative after sells, trim equity pro-rata
        if book.cash < 0 and book.lots:
            eq_val_open = 0.0
            for key, lots in book.lots.items():
                p = px.get(key)
                k_ex = p.at(ex_i) if p else None
                if p and k_ex is not None:
                    eq_val_open += sum(lt.units for lt in lots) * p.ao[k_ex]
            if eq_val_open > 0:
                shortfall = (-book.cash) * 1.03  # small buffer for sell charges
                frac = min(1.0, shortfall / eq_val_open)
                for key in list(book.lots):
                    p = px.get(key)
                    k_ex = p.at(ex_i) if p else None
                    if p and k_ex is not None:
                        book.sell_fraction(key, frac, p.ao[k_ex], ex_d, cost_mult)

        # 2. If defensive partial equity (e.g. 50% in P4), trim excess equity into LIQUIDBEES
        total_val = book.nav(sig_i, px)
        target_eq_total = max(0.0, total_val * eq_alloc)
        if eq_alloc == 0.0 and use_liquidbees:
            if book.cash > 0:
                book.liquidbees += book.cash * (1.0 - LIQUIDBEES_SWITCH_COST * cost_mult)
                book.cash = 0.0
        else:
            # Redeem LIQUIDBEES if we need cash for equity allocation
            curr_eq_val = total_val - book.cash - book.liquidbees
            if use_liquidbees and eq_alloc < 1.0 and curr_eq_val > target_eq_total * 1.05:
                trim_frac = (curr_eq_val - target_eq_total) / curr_eq_val
                for key in list(book.lots):
                    p = px.get(key)
                    k_ex = p.at(ex_i) if p else None
                    if p and k_ex is not None:
                        book.sell_fraction(key, trim_frac, p.ao[k_ex], ex_d, cost_mult)
            if use_liquidbees and book.liquidbees > 0 and curr_eq_val + book.cash < target_eq_total:
                need = min(book.liquidbees, target_eq_total - (curr_eq_val + book.cash))
                book.liquidbees -= need
                book.cash += need * (1.0 - LIQUIDBEES_SWITCH_COST * cost_mult)

            # 3. Buy new entrants from buy_list up to n_hold
            target_slot = target_eq_total / max(1, n_hold)
            for key in buy_list:
                if len(book.lots) >= n_hold:
                    break
                if key in book.lots:
                    continue
                p = px.get(key)
                k_ex = p.at(ex_i) if p else None
                if p is not None and k_ex is not None:
                    spend = min(target_slot, book.cash)
                    if spend > 0:
                        book.buy(key, spend, p.o[k_ex], p.ao[k_ex], ex_d, cost_mult)

            # 4. Top-up underweight holdings (and park defensive remainder in LIQUIDBEES for P4)
            avail_eq_cash = max(0.0, book.cash - (total_val * (1.0 - eq_alloc) - book.liquidbees)) if use_liquidbees else book.cash
            if avail_eq_cash > 100.0 and book.lots:
                held_vals = []
                for key, lots in book.lots.items():
                    p = px.get(key)
                    k_ex = p.at(ex_i) if p else None
                    if p and k_ex is not None:
                        held_vals.append((sum(lt.units for lt in lots) * p.ao[k_ex], key, p, k_ex))
                held_vals.sort(key=lambda x: (x[0], x[1]))
                for val_h, key, p, k_ex in held_vals:
                    need = target_slot - val_h
                    if need > 100.0 and avail_eq_cash > 100.0:
                        spend = min(need, avail_eq_cash, book.cash)
                        before_c = book.cash
                        book.buy(key, spend, p.o[k_ex], p.ao[k_ex], ex_d, cost_mult)
                        avail_eq_cash -= (before_c - book.cash)

            if use_liquidbees and eq_alloc < 1.0 and book.cash > 100.0:
                book.liquidbees += book.cash * (1.0 - LIQUIDBEES_SWITCH_COST * cost_mult)
                book.cash = 0.0

        prev_nifty = n_close if n_close > 0 else prev_nifty
        prev_exec_date = ex_d

    # Final mark at period end
    end_i = max(i for i, d in enumerate(dates) if d <= end_date)
    end_d = dates[end_i]
    if use_liquidbees and book.liquidbees > 0 and prev_exec_date is not None:
        book.liquidbees *= (1.0 + LIQUIDBEES_ANNUAL_YIELD * (max(0, (end_d - prev_exec_date).days) / 365.0))
    final_nav = book.nav(end_i, px)
    end_nifty = _nifty_close_le(end_d)
    if prev_exec_date is not None and prev_unit_nav > 0 and prev_nifty and end_nifty > 0:
        unit_nav_end = final_nav / fund_units
        p_ret = unit_nav_end / prev_unit_nav - 1.0
        n_ret = end_nifty / prev_nifty - 1.0
        monthly_dates.append(end_d)
        monthly_rets.append(p_ret)
        nifty_monthly_rets.append(n_ret)
        excess_monthly_rets.append(p_ret - n_ret)
        nav_series.append((end_d, final_nav))

    # Compute time-weighted metrics from monthly returns
    def _tw_metrics(rets: list[float]) -> dict[str, Any]:
        if not rets:
            return {"cagr_pct": None, "sharpe": None, "max_dd_pct": None}
        eq = 1.0
        peak = 1.0
        mdd = 0.0
        for r in rets:
            eq *= (1.0 + r)
            peak = max(peak, eq)
            mdd = max(mdd, (peak - eq) / peak * 100.0)
        yrs = len(rets) / 12.0
        cagr = (eq ** (1.0 / yrs) - 1.0) * 100.0 if yrs > 0 and eq > 0 else -100.0
        mu = sum(rets) / len(rets)
        sd = math.sqrt(sum((r - mu) ** 2 for r in rets) / max(1, len(rets) - 1)) if len(rets) > 1 else 0.0
        sharpe = (mu / sd) * math.sqrt(12.0) if sd > 0 else 0.0
        down = [min(0.0, r) for r in rets]
        dd_sd = math.sqrt(sum(d * d for d in down) / len(down)) if down else 0.0
        sortino = (mu / dd_sd) * math.sqrt(12.0) if dd_sd > 0 else 0.0
        calmar = cagr / mdd if mdd > 0 else None
        return {
            "months": len(rets),
            "total_return_pct": round((eq - 1.0) * 100.0, 2),
            "cagr_pct": round(cagr, 2),
            "ann_vol_pct": round(sd * math.sqrt(12.0) * 100.0, 2),
            "sharpe": round(sharpe, 3),
            "sortino": round(sortino, 3),
            "max_dd_pct": round(mdd, 2),
            "calmar": round(calmar, 3) if calmar is not None else None,
        }

    port_m = _tw_metrics(monthly_rets)
    nifty_m = _tw_metrics(nifty_monthly_rets)
    subperiods = {}
    for y0, y1, label in ((2010, 2014, "2010-14"), (2015, 2019, "2015-19"), (2020, 2025, "2020-Jun25")):
        pr = [r for d, r in zip(monthly_dates, monthly_rets, strict=True) if y0 <= d.year <= y1]
        nr = [r for d, r in zip(monthly_dates, nifty_monthly_rets, strict=True) if y0 <= d.year <= y1]
        if pr:
            pm = _tw_metrics(pr)
            nm = _tw_metrics(nr)
            subperiods[label] = {
                "cagr_pct": pm["cagr_pct"],
                "nifty_cagr_pct": nm["cagr_pct"],
                "excess_cagr_pct": round((pm["cagr_pct"] or 0.0) - (nm["cagr_pct"] or 0.0), 2),
                "max_dd_pct": pm["max_dd_pct"],
                "sharpe": pm["sharpe"],
            }

    excess_ci = rstats.block_bootstrap_interval(
        [r * 100.0 for r in excess_monthly_rets], block_size=6, resamples=2000, seed=20261208
    )
    dsr_raw = rstats.deflated_sharpe(monthly_rets, trials=7)
    dsr_excess = rstats.deflated_sharpe(excess_monthly_rets, trials=7)

    return {
        "variant": variant,
        "initial_capital_rs": initial_capital,
        "monthly_sip_rs": monthly_sip,
        "total_contributed_rs": round(total_contributed, 2),
        "final_nav_rs": round(final_nav, 2),
        "total_fees_rs": round(book.total_fees, 2),
        "total_tax_rs": round(book.total_tax, 2),
        "portfolio": port_m,
        "nifty50": nifty_m,
        "excess_cagr_pct": round((port_m["cagr_pct"] or 0.0) - (nifty_m["cagr_pct"] or 0.0), 2),
        "subperiods": subperiods,
        "excess_monthly_block_ci95_pct": excess_ci,
        "deflated_sharpe_raw": dsr_raw,
        "deflated_sharpe_excess": dsr_excess,
        "_monthly_dates": [d.isoformat() for d in monthly_dates],
        "_monthly_rets": monthly_rets,
        "_excess_rets": excess_monthly_rets,
    }


def run_track1_portfolio_19y(
    engine: DuckDBResearchEngine,
    nifty_json_path: Path,
    data_dir: Path,
) -> dict[str, Any]:
    print("[TRACK 1] Loading 17.5-year selection market (2008-01-01..2025-06-30, holdout NOT loaded) ...")
    dates_sel, px_sel = load_19y_market(engine, SEL_END)
    nifty_sel, nifty_ab200_sel = load_nifty_19y(nifty_json_path, engine, data_dir, SEL_END)

    # Identify month-end rebalance pairs (signal on month end, execute on next trading day open)
    reb_sel = [(i, i + 1) for i in range(len(dates_sel) - 1) if dates_sel[i + 1].month != dates_sel[i].month]
    print(f"  -> Loaded {len(dates_sel)} sessions, {len(px_sel)} unique survivorship-free ISINs/symbols, {len(reb_sel)} month-ends")

    # Precompute PIT Top-200 universes once across all month-ends (shared by all 6 variants)
    monthly_unis_sel: dict[int, tuple[dict[str, StockFactor], float]] = {}
    for sig_i, ex_i in reb_sel:
        if dates_sel[ex_i] >= SEL_START:
            monthly_unis_sel[sig_i] = compute_monthly_universe(sig_i, px_sel)

    variants = (
        "P1_MOM20_BASE",
        "P2_MOMLV20_BASE",
        "P3_SHARPE_MOM_SECCAP20",
        "P4_DUAL_SHARPE_MOM20",
        "P6_COMPACT_SHARPE_MOM10",
        "P7_COMPACT_MOMLV12",
    )

    sel_results: dict[str, dict[str, Any]] = {}
    raw_ret_blocks: list[list[list[float]]] = []
    excess_ret_blocks: list[list[list[float]]] = []

    for v in variants:
        res_1x = simulate_portfolio_variant(
            v, dates_sel, px_sel, nifty_sel, nifty_ab200_sel, monthly_unis_sel, reb_sel,
            start_date=SEL_START, end_date=SEL_END, initial_capital=500_000.0, cost_mult=1.0,
        )
        res_15x = simulate_portfolio_variant(
            v, dates_sel, px_sel, nifty_sel, nifty_ab200_sel, monthly_unis_sel, reb_sel,
            start_date=SEL_START, end_date=SEL_END, initial_capital=500_000.0, cost_mult=1.5,
        )
        res_2x = simulate_portfolio_variant(
            v, dates_sel, px_sel, nifty_sel, nifty_ab200_sel, monthly_unis_sel, reb_sel,
            start_date=SEL_START, end_date=SEL_END, initial_capital=500_000.0, cost_mult=2.0,
        )
        # Capital scaling (Rs 50k lumpsum, Rs 50k + Rs 10k/mo SIP, Rs 2L lumpsum)
        cap_50k = simulate_portfolio_variant(
            v, dates_sel, px_sel, nifty_sel, nifty_ab200_sel, monthly_unis_sel, reb_sel,
            start_date=SEL_START, end_date=SEL_END, initial_capital=50_000.0, cost_mult=1.0,
        )
        cap_2l = simulate_portfolio_variant(
            v, dates_sel, px_sel, nifty_sel, nifty_ab200_sel, monthly_unis_sel, reb_sel,
            start_date=SEL_START, end_date=SEL_END, initial_capital=200_000.0, cost_mult=1.0,
        )
        cap_sip10k = simulate_portfolio_variant(
            v, dates_sel, px_sel, nifty_sel, nifty_ab200_sel, monthly_unis_sel, reb_sel,
            start_date=SEL_START, end_date=SEL_END, initial_capital=50_000.0, monthly_sip=10_000.0, cost_mult=1.0,
        )

        # Partition monthly returns into 10 equal chronological blocks for CPCV/PBO
        m_rets = res_1x["_monthly_rets"]
        e_rets = res_1x["_excess_rets"]
        n_m = len(m_rets)
        n_grp = 10
        blocks_r: list[list[float]] = [[] for _ in range(n_grp)]
        blocks_e: list[list[float]] = [[] for _ in range(n_grp)]
        for idx, (rr, er) in enumerate(zip(m_rets, e_rets, strict=True)):
            g = min(n_grp - 1, (idx * n_grp) // max(1, n_m))
            blocks_r[g].append(rr)
            blocks_e[g].append(er)
        raw_ret_blocks.append(blocks_r)
        excess_ret_blocks.append(blocks_e)

        sel_results[v] = {
            **{k: val for k, val in res_1x.items() if not k.startswith("_")},
            "cost_stress": {
                "cagr_1x_pct": res_1x["portfolio"]["cagr_pct"],
                "cagr_1_5x_pct": res_15x["portfolio"]["cagr_pct"],
                "cagr_2x_pct": res_2x["portfolio"]["cagr_pct"],
                "excess_cagr_2x_pct": res_2x["excess_cagr_pct"],
            },
            "capital_scaling": {
                "rs_50k_lumpsum": {
                    "cagr_pct": cap_50k["portfolio"]["cagr_pct"],
                    "excess_cagr_pct": cap_50k["excess_cagr_pct"],
                    "max_dd_pct": cap_50k["portfolio"]["max_dd_pct"],
                    "final_nav_rs": cap_50k["final_nav_rs"],
                    "total_fees_rs": cap_50k["total_fees_rs"],
                },
                "rs_50k_plus_10k_sip": {
                    "cagr_pct": cap_sip10k["portfolio"]["cagr_pct"],
                    "excess_cagr_pct": cap_sip10k["excess_cagr_pct"],
                    "total_contributed_rs": cap_sip10k["total_contributed_rs"],
                    "final_nav_rs": cap_sip10k["final_nav_rs"],
                    "total_fees_rs": cap_sip10k["total_fees_rs"],
                },
                "rs_2l_lumpsum": {
                    "cagr_pct": cap_2l["portfolio"]["cagr_pct"],
                    "excess_cagr_pct": cap_2l["excess_cagr_pct"],
                    "max_dd_pct": cap_2l["portfolio"]["max_dd_pct"],
                    "final_nav_rs": cap_2l["final_nav_rs"],
                },
                "rs_5l_lumpsum": {
                    "cagr_pct": res_1x["portfolio"]["cagr_pct"],
                    "excess_cagr_pct": res_1x["excess_cagr_pct"],
                    "max_dd_pct": res_1x["portfolio"]["max_dd_pct"],
                    "final_nav_rs": res_1x["final_nav_rs"],
                },
            },
        }
        print(
            f"  [SEL] {v:<24} CAGR={res_1x['portfolio']['cagr_pct']:>5.2f}% "
            f"(NIFTY {res_1x['nifty50']['cagr_pct']:>5.2f}%, exc={res_1x['excess_cagr_pct']:>+5.2f}%), "
            f"Sharpe={res_1x['portfolio']['sharpe']:.2f}, MaxDD={res_1x['portfolio']['max_dd_pct']:.1f}%, "
            f"Calmar={res_1x['portfolio']['calmar']}, 2xCAGR={res_2x['portfolio']['cagr_pct']:.2f}%, "
            f"50k_CAGR={cap_50k['portfolio']['cagr_pct']:.2f}%, DSR_raw={res_1x['deflated_sharpe_raw']['dsr']}, "
            f"DSR_exc={res_1x['deflated_sharpe_excess']['dsr']}"
        )

    cpcv_raw = rstats.combinatorial_purged_cv(raw_ret_blocks, n_test_groups=2, embargo_groups=1)
    cpcv_exc = rstats.combinatorial_purged_cv(excess_ret_blocks, n_test_groups=2, embargo_groups=1)
    print(f"  [CPCV] raw PBO={cpcv_raw.get('pbo')} | excess-vs-NIFTY PBO={cpcv_exc.get('pbo')}")

    # Check pre-registered selection gates per variant
    passing_variants: list[str] = []
    for v in variants:
        r = sel_results[v]
        pm = r["portfolio"]
        nm = r["nifty50"]
        fails: list[str] = []
        if (r["excess_cagr_pct"] or 0.0) < 3.0:
            fails.append(f"excess_cagr={r['excess_cagr_pct']}% < +3.0%")
        if (pm["sharpe"] or 0.0) <= (nm["sharpe"] or 0.0):
            fails.append(f"sharpe={pm['sharpe']} <= nifty={nm['sharpe']}")
        if (pm["max_dd_pct"] or 100.0) > 35.0:
            fails.append(f"max_dd={pm['max_dd_pct']}% > 35%")
        subs = r["subperiods"]
        beat_subs = sum(1 for s in subs.values() if (s["excess_cagr_pct"] or -1) > 0)
        pos_subs = sum(1 for s in subs.values() if (s["cagr_pct"] or -1) > 0)
        if beat_subs < 2 or pos_subs < 3:
            fails.append(f"subperiods beat={beat_subs}/3 pos={pos_subs}/3")
        if (r["cost_stress"]["excess_cagr_2x_pct"] or 0.0) < 2.0:
            fails.append(f"excess_cagr_2x={r['cost_stress']['excess_cagr_2x_pct']}% < +2.0%")
        if (r["deflated_sharpe_raw"].get("dsr") or 0.0) < 0.90:
            fails.append(f"dsr_raw={r['deflated_sharpe_raw'].get('dsr')} < 0.90")
        if cpcv_raw.get("available"):
            neg_pct = cpcv_raw.get("oos_pct_negative_sharpe")
            if neg_pct is None or neg_pct > 0.0:
                fails.append(f"cpcv_neg_oos_sharpe={neg_pct} > 0")
            pbo_val = cpcv_raw.get("pbo")
            if pbo_val is None or pbo_val >= 0.35:
                fails.append(f"cpcv_pbo={pbo_val} >= 0.35")
        if (r["capital_scaling"]["rs_50k_lumpsum"]["excess_cagr_pct"] or -1) <= 0:
            fails.append(f"rs_50k_excess={r['capital_scaling']['rs_50k_lumpsum']['excess_cagr_pct']}% <= 0")
        r["selection_passed"] = len(fails) == 0
        r["selection_fail_reasons"] = fails
        r["holdout_state"] = "sealed"
        r["holdout_result"] = None
        r["verdict"] = "FAIL"
        if r["selection_passed"]:
            passing_variants.append(v)

    # Open Sealed Holdout (2025-07-01..2026-11-30) ONCE ONLY for candidates passing ALL selection gates!
    if passing_variants:
        print(f"[TRACK 1 HOLDOUT] Opening sealed holdout (2025-07-01..2026-11-30) ONCE for {passing_variants} ...")
        dates_full, px_full = load_19y_market(engine, HO_END)
        nifty_full, nifty_ab200_full = load_nifty_19y(nifty_json_path, engine, data_dir, HO_END)
        reb_full = [(i, i + 1) for i in range(len(dates_full) - 1) if dates_full[i + 1].month != dates_full[i].month]
        monthly_unis_ho: dict[int, tuple[dict[str, StockFactor], float]] = {}
        for sig_i, ex_i in reb_full:
            if HO_START <= dates_full[ex_i] <= HO_END:
                monthly_unis_ho[sig_i] = compute_monthly_universe(sig_i, px_full)

        for v in passing_variants:
            ho_res = simulate_portfolio_variant(
                v, dates_full, px_full, nifty_full, nifty_ab200_full, monthly_unis_ho, reb_full,
                start_date=HO_START, end_date=HO_END, initial_capital=500_000.0, cost_mult=1.0,
            )
            ho_50k = simulate_portfolio_variant(
                v, dates_full, px_full, nifty_full, nifty_ab200_full, monthly_unis_ho, reb_full,
                start_date=HO_START, end_date=HO_END, initial_capital=50_000.0, cost_mult=1.0,
            )
            ho_clean = {k: val for k, val in ho_res.items() if not k.startswith("_")}
            ho_clean["rs_50k_lumpsum"] = {
                "total_return_pct": ho_50k["portfolio"]["total_return_pct"],
                "cagr_pct": ho_50k["portfolio"]["cagr_pct"],
                "excess_cagr_pct": ho_50k["excess_cagr_pct"],
                "max_dd_pct": ho_50k["portfolio"]["max_dd_pct"],
            }
            sel_results[v]["holdout_state"] = "spent"
            sel_results[v]["holdout_result"] = ho_clean
            ho_ret = ho_res["portfolio"]["total_return_pct"] or -100.0
            ho_exc = ho_res["excess_cagr_pct"] or -100.0
            ho_dd = ho_res["portfolio"]["max_dd_pct"] or 100.0
            if ho_exc > 0 and ho_ret > 0 and ho_dd <= 25.0:
                sel_results[v]["verdict"] = "PASS"
            elif ho_ret > 0:
                sel_results[v]["verdict"] = "CONSISTENT"
            else:
                sel_results[v]["verdict"] = "FAIL"
            print(
                f"  [HOLDOUT] {v:<24} Ret={ho_ret:>+6.2f}% (NIFTY {ho_res['nifty50']['total_return_pct']:>+6.2f}%), "
                f"CAGR={ho_res['portfolio']['cagr_pct']:>+5.2f}% (exc={ho_exc:>+5.2f}%), "
                f"MaxDD={ho_dd:.1f}%, 50k_Ret={ho_50k['portfolio']['total_return_pct']:>+6.2f}%, "
                f"verdict={sel_results[v]['verdict']}"
            )

    return {
        "track": "Track 1: 19-Year Survivorship-Free NSE Portfolio Strategies",
        "selection_period": f"{SEL_START}..{SEL_END}",
        "holdout_period": f"{HO_START}..{HO_END}",
        "cpcv_pbo_raw": cpcv_raw,
        "cpcv_pbo_excess": cpcv_exc,
        "passing_selection": passing_variants,
        "variants": sel_results,
    }


# ---------------------------------------------------------------------------
# TRACK 2: Wide-Stop (>= 1.5%) Cost-Filtered 1m Intraday Setups (2022-2026)
# ---------------------------------------------------------------------------


def run_track2_intraday_1m(engine: DuckDBResearchEngine) -> dict[str, Any]:
    """Run I1, I2, I3 wide-stop intraday candidates on nifty200-1m-2022 Parquet via DuckDB."""
    print("[TRACK 2] Scanning nifty200-1m-2022 Parquet (2022-04-01..2025-06-30, hardened 8 bps slippage, >=1.5% stop) ...")
    t0 = time.perf_counter()

    # Step 1: Aggregate daily OHLCV + first-15m volume + prior close + SMA50 strictly in DuckDB (<1s!)
    glob = (engine.root / "nifty200-1m-2022" / "year=*" / "month=*" / "bars.parquet").as_posix()
    daily_rows = engine._conn.execute(
        f"""
        WITH base AS (
            SELECT
                instrument_key,
                session_date,
                arg_min(open, "at") AS day_open,
                max(high) AS day_high,
                min(low) AS day_low,
                arg_max(close, "at") AS day_close,
                sum(volume) AS day_vol,
                sum(CASE WHEN substr("at", 12, 5) < '09:30' THEN volume ELSE 0 END) AS vol_15m
            FROM read_parquet('{glob}', hive_partitioning=true)
            WHERE session_date <= '2025-06-30'
            GROUP BY instrument_key, session_date
        ),
        enriched AS (
            SELECT
                instrument_key,
                session_date,
                day_open,
                day_close,
                vol_15m,
                lag(day_close, 1) OVER (PARTITION BY instrument_key ORDER BY session_date) AS prev_close,
                avg(day_close) OVER (PARTITION BY instrument_key ORDER BY session_date ROWS BETWEEN 50 PRECEDING AND 1 PRECEDING) AS prev_sma50,
                avg(vol_15m) OVER (PARTITION BY instrument_key ORDER BY session_date ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS avg_vol_15m,
                count(*) OVER (PARTITION BY instrument_key ORDER BY session_date ROWS BETWEEN 50 PRECEDING AND 1 PRECEDING) AS hist_days
            FROM base
        )
        SELECT instrument_key, session_date, day_open, prev_close, prev_sma50, vol_15m, avg_vol_15m
        FROM enriched
        WHERE session_date >= '2022-04-01'
          AND hist_days >= 50
          AND prev_close > 50.0
          AND avg_vol_15m > 0
        ORDER BY session_date, instrument_key
        """
    ).fetchall()

    # Filter candidate (instrument_key, session_date) pairs needing 1m replay in Python (fast!)
    i1_cands: dict[tuple[str, str], tuple[float, float]] = {}  # (inst, day) -> (prev_close, rvol15)
    i2_cands: dict[tuple[str, str], tuple[float, float]] = {}
    i3_pool_days: dict[str, list[tuple[str, float]]] = defaultdict(list)  # day -> [(inst, prev_close)]

    for inst, day_s, d_open, prev_c, prev_sma50, v15, avg_v15 in daily_rows:
        if inst.startswith("NSE_INDEX|"):
            continue
        gap = d_open / prev_c - 1.0
        rvol15 = v15 / avg_v15
        if -0.07 <= gap <= -0.02 and prev_c > prev_sma50 and rvol15 >= 2.0:
            i1_cands[(inst, day_s)] = (prev_c, rvol15)
        if rvol15 >= 2.0:
            i2_cands[(inst, day_s)] = (prev_c, rvol15)
        if prev_c > prev_sma50 and rvol15 >= 1.5:
            i3_pool_days[day_s].append((inst, prev_c))

    # Also build NIFTY 1m benchmark return by (session_date, HH:MM) for I3 RS calculation
    nifty_1m_rows = engine._conn.execute(
        f"""
        SELECT session_date, substr("at", 12, 5) AS hhmm, open, close
        FROM read_parquet('{glob}', hive_partitioning=true)
        WHERE instrument_key = 'NSE_INDEX|Nifty 50'
          AND session_date >= '2022-04-01' AND session_date <= '2025-06-30'
        ORDER BY "at"
        """
    ).fetchall()
    nifty_open_by_day: dict[str, float] = {}
    nifty_ret_at: dict[tuple[str, str], float] = {}
    for d_s, hhmm, op, cl in nifty_1m_rows:
        if d_s not in nifty_open_by_day:
            nifty_open_by_day[d_s] = float(op)
        nifty_ret_at[(d_s, hhmm)] = float(cl) / nifty_open_by_day[d_s] - 1.0

    # Collect union of (inst, day) pairs to load 1m bars via one DuckDB temp-table join!
    needed_pairs: set[tuple[str, str]] = set(i1_cands) | set(i2_cands)
    for d_s, items in i3_pool_days.items():
        for inst, _pc in items:
            needed_pairs.add((inst, d_s))
    print(
        f"  -> Pre-screened candidate instrument-sessions: I1={len(i1_cands)}, I2={len(i2_cands)}, "
        f"union={len(needed_pairs)} in {time.perf_counter()-t0:.2f}s"
    )

    engine._conn.execute("CREATE OR REPLACE TEMP TABLE p8_pairs (instrument_key VARCHAR, session_date VARCHAR)")
    engine._conn.executemany("INSERT INTO p8_pairs VALUES (?, ?)", list(needed_pairs))
    bar_rows = engine._conn.execute(
        f"""
        SELECT b.instrument_key, b.session_date, substr(b."at", 12, 5) AS hhmm,
               b.open, b.high, b.low, b.close, b.volume
        FROM read_parquet('{glob}', hive_partitioning=true) b
        INNER JOIN p8_pairs p
          ON b.instrument_key = p.instrument_key AND b.session_date = p.session_date
        ORDER BY b.instrument_key, b.session_date, b."at"
        """
    ).fetchall()
    engine._conn.execute("DROP TABLE p8_pairs")

    bars_by_pair: dict[tuple[str, str], list[tuple[str, float, float, float, float, int]]] = defaultdict(list)
    for inst, d_s, hhmm, o, h, lo, c, vol in bar_rows:
        bars_by_pair[(inst, d_s)].append((hhmm, float(o), float(h), float(lo), float(c), int(vol)))

    risk_rs = 250.0  # 0.5% of Rs 50,000 (tests viability even at Rs 50k!)

    @dataclass
    class IntradayTrade:
        session_date: date
        realized_r: Decimal
        gross_pnl: Decimal
        fees_total: Decimal
        risk_amount: Decimal

    def _sim_intraday_exit(
        bars: list[tuple[str, float, float, float, float, int]],
        start_k: int,
        side: int,
        entry_px: float,
        stop_px: float,
        target_px: float,
        day_s: str,
        slip_bps: float = 8.0,
    ) -> IntradayTrade | None:
        stop_dist = abs(entry_px - stop_px)
        if stop_dist <= 0 or entry_px <= 0:
            return None
        qty = int(risk_rs // stop_dist)
        if qty <= 0:
            return None
        actual_risk = qty * stop_dist
        exit_px = entry_px
        for hhmm, _o, h, lo, c, _v in bars[start_k:]:
            if hhmm >= "15:05":
                exit_px = c
                break
            if side > 0:
                if lo <= stop_px:
                    exit_px = stop_px
                    break
                if h >= target_px:
                    exit_px = target_px
                    break
            else:
                if h >= stop_px:
                    exit_px = stop_px
                    break
                if lo <= target_px:
                    exit_px = target_px
                    break
            exit_px = c
        gross = side * (exit_px - entry_px) * qty
        fees = intraday_round_trip_cost(entry_px * qty, exit_px * qty, slippage_bps=slip_bps)
        net = gross - fees
        return IntradayTrade(
            session_date=date.fromisoformat(day_s),
            realized_r=Decimal(f"{net / actual_risk:.6f}"),
            gross_pnl=Decimal(f"{gross:.4f}"),
            fees_total=Decimal(f"{fees:.4f}"),
            risk_amount=Decimal(f"{actual_risk:.4f}"),
        )

    i1_trades: list[IntradayTrade] = []
    i2_trades: list[IntradayTrade] = []
    i3_trades: list[IntradayTrade] = []
    ctrl_long_r: list[float] = []
    ctrl_short_r: list[float] = []
    rng = random.Random(20261208)

    for (inst, d_s), bars in sorted(bars_by_pair.items()):
        if len(bars) < 60:
            continue
        cum_pv = 0.0
        cum_v = 0.0
        ses_hi = -1e18
        ses_lo = 1e18
        i1_done = False
        i2_done = False
        i3_done = False
        prev_c_i1 = i1_cands.get((inst, d_s), (0.0, 0.0))[0]
        prev_c_i2 = i2_cands.get((inst, d_s), (0.0, 0.0))[0]
        day_open = bars[0][1]
        vol_hist: list[int] = []

        for k, (hhmm, o, h, lo, c, v) in enumerate(bars):
            tp = (h + lo + c) / 3.0
            cum_pv += tp * v
            cum_v += v
            vwap = cum_pv / cum_v if cum_v > 0 else c
            ses_hi = max(ses_hi, h)
            ses_lo = min(ses_lo, lo)
            avg_v20 = sum(vol_hist[-20:]) / len(vol_hist[-20:]) if len(vol_hist) >= 10 else 0.0
            vol_hist.append(v)

            if k + 1 >= len(bars) or hhmm >= "14:30":
                break

            # I1: Gap-down VWAP reclaim LONG (09:30..11:30), >=1.5% stop floor
            if (
                not i1_done
                and prev_c_i1 > 0
                and "09:30" <= hhmm <= "11:30"
                and c > vwap
                and c > o
                and k >= 1
                and bars[k - 1][4] <= vwap
            ):
                entry = bars[k + 1][1]
                stop = min(ses_lo, entry * (1.0 - 0.015))
                stop_pct = (entry - stop) / entry
                if 0.015 <= stop_pct <= 0.05:
                    tr = _sim_intraday_exit(bars, k + 1, 1, entry, stop, entry + 2.0 * (entry - stop), d_s)
                    if tr is not None:
                        i1_trades.append(tr)
                        i1_done = True

            # I2: Intraday opening surge >= +3% then VWAP breakdown SHORT (09:30..11:00), >=1.5% stop floor
            if (
                not i2_done
                and prev_c_i2 > 0
                and "09:30" <= hhmm <= "11:00"
                and (ses_hi / prev_c_i2 - 1.0) >= 0.03
                and c < vwap
                and c < o
                and k >= 1
                and bars[k - 1][4] >= vwap
            ):
                entry = bars[k + 1][1]
                stop = max(ses_hi, entry * (1.0 + 0.015))
                stop_pct = (stop - entry) / entry
                if 0.015 <= stop_pct <= 0.05:
                    tr = _sim_intraday_exit(bars, k + 1, -1, entry, stop, entry - 2.0 * (stop - entry), d_s)
                    if tr is not None:
                        i2_trades.append(tr)
                        i2_done = True

            # I3: Midday breakout (10:30..13:15) after tight 30m consolidation (<1%), RS >= +1%, >=1.5% stop floor
            if not i3_done and "10:30" <= hhmm <= "13:15" and k >= 45 and avg_v20 > 0:
                n_ret = nifty_ret_at.get((d_s, hhmm))
                if n_ret is not None and day_open > 0:
                    stock_ret = c / day_open - 1.0
                    prev30_hi = max(b[2] for b in bars[k - 30 : k])
                    prev30_lo = min(b[3] for b in bars[k - 30 : k])
                    morning_hi = max(b[2] for b in bars[:k])
                    tight = (prev30_hi - prev30_lo) / c < 0.010 if c > 0 else False
                    if (stock_ret - n_ret) >= 0.01 and c > vwap and tight and c > morning_hi and v >= 2.0 * avg_v20:
                        entry = bars[k + 1][1]
                        stop = min(prev30_lo, entry * (1.0 - 0.015))
                        stop_pct = (entry - stop) / entry
                        if 0.015 <= stop_pct <= 0.04:
                            tr = _sim_intraday_exit(bars, k + 1, 1, entry, stop, entry + 2.0 * (entry - stop), d_s)
                            if tr is not None:
                                i3_trades.append(tr)
                                i3_done = True

        # Matched random-entry control (1.5% stop, 2R target, 10:00 entry) on 5% sample of pairs
        if rng.random() < 0.05 and len(bars) > 60:
            ent = bars[45][1]
            tr_l = _sim_intraday_exit(bars, 45, 1, ent, ent * 0.985, ent * 1.03, d_s)
            tr_s = _sim_intraday_exit(bars, 45, -1, ent, ent * 1.015, ent * 0.97, d_s)
            if tr_l:
                ctrl_long_r.append(float(tr_l.realized_r))
            if tr_s:
                ctrl_short_r.append(float(tr_s.realized_r))

    ctrl_long = round(sum(ctrl_long_r) / len(ctrl_long_r), 4) if ctrl_long_r else None
    ctrl_short = round(sum(ctrl_short_r) / len(ctrl_short_r), 4) if ctrl_short_r else None

    def _eval_intraday(name: str, trades: list[IntradayTrade], ctrl_mean: float | None) -> dict[str, Any]:
        if not trades:
            return {"trades": 0, "verdict": "FAIL", "holdout_state": "sealed"}
        rs = [float(t.realized_r) for t in trades]
        gross_rs = [float(t.gross_pnl / t.risk_amount) for t in trades]
        base = rstats.summary(rs)
        bci = rstats.block_bootstrap_interval(rs, block_size=5, resamples=2000, seed=20261208)
        dsr = rstats.deflated_sharpe(rs, trials=3)
        cs = rstats.cost_sensitivity(trades)
        by_yr: dict[str, list[float]] = defaultdict(list)
        for t in trades:
            yr = "2022-23" if t.session_date.year <= 2023 else str(t.session_date.year)
            by_yr[yr].append(float(t.realized_r))
        yr_means = {k: round(sum(v) / len(v), 4) for k, v in sorted(by_yr.items())}
        pos_yrs = sum(1 for m in yr_means.values() if m > 0)

        fails: list[str] = []
        if len(trades) < 120:
            fails.append(f"trades={len(trades)} < 120")
        if (base["mean_r"] or -1) <= 0.05:
            fails.append(f"mean_r={base['mean_r']} <= +0.05")
        if (bci["low"] or -1) <= 0:
            fails.append(f"block_ci95_low={bci['low']} <= 0")
        if ctrl_mean is not None and (base["mean_r"] or -1) < ctrl_mean + 0.03:
            fails.append(f"edge_over_ctrl={(base['mean_r'] or 0)-ctrl_mean:.4f} < +0.03")
        if (cs["x1_5"] or -1) <= 0:
            fails.append(f"cost_1_5x={cs['x1_5']} <= 0")
        if (dsr.get("dsr") or 0) < 0.90:
            fails.append(f"dsr={dsr.get('dsr')} < 0.90")
        if pos_yrs < 2:
            fails.append(f"positive_years={pos_yrs} < 2")

        print(
            f"  [TRACK 2] {name:<28} trades={len(trades):>4}, gross_r={sum(gross_rs)/len(gross_rs):>+.4f}, "
            f"net_r(8bps)={base['mean_r']:>+.4f}, block_CI=[{bci['low']}, {bci['high']}], "
            f"1.5x={cs['x1_5']}, DSR={dsr.get('dsr')}, yrs={yr_means}, pass={len(fails)==0}"
        )
        return {
            **base,
            "gross_mean_r": round(sum(gross_rs) / len(gross_rs), 4),
            "cost_r": round((sum(gross_rs) / len(gross_rs)) - (base["mean_r"] or 0.0), 4),
            "block_bootstrap_ci95": bci,
            "deflated_sharpe": dsr,
            "cost_sensitivity": cs,
            "by_year_mean_r": yr_means,
            "control_mean_r": ctrl_mean,
            "selection_passed": len(fails) == 0,
            "selection_fail_reasons": fails,
            "holdout_state": "sealed",
            "verdict": "PROMISING" if len(fails) == 0 else "FAIL",
        }

    return {
        "track": "Track 2: Wide-Stop (>=1.5%) Cost-Filtered 1m Intraday (8 bps slippage)",
        "selection_period": "2022-04-01..2025-06-30",
        "holdout_period": "2025-07-01..2026-11-26",
        "random_control": {"long_1_5pct_stop": ctrl_long, "short_1_5pct_stop": ctrl_short},
        "candidates": {
            "I1_GAP_DOWN_VWAP_RECLAIM": _eval_intraday("I1_GAP_DOWN_VWAP_RECLAIM", i1_trades, ctrl_long),
            "I2_OPEN_SURGE_FADE_SHORT": _eval_intraday("I2_OPEN_SURGE_FADE_SHORT", i2_trades, ctrl_short),
            "I3_MIDDAY_HIGH_BREAKOUT": _eval_intraday("I3_MIDDAY_HIGH_BREAKOUT", i3_trades, ctrl_long),
        },
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("RESEARCH_DATA_DIR", "/app/research_data"))
    parser.add_argument("--parquet-dir", default=os.environ.get("RESEARCH_PARQUET_DIR", str(parquet_root())))
    parser.add_argument("--nifty-json", default="/app/research_events/NIFTY_day.json")
    parser.add_argument("--output", default="/app/parquet_lake/alpha_discovery_19y_results.json")
    parser.add_argument("--track1-only", action="store_true", help="Re-run Track 1 only and preserve existing Track 2")
    args = parser.parse_args()

    t0 = time.perf_counter()
    out_p = Path(args.output)
    prev_track2 = None
    if args.track1_only and out_p.is_file():
        try:
            prev_track2 = json.loads(out_p.read_text(encoding="utf-8")).get("track2_intraday_1m")
        except Exception:
            prev_track2 = None

    with DuckDBResearchEngine(Path(args.parquet_dir), memory_limit="5GB", threads=6) as engine:
        track1 = run_track1_portfolio_19y(engine, Path(args.nifty_json), Path(args.data_dir))
        track2 = prev_track2 if prev_track2 is not None else run_track2_intraday_1m(engine)

    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "total_elapsed_seconds": round(time.perf_counter() - t0, 2),
        "prereg_doc": "docs/research/alpha-campaign-prereg-2026-12-08.md",
        "amendment": "Amendment 1: unit-NAV after-fee/tax returns, self-funding April tax, P5 disqualified for static-sector survivorship leak, P7_COMPACT_MOMLV12 added (DSR trials=7).",
        "disqualified_variants": {
            "P5_SECTOR_ROTATION_15": "DISQUALIFIED_STATIC_SECTOR_BIAS: static 2026 SECTORS lookup excluded historical unmapped PIT Top-200 stocks; requires historical PIT NSE sector table before re-testing."
        },
        "live_trading_lock": "OFF (PAPER ONLY)",
        "track1_portfolio_19y": track1,
        "track2_intraday_1m": track2,
    }
    out_p.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"[DONE] Alpha Discovery Campaign finished in {payload['total_elapsed_seconds']}s -> {out_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
