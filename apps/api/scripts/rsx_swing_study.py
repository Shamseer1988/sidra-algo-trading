"""RSX-1 swing study: relative-strength leaders with a risk-off exit and a drawdown brake.

RESEARCH ONLY. Reads NSE cash bhavcopies (every share, delisted ones included) and the
NIFTY 50 daily file, simulates a Rs 10 lakh long-only delivery portfolio day by day with
costs and capital-gains tax, and prints a report (and a JSON file). Imports nothing from
the application, touches no database and cannot place an order. It reuses the loaders,
price adjustment, universe, costs, tax and statistics of ``trend_swing_study.py`` (T2/T2B).

Rules, periods and pass gates: docs/research/rsx-swing-prereg-2026-12-21.md.
How to run it on the research VM: docs/research/RSX_SWING_STUDY_README.md.

    python -I rsx_swing_study.py --cm-dir /cm/day --cm-dir /cm/val --nifty NIFTY_day.json \
        --period in_sample --json rsx_in_sample.json

Variants (all reported, Bonferroni over four):
    V0_T2B           T2B exactly as trend_swing_study.py runs it (engine check: 2010-Jun 2025 gave
                     14.23% after tax, -35.7% drawdown)
    V1_RSX           RSX-1 as written
    V2_RSX_NO_BRAKE  RSX-1 without the drawdown brake
    V3_RSX_NO_OFF    RSX-1 without the regime OFF sell-all
"""

from __future__ import annotations

import argparse
import bisect
import csv
import gzip
import json
import math
import random
import statistics
import sys
from array import array
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pro_swing_study as ps  # noqa: E402
import trend_swing_study as tsw  # noqa: E402

# ---------------------------------------------------------------- fixed rules (pre-registered)

PERIODS = {
    "in_sample": (date(2010, 1, 1), date(2020, 12, 31)),
    "out_of_sample": (date(2021, 1, 1), date(2025, 6, 30)),
    "seen_market": (date(2025, 7, 1), date(2026, 11, 30)),
}
VARIANTS = ("V0_T2B", "V1_RSX", "V2_RSX_NO_BRAKE", "V3_RSX_NO_OFF")
CI_LEVEL = 1 - 0.05 / 4

CAPITAL = 1_000_000.0
UNIVERSE_N = 200  # trade only the 200 most liquid shares (60-session median traded value)
BREADTH_N = 500  # breadth is measured on the top 500
BREADTH_MIN = 0.5
RS_TOP = 0.90  # entry: top 10% by 126-session excess return over NIFTY
RS_EXIT = 0.70  # weekly exit: below the top 30%
NEAR_HIGH = 0.90  # close within 10% of its 252-session high
MAX_ATR_PCT = 0.04  # ATR(20) at most 4% of the close
STOP_ATR, STOP_MAX = 2.0, 0.08  # initial stop: 2 x ATR(20), never more than 8% below the fill
TRAIL_ATR, TRAIL_ATR_TIGHT = 3.0, 2.0
RISK = 0.006  # of equity per trade (half in CAUTION)
CAP = 0.10  # of equity per position
MAX_POS, MAX_POS_CAUTION = 12, 6
MAX_NEW_WEEK = 3
HEAT_CAP = 0.06
COOLDOWN = 5
SLIP = 0.0010  # 10 bps a side
CASH_YIELD = 0.06  # LIQUIDBEES on idle cash, a year
# drawdown brake: (level, from drawdown); level 1 halves risk and allows 1 new entry a week,
# 2 stops new entries and tightens trails, 3 cuts invested value to 30% of equity.
BRAKE_LEVELS = ((3, 0.11), (2, 0.08), (1, 0.05))
BRAKE_RESET = 0.04
BRAKE_ON_STREAK = 20
BRAKE_HALF_BELOW = 0.08
BRAKE_MAX_INVESTED = 0.30
SEED = 20261221
N_CONTROLS = 20

ON, CAUTION, OFF = "ON", "CAUTION", "OFF"


# ---------------------------------------------------------------- data


def load_market(cm_dirs: list[Path], end: date) -> tuple[list[date], dict[str, ps.Series]]:
    """``ps.load_market`` over several bhavcopy folders (selection + validation), each date once, none after ``end``."""
    files: dict[date, Path] = {}
    for folder in cm_dirs:
        for p in sorted(folder.iterdir()):
            if p.name.endswith(".csv.gz"):
                d = date.fromisoformat(p.name[:10])
                if d <= end:
                    files.setdefault(d, p)
    dates: list[date] = []
    series: dict[str, ps.Series] = {}
    for d in sorted(files):
        di = len(dates)
        dates.append(d)
        with gzip.open(files[d], "rt", newline="") as fh:
            rd = csv.reader(fh)
            next(rd, None)
            for row in rd:
                if len(row) < 9 or row[1] != "EQ":
                    continue
                try:
                    o, h, lo, c, pv, v = (float(x) for x in row[3:9])
                except ValueError:
                    continue
                if o <= 0 or c <= 0 or h <= 0 or lo <= 0:
                    continue
                s = series.get(row[0])
                if s is None:
                    s = series[row[0]] = ps.Series(row[0])
                s.di.append(di)
                s.o.append(o)
                s.h.append(h)
                s.l.append(lo)
                s.c.append(c)
                s.pv.append(pv)
                s.v.append(v)
    assert dates and dates[-1] <= end, "data after the period end was loaded"
    return dates, series


@dataclass
class Market:
    """Per market day: NIFTY checks, breadth, the regime state and the 126-session NIFTY return."""

    index: tsw.Index
    above200: list[bool]
    sma50_above200: list[bool]
    breadth: list[float]
    state: list[str]


def regime_state(above200: bool, structure: bool, breadth_ok: bool) -> str:
    score = int(above200) + int(structure) + int(breadth_ok)
    return ON if score == 3 else (CAUTION if score == 2 else OFF)


def load_market_state(path: Path, dates: list[date], end: date, series, uni500) -> Market:
    index = tsw.load_index(path, dates, end)
    rows = [r for r in json.loads(path.read_text()) if date.fromisoformat(r[0]) <= end]
    closes = array("d", (float(r[4]) for r in rows))
    s50, s200 = ps.rolling_mean(closes, 50), ps.rolling_mean(closes, 200)
    by = {date.fromisoformat(r[0]): k for k, r in enumerate(rows)}
    structure, last = [], None
    for d in dates:
        k = by.get(d, last)
        if d in by:
            last = k
        structure.append(k is not None and tsw._ok(s50[k], s200[k]) and s50[k] > s200[k])
    br = tsw.breadth(series, uni500)
    state = [regime_state(u, st, b > BREADTH_MIN) for u, st, b in zip(index.up, structure, br, strict=True)]
    return Market(index, list(index.up), structure, br, state)


# ---------------------------------------------------------------- signals


def entry_ok(s, i: int) -> bool:
    """Trend, near the 52-week high, and not too jumpy (adjusted prices)."""
    if not tsw._ok(s.sma50[i], s.sma200[i], s.hi252[i], s.atr20[i], s.ret126[i]):
        return False
    c = s.ac[i]
    return c > s.sma50[i] > s.sma200[i] and c >= NEAR_HIGH * s.hi252[i] and s.atr20[i] <= MAX_ATR_PCT * c


def rsx_signals(dates, series, uni200, mkt: Market) -> tuple[dict[int, list[tsw.Signal]], dict[int, dict]]:
    """Week-end signals (not on OFF days), best risk-adjusted strength first; and the weekly RS percentiles."""
    sigs: dict[int, list[tsw.Signal]] = {}
    rs_weekly: dict[int, dict] = {}
    for di in range(len(dates)):
        if not tsw.is_week_end(dates, di):
            continue
        members = uni200[di]
        rs = tsw.rs_percentiles(members, series, mkt.index, di)
        rs_weekly[di] = rs
        if mkt.state[di] == OFF:
            continue
        out = []
        for sym, i, r in members:
            s = series[sym]
            p = rs.get(sym)
            if p is None or p < RS_TOP or not entry_ok(s, i):
                continue
            excess = s.ret126[i] - mkt.index.ret126[di]
            out.append(tsw.Signal(sym, i, excess / (s.atr20[i] / s.ac[i]), r, stop_dist=STOP_ATR * s.atr20[i]))
        if out:
            out.sort(key=lambda g: (-g.score, g.sym))
            sigs[di] = out
    return sigs, rs_weekly


def initial_stop(fill_adj: float, atr_dist: float) -> float:
    """2 x ATR(20) below the fill, but never more than 8% below it."""
    return fill_adj - min(atr_dist, STOP_MAX * fill_adj)


# ---------------------------------------------------------------- the drawdown brake


@dataclass
class Brake:
    level: int = 0
    on_streak: int = 0

    def update(self, drawdown: float, state: str) -> int:
        """``drawdown`` as a positive fraction below the peak. Steps up at once; steps down only on recovery."""
        self.on_streak = self.on_streak + 1 if state == ON else 0
        raw = next((lvl for lvl, at in BRAKE_LEVELS if drawdown >= at), 0)
        if raw >= self.level:
            self.level = raw
        elif drawdown < BRAKE_RESET:
            self.level = 0
        elif self.on_streak >= BRAKE_ON_STREAK and drawdown < BRAKE_HALF_BELOW:
            self.level = min(self.level, 1)
        return self.level


# ---------------------------------------------------------------- the portfolio


@dataclass
class Config:
    brake: bool = True
    off_exit: bool = True
    cost_mult: float = 1.0
    capital: float = CAPITAL
    tax: bool = True
    cash_yield: float = CASH_YIELD


@dataclass
class RunX(tsw.Run):
    brake_days: dict[int, int] = field(default_factory=dict)
    state_days: dict[str, int] = field(default_factory=dict)
    cash_income: float = 0.0


def simulate(
    dates,
    series,
    uni200,
    mkt: Market,
    sigs,
    rs_weekly,
    *,
    start: date,
    cfg: Config,
    forced: dict[int, int] | None = None,
    pool=None,
    rng: random.Random | None = None,
) -> RunX:
    """One RSX portfolio, day by day. ``forced`` (control mode): entries per fill day, drawn from ``pool``."""
    run = RunX()
    cash = cfg.capital
    cm = cfg.cost_mult
    held: dict[str, tsw.Pos] = {}
    sold_on: dict[str, int] = {}
    realized: dict[int, list[float]] = {}
    unpaid: set[int] = set()
    first = bisect.bisect_left(dates, start)
    prev_equity = peak = cfg.capital
    prev_day = dates[first]
    brake = Brake()
    new_this_week = 0

    def sell(p: tsw.Pos, adj_price: float, di: int, reason: str) -> None:
        nonlocal cash
        gross = p.units * adj_price * (1 - p.slip * cm)
        ch = tsw.leg_charges(gross, False) * cm
        proceeds = gross - ch
        cash += proceeds
        run.costs += ch + p.units * adj_price * p.slip * cm
        gain = proceeds - p.basis
        rec = realized.setdefault(tsw.fy(dates[di]), [0.0, 0.0])
        rec[0 if (dates[di] - p.entry_date).days <= 365 else 1] += gain
        unpaid.add(tsw.fy(dates[di]))
        run.trades.append(
            tsw.TradeRec(p.sym, p.entry_date, dates[di], di - p.entry_di + 1, gain / p.basis, gain, reason)
        )
        del held[p.sym]
        sold_on[p.sym] = di

    for di in range(first, len(dates)):
        today = dates[di]
        # idle cash in a liquid ETF; its gain is taxed as short-term in the year it is earned
        if cash > 0 and cfg.cash_yield:
            income = cash * ((1 + cfg.cash_yield) ** ((today - prev_day).days / 365) - 1)
            cash += income
            run.cash_income += income
            realized.setdefault(tsw.fy(today), [0.0, 0.0])[0] += income
            unpaid.add(tsw.fy(today))
        prev_day = today
        if cfg.tax and today.month >= 7:
            for y in sorted(unpaid):
                if y <= tsw.fy(today) - 1:
                    t = tsw.fy_tax(*realized.get(y, [0.0, 0.0]))
                    cash -= t
                    run.tax_paid += t
                    unpaid.discard(y)
        if di > first and tsw.is_week_end(dates, di - 1):
            new_this_week = 0
        for p in list(held.values()):
            s = series[p.sym]
            if bisect.bisect_left(s.di, di) >= len(s.di):
                sell(p, s.ac[len(s) - 1], di, "delisted")
        for p in list(held.values()):
            s = series[p.sym]
            i = s.own_index(di)
            if p.exit_next and i is not None:
                sell(p, s.ao[i], di, p.exit_next)
        # entries from yesterday's (week-end) signals, at today's open, under yesterday's state and brake
        if di > first:
            state = mkt.state[di - 1]
            level = brake.level if cfg.brake else 0
            risk = RISK * (0.5 if state == CAUTION else 1.0) * (0.5 if level >= 1 else 1.0)
            max_pos = MAX_POS_CAUTION if state == CAUTION else MAX_POS
            week_cap = 1 if level == 1 else MAX_NEW_WEEK
            allowed = state != OFF and level < 2
            n_new = 0
            if forced is not None:
                want = forced.get(di, 0)
                choices = list(pool.get(di - 1, [])) if want else []
                rng.shuffle(choices)
                todo = iter(
                    [
                        tsw.Signal(sym, i, 0.0, r, stop_dist=STOP_ATR * series[sym].atr20[i])
                        for sym, i, r in choices
                        if tsw._ok(series[sym].atr20[i])
                    ]
                )
                allowed = want > 0
            else:
                want = max(0, week_cap - new_this_week)
                todo = iter(sigs.get(di - 1, []))
            heat = 0.0
            for p in held.values():
                s = series[p.sym]
                k = tsw._close_on_or_before(s, di - 1)
                if k is not None:
                    heat += p.units * max(s.ac[k] - p.stop, 0.0)
            for g in todo if allowed else ():
                if n_new >= want or len(held) >= max_pos:
                    break
                if g.sym in held or di - sold_on.get(g.sym, -(10**9)) <= COOLDOWN:
                    continue
                s = series[g.sym]
                i = s.own_index(di)
                if i is None:
                    continue
                fill_raw = s.o[i] * (1 + SLIP * cm)
                fill_adj = s.ao[i] * (1 + SLIP * cm)
                stop = initial_stop(fill_adj, g.stop_dist)
                if not (0 < stop < fill_adj):
                    continue
                units = min(risk * prev_equity / (fill_adj - stop), CAP * prev_equity / fill_adj)
                if heat + units * (fill_adj - stop) > HEAT_CAP * prev_equity:
                    units = (HEAT_CAP * prev_equity - heat) / (fill_adj - stop)
                qty = math.floor(units * fill_adj / fill_raw)
                if qty <= 0:
                    continue
                spend = qty * fill_raw
                ch = tsw.leg_charges(spend, True) * cm
                if cash - spend - ch < 0:
                    qty = math.floor((cash - ch) / fill_raw)
                    if qty <= 0:
                        continue
                    spend = qty * fill_raw
                    ch = tsw.leg_charges(spend, True) * cm
                    if cash - spend - ch < 0:
                        continue
                cash -= spend + ch
                run.costs += ch + qty * s.o[i] * SLIP * cm
                units_held = qty * fill_raw / fill_adj
                held[g.sym] = tsw.Pos(g.sym, units_held, qty, fill_adj, today, di, stop, spend + ch, SLIP, fill_adj)
                heat += units_held * (fill_adj - stop)
                n_new += 1
            if n_new:
                run.entries_by_di[di] = n_new
                new_this_week += n_new
        # the day: hard stop against the low; then the close decides tomorrow's exits
        state = mkt.state[di]
        run.state_days[state] = run.state_days.get(state, 0) + 1
        tight = state == CAUTION or (cfg.brake and brake.level >= 2)
        rs = rs_weekly.get(di)
        for p in list(held.values()):
            s = series[p.sym]
            i = s.own_index(di)
            if i is None:
                continue
            if s.al[i] <= p.stop:
                sell(p, min(s.ao[i], p.stop) if di != p.entry_di else p.stop, di, "stop")
                continue
            c = s.ac[i]
            p.maxc = max(p.maxc, c)
            p.exit_next = None
            if cfg.off_exit and state == OFF:
                p.exit_next = "regime OFF"
            elif tsw._ok(s.atr20[i]) and c < max(
                p.trail, p.maxc - (TRAIL_ATR_TIGHT if tight else TRAIL_ATR) * s.atr20[i]
            ):
                p.exit_next = "trail"
            elif tsw._ok(s.sma50[i]) and c < s.sma50[i]:
                p.exit_next = "below SMA50"
            elif rs is not None and tsw._rs_of(rs, series, mkt.index, p.sym, i, di) < RS_EXIT:
                p.exit_next = "RS rank"
            if tsw._ok(s.atr20[i]):
                p.trail = max(p.trail, p.maxc - (TRAIL_ATR_TIGHT if tight else TRAIL_ATR) * s.atr20[i])
        # mark to market, then the brake
        values = {}
        for p in held.values():
            s = series[p.sym]
            k = tsw._close_on_or_before(s, di)
            values[p.sym] = p.units * s.ac[k]
        pos_value = sum(values.values())
        eq = cash + pos_value
        peak = max(peak, eq)
        if cfg.brake:
            level = brake.update(1 - eq / peak, state)
            run.brake_days[level] = run.brake_days.get(level, 0) + 1
            if level == 3 and eq > 0:
                keep = pos_value - sum(values[p.sym] for p in held.values() if p.exit_next)
                weakest = sorted(
                    (p for p in held.values() if not p.exit_next),
                    key=lambda p: _strength(series[p.sym], di, mkt.index),
                )
                for p in weakest:
                    if keep <= BRAKE_MAX_INVESTED * eq:
                        break
                    p.exit_next = "drawdown brake"
                    keep -= values[p.sym]
        run.equity.append((today, eq))
        run.exposure.append(pos_value / eq if eq > 0 else 0.0)
        prev_equity = eq
    last = len(dates) - 1
    run.final_held = run.equity[-1][1] if run.equity else cfg.capital
    liq = cash
    pend = {y: list(v) for y, v in realized.items() if y in unpaid}
    for p in held.values():
        s = series[p.sym]
        k = tsw._close_on_or_before(s, last)
        gross = p.units * s.ac[k] * (1 - p.slip * cm)
        proceeds = gross - tsw.leg_charges(gross, False) * cm
        liq += proceeds
        rec = pend.setdefault(tsw.fy(dates[last]), [0.0, 0.0])
        rec[0 if (dates[last] - p.entry_date).days <= 365 else 1] += proceeds - p.basis
    run.final_after_tax = liq - (sum(tsw.fy_tax(*v) for v in pend.values()) if cfg.tax else 0.0)
    return run


def _strength(s, di: int, index: tsw.Index) -> float:
    k = tsw._close_on_or_before(s, di)
    r = s.ret126[k] if k is not None else math.nan
    base = index.ret126[di]
    return -math.inf if math.isnan(r) or math.isnan(base) else r - base


def control_pool(dates, series, uni200) -> dict[int, list[tuple[str, int, int]]]:
    return tsw.control_pool(dates, series, uni200)


# ---------------------------------------------------------------- evaluation


def gates(period: str, ev: dict) -> dict[str, bool]:
    st = ev["stats"]
    n = ev["nifty_cagr_after_tax"]
    mar = st["cagr_after_tax"] / -st["max_drawdown"] if st["max_drawdown"] < 0 else math.inf
    if period != "in_sample":
        return {
            "after-tax CAGR above NIFTY": st["cagr_after_tax"] > n,
            "max DD no worse than -20%": st["max_drawdown"] >= -0.20,
        }
    out = {
        "1 trades >= 150": st["trades"] >= 150,
        "2 after-tax CAGR >= NIFTY + 8 pts": st["cagr_after_tax"] >= n + 0.08,
        "3 max DD no worse than -18%": st["max_drawdown"] >= -0.18,
        "4 MAR (after-tax CAGR / max DD) >= 1.0": mar >= 1.0,
        "5 1.5x costs: after-tax CAGR >= NIFTY + 5 pts": ev["cagr_after_tax_1p5x"] >= n + 0.05,
        "6 monthly excess CI low > 0": ev["monthly_excess"][1] > 0,
        "7 excess > 0 in >= 2 of 3 sub-periods": sum(1 for v in ev["periods_excess"].values() if v > 0) >= 2,
    }
    if ev.get("lead"):
        out["8 lead over random entry CI low > 0"] = ev["lead"][1] > 0
    return out


SUBPERIODS = ((2010, 2014, "2010-14"), (2015, 2019, "2015-19"), (2020, 2020, "2020"))


def evaluate(period: str, cand: str, main, r15, r2, controls, nifty_curve, nifty_after_tax, capital=CAPITAL) -> dict:
    nm = dict(tsw.monthly_returns(nifty_curve, capital))
    st = tsw.stats(main, capital, nm)
    d0, d1 = date.fromisoformat(st["start"]), date.fromisoformat(st["end"])
    n_cagr = tsw.cagr(capital, nifty_after_tax, d0, d1)
    n_dd, _, _ = tsw.drawdown(nifty_curve)
    excess = [(d, r - nm[d]) for d, r in tsw.monthly_returns(main.equity, capital) if d in nm]
    m, lo, hi = ps.month_block_ci(excess, CI_LEVEL, SEED)
    periods = {}
    for a, b, label in SUBPERIODS:
        xs = [v for d, v in excess if a <= d.year <= b]
        if xs:
            periods[label] = statistics.fmean(xs)
    ev = {
        "candidate": cand,
        "period": period,
        "stats": st,
        "mar_after_tax": st["cagr_after_tax"] / -st["max_drawdown"] if st["max_drawdown"] < 0 else math.nan,
        "nifty_cagr_after_tax": n_cagr,
        "nifty_max_drawdown": n_dd,
        "monthly_excess": [m, lo, hi],
        "periods_excess": periods,
        "cagr_after_tax_1p5x": tsw.cagr(capital, r15.final_after_tax, d0, d1),
        "cagr_after_tax_2x": tsw.cagr(capital, r2.final_after_tax, d0, d1),
    }
    if controls:
        ctl_by_day: dict[date, list[float]] = {}
        for c in controls:
            for t in c.trades:
                ctl_by_day.setdefault(t.entry, []).append(t.net_pct)
        leads = [
            (t.entry, t.net_pct - statistics.fmean(ctl_by_day[t.entry])) for t in main.trades if t.entry in ctl_by_day
        ]
        ev["lead"] = list(ps.month_block_ci(leads, CI_LEVEL, SEED + 1))
        ev["lead_n"] = len(leads)
        ctl = sorted(tsw.cagr(capital, c.final_after_tax, d0, d1) for c in controls)
        ev["control_cagr_median"] = statistics.median(ctl)
    ev["checks"] = gates(period, ev)
    ev["verdict"] = "PASS" if all(ev["checks"].values()) else "FAIL"
    return ev


def report(ev: dict) -> str:
    st = ev["stats"]
    lines = [
        f"{ev['candidate']}   {ev['period']}   {st['start']}..{st['end']}",
        (
            f"  after-tax CAGR {st['cagr_after_tax']:.2%} (pre-tax {st['cagr_held']:.2%}; 1.5x costs"
            f" {ev['cagr_after_tax_1p5x']:.2%}; 2x {ev['cagr_after_tax_2x']:.2%})  vs NIFTY {ev['nifty_cagr_after_tax']:.2%}"
        ),
        (
            f"  max DD {st['max_drawdown']:.1%} on {st['max_drawdown_date']} (NIFTY {ev['nifty_max_drawdown']:.1%});"
            f"  MAR {ev['mar_after_tax']:.2f};  longest underwater {st['longest_underwater_sessions']} sessions"
        ),
        f"  Rs {CAPITAL:,.0f} -> {st['final_after_tax']:,.0f} after tax; costs Rs {st['costs_rs']:,.0f}, tax Rs {st['tax_rs']:,.0f}",
        (
            f"  trades {st['trades']}  win {st['win_rate']:.1%}  PF {st['profit_factor']:.2f}  avg win"
            f" {st['avg_win_pct']:+.1%} / loss {st['avg_loss_pct']:+.1%}  hold {st['avg_hold_sessions']:.0f} sessions"
        ),
        f"  exits {st['exit_reasons']}",
        (
            f"  Sharpe {st['sharpe']:.2f} Sortino {st['sortino']:.2f} vol {st['volatility']:.1%}  exposure avg"
            f" {st['avg_exposure']:.2f} max {st['max_exposure']:.2f}  profitable months {st['profitable_months']:.0%}"
        ),
        f"  monthly excess {ev['monthly_excess'][0]:+.3%} [{ev['monthly_excess'][1]:+.3%}, {ev['monthly_excess'][2]:+.3%}]"
        + ("  sub-periods " + "  ".join(f"{k} {v:+.3%}" for k, v in ev["periods_excess"].items())),
    ]
    if "lead" in ev:
        lines.append(
            f"  lead over random entry {ev['lead'][0]:+.2%} [{ev['lead'][1]:+.2%}, {ev['lead'][2]:+.2%}]"
            f" (n {ev['lead_n']}); control CAGR median {ev['control_cagr_median']:.2%}"
        )
    for key in ("regime_days", "brake_days"):
        if key in ev:
            lines.append(f"  {key.replace('_', ' ')} {ev[key]}")
    lines.append("  years " + " ".join(f"{y}:{r:+.0%}" for y, r in st["years"].items()))
    lines.append("  " + "  ".join(f"[{'x' if ok else ' '}] {k}" for k, ok in ev["checks"].items()))
    lines.append(f"  => {ev['verdict']}")
    return "\n".join(lines)


# ---------------------------------------------------------------- main


def run_period(
    cm_dirs: list[Path], nifty: Path, period: str, start: date, end: date, variants, n_controls: int, trades_csv=None
) -> dict:
    dates, series = load_market(cm_dirs, end)
    assert dates[-1] <= end, "data after the period end was loaded"
    for s in series.values():
        tsw.prepare(s)
    uni500 = tsw.build_universe(dates, series)
    uni200 = [[m for m in members if m[2] <= UNIVERSE_N] for members in uni500]
    mkt = load_market_state(nifty, dates, end, series, uni500)
    print(f"sessions {len(dates)} {dates[0]}..{dates[-1]}, shares {len(series)}", flush=True)
    nifty_curve, nifty_after_tax = tsw.nifty_run(mkt.index, dates, start, CAPITAL)
    out: dict = {"period": period, "start": start.isoformat(), "end": end.isoformat()}
    rule = "=" * 110
    print(rule)
    print(f"RSX-1 SWING STUDY  {period}  Rs {CAPITAL:,.0f}  {start}..{end}  no leverage  research only")
    print(rule)
    sigs, rs_weekly = rsx_signals(dates, series, uni200, mkt)
    pool = control_pool(dates, series, uni200)
    for cand in variants:
        if cand == "V0_T2B":
            b_uni, b_index, _br = tsw.s3b_inputs(series, uni500, mkt.index)
            t_sigs, t_rs = tsw.signals_for("T2B_RS_BREADTH", dates, series, b_uni, b_index)
            kw = {"start": start}
            args = ("T2B_RS_BREADTH", dates, series, b_uni, b_index, t_sigs, t_rs)
            main = tsw.simulate(*args, **kw)
            r15 = tsw.simulate(*args, cost_mult=1.5, **kw)
            r2 = tsw.simulate(*args, cost_mult=2.0, **kw)
            ev = evaluate(period, cand, main, r15, r2, [], nifty_curve, nifty_after_tax)
        else:
            cfg = Config(brake=cand != "V2_RSX_NO_BRAKE", off_exit=cand != "V3_RSX_NO_OFF")
            args = (dates, series, uni200, mkt, sigs, rs_weekly)
            main = simulate(*args, start=start, cfg=cfg)
            r15 = simulate(*args, start=start, cfg=Config(cfg.brake, cfg.off_exit, cost_mult=1.5))
            r2 = simulate(*args, start=start, cfg=Config(cfg.brake, cfg.off_exit, cost_mult=2.0))
            controls = []
            if cand == "V1_RSX":
                controls = [
                    simulate(
                        *args,
                        start=start,
                        cfg=cfg,
                        forced=main.entries_by_di,
                        pool=pool,
                        rng=random.Random(SEED + k),
                    )
                    for k in range(n_controls)
                ]
            ev = evaluate(period, cand, main, r15, r2, controls, nifty_curve, nifty_after_tax)
            ev["regime_days"] = main.state_days
            ev["brake_days"] = main.brake_days
            ev["cash_income_rs"] = main.cash_income
            if cand == "V1_RSX":
                no_yield = simulate(*args, start=start, cfg=Config(cfg.brake, cfg.off_exit, cash_yield=0.0))
                small = simulate(*args, start=start, cfg=Config(cfg.brake, cfg.off_exit, capital=200_000.0))
                ev["info_no_cash_yield"] = {
                    k: tsw.stats(no_yield, CAPITAL, {})[k] for k in ("cagr_after_tax", "max_drawdown")
                }
                ev["info_capital_2l"] = {
                    k: tsw.stats(small, 200_000.0, {})[k] for k in ("cagr_after_tax", "max_drawdown", "costs_rs")
                }
        ev["curve"] = [(d.isoformat(), v) for d, v in main.equity]
        out[cand] = ev
        print(report(ev), flush=True)
        if "info_no_cash_yield" in ev:
            print(
                f"  info: without cash yield CAGR {ev['info_no_cash_yield']['cagr_after_tax']:.2%};"
                f"  Rs 2L capital CAGR {ev['info_capital_2l']['cagr_after_tax']:.2%}"
                f" DD {ev['info_capital_2l']['max_drawdown']:.1%}",
                flush=True,
            )
        if trades_csv:
            with open(trades_csv.with_name(f"{trades_csv.stem}_{period}_{cand}.csv"), "w", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["symbol", "entry", "exit", "sessions", "net_pct", "net_rs", "reason"])
                for t in main.trades:
                    w.writerow([t.sym, t.entry, t.exit, t.days, f"{t.net_pct:.5f}", f"{t.net_rs:.2f}", t.reason])
    n_dd, n_trough, _ = tsw.drawdown(nifty_curve)
    print(
        f"NIFTY 50 buy-and-hold: after-tax CAGR"
        f" {tsw.cagr(CAPITAL, nifty_after_tax, nifty_curve[0][0], nifty_curve[-1][0]):.2%}  max DD {n_dd:.1%} on {n_trough}"
    )
    print(rule)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cm-dir", type=Path, action="append", required=True, help="bhavcopy folder; repeat for several")
    ap.add_argument("--nifty", type=Path, required=True)
    ap.add_argument("--period", choices=tuple(PERIODS), required=True)
    ap.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    ap.add_argument("--controls", type=int, default=N_CONTROLS)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--trades-csv", type=Path)
    a = ap.parse_args(argv)
    start, end = PERIODS[a.period]
    out = run_period(a.cm_dir, a.nifty, a.period, start, end, a.variants, a.controls, a.trades_csv)
    if a.json:
        a.json.write_text(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
