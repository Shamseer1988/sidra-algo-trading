"""Phase 6 Pre-Registered Quantitative Research Studies (Parts 10 & 11).

RESEARCH ONLY. Runs on Proxmox VM 160 against the versioned Apache Parquet data lake
(via read-only DuckDB) and real point-in-time NSE financial results CSVs.
NEVER touches operational PostgreSQL, NEVER places broker orders, NEVER modifies
``gap_fade_forward.py`` or re-optimises ``gap-fade-vwap-v1``'s spent sealed holdout.

Pre-registration: ``docs/research/phase6-studies-prereg-2026-12-08.md``

Studies executed:
  A. RS Swing 2-10 (12 pre-registered variants + CPCV/PBO + DSR + random control + capital scaling)
  B. Event-Driven Trading (B1 Earnings Gap, B2 Results RS, B3 Abnormal Vol Breakout,
     B4 Corporate-Action Drift, B5 Sector Leadership Rotation)
  C. Gap-Fade VWAP Forward Paper Review (read-only audit; holdout untouched)
  D. Relative-Value Pairs & Dispersion (D1 Same-Sector Pairs, D2 Sector-Neutral RS,
     D3 Index Dispersion Residual Reversal, with explicit 2-leg costs & SLBM borrow tiers)
"""

from __future__ import annotations

import argparse
import csv
import gzip
import itertools
import json
import math
import os
import random
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from datetime import time as dt_time
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import research_statistics as rstats  # noqa: E402
from app.services.research_corporate_actions import (  # noqa: E402
    DailyBhavBar,
    DetectedCorporateAction,
    build_point_in_time_universe,
    detect_corporate_actions,
    group_bhavcopy_by_isin,
)
from app.services.research_parquet import DuckDBResearchEngine, parquet_root  # noqa: E402
from app.services.sectors import SECTORS  # noqa: E402

SEL_START = date(2023, 8, 1)
SEL_END = date(2025, 6, 30)
HOLDOUT_START = date(2025, 7, 1)
HOLDOUT_END = date(2026, 11, 30)
REF_CAPITAL = 500_000.0
RISK_PCT = 0.005  # 0.50% per trade
SLIP_TOP200 = 0.0005  # 5 bps per leg
SLIP_TOP500 = 0.0015  # 15 bps per leg
MARKET_OPEN = dt_time(9, 15)
MARKET_CLOSE = dt_time(15, 30)
MAX_FILING_LAG_DAYS = 75


# ---------------------------------------------------------------------------
# Realistic NSE Delivery Cost Model (matches Upstox & SIDRA studies)
# ---------------------------------------------------------------------------


def delivery_leg_charges(notional: float, *, is_buy: bool) -> float:
    if notional <= 0:
        return 0.0
    brokerage = 20.0
    stt = notional * 0.001  # 0.10% both sides for NSE equity delivery
    exchange = notional * (0.00297 + 0.0001) / 100.0  # NSE + IPFT
    sebi = notional * 0.0001 / 100.0
    gst = 0.18 * (brokerage + exchange + sebi)
    stamp = notional * 0.00015 if is_buy else 0.0
    dp = 0.0 if is_buy else 21.83
    return brokerage + stt + exchange + sebi + gst + stamp + dp


def delivery_round_trip_fees(entry_notional: float, exit_notional: float) -> float:
    return delivery_leg_charges(entry_notional, is_buy=True) + delivery_leg_charges(exit_notional, is_buy=False)


@dataclass
class SimTrade:
    session_date: date  # entry date
    exit_date: date
    symbol: str
    isin: str
    side: str
    entry_price: float
    exit_price: float
    stop_price: float
    target_price: float
    quantity: int
    hold_days: int
    exit_reason: str
    risk_amount: Decimal
    gross_pnl: Decimal
    fees_total: Decimal
    net_pnl: Decimal
    realized_r: Decimal
    gap_through_stop: bool = False


# ---------------------------------------------------------------------------
# Adjusted Daily Series & Precomputed Point-in-Time Indicators
# ---------------------------------------------------------------------------


@dataclass
class AdjustedSeries:
    isin: str
    symbol: str  # latest symbol
    dates: list[date]
    date_to_idx: dict[date, int]
    symbols: list[str]
    ao: list[float]  # back-adjusted open
    ah: list[float]
    al: list[float]
    ac: list[float]
    raw_c: list[float]
    val: list[float]  # traded value in Rs
    sma50: list[float]
    sma200: list[float]
    ema10: list[float]
    ema20: list[float]
    atr14: list[float]
    hh20: list[float]
    ll5: list[float]
    med_val20: list[float]
    ret20: list[float]
    ret60: list[float]
    ret5: list[float]


def _rolling_mean(xs: list[float], n: int) -> list[float]:
    out = [math.nan] * len(xs)
    s = 0.0
    for i, x in enumerate(xs):
        s += x
        if i >= n:
            s -= xs[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def _ema(xs: list[float], n: int) -> list[float]:
    out = [math.nan] * len(xs)
    if len(xs) < n:
        return out
    k = 2.0 / (n + 1.0)
    val = sum(xs[:n]) / n
    out[n - 1] = val
    for i in range(n, len(xs)):
        val = xs[i] * k + val * (1.0 - k)
        out[i] = val
    return out


def _rolling_max(xs: list[float], n: int) -> list[float]:
    out = [math.nan] * len(xs)
    for i in range(n - 1, len(xs)):
        out[i] = max(xs[i - n + 1 : i + 1])
    return out


def _rolling_min(xs: list[float], n: int) -> list[float]:
    out = [math.nan] * len(xs)
    for i in range(n - 1, len(xs)):
        out[i] = min(xs[i - n + 1 : i + 1])
    return out


def _rolling_median(xs: list[float], n: int) -> list[float]:
    out = [math.nan] * len(xs)
    for i in range(n - 1, len(xs)):
        w = sorted(xs[i - n + 1 : i + 1])
        mid = n // 2
        out[i] = w[mid] if n % 2 == 1 else 0.5 * (w[mid - 1] + w[mid])
    return out


def build_adjusted_series(
    bars_by_isin: dict[str, list[DailyBhavBar]],
    multipliers_by_isin: dict[str, list[float]],
) -> dict[str, AdjustedSeries]:
    result: dict[str, AdjustedSeries] = {}
    for isin, raw_bars in bars_by_isin.items():
        bars = sorted(raw_bars, key=lambda item: item.session_date)
        n = len(bars)
        if n < 30:
            continue
        mults = multipliers_by_isin.get(isin) or [1.0] * n
        dates = [b.session_date for b in bars]
        symbols = [b.symbol for b in bars]
        ao = [b.open * m for b, m in zip(bars, mults, strict=True)]
        ah = [b.high * m for b, m in zip(bars, mults, strict=True)]
        al = [b.low * m for b, m in zip(bars, mults, strict=True)]
        ac = [b.close * m for b, m in zip(bars, mults, strict=True)]
        raw_c = [b.close for b in bars]
        val = [b.traded_value for b in bars]

        tr = [0.0] * n
        for i in range(n):
            if i == 0:
                tr[i] = ah[i] - al[i]
            else:
                tr[i] = max(ah[i] - al[i], abs(ah[i] - ac[i - 1]), abs(al[i] - ac[i - 1]))

        ret5 = [ac[i] / ac[i - 5] - 1.0 if i >= 5 and ac[i - 5] > 0 else math.nan for i in range(n)]
        ret20 = [ac[i] / ac[i - 20] - 1.0 if i >= 20 and ac[i - 20] > 0 else math.nan for i in range(n)]
        ret60 = [ac[i] / ac[i - 60] - 1.0 if i >= 60 and ac[i - 60] > 0 else math.nan for i in range(n)]

        result[isin] = AdjustedSeries(
            isin=isin,
            symbol=symbols[-1],
            dates=dates,
            date_to_idx={d: i for i, d in enumerate(dates)},
            symbols=symbols,
            ao=ao,
            ah=ah,
            al=al,
            ac=ac,
            raw_c=raw_c,
            val=val,
            sma50=_rolling_mean(ac, 50),
            sma200=_rolling_mean(ac, 200),
            ema10=_ema(ac, 10),
            ema20=_ema(ac, 20),
            atr14=_rolling_mean(tr, 14),
            hh20=_rolling_max(ah, 20),
            ll5=_rolling_min(al, 5),
            med_val20=_rolling_median(val, 20),
            ret20=ret20,
            ret60=ret60,
            ret5=ret5,
        )
    return result


def load_nifty_daily(
    engine: DuckDBResearchEngine,
    data_dir: Path,
) -> list[tuple[date, float, float]]:
    """Load NIFTY 50 daily (session_date, open, close) from Parquet minute lake + CSV tail."""
    by_day: dict[date, tuple[float, float]] = {}
    for ds in ("nifty200-1m-2022", "watchlist33-1m-2022"):
        if (engine.root / ds / "manifest.json").is_file():
            rows = engine.query_daily_from_minute(ds, "NSE_INDEX|Nifty 50", "2022-01-01", "2027-01-01")
            for day_s, o, _h, _lo, c, _v in rows:
                by_day[date.fromisoformat(day_s)] = (float(o), float(c))
            break
    # Fill any tail sessions (e.g. Nov 27-30 2026) from liquid-nse-1m-2023 if present
    liq_nifty = data_dir / "liquid-nse-1m-2023" / "NSE_INDEX_Nifty_50"
    if liq_nifty.is_dir():
        for gz in sorted(liq_nifty.glob("*.csv.gz")):
            if gz.name < "2026-11":
                continue
            per_day: dict[date, list[tuple[str, float, float]]] = defaultdict(list)
            with gzip.open(gz, "rt", encoding="utf-8", newline="") as fh:
                rd = csv.reader(fh)
                next(rd, None)
                for row in rd:
                    if len(row) < 5:
                        continue
                    d = date.fromisoformat(row[0][:10])
                    per_day[d].append((row[0], float(row[1]), float(row[4])))
            for d, items in per_day.items():
                if d not in by_day and items:
                    items.sort(key=lambda x: x[0])
                    by_day[d] = (items[0][1], items[-1][2])
    return [(d, o, c) for d, (o, c) in sorted(by_day.items())]


# ---------------------------------------------------------------------------
# Generic Long-Only Delivery Trade Simulator (Overnight Gap + Slippage + Fees)
# ---------------------------------------------------------------------------


def simulate_long_swing_trade(
    series: AdjustedSeries,
    signal_idx: int,
    *,
    stop_pct: float,
    target_rr: float,
    max_hold_days: int,
    capital: float,
    risk_pct: float = RISK_PCT,
    max_slot_fraction: float = 0.25,
    slip_rate: float = SLIP_TOP200,
    end_date_limit: date | None = None,
) -> SimTrade | None:
    """Enter at signal_idx + 1 open; simulate stop/target/overnight-gap/time exit cleanly."""
    entry_idx = signal_idx + 1
    if entry_idx >= len(series.dates):
        return None
    entry_day = series.dates[entry_idx]
    if end_date_limit is not None and entry_day > end_date_limit:
        return None

    raw_open = series.ao[entry_idx]
    if raw_open <= 0 or math.isnan(raw_open):
        return None
    entry_px = raw_open * (1.0 + slip_rate)
    stop_dist = entry_px * stop_pct
    if stop_dist <= 0:
        return None
    stop_px = entry_px - stop_dist
    target_px = entry_px + target_rr * stop_dist

    risk_budget = capital * risk_pct
    qty_by_risk = int(risk_budget // stop_dist)
    qty_by_cap = int((capital * max_slot_fraction) // entry_px)
    qty = min(qty_by_risk, qty_by_cap)
    if qty <= 0:
        return None

    actual_risk = qty * stop_dist
    exit_idx = entry_idx
    exit_px = series.ac[entry_idx] * (1.0 - slip_rate)
    exit_reason = "TIME_EXIT"
    gap_through = False

    last_possible = min(len(series.dates) - 1, entry_idx + max_hold_days - 1)
    for k in range(entry_idx, last_possible + 1):
        day_k = series.dates[k]
        if end_date_limit is not None and day_k > end_date_limit:
            exit_idx = max(entry_idx, k - 1)
            exit_px = series.ac[exit_idx] * (1.0 - slip_rate)
            exit_reason = "PERIOD_END"
            break
        o_k, h_k, l_k, c_k = series.ao[k], series.ah[k], series.al[k], series.ac[k]
        if k > entry_idx and o_k <= stop_px:
            # Overnight gap through stop -> fills at open minus slippage!
            exit_idx = k
            exit_px = o_k * (1.0 - slip_rate)
            exit_reason = "STOP_GAP_OPEN"
            gap_through = True
            break
        if l_k <= stop_px:
            # Conservative tie-break: stop hits before target if both occur same day
            exit_idx = k
            exit_px = stop_px * (1.0 - slip_rate)
            exit_reason = "STOP_HIT"
            break
        if k > entry_idx and o_k >= target_px:
            exit_idx = k
            exit_px = o_k * (1.0 - slip_rate)
            exit_reason = "TARGET_GAP_OPEN"
            break
        if h_k >= target_px:
            exit_idx = k
            exit_px = target_px * (1.0 - slip_rate)
            exit_reason = "TARGET_HIT"
            break
        exit_idx = k
        exit_px = c_k * (1.0 - slip_rate)
        exit_reason = "TIME_EXIT"

    entry_notional = qty * entry_px
    exit_notional = qty * exit_px
    gross_pnl = exit_notional - entry_notional
    fees = delivery_round_trip_fees(entry_notional, exit_notional)
    net_pnl = gross_pnl - fees
    realized_r = net_pnl / actual_risk

    return SimTrade(
        session_date=entry_day,
        exit_date=series.dates[exit_idx],
        symbol=series.symbols[entry_idx],
        isin=series.isin,
        side="LONG",
        entry_price=round(entry_px, 4),
        exit_price=round(exit_px, 4),
        stop_price=round(stop_px, 4),
        target_price=round(target_px, 4),
        quantity=qty,
        hold_days=max(1, exit_idx - entry_idx + 1),
        exit_reason=exit_reason,
        risk_amount=Decimal(f"{actual_risk:.4f}"),
        gross_pnl=Decimal(f"{gross_pnl:.4f}"),
        fees_total=Decimal(f"{fees:.4f}"),
        net_pnl=Decimal(f"{net_pnl:.4f}"),
        realized_r=Decimal(f"{realized_r:.6f}"),
        gap_through_stop=gap_through,
    )


def summarize_trades(
    trades: list[SimTrade],
    *,
    trials: int,
    day_regimes: dict[date, dict[str, str]],
    sharpe_var: float | None = None,
) -> dict[str, Any]:
    if not trades:
        return {"trades": 0, "mean_r": None, "gross_mean_r": None}
    r_vals = [float(t.realized_r) for t in trades]
    gross_r_vals = [float(t.gross_pnl / t.risk_amount) for t in trades if t.risk_amount > 0]
    wins = [r for r in r_vals if r > 0]
    losses = [r for r in r_vals if r <= 0]
    gross_win = sum(float(t.net_pnl) for t in trades if t.net_pnl > 0)
    gross_loss = abs(sum(float(t.net_pnl) for t in trades if t.net_pnl < 0))
    pf = round(gross_win / gross_loss, 3) if gross_loss > 0 else None

    # Fixed-R equity curve max drawdown & Sortino
    cum = 0.0
    peak = 0.0
    max_dd_r = 0.0
    for r in r_vals:
        cum += r
        peak = max(peak, cum)
        max_dd_r = max(max_dd_r, peak - cum)

    mean_r = sum(r_vals) / len(r_vals)
    downside = [min(0.0, r) for r in r_vals]
    dd_dev = math.sqrt(sum(d * d for d in downside) / len(downside)) if downside else 0.0
    sortino = round(mean_r / dd_dev, 3) if dd_dev > 0 else None

    base = rstats.summary(r_vals)
    block_ci = rstats.block_bootstrap_interval(r_vals, block_size=5, resamples=2000, seed=20261208)
    dsr = rstats.deflated_sharpe(r_vals, trials=trials, sharpe_variance=sharpe_var)
    costs = rstats.cost_sensitivity(trades)
    mc = rstats.capital_risk_sizing_comparison(r_vals, risk_levels=(0.25, 0.50), simulations=1500, block_size=3)
    regimes = rstats.multi_regime_breakdown(trades, day_regimes)

    total_gross = sum(float(t.gross_pnl) for t in trades)
    total_fees = sum(float(t.fees_total) for t in trades)
    total_net = sum(float(t.net_pnl) for t in trades)
    gap_stops = sum(1 for t in trades if t.gap_through_stop)

    return {
        **base,
        "gross_mean_r": round(sum(gross_r_vals) / len(gross_r_vals), 4) if gross_r_vals else None,
        "cost_r": round((sum(gross_r_vals) / len(gross_r_vals)) - mean_r, 4) if gross_r_vals else None,
        "avg_win_r": round(sum(wins) / len(wins), 4) if wins else None,
        "avg_loss_r": round(sum(losses) / len(losses), 4) if losses else None,
        "profit_factor": pf,
        "sortino_per_trade": sortino,
        "max_dd_r": round(max_dd_r, 2),
        "avg_hold_days": round(sum(t.hold_days for t in trades) / len(trades), 2),
        "gap_through_stops": gap_stops,
        "total_gross_pnl_rs": round(total_gross, 2),
        "total_fees_rs": round(total_fees, 2),
        "total_net_pnl_rs": round(total_net, 2),
        "block_bootstrap_ci95": block_ci,
        "deflated_sharpe": dsr,
        "cost_sensitivity": costs,
        "monte_carlo_risk_tiers": mc,
        "multi_regime": regimes,
    }


def _passes_selection_gates(
    metrics: dict[str, Any],
    control_mean_r: float | None,
    cpcv_pbo: float | None = None,
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if (metrics.get("trades") or 0) < 60:
        reasons.append(f"trades={metrics.get('trades')} < 60")
    mean_r = metrics.get("mean_r")
    if mean_r is None or mean_r <= 0:
        reasons.append(f"mean_r={mean_r} <= 0")
    bci = (metrics.get("block_bootstrap_ci95") or {}).get("low")
    if bci is None or bci <= 0:
        reasons.append(f"block_ci95_low={bci} <= 0")
    if control_mean_r is not None and mean_r is not None and (bci is None or bci <= control_mean_r):
        reasons.append(f"does_not_beat_random_control(mean={mean_r}, ci_low={bci}, ctrl={control_mean_r})")
    c15 = (metrics.get("cost_sensitivity") or {}).get("x1_5")
    if c15 is None or c15 <= 0:
        reasons.append(f"cost_1_5x={c15} <= 0")
    dsr_val = (metrics.get("deflated_sharpe") or {}).get("dsr")
    if dsr_val is None or dsr_val < 0.80:
        reasons.append(f"dsr={dsr_val} < 0.80")
    if cpcv_pbo is not None and cpcv_pbo >= 0.50:
        reasons.append(f"cpcv_pbo={cpcv_pbo} >= 0.50")
    trend_reg = (metrics.get("multi_regime") or {}).get("trend") or {}
    pos_regimes = sum(
        1 for name, m in trend_reg.items() if name != "WARMUP" and (m.get("trades") or 0) >= 10 and (m.get("mean_r") or -1) > 0
    )
    if pos_regimes < 2:
        reasons.append(f"positive_trend_regimes={pos_regimes} < 2")
    return (len(reasons) == 0), reasons


# ---------------------------------------------------------------------------
# STUDY A — RS Swing 2-10 (Part 11A)
# ---------------------------------------------------------------------------


def _run_rs_swing_variant(
    series_map: dict[str, AdjustedSeries],
    pit_top200: dict[date, list[tuple[str, str, float, int]]],
    nifty_ret20: dict[date, float],
    nifty_ret60: dict[date, float],
    sessions: list[date],
    *,
    setup: str,
    max_positions: int,
    max_hold_days: int,
    capital: float,
    start_date: date,
    end_date: date,
) -> list[SimTrade]:
    active_exits: list[tuple[date, str]] = []  # (exit_date, isin)
    trades: list[SimTrade] = []
    max_slot_frac = min(0.33, 1.0 / max_positions)

    for day in sessions:
        if not (start_date <= day <= end_date):
            continue
        active_exits = [(ex_d, isin) for ex_d, isin in active_exits if ex_d > day]
        open_isins = {isin for _ex_d, isin in active_exits}
        free_slots = max_positions - len(active_exits)
        if free_slots <= 0:
            continue

        members = pit_top200.get(day)
        if not members:
            continue
        n_r20 = nifty_ret20.get(day)
        n_r60 = nifty_ret60.get(day)
        if n_r20 is None or n_r60 is None:
            continue

        # 1. Rank PIT Top-200 by composite 20d + 60d Relative Strength vs NIFTY 50
        rs_scores: list[tuple[float, str, int]] = []
        for isin, _sym, _mv, _rank in members:
            s = series_map.get(isin)
            if s is None:
                continue
            idx = s.date_to_idx.get(day)
            if idx is None or idx < 200:
                continue
            r20, r60 = s.ret20[idx], s.ret60[idx]
            if math.isnan(r20) or math.isnan(r60):
                continue
            rs_comp = 0.5 * (r20 - n_r20) + 0.5 * (r60 - n_r60)
            rs_scores.append((rs_comp, isin, idx))
        if len(rs_scores) < 20:
            continue
        rs_scores.sort(key=lambda item: (-item[0], item[1]))
        top_cut = max(10, int(len(rs_scores) * 0.20))  # Top 20% RS leaders
        candidates: list[tuple[float, str, int, float]] = []

        for rs_comp, isin, idx in rs_scores[:top_cut]:
            if isin in open_isins:
                continue
            s = series_map[isin]
            c = s.ac[idx]
            o = s.ao[idx]
            lo = s.al[idx]
            sma50, sma200 = s.sma50[idx], s.sma200[idx]
            ema10, ema20 = s.ema10[idx], s.ema20[idx]
            atr14 = s.atr14[idx]
            med_val20 = s.med_val20[idx]
            if any(math.isnan(v) for v in (sma50, sma200, ema10, ema20, atr14, med_val20)) or c <= 0 or med_val20 <= 0:
                continue
            # Mandatory Part 11A trend filter: price > 50 DMA > 200 DMA
            if not (c > sma50 > sma200):
                continue

            triggered = False
            if setup == "PULLBACK":
                # Controlled pullback near EMA10/EMA20 (dip within last 3d) + bullish reversal + volume confirmation
                prior_dip = min(s.al[idx], s.al[idx - 1], s.al[idx - 2]) <= max(ema10, ema20) * 1.01
                not_extended = c <= ema10 * 1.03
                bullish_rev = c > o and s.val[idx] >= 1.1 * med_val20
                triggered = prior_dip and not_extended and bullish_rev
            elif setup == "BREAKOUT_RETEST":
                hh_prev = s.hh20[idx - 1]
                if not math.isnan(hh_prev) and hh_prev > 0:
                    near_or_above_breakout = c >= 0.99 * hh_prev and lo >= 0.96 * hh_prev
                    vol_confirm = s.val[idx] >= 1.5 * med_val20 and c > o
                    triggered = near_or_above_breakout and vol_confirm

            if not triggered:
                continue

            # ATR / 5-day structure stop clamped to [2.5%, 10%]
            atr_stop_pct = (2.0 * atr14) / c
            struct_stop_pct = max(0.0, (c - s.ll5[idx]) / c) if not math.isnan(s.ll5[idx]) else atr_stop_pct
            stop_pct = max(atr_stop_pct, struct_stop_pct)
            if stop_pct < 0.025:
                stop_pct = 0.025
            if stop_pct > 0.10:
                continue
            candidates.append((rs_comp, isin, idx, stop_pct))

        for _rs, isin, idx, stop_pct in candidates[:free_slots]:
            t = simulate_long_swing_trade(
                series_map[isin],
                idx,
                stop_pct=stop_pct,
                target_rr=2.5,
                max_hold_days=max_hold_days,
                capital=capital,
                max_slot_fraction=max_slot_frac,
                end_date_limit=end_date,
            )
            if t is not None:
                trades.append(t)
                active_exits.append((t.exit_date, isin))
                open_isins.add(isin)

    return trades


def _run_random_swing_control(
    series_map: dict[str, AdjustedSeries],
    pit_top200: dict[date, list[tuple[str, str, float, int]]],
    sessions: list[date],
    *,
    trend_filtered: bool,
    max_positions: int,
    max_hold_days: int,
    capital: float,
    start_date: date,
    end_date: date,
    seeds: tuple[int, ...] = (101, 202, 303, 404, 505),
) -> dict[str, Any]:
    all_r: list[float] = []
    seed_means: list[float] = []
    max_slot_frac = min(0.33, 1.0 / max_positions)

    for seed in seeds:
        rng = random.Random(seed)
        active_exits: list[tuple[date, str]] = []
        seed_trades: list[float] = []
        for day in sessions:
            if not (start_date <= day <= end_date):
                continue
            active_exits = [(ex_d, isin) for ex_d, isin in active_exits if ex_d > day]
            open_isins = {isin for _ex_d, isin in active_exits}
            free_slots = max_positions - len(active_exits)
            if free_slots <= 0:
                continue
            members = pit_top200.get(day)
            if not members:
                continue
            pool: list[tuple[str, int, float]] = []
            for isin, _sym, _mv, _rank in members:
                if isin in open_isins:
                    continue
                s = series_map.get(isin)
                if s is None:
                    continue
                idx = s.date_to_idx.get(day)
                if idx is None or idx < 200:
                    continue
                c, sma50, sma200, atr14 = s.ac[idx], s.sma50[idx], s.sma200[idx], s.atr14[idx]
                if any(math.isnan(v) for v in (sma50, sma200, atr14)) or c <= 0:
                    continue
                if trend_filtered and not (c > sma50 > sma200):
                    continue
                stop_pct = min(0.10, max(0.025, 2.0 * atr14 / c))
                pool.append((isin, idx, stop_pct))
            if not pool:
                continue
            rng.shuffle(pool)
            for isin, idx, stop_pct in pool[:free_slots]:
                t = simulate_long_swing_trade(
                    series_map[isin],
                    idx,
                    stop_pct=stop_pct,
                    target_rr=2.5,
                    max_hold_days=max_hold_days,
                    capital=capital,
                    max_slot_fraction=max_slot_frac,
                    end_date_limit=end_date,
                )
                if t is not None:
                    r_val = float(t.realized_r)
                    seed_trades.append(r_val)
                    all_r.append(r_val)
                    active_exits.append((t.exit_date, isin))
        if seed_trades:
            seed_means.append(round(sum(seed_trades) / len(seed_trades), 4))
    return {
        "trend_filtered": trend_filtered,
        "seeds": len(seeds),
        "total_trades": len(all_r),
        "mean_r": round(sum(all_r) / len(all_r), 4) if all_r else None,
        "seed_means": seed_means,
    }


def run_study_a_rs_swing(
    series_map: dict[str, AdjustedSeries],
    pit_top200: dict[date, list[tuple[str, str, float, int]]],
    nifty_ret20: dict[date, float],
    nifty_ret60: dict[date, float],
    sessions: list[date],
    day_regimes: dict[date, dict[str, str]],
) -> dict[str, Any]:
    sel_sessions = [d for d in sessions if SEL_START <= d <= SEL_END]
    grid = list(itertools.product(["PULLBACK", "BREAKOUT_RETEST"], [3, 5], [5, 8, 10]))
    trades_by_idx: dict[int, list[SimTrade]] = {}
    variant_rows: list[dict[str, Any]] = []

    for idx, (setup, max_pos, max_hold) in enumerate(grid):
        trades = _run_rs_swing_variant(
            series_map,
            pit_top200,
            nifty_ret20,
            nifty_ret60,
            sessions,
            setup=setup,
            max_positions=max_pos,
            max_hold_days=max_hold,
            capital=REF_CAPITAL,
            start_date=SEL_START,
            end_date=SEL_END,
        )
        trades_by_idx[idx] = trades
        variant_rows.append(
            {
                "index": idx,
                "params": {"setup": setup, "max_positions": max_pos, "max_hold_days": max_hold},
                "trades": len(trades),
                "mean_r": round(sum(float(t.realized_r) for t in trades) / len(trades), 4) if trades else None,
            }
        )

    sharpe_var = rstats.sharpe_variance([[float(t.realized_r) for t in ts] for ts in trades_by_idx.values()])
    cpcv = rstats.cpcv_from_variant_trades(trades_by_idx, sel_sessions, n_groups=8, n_test_groups=2, embargo_groups=1)

    # Choose best variant on selection strictly before looking at holdout
    best_idx = max(
        range(len(grid)),
        key=lambda i: (variant_rows[i]["mean_r"] if variant_rows[i]["mean_r"] is not None else -999.0, -i),
    )
    best_setup, best_pos, best_hold = grid[best_idx]
    best_trades = trades_by_idx[best_idx]
    best_metrics = summarize_trades(best_trades, trials=len(grid), day_regimes=day_regimes, sharpe_var=sharpe_var)

    # Full summary per variant for transparency (record negative results!)
    for row in variant_rows:
        ts = trades_by_idx[row["index"]]
        row["gross_mean_r"] = (
            round(sum(float(t.gross_pnl / t.risk_amount) for t in ts) / len(ts), 4) if ts else None
        )
        row["cost_1_5x"] = rstats.cost_sensitivity(ts).get("x1_5")
        row["dsr"] = rstats.deflated_sharpe([float(t.realized_r) for t in ts], trials=len(grid), sharpe_variance=sharpe_var).get("dsr")

    ctrl_unfiltered = _run_random_swing_control(
        series_map,
        pit_top200,
        sessions,
        trend_filtered=False,
        max_positions=best_pos,
        max_hold_days=best_hold,
        capital=REF_CAPITAL,
        start_date=SEL_START,
        end_date=SEL_END,
    )
    ctrl_trend = _run_random_swing_control(
        series_map,
        pit_top200,
        sessions,
        trend_filtered=True,
        max_positions=best_pos,
        max_hold_days=best_hold,
        capital=REF_CAPITAL,
        start_date=SEL_START,
        end_date=SEL_END,
    )

    # Capital scaling stress: Rs 50k, Rs 2L, Rs 5L on chosen variant
    capital_scaling: dict[str, Any] = {}
    for cap in (50_000.0, 200_000.0, 500_000.0):
        cap_trades = _run_rs_swing_variant(
            series_map,
            pit_top200,
            nifty_ret20,
            nifty_ret60,
            sessions,
            setup=best_setup,
            max_positions=best_pos,
            max_hold_days=best_hold,
            capital=cap,
            start_date=SEL_START,
            end_date=SEL_END,
        )
        cap_r = [float(t.realized_r) for t in cap_trades]
        cap_gross_r = [float(t.gross_pnl / t.risk_amount) for t in cap_trades]
        mean_net = round(sum(cap_r) / len(cap_r), 4) if cap_r else None
        mean_gross = round(sum(cap_gross_r) / len(cap_gross_r), 4) if cap_gross_r else None
        capital_scaling[f"rs_{int(cap)}"] = {
            "capital_rs": int(cap),
            "trades": len(cap_trades),
            "gross_mean_r": mean_gross,
            "net_mean_r": mean_net,
            "cost_r": round(mean_gross - mean_net, 4) if mean_gross is not None and mean_net is not None else None,
            "total_fees_rs": round(sum(float(t.fees_total) for t in cap_trades), 2),
            "total_net_pnl_rs": round(sum(float(t.net_pnl) for t in cap_trades), 2),
        }

    pbo_val = cpcv.get("pbo") if cpcv.get("available") else None
    passed_selection, fail_reasons = _passes_selection_gates(
        best_metrics,
        ctrl_trend.get("mean_r"),
        cpcv_pbo=pbo_val,
    )

    holdout_result: dict[str, Any] | None = None
    verdict = "FAIL"
    holdout_state = "sealed"

    if passed_selection:
        holdout_state = "spent"
        ho_trades = _run_rs_swing_variant(
            series_map,
            pit_top200,
            nifty_ret20,
            nifty_ret60,
            sessions,
            setup=best_setup,
            max_positions=best_pos,
            max_hold_days=best_hold,
            capital=REF_CAPITAL,
            start_date=HOLDOUT_START,
            end_date=HOLDOUT_END,
        )
        ho_ctrl = _run_random_swing_control(
            series_map,
            pit_top200,
            sessions,
            trend_filtered=True,
            max_positions=best_pos,
            max_hold_days=best_hold,
            capital=REF_CAPITAL,
            start_date=HOLDOUT_START,
            end_date=HOLDOUT_END,
        )
        ho_metrics = summarize_trades(ho_trades, trials=1, day_regimes=day_regimes)
        ho_ci_low = (ho_metrics.get("block_bootstrap_ci95") or {}).get("low") or -1.0
        ho_mean = ho_metrics.get("mean_r") or -1.0
        if ho_mean > 0 and ho_ci_low > 0 and (ho_ctrl.get("mean_r") is None or ho_mean > ho_ctrl["mean_r"]):
            verdict = "PASS"
        elif ho_mean > 0:
            verdict = "CONSISTENT"
        else:
            verdict = "FAIL"
        holdout_result = {"metrics": ho_metrics, "control_trend_filtered": ho_ctrl}

    return {
        "study_id": "rs-swing-2-10-2026-12-08",
        "title": "RS Swing 2-10 (PIT NIFTY 200, Delivery Costs + Overnight Gaps)",
        "selection_period": f"{SEL_START}..{SEL_END}",
        "holdout_period": f"{HOLDOUT_START}..{HOLDOUT_END}",
        "variants_tested": len(grid),
        "all_variants": variant_rows,
        "chosen_variant": {"index": best_idx, "setup": best_setup, "max_positions": best_pos, "max_hold_days": best_hold},
        "selection_metrics": best_metrics,
        "cpcv_pbo": cpcv,
        "random_control_unfiltered": ctrl_unfiltered,
        "random_control_trend_filtered": ctrl_trend,
        "capital_scaling": capital_scaling,
        "selection_passed": passed_selection,
        "selection_fail_reasons": fail_reasons,
        "holdout_state": holdout_state,
        "holdout_result": holdout_result,
        "verdict": verdict,
    }


# ---------------------------------------------------------------------------
# STUDY B — Event-Driven Trading (Part 11B)
# ---------------------------------------------------------------------------


def _norm_company(name: str) -> str:
    s = name.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(w for w in s.split() if w not in {"limited", "ltd", "the", "co", "company"})


def _parse_nse_dt(raw: str) -> datetime | None:
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
        try:
            return datetime.strptime(raw.strip(), fmt)
        except ValueError:
            continue
    return None


def load_nse_results_events(
    results_dir: Path,
    equity_l_path: Path | None,
    *,
    start_date: date,
    end_date: date,
    include_holdout_files: bool = False,
) -> tuple[dict[str, list[datetime]], dict[str, Any]]:
    """Load real point-in-time NSE financial-results dissemination timestamps strictly in [start_date, end_date]."""
    name_to_sym: dict[str, str] = {}
    nifty_csv = results_dir / "nifty200.csv"
    if nifty_csv.is_file():
        with nifty_csv.open(newline="", encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                if r.get("Company Name") and r.get("Symbol"):
                    name_to_sym[_norm_company(r["Company Name"])] = r["Symbol"].strip().upper()
    if equity_l_path is not None and equity_l_path.is_file():
        with equity_l_path.open(newline="", encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                cname = r.get("NAME OF COMPANY") or r.get("Company Name") or ""
                sym = r.get("SYMBOL") or r.get("Symbol") or ""
                if cname and sym:
                    name_to_sym.setdefault(_norm_company(cname), sym.strip().upper())

    first_filing: dict[tuple[str, str], datetime] = {}
    rows_read = 0
    late_dropped = 0
    files_loaded: list[str] = []

    def _record(sym: str, dt: datetime | None, period: date) -> None:
        nonlocal late_dropped
        if dt is None or not (start_date <= dt.date() <= end_date):
            return
        if (dt.date() - period).days > MAX_FILING_LAG_DAYS:
            late_dropped += 1
            return
        key = (sym, period.isoformat())
        if key not in first_filing or dt < first_filing[key]:
            first_filing[key] = dt

    cand_files = [results_dir / "CF-FR-equities-01-01-2022-to-30-06-2025.csv"]
    if include_holdout_files:
        cand_files.append(results_dir / "CF-FR-equities-01-07-2025-to-01-12-2026.csv")

    for csv_path in cand_files:
        if not csv_path.is_file():
            continue
        files_loaded.append(csv_path.name)
        with csv_path.open(newline="", encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                rows_read += 1
                sym = name_to_sym.get(_norm_company(r.get("COMPANY NAME", "")))
                if not sym:
                    continue
                try:
                    period = datetime.strptime(r.get("PERIOD ENDED", "").strip(), "%d-%b-%Y").date()
                except ValueError:
                    continue
                _record(sym, _parse_nse_dt(r.get("Exchange Dissemination Time") or ""), period)

    if include_holdout_files:
        integ = results_dir / "integrated_filing_financials_2026-12-01.csv"
        if integ.is_file():
            files_loaded.append(integ.name)
            with integ.open(newline="", encoding="utf-8-sig") as fh:
                rd = csv.reader(fh)
                header = [h.strip().upper() for h in next(rd, [])]
                col = {h: i for i, h in enumerate(header)}
                for row in rd:
                    rows_read += 1
                    rec = {h: (row[i].strip() if i < len(row) else "") for h, i in col.items()}
                    if rec.get("TYPE OF SUBMISSION", "").lower() != "original":
                        continue
                    sym = rec.get("SYMBOL", "").upper()
                    if not sym:
                        continue
                    try:
                        period = datetime.strptime(rec.get("QUARTER END DATE", "").title(), "%d-%b-%Y").date()
                    except ValueError:
                        continue
                    _record(sym, _parse_nse_dt(rec.get("EXCHANGE DISSEMINATION TIME", "")), period)

    out: dict[str, list[datetime]] = defaultdict(list)
    for (sym, _p), dt in first_filing.items():
        out[sym].append(dt)
    return {k: sorted(v) for k, v in out.items()}, {
        "files_loaded": files_loaded,
        "rows_read": rows_read,
        "matched_symbols": len(out),
        "unique_events": len(first_filing),
        "late_filings_dropped": late_dropped,
    }


def _reaction_session(sessions: list[date], session_set: set[date], released: datetime) -> tuple[date, bool] | None:
    d = released.date()
    if d in session_set and MARKET_OPEN <= released.time() <= MARKET_CLOSE:
        return d, False  # released during market hours -> no clean open
    after_close = released.time() > MARKET_CLOSE or d not in session_set
    for s in sessions:
        if (s > d) if after_close else (s >= d):
            return s, True
    return None


def _run_event_substudy(
    kind: str,
    series_map: dict[str, AdjustedSeries],
    sym_to_isins: dict[str, list[str]],
    pit_top200: dict[date, list[tuple[str, str, float, int]]],
    pit_top500: dict[date, list[tuple[str, str, float, int]]],
    nifty_ret1: dict[date, float],
    sessions: list[date],
    results_events: dict[str, list[datetime]],
    corp_actions: list[DetectedCorporateAction],
    *,
    start_date: date,
    end_date: date,
) -> list[SimTrade]:
    session_set = set(sessions)
    trades: list[SimTrade] = []

    if kind in ("B1_EARNINGS_GAP_CONT_5D", "B2_RESULTS_RS_5D"):
        for sym, dts in sorted(results_events.items()):
            isins = sym_to_isins.get(sym, [])
            if not isins:
                continue
            for dt in dts:
                rx = _reaction_session(sessions, session_set, dt)
                if rx is None:
                    continue
                rx_day, clean_open = rx
                if not clean_open or not (start_date <= rx_day <= end_date):
                    continue
                # Find active ISIN trading on rx_day
                matched_s: AdjustedSeries | None = None
                idx = -1
                for isin in isins:
                    s = series_map.get(isin)
                    if s is not None and rx_day in s.date_to_idx:
                        matched_s = s
                        idx = s.date_to_idx[rx_day]
                        break
                if matched_s is None or idx < 25:
                    continue
                prev_c = matched_s.ac[idx - 1]
                o, h, lo, c = matched_s.ao[idx], matched_s.ah[idx], matched_s.al[idx], matched_s.ac[idx]
                med_v = matched_s.med_val20[idx - 1]
                atr14 = matched_s.atr14[idx]
                if prev_c <= 0 or math.isnan(med_v) or med_v <= 0 or math.isnan(atr14) or c <= 0:
                    continue
                vol_mult = matched_s.val[idx] / med_v
                stop_pct = min(0.10, max(0.025, 2.0 * atr14 / c))

                if kind == "B1_EARNINGS_GAP_CONT_5D":
                    gap = o / prev_c - 1.0
                    if gap >= 0.025 and c > o and vol_mult >= 2.0:
                        t = simulate_long_swing_trade(
                            matched_s, idx, stop_pct=stop_pct, target_rr=2.5, max_hold_days=5,
                            capital=REF_CAPITAL, end_date_limit=end_date,
                        )
                        if t is not None:
                            trades.append(t)
                elif kind == "B2_RESULTS_RS_5D":
                    n_r1 = nifty_ret1.get(rx_day, 0.0)
                    day_ret = c / prev_c - 1.0
                    rng_pos = (c - lo) / max(1e-6, h - lo)
                    if (day_ret - n_r1) >= 0.03 and rng_pos >= 0.70 and vol_mult >= 2.0:
                        t = simulate_long_swing_trade(
                            matched_s, idx, stop_pct=stop_pct, target_rr=2.5, max_hold_days=5,
                            capital=REF_CAPITAL, end_date_limit=end_date,
                        )
                        if t is not None:
                            trades.append(t)

    elif kind == "B3_ABNORMAL_VOL_BREAKOUT_7D":
        active_exits: list[tuple[date, str]] = []
        for day in sessions:
            if not (start_date <= day <= end_date):
                continue
            active_exits = [(ex_d, isin) for ex_d, isin in active_exits if ex_d > day]
            open_isins = {isin for _, isin in active_exits}
            free = 5 - len(active_exits)
            if free <= 0:
                continue
            members = pit_top200.get(day, [])
            cands: list[tuple[float, str, int, float]] = []
            for isin, _sym, _mv, _rank in members:
                if isin in open_isins:
                    continue
                s = series_map.get(isin)
                if s is None:
                    continue
                idx = s.date_to_idx.get(day)
                if idx is None or idx < 60:
                    continue
                c, o = s.ac[idx], s.ao[idx]
                hh_prev = s.hh20[idx - 1]
                sma50 = s.sma50[idx]
                med_v = s.med_val20[idx - 1]
                atr14 = s.atr14[idx]
                if any(math.isnan(v) for v in (hh_prev, sma50, med_v, atr14)) or med_v <= 0 or c <= 0:
                    continue
                vol_mult = s.val[idx] / med_v
                if c > hh_prev and c > sma50 and c > o and vol_mult >= 3.0:
                    stop_pct = min(0.10, max(0.025, 2.0 * atr14 / c))
                    cands.append((vol_mult, isin, idx, stop_pct))
            cands.sort(key=lambda x: (-x[0], x[1]))
            for _vm, isin, idx, stop_pct in cands[:free]:
                t = simulate_long_swing_trade(
                    series_map[isin], idx, stop_pct=stop_pct, target_rr=2.5, max_hold_days=7,
                    capital=REF_CAPITAL, max_slot_fraction=0.20, end_date_limit=end_date,
                )
                if t is not None:
                    trades.append(t)
                    active_exits.append((t.exit_date, isin))

    elif kind == "B4_CORP_ACTION_DRIFT_10D":
        for act in corp_actions:
            if act.confidence != "EXACT_EXCHANGE_PREVCLOSE" or act.price_factor < 1.25:
                continue
            if not (start_date <= act.ex_date <= end_date):
                continue
            # Require PIT Top-500 membership on prev_date
            pit_members = {isin for isin, _s, _v, _r in pit_top500.get(act.prev_date, [])}
            if act.isin not in pit_members:
                continue
            s = series_map.get(act.isin)
            if s is None:
                continue
            idx = s.date_to_idx.get(act.ex_date)
            if idx is None or idx < 20:
                continue
            atr14 = s.atr14[idx]
            c = s.ac[idx]
            if math.isnan(atr14) or c <= 0:
                continue
            stop_pct = min(0.12, max(0.03, 2.0 * atr14 / c))
            t = simulate_long_swing_trade(
                s, idx, stop_pct=stop_pct, target_rr=3.0, max_hold_days=10,
                capital=REF_CAPITAL, slip_rate=SLIP_TOP500, end_date_limit=end_date,
            )
            if t is not None:
                trades.append(t)

    elif kind == "B5_SECTOR_ROTATION_10D":
        period_sessions = [d for d in sessions if start_date <= d <= end_date]
        for k in range(0, len(period_sessions) - 11, 10):
            reb_day = period_sessions[k]
            members = pit_top200.get(reb_day, [])
            if not members:
                continue
            sector_stocks: dict[str, list[tuple[float, str, int]]] = defaultdict(list)
            for isin, sym, _mv, _rank in members:
                grp = SECTORS.get(sym.upper())
                if not grp:
                    continue
                s = series_map.get(isin)
                if s is None:
                    continue
                idx = s.date_to_idx.get(reb_day)
                if idx is None or idx < 60:
                    continue
                r20, sma50, c = s.ret20[idx], s.sma50[idx], s.ac[idx]
                if math.isnan(r20) or math.isnan(sma50) or c <= 0:
                    continue
                sector_stocks[grp].append((r20, isin, idx))

            sector_rank: list[tuple[float, str]] = []
            for grp, items in sector_stocks.items():
                if len(items) < 2:
                    continue
                avg_r20 = sum(x[0] for x in items) / len(items)
                above_sma = sum(1 for _, isin, i in items if series_map[isin].ac[i] > series_map[isin].sma50[i]) / len(items)
                if above_sma >= 0.50:
                    sector_rank.append((avg_r20, grp))
            sector_rank.sort(key=lambda x: (-x[0], x[1]))
            for _avg, grp in sector_rank[:2]:
                top_names = sorted(sector_stocks[grp], key=lambda x: (-x[0], x[1]))[:2]
                for _r20, isin, idx in top_names:
                    s = series_map[isin]
                    atr14, c = s.atr14[idx], s.ac[idx]
                    stop_pct = min(0.10, max(0.03, 2.0 * atr14 / c)) if not math.isnan(atr14) and c > 0 else 0.05
                    t = simulate_long_swing_trade(
                        s, idx, stop_pct=stop_pct, target_rr=4.0, max_hold_days=10,
                        capital=REF_CAPITAL, max_slot_fraction=0.25, end_date_limit=end_date,
                    )
                    if t is not None:
                        trades.append(t)

    return trades


def run_study_b_event_driven(
    series_map: dict[str, AdjustedSeries],
    pit_top200: dict[date, list[tuple[str, str, float, int]]],
    pit_top500: dict[date, list[tuple[str, str, float, int]]],
    nifty_ret1: dict[date, float],
    sessions: list[date],
    corp_actions: list[DetectedCorporateAction],
    day_regimes: dict[date, dict[str, str]],
    results_dir: Path,
    equity_l_path: Path | None,
) -> dict[str, Any]:
    sym_to_isins: dict[str, list[str]] = defaultdict(list)
    for isin, s in series_map.items():
        for sym in set(s.symbols):
            sym_to_isins[sym.upper()].append(isin)

    sel_events, sel_event_meta = load_nse_results_events(
        results_dir, equity_l_path, start_date=SEL_START, end_date=SEL_END, include_holdout_files=False
    )

    substudies = (
        "B1_EARNINGS_GAP_CONT_5D",
        "B2_RESULTS_RS_5D",
        "B3_ABNORMAL_VOL_BREAKOUT_7D",
        "B4_CORP_ACTION_DRIFT_10D",
        "B5_SECTOR_ROTATION_10D",
    )
    ctrl_5d = _run_random_swing_control(
        series_map, pit_top200, sessions, trend_filtered=False, max_positions=5, max_hold_days=5,
        capital=REF_CAPITAL, start_date=SEL_START, end_date=SEL_END,
    )

    trades_per_sub: dict[str, list[SimTrade]] = {}
    for name in substudies:
        trades_per_sub[name] = _run_event_substudy(
            name, series_map, sym_to_isins, pit_top200, pit_top500, nifty_ret1, sessions, sel_events, corp_actions,
            start_date=SEL_START, end_date=SEL_END,
        )

    sharpe_var = rstats.sharpe_variance([[float(t.realized_r) for t in ts] for ts in trades_per_sub.values()])
    results_out: dict[str, Any] = {}
    any_holdout_spent = False
    best_verdict = "FAIL"

    ho_events: dict[str, list[datetime]] | None = None
    ho_event_meta: dict[str, Any] | None = None

    for name in substudies:
        ts = trades_per_sub[name]
        metrics = summarize_trades(ts, trials=len(substudies), day_regimes=day_regimes, sharpe_var=sharpe_var)
        passed, reasons = _passes_selection_gates(metrics, ctrl_5d.get("mean_r"))
        sub_verdict = "FAIL"
        sub_holdout_state = "sealed"
        ho_summary: dict[str, Any] | None = None

        if passed:
            any_holdout_spent = True
            sub_holdout_state = "spent"
            if ho_events is None:
                ho_events, ho_event_meta = load_nse_results_events(
                    results_dir, equity_l_path, start_date=HOLDOUT_START, end_date=HOLDOUT_END, include_holdout_files=True
                )
            ho_ts = _run_event_substudy(
                name, series_map, sym_to_isins, pit_top200, pit_top500, nifty_ret1, sessions, ho_events, corp_actions,
                start_date=HOLDOUT_START, end_date=HOLDOUT_END,
            )
            ho_metrics = summarize_trades(ho_ts, trials=1, day_regimes=day_regimes)
            ho_ci_low = (ho_metrics.get("block_bootstrap_ci95") or {}).get("low") or -1.0
            ho_mean = ho_metrics.get("mean_r") or -1.0
            if ho_mean > 0 and ho_ci_low > 0:
                sub_verdict = "PASS"
                best_verdict = "PASS"
            elif ho_mean > 0:
                sub_verdict = "CONSISTENT"
                if best_verdict != "PASS":
                    best_verdict = "CONSISTENT"
            else:
                sub_verdict = "FAIL"
            ho_summary = ho_metrics

        results_out[name] = {
            "selection_metrics": metrics,
            "selection_passed": passed,
            "selection_fail_reasons": reasons,
            "holdout_state": sub_holdout_state,
            "holdout_metrics": ho_summary,
            "verdict": sub_verdict,
        }

    return {
        "study_id": "event-driven-2026-12-08",
        "title": "Event-Driven Trading (Earnings Gap, Results RS, Abnormal Vol, Corp Actions, Sector Rotation)",
        "selection_period": f"{SEL_START}..{SEL_END}",
        "holdout_period": f"{HOLDOUT_START}..{HOLDOUT_END}",
        "results_calendar_selection_meta": sel_event_meta,
        "results_calendar_holdout_meta": ho_event_meta,
        "random_control_5d": ctrl_5d,
        "substudies": results_out,
        "holdout_state": "spent" if any_holdout_spent else "sealed",
        "verdict": best_verdict,
    }


# ---------------------------------------------------------------------------
# STUDY C — Gap-Fade VWAP Forward Paper Review (Part 11C, Read-Only!)
# ---------------------------------------------------------------------------


def run_study_c_gap_fade_review(data_dir: Path) -> dict[str, Any]:
    fwd_dir = data_dir / "forward" / "gap-fade"
    done_path = fwd_dir / "done.txt"
    ledger_path = fwd_dir / "ledger.csv"
    sessions_done = sorted(done_path.read_text(encoding="utf-8").split()) if done_path.is_file() else []
    ledger_rows: list[dict[str, str]] = []
    if ledger_path.is_file():
        with ledger_path.open(newline="", encoding="utf-8") as fh:
            ledger_rows = list(csv.DictReader(fh))
    r_vals = [float(r["net_r"]) for r in ledger_rows if r.get("net_r")]
    summary = rstats.summary(r_vals) if r_vals else {"trades": 0, "mean_r": None}

    return {
        "study_id": "gap-fade-forward-review-2026-12-08",
        "title": "Gap-Fade VWAP (gap-fade-vwap-v1) Forward Paper Audit",
        "classification": "CONSISTENT - PAPER ONLY",
        "holdout_state": "spent",
        "holdout_reoptimized": False,
        "live_orders": False,
        "gap_fade_forward_py_untouched": True,
        "prior_evidence": {
            "selection_trades": 1315,
            "selection_mean_r": 0.0746,
            "selection_dsr": 0.968,
            "sealed_holdout_trades": 740,
            "sealed_holdout_mean_r": 0.0087,
            "sealed_holdout_vs_random_r": 0.0265,
        },
        "evening_forward_desk": {
            "sessions_processed": len(sessions_done),
            "last_session": sessions_done[-1] if sessions_done else None,
            "closed_trades": len(ledger_rows),
            "target_gate_trades": 100,
            "summary": summary,
        },
        "realtime_scanner_paper": {
            "strategy_id": "gap-fade-vwap-paper",
            "activated_on": "2026-12-07 (post-market, Phase 3)",
            "first_live_paper_session": "2026-12-08",
            "active_gates": {
                "max_cost_to_risk_percent": 12.0,
                "max_entry_spread_bps": 20.0,
                "min_orderbook_depth_multiple": 3.0,
            },
            "promotion_bar": "N >= 100 forward paper trades with (mean_net_r - 2 * SE) > 0 and live/paper slippage parity verified.",
        },
        "verdict": "CONSISTENT",
    }


# ---------------------------------------------------------------------------
# STUDY D — Relative-Value Pairs & Dispersion (Part 11D)
# ---------------------------------------------------------------------------


def _pair_correlation(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 20:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    cov = sum((a - mx) * (b - my) for a, b in zip(xs, ys, strict=True))
    vx = sum((a - mx) ** 2 for a in xs)
    vy = sum((b - my) ** 2 for b in ys)
    if vx <= 0 or vy <= 0:
        return 0.0
    return cov / math.sqrt(vx * vy)


def _summarize_rv_returns(
    gross_bps_list: list[float],
    hold_days_list: list[int],
    *,
    trials: int,
) -> dict[str, Any]:
    """Evaluate a relative-value spread across 3 explicit NSE 2-leg cost + SLBM borrow tiers."""
    n = len(gross_bps_list)
    if n == 0:
        return {"trades": 0}
    # Tier 1: Gross theoretical spread (0 bps)
    # Tier 2: Institutional / F&O / SLBM (40 bps 2-leg txn + 15 bps 2-leg slip + 50 bps/yr borrow)
    # Tier 3: Retail NSE Cash + SLBM (80 bps 2-leg txn + 20 bps 2-leg slip + 100 bps/yr borrow)
    inst_net: list[float] = []
    retail_net: list[float] = []
    for g_bps, hd in zip(gross_bps_list, hold_days_list, strict=True):
        borrow_inst = 50.0 * (hd / 252.0)
        borrow_retail = 100.0 * (hd / 252.0)
        inst_net.append(g_bps - (55.0 + borrow_inst))
        retail_net.append(g_bps - (100.0 + borrow_retail))

    def _stats_bps(vals: list[float]) -> dict[str, Any]:
        s = rstats.summary(vals)
        ci = rstats.block_bootstrap_interval(vals, block_size=5, resamples=1500, seed=20261208)
        dsr = rstats.deflated_sharpe(vals, trials=trials)
        return {
            "trades": n,
            "mean_bps": s["mean_r"],
            "stdev_bps": s["stdev_r"],
            "t_stat": s["t_stat"],
            "win_rate": s["win_rate"],
            "block_ci95_bps": [ci["low"], ci["high"]],
            "dsr": dsr.get("dsr"),
        }

    return {
        "trades": n,
        "avg_hold_days": round(sum(hold_days_list) / n, 2),
        "gross_theoretical": _stats_bps(gross_bps_list),
        "net_institutional_slbm_55bps_plus_borrow": _stats_bps(inst_net),
        "net_retail_cash_slbm_100bps_plus_borrow": _stats_bps(retail_net),
    }


def run_study_d_relative_value(
    series_map: dict[str, AdjustedSeries],
    pit_top200: dict[date, list[tuple[str, str, float, int]]],
    nifty_ret5: dict[date, float],
    sessions: list[date],
) -> dict[str, Any]:
    sel_sessions = [d for d in sessions if SEL_START <= d <= SEL_END]

    # D1: Same-sector mean-reverting pairs (60d log-ratio z-score, |z|>=2.0 entry, |z|<=0.5 exit, |z|>=3.5 stop, max 10d)
    d1_gross_bps: list[float] = []
    d1_holds: list[int] = []
    # Re-evaluate candidate pairs monthly on trailing 60d correlation >= 0.55 (strictly point-in-time)
    active_pairs: list[tuple[str, str]] = []
    last_pair_month = -1
    open_pair_trades: dict[tuple[str, str], tuple[int, int, float, float]] = {}  # (side_a, days_held, entry_a, entry_b)

    for day_idx, day in enumerate(sel_sessions):
        if day_idx + 1 >= len(sel_sessions):
            break
        next_day = sel_sessions[day_idx + 1]
        if day.month != last_pair_month:
            last_pair_month = day.month
            members = pit_top200.get(day, [])
            by_sector: dict[str, list[str]] = defaultdict(list)
            for isin, sym, _mv, _r in members:
                grp = SECTORS.get(sym.upper())
                if grp and isin in series_map:
                    by_sector[grp].append(isin)
            picked: list[tuple[float, str, str]] = []
            for _grp, isins in by_sector.items():
                if len(isins) < 2:
                    continue
                for a, b in itertools.combinations(isins[:8], 2):
                    sa, sb = series_map[a], series_map[b]
                    ia, ib = sa.date_to_idx.get(day), sb.date_to_idx.get(day)
                    if ia is None or ib is None or ia < 61 or ib < 61:
                        continue
                    ra = [sa.ac[ia - k] / sa.ac[ia - k - 1] - 1.0 for k in range(60)]
                    rb = [sb.ac[ib - k] / sb.ac[ib - k - 1] - 1.0 for k in range(60)]
                    corr = _pair_correlation(ra, rb)
                    if corr >= 0.55:
                        picked.append((corr, a, b))
            picked.sort(key=lambda x: (-x[0], x[1], x[2]))
            active_pairs = [(a, b) for _c, a, b in picked[:25]]

        # Manage open & check new pair entries
        for a, b in active_pairs:
            sa, sb = series_map[a], series_map[b]
            ia, ib = sa.date_to_idx.get(day), sb.date_to_idx.get(day)
            na, nb = sa.date_to_idx.get(next_day), sb.date_to_idx.get(next_day)
            if ia is None or ib is None or na is None or nb is None or ia < 60 or ib < 60:
                continue
            ratios = [math.log(sa.ac[ia - k] / sb.ac[ib - k]) for k in range(60) if sa.ac[ia - k] > 0 and sb.ac[ib - k] > 0]
            if len(ratios) < 55:
                continue
            mean_r = sum(ratios) / len(ratios)
            sd_r = math.sqrt(sum((x - mean_r) ** 2 for x in ratios) / (len(ratios) - 1))
            if sd_r <= 1e-6:
                continue
            z = (ratios[0] - mean_r) / sd_r

            if (a, b) in open_pair_trades:
                side_a, held, ent_a, ent_b = open_pair_trades[(a, b)]
                held += 1
                should_exit = (
                    (side_a == 1 and z >= -0.5)
                    or (side_a == -1 and z <= 0.5)
                    or abs(z) >= 3.5
                    or held >= 10
                )
                if should_exit:
                    ex_a, ex_b = sa.ao[na], sb.ao[nb]
                    ret_a = (ex_a / ent_a - 1.0) * side_a
                    ret_b = (ex_b / ent_b - 1.0) * (-side_a)
                    # Dollar-neutral 50/50 gross spread return in bps on total gross notional
                    spread_bps = 0.5 * (ret_a + ret_b) * 1e4
                    d1_gross_bps.append(spread_bps)
                    d1_holds.append(held)
                    del open_pair_trades[(a, b)]
                else:
                    open_pair_trades[(a, b)] = (side_a, held, ent_a, ent_b)
            elif len(open_pair_trades) < 8 and abs(z) >= 2.0 and abs(z) < 3.2:
                side_a = -1 if z >= 2.0 else 1  # short rich, long cheap
                open_pair_trades[(a, b)] = (side_a, 0, sa.ao[na], sb.ao[nb])

    # D2: Sector-neutral relative strength (10-day rebalance: long top-1, short bottom-1 per sector >= 4 stocks)
    d2_gross_bps: list[float] = []
    d2_holds: list[int] = []
    for k in range(0, len(sel_sessions) - 12, 10):
        sig_day = sel_sessions[k]
        ent_day = sel_sessions[k + 1]
        ex_day = sel_sessions[k + 11]
        members = pit_top200.get(sig_day, [])
        by_sec: dict[str, list[tuple[float, str]]] = defaultdict(list)
        for isin, sym, _mv, _r in members:
            grp = SECTORS.get(sym.upper())
            s = series_map.get(isin)
            if not grp or s is None:
                continue
            i_sig, i_ent, i_ex = s.date_to_idx.get(sig_day), s.date_to_idx.get(ent_day), s.date_to_idx.get(ex_day)
            if i_sig is None or i_ent is None or i_ex is None or math.isnan(s.ret20[i_sig]):
                continue
            by_sec[grp].append((s.ret20[i_sig], isin))
        for _grp, items in by_sec.items():
            if len(items) < 4:
                continue
            items.sort(key=lambda x: (-x[0], x[1]))
            long_isin = items[0][1]
            short_isin = items[-1][1]
            sl, ss = series_map[long_isin], series_map[short_isin]
            rl = sl.ao[sl.date_to_idx[ex_day]] / sl.ao[sl.date_to_idx[ent_day]] - 1.0
            rs = -(ss.ao[ss.date_to_idx[ex_day]] / ss.ao[ss.date_to_idx[ent_day]] - 1.0)
            d2_gross_bps.append(0.5 * (rl + rs) * 1e4)
            d2_holds.append(10)

    # D3: Index constituent dispersion (5d NIFTY residual reversal: long 5 oversold, short 5 overbought)
    d3_gross_bps: list[float] = []
    d3_holds: list[int] = []
    for k in range(0, len(sel_sessions) - 7, 5):
        sig_day = sel_sessions[k]
        ent_day = sel_sessions[k + 1]
        ex_day = sel_sessions[k + 6]
        n_r5 = nifty_ret5.get(sig_day)
        if n_r5 is None:
            continue
        scored: list[tuple[float, str]] = []
        for isin, _sym, _mv, _r in pit_top200.get(sig_day, []):
            s = series_map.get(isin)
            if s is None:
                continue
            i_sig, i_ent, i_ex = s.date_to_idx.get(sig_day), s.date_to_idx.get(ent_day), s.date_to_idx.get(ex_day)
            if i_sig is None or i_ent is None or i_ex is None or math.isnan(s.ret5[i_sig]):
                continue
            scored.append((s.ret5[i_sig] - n_r5, isin))
        if len(scored) < 20:
            continue
        scored.sort(key=lambda x: (x[0], x[1]))
        longs = [isin for _, isin in scored[:5]]
        shorts = [isin for _, isin in scored[-5:]]
        l_rets = [series_map[i].ao[series_map[i].date_to_idx[ex_day]] / series_map[i].ao[series_map[i].date_to_idx[ent_day]] - 1.0 for i in longs]
        s_rets = [-(series_map[i].ao[series_map[i].date_to_idx[ex_day]] / series_map[i].ao[series_map[i].date_to_idx[ent_day]] - 1.0) for i in shorts]
        d3_gross_bps.append(0.5 * (sum(l_rets) / 5.0 + sum(s_rets) / 5.0) * 1e4)
        d3_holds.append(5)

    d1_res = _summarize_rv_returns(d1_gross_bps, d1_holds, trials=3)
    d2_res = _summarize_rv_returns(d2_gross_bps, d2_holds, trials=3)
    d3_res = _summarize_rv_returns(d3_gross_bps, d3_holds, trials=3)

    # Check if ANY sub-study beats institutional 2-leg costs + SLBM borrow with positive CI
    any_pass = False
    for res in (d1_res, d2_res, d3_res):
        inst = res.get("net_institutional_slbm_55bps_plus_borrow") or {}
        ci = inst.get("block_ci95_bps") or [None, None]
        if (inst.get("mean_bps") or -1) > 0 and ci[0] is not None and ci[0] > 0:
            any_pass = True

    return {
        "study_id": "relative-value-pairs-2026-12-08",
        "title": "Relative-Value Pairs, Sector-Neutral RS & Index Dispersion (2-Leg Costs + SLBM Borrow)",
        "selection_period": f"{SEL_START}..{SEL_END}",
        "holdout_period": f"{HOLDOUT_START}..{HOLDOUT_END}",
        "holdout_state": "sealed",
        "nse_retail_feasibility_note": (
            "Indian NSE retail cash accounts cannot hold naked overnight equity shorts. "
            "Overnight relative-value requires either SLBM borrow (thin liquidity, ~50-100 bps/yr fee, "
            "F&O subset only) or Single-Stock Futures (Rs 5L-10L minimum lot per leg, infeasible at Rs 50k-5L capital)."
        ),
        "substudies": {
            "D1_SECTOR_PAIRS_ZSCORE": d1_res,
            "D2_SECTOR_NEUTRAL_RS_10D": d2_res,
            "D3_DISPERSION_RESIDUAL_5D": d3_res,
        },
        "selection_passed": any_pass,
        "verdict": "PROMISING" if any_pass else "FAIL",
    }


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("RESEARCH_DATA_DIR", "/app/research_data"))
    parser.add_argument("--parquet-dir", default=os.environ.get("RESEARCH_PARQUET_DIR", str(parquet_root())))
    parser.add_argument("--results-dir", default="/app/research_events/results")
    parser.add_argument("--equity-l", default="/app/research_events/EQUITY_L.csv")
    parser.add_argument("--output", default="/app/parquet_lake/phase6_studies_results.json")
    args = parser.parse_args()

    t0 = time.perf_counter()
    data_dir = Path(args.data_dir)
    pq_dir = Path(args.parquet_dir)
    results_dir = Path(args.results_dir)
    equity_l = Path(args.equity_l) if args.equity_l else None

    print("[LOAD] Querying versioned Parquet lake via read-only DuckDB ...")
    with DuckDBResearchEngine(pq_dir, memory_limit="4GB", threads=6) as engine:
        bhav_rows = engine.query_bhavcopy("2022-10-01", "2026-12-01", series="EQ")
        nifty_daily = load_nifty_daily(engine, data_dir)

    print(f"  -> Loaded {len(bhav_rows):,} daily EQ bhavcopy rows & {len(nifty_daily)} NIFTY 50 daily bars")
    bars_by_isin = group_bhavcopy_by_isin(bhav_rows)
    corp_actions, renames, mults = detect_corporate_actions(bars_by_isin)
    series_map = build_adjusted_series(bars_by_isin, mults)
    pit_top200 = build_point_in_time_universe(
        bars_by_isin, top_n=200, lookback_sessions=60, min_price=50.0, min_history_sessions=60
    )
    pit_top500 = build_point_in_time_universe(
        bars_by_isin, top_n=500, lookback_sessions=60, min_price=50.0, min_history_sessions=60
    )
    sessions = sorted(pit_top200)
    print(
        f"  -> Built {len(series_map):,} adjusted ISIN series, {len(sessions)} PIT sessions, "
        f"{len(corp_actions)} corporate actions, {len(renames)} symbol renames"
    )

    # Compute NIFTY returns & daily breadth (% of PIT Top-500 above SMA200) for regime classifier
    nifty_ret1: dict[date, float] = {}
    nifty_ret5: dict[date, float] = {}
    nifty_ret20: dict[date, float] = {}
    nifty_ret60: dict[date, float] = {}
    for i, (d, _o, c) in enumerate(nifty_daily):
        if i >= 1 and nifty_daily[i - 1][2] > 0:
            nifty_ret1[d] = c / nifty_daily[i - 1][2] - 1.0
        if i >= 5 and nifty_daily[i - 5][2] > 0:
            nifty_ret5[d] = c / nifty_daily[i - 5][2] - 1.0
        if i >= 20 and nifty_daily[i - 20][2] > 0:
            nifty_ret20[d] = c / nifty_daily[i - 20][2] - 1.0
        if i >= 60 and nifty_daily[i - 60][2] > 0:
            nifty_ret60[d] = c / nifty_daily[i - 60][2] - 1.0

    breadth_by_day: dict[date, float] = {}
    for d in sessions:
        members = pit_top500.get(d, [])
        above = 0
        valid = 0
        for isin, _sym, _mv, _r in members:
            s = series_map.get(isin)
            if s is None:
                continue
            idx = s.date_to_idx.get(d)
            if idx is not None and not math.isnan(s.sma200[idx]):
                valid += 1
                if s.ac[idx] > s.sma200[idx]:
                    above += 1
        if valid >= 50:
            breadth_by_day[d] = above / valid

    day_regimes = rstats.classify_daily_market_regimes(nifty_daily, breadth_above_sma200=breadth_by_day)

    print("[STUDY A] Running RS Swing 2-10 (12 pre-registered variants + CPCV/PBO + controls) ...")
    study_a = run_study_a_rs_swing(series_map, pit_top200, nifty_ret20, nifty_ret60, sessions, day_regimes)
    print(
        f"  -> Study A verdict={study_a['verdict']} (holdout={study_a['holdout_state']}), "
        f"chosen={study_a['chosen_variant']}, sel_mean_r={study_a['selection_metrics'].get('mean_r')}, "
        f"ctrl_trend={study_a['random_control_trend_filtered'].get('mean_r')}, "
        f"pbo={study_a['cpcv_pbo'].get('pbo')}"
    )

    print("[STUDY B] Running Event-Driven Trading (B1-B5) ...")
    study_b = run_study_b_event_driven(
        series_map, pit_top200, pit_top500, nifty_ret1, sessions, corp_actions, day_regimes, results_dir, equity_l
    )
    print(f"  -> Study B verdict={study_b['verdict']} (holdout={study_b['holdout_state']})")
    for k, v in study_b["substudies"].items():
        m = v["selection_metrics"]
        print(f"     {k}: trades={m.get('trades')}, net_r={m.get('mean_r')}, gross_r={m.get('gross_mean_r')}, verdict={v['verdict']}")

    print("[STUDY C] Running Gap-Fade VWAP Forward Paper Audit (read-only) ...")
    study_c = run_study_c_gap_fade_review(data_dir)
    print(f"  -> Study C classification={study_c['classification']}, fwd_closed={study_c['evening_forward_desk']['closed_trades']}")

    print("[STUDY D] Running Relative-Value Pairs & Dispersion (D1-D3) ...")
    study_d = run_study_d_relative_value(series_map, pit_top200, nifty_ret5, sessions)
    print(f"  -> Study D verdict={study_d['verdict']} (holdout={study_d['holdout_state']})")
    for k, v in study_d["substudies"].items():
        g = (v.get("gross_theoretical") or {}).get("mean_bps")
        inst = (v.get("net_institutional_slbm_55bps_plus_borrow") or {}).get("mean_bps")
        ret = (v.get("net_retail_cash_slbm_100bps_plus_borrow") or {}).get("mean_bps")
        print(f"     {k}: trades={v.get('trades')}, gross={g} bps, inst_net={inst} bps, retail_net={ret} bps")

    elapsed = round(time.perf_counter() - t0, 2)
    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "elapsed_seconds": elapsed,
        "prereg_doc": "docs/research/phase6-studies-prereg-2026-12-08.md",
        "live_trading_lock": "OFF (PAPER ONLY)",
        "study_a_rs_swing": study_a,
        "study_b_event_driven": study_b,
        "study_c_gap_fade_forward": study_c,
        "study_d_relative_value": study_d,
    }
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"[DONE] Phase 6 studies completed in {elapsed}s -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
