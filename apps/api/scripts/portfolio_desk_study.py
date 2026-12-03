"""Phase A: monthly rules-based NIFTY 200 portfolio with a Rs 1 lakh SIP, costs and tax.

RESEARCH ONLY. Reads NSE cash bhavcopies and NIFTY daily closes, prints a report.
Imports nothing from the application, touches no database and cannot place an
order. Rules and pass criteria: docs/research/portfolio-desk-prereg-2026-12-02.md.

    python -I portfolio_desk_study.py --cm-dir /cm --nifty NIFTY_day.json --json out.json
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import os
import sys
from array import array
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pro_swing_study as ps  # noqa: E402

END = date(2025, 6, 30)
FIRST_CONTRIBUTION = date(2010, 1, 1)
CONTRIBUTION = 100_000.0
N_HOLD, N_KEEP, N_UNIVERSE = 20, 40, 200
MIN_PRICE = 20.0
SLIP = 0.001
INDEX_BUY_COST = 0.0005
STCG, LTCG, LTCG_EXEMPT = 0.20, 0.125, 125_000.0
CI_LEVEL = 1 - 0.05 / 4
SUBPERIODS = ((2010, 2014, "2010-14"), (2015, 2019, "2015-19"), (2020, 2025, "2020-Jun25"))
VARIANTS = ("V1_MOM20", "V2_MOMLV20", "V3_MOMLV20_REGIME", "V4_LOWVOL20")


# ---------------------------------------------------------------- data


@dataclass
class Px:
    di: list[int]
    o: list[float]  # raw
    c: list[float]  # raw
    ao: list[float]  # adjusted
    ac: list[float]  # adjusted
    v: list[float]

    def at(self, di: int) -> int | None:
        k = bisect.bisect_left(self.di, di)
        return k if k < len(self.di) and self.di[k] == di else None

    def last_on_or_before(self, di: int) -> int | None:
        k = bisect.bisect_right(self.di, di) - 1
        return k if k >= 0 else None


def load(cm_dir: Path, end: date) -> tuple[list[date], dict[str, Px]]:
    dates, series = ps.load_market(cm_dir, end)
    out = {}
    for sym, s in series.items():
        m = ps.adjustment_multipliers(s.o, s.c, s.pv)
        out[sym] = Px(
            s.di,
            s.o,
            s.c,
            array("d", (a * b for a, b in zip(s.o, m, strict=True))),
            array("d", (a * b for a, b in zip(s.c, m, strict=True))),
            s.v,
        )
    return dates, out


def month_ends(dates: list[date]) -> list[int]:
    return [i for i in range(len(dates) - 1) if dates[i + 1].month != dates[i].month]


def scores_at(t: int, px: dict[str, Px]) -> dict[str, tuple[float, float, int]]:
    """Universe at market-day t: {symbol: (mom, vol, liquidity rank)}."""
    cands = []
    for sym, p in px.items():
        i = p.at(t)
        if i is None or i < 252 or p.c[i] < MIN_PRICE:
            continue
        if i - bisect.bisect_left(p.di, t - 251) + 1 < 230:
            continue
        vals = sorted(p.v[i - 125 : i + 1])
        med = vals[len(vals) // 2] if len(vals) % 2 else 0.5 * (vals[len(vals) // 2 - 1] + vals[len(vals) // 2])
        rets = [p.ac[k] / p.ac[k - 1] - 1 for k in range(i - 251, i + 1)]
        mu = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - mu) ** 2 for r in rets) / (len(rets) - 1))
        mom = p.ac[i - 21] / p.ac[i - 252] - 1
        cands.append((med, sym, mom, vol))
    cands.sort(key=lambda x: (-x[0], x[1]))
    return {sym: (mom, vol, r) for r, (_m, sym, mom, vol) in enumerate(cands[:N_UNIVERSE], start=1)}


def pct_rank(values: dict[str, float]) -> dict[str, float]:
    order = sorted(values, key=lambda k: (values[k], k))
    n = max(1, len(order) - 1)
    return {k: i / n for i, k in enumerate(order)}


def ranking(variant: str, uni: dict[str, tuple[float, float, int]]) -> list[str]:
    if variant == "V1_MOM20":
        score = {s: m for s, (m, v, r) in uni.items()}
    elif variant == "V4_LOWVOL20":
        score = {s: -v for s, (m, v, r) in uni.items()}
    else:
        rm = pct_rank({s: m for s, (m, v, r) in uni.items()})
        rv = pct_rank({s: -v for s, (m, v, r) in uni.items()})
        score = {s: rm[s] + rv[s] for s in uni}
    return sorted(score, key=lambda s: (-score[s], s))


def nifty_monthly(path: Path, dates: list[date]) -> tuple[dict[date, tuple[float, float]], dict[date, bool]]:
    rows = [r for r in json.loads(path.read_text()) if date.fromisoformat(r[0]) <= END]
    by = {date.fromisoformat(r[0]): (float(r[1]), float(r[4])) for r in rows}
    closes = [float(r[4]) for r in rows]
    sma = ps.rolling_mean(closes, 200)
    above = {date.fromisoformat(r[0]): (not math.isnan(sma[i])) and closes[i] > sma[i] for i, r in enumerate(rows)}
    return by, above


# ---------------------------------------------------------------- costs and tax


def leg_charges(value: float, is_buy: bool) -> float:
    brokerage = 20.0
    stt = value * 0.001
    exchange = value * (0.00297 + 0.0001) / 100
    sebi = value * 0.0001 / 100
    gst = 0.18 * (brokerage + exchange + sebi)
    stamp = value * 0.00015 if is_buy else 0.0
    dp = 0.0 if is_buy else 21.83
    return brokerage + stt + exchange + sebi + gst + stamp + dp


def fy(d: date) -> int:
    return d.year if d.month >= 4 else d.year - 1


def fy_tax(st: float, lt: float) -> float:
    if st < 0:
        lt += st
        st = 0.0
    return STCG * max(st, 0.0) + LTCG * max(lt - LTCG_EXEMPT, 0.0)


@dataclass
class Lot:
    units: float  # adjusted-price units
    basis: float  # rupees paid incl. buy charges
    bought: date


@dataclass
class Book:
    cash: float = 0.0
    lots: dict[str, list[Lot]] = field(default_factory=dict)
    realized: dict[int, list[float]] = field(default_factory=dict)  # fy -> [st, lt]
    costs: float = 0.0
    tax_paid: float = 0.0
    sold_value: float = 0.0
    delisted: int = 0

    def units(self, sym: str) -> float:
        return sum(lot.units for lot in self.lots.get(sym, []))

    def sell(self, sym: str, adj_price: float, when: date, mult: float) -> None:
        lots = self.lots.pop(sym, [])
        gross = sum(lot.units for lot in lots) * adj_price * (1 - SLIP * mult)
        if gross <= 0:
            return
        ch = leg_charges(gross, False) * mult
        proceeds = gross - ch
        self.cash += proceeds
        self.costs += ch + sum(lot.units for lot in lots) * adj_price * SLIP * mult
        self.sold_value += gross
        total_units = sum(lot.units for lot in lots)
        rec = self.realized.setdefault(fy(when), [0.0, 0.0])
        for lot in lots:
            share = proceeds * lot.units / total_units
            gain = share - lot.basis
            rec[0 if (when - lot.bought).days <= 365 else 1] += gain

    def buy(self, sym: str, budget: float, raw_open: float, adj_open: float, when: date, mult: float) -> bool:
        fill = raw_open * (1 + SLIP * mult)
        qty = math.floor(max(0.0, budget - leg_charges(budget, True) * mult) / fill)
        if qty <= 0:
            return False
        spend_shares = qty * fill
        ch = leg_charges(spend_shares, True) * mult
        if spend_shares + ch > self.cash:
            return False
        self.cash -= spend_shares + ch
        self.costs += ch + qty * raw_open * SLIP * mult
        units = qty * raw_open / adj_open  # rupee value = units * adjusted price
        self.lots.setdefault(sym, []).append(Lot(units, spend_shares + ch, when))
        return True


def value(book: Book, px: dict[str, Px], di: int) -> float:
    v = book.cash
    for sym, lots in book.lots.items():
        k = px[sym].last_on_or_before(di)
        if k is not None:
            v += sum(lot.units for lot in lots) * px[sym].ac[k]
    return v


# ---------------------------------------------------------------- simulation


def simulate(variant: str, dates, px, mes: list[int], unis: dict[int, dict], above: dict[date, bool], mult: float = 1.0):
    book = Book()
    flows: list[tuple[date, float]] = []
    monthly: list[tuple[date, float]] = []  # (month, time-weighted return)
    prev_val = None
    for k, me in enumerate(mes):
        s = me + 1
        when = dates[s]
        if when < FIRST_CONTRIBUTION:
            continue
        # contribution, and last year's tax in April
        book.cash += CONTRIBUTION
        flows.append((when, -CONTRIBUTION))
        tax = 0.0
        if when.month == 4 and fy(when) - 1 in book.realized:
            st, lt = book.realized[fy(when) - 1]
            tax = fy_tax(st, lt)
            book.cash -= tax
            book.tax_paid += tax
        start_val = (prev_val or 0.0) + CONTRIBUTION - tax
        # delistings: no session on or after s
        for sym in list(book.lots):
            p = px[sym]
            if bisect.bisect_left(p.di, s) >= len(p.di):
                last = len(p.di) - 1
                book.sell(sym, p.ac[last], dates[p.di[last]], mult)
                book.delisted += 1
        uni = unis[me]
        risk_off = variant == "V3_MOMLV20_REGIME" and not above.get(dates[me], False)
        order = ranking(variant, uni) if uni else []
        keep = set(order[:N_KEEP])
        top = order[:N_HOLD]
        for sym in list(book.lots):
            if risk_off or sym not in keep:
                i = px[sym].at(s)
                if i is not None:
                    book.sell(sym, px[sym].ao[i], when, mult)
        if not risk_off:
            total = value(book, px, me) if book.lots else book.cash
            target = total / N_HOLD
            for sym in top:
                if len(book.lots) >= N_HOLD:
                    break
                if sym in book.lots:
                    continue
                i = px[sym].at(s)
                if i is None:
                    continue
                book.buy(sym, min(target, book.cash), px[sym].o[i], px[sym].ao[i], when, mult)
            # top up the names furthest below equal weight
            held = []
            for sym in book.lots:
                i = px[sym].at(s)
                if i is not None:
                    held.append((book.units(sym) * px[sym].ao[i], sym, i))
            for val, sym, i in sorted(held):
                if book.cash <= 0:
                    break
                need = target - val
                if need > 0:
                    book.buy(sym, min(need, book.cash), px[sym].o[i], px[sym].ao[i], when, mult)
        nxt = mes[k + 1] if k + 1 < len(mes) else len(dates) - 1
        end_val = value(book, px, nxt)
        monthly.append((date(when.year, when.month, 1), end_val / start_val - 1 if start_val > 0 else 0.0))
        prev_val = end_val
    # liquidation at the last close
    last = len(dates) - 1
    held_val = value(book, px, last)
    final_fy = fy(dates[last])
    for sym in list(book.lots):
        k = px[sym].last_on_or_before(last)
        book.sell(sym, px[sym].ac[k], dates[last], mult)
    st, lt = book.realized.get(final_fy, [0.0, 0.0])
    liq_tax = fy_tax(st, lt)
    after_tax_val = book.cash - liq_tax
    return {
        "flows": flows,
        "monthly": monthly,
        "held_value": held_val,
        "after_tax_value": after_tax_val,
        "costs": book.costs,
        "tax_paid": book.tax_paid + liq_tax,
        "sold_value": book.sold_value,
        "delisted": book.delisted,
    }


def benchmark(dates, nifty: dict[date, tuple[float, float]], mes: list[int]):
    units = basis_total = 0.0
    flows, monthly, lots = [], [], []
    prev_val = None
    for k, me in enumerate(mes):
        s = me + 1
        when = dates[s]
        if when < FIRST_CONTRIBUTION or when not in nifty:
            continue
        o = nifty[when][0]
        u = CONTRIBUTION * (1 - INDEX_BUY_COST) / o
        units += u
        basis_total += CONTRIBUTION
        lots.append((u, CONTRIBUTION, when))
        flows.append((when, -CONTRIBUTION))
        start_val = (prev_val or 0.0) + CONTRIBUTION
        nxt = dates[mes[k + 1]] if k + 1 < len(mes) else dates[-1]
        c = nifty.get(nxt, nifty[max(d for d in nifty if d <= nxt)])[1]
        end_val = units * c
        monthly.append((date(when.year, when.month, 1), end_val / start_val - 1))
        prev_val = end_val
    last = max(d for d in nifty if d <= dates[-1])
    held = units * nifty[last][1]
    st = lt = 0.0
    for u, b, d in lots:
        g = u * nifty[last][1] - b
        if (last - d).days <= 365:
            st += g
        else:
            lt += g
    return {"flows": flows, "monthly": monthly, "held_value": held, "after_tax_value": held - fy_tax(st, lt)}


# ---------------------------------------------------------------- metrics


def xirr(flows: list[tuple[date, float]], final: tuple[date, float]) -> float:
    cf = [*flows, final]
    t0 = cf[0][0]

    def npv(r: float) -> float:
        return sum(v / (1 + r) ** ((d - t0).days / 365.0) for d, v in cf)

    lo, hi = -0.99, 5.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def twr_stats(monthly: list[tuple[date, float]]) -> dict:
    idx = peak = 1.0
    dd = 0.0
    years: dict[int, float] = {}
    for d, r in monthly:
        idx *= 1 + r
        peak = max(peak, idx)
        dd = min(dd, idx / peak - 1)
        years[d.year] = (1 + years.get(d.year, 0.0)) * (1 + r) - 1
    n = len(monthly)
    return {"cagr": idx ** (12 / n) - 1 if n else math.nan, "max_drawdown": dd, "years": years}


def evaluate(name: str, res: dict, res15: dict, bench: dict, last_day: date) -> dict:
    final = (last_day, res["after_tax_value"])
    x_at = xirr(res["flows"], final)
    x_held = xirr(res["flows"], (last_day, res["held_value"]))
    x15 = xirr(res15["flows"], (last_day, res15["after_tax_value"]))
    bx = xirr(bench["flows"], (last_day, bench["after_tax_value"]))
    tw, btw = twr_stats(res["monthly"]), twr_stats(bench["monthly"])
    bm = dict(bench["monthly"])
    excess = [(d, r - bm[d]) for d, r in res["monthly"] if d in bm]
    m, lo, hi = ps.month_block_ci(excess, CI_LEVEL, ps.SEED)
    periods = {}
    for a, b, label in SUBPERIODS:
        xs = [v for d, v in excess if a <= d.year <= b]
        periods[label] = sum(xs) / len(xs) if xs else math.nan
    checks = {
        "after-tax XIRR >= NIFTY + 2 pts": x_at >= bx + 0.02,
        "excess > 0 in >= 2 of 3 periods": sum(1 for v in periods.values() if v > 0) >= 2,
        "max DD not worse than NIFTY by > 10 pts": tw["max_drawdown"] >= btw["max_drawdown"] - 0.10,
        "1.5x costs: after-tax XIRR >= NIFTY + 1 pt": x15 >= bx + 0.01,
        "monthly excess CI low > 0 (98.75%)": lo > 0,
    }
    core = all(v for k, v in checks.items() if not k.startswith("monthly excess"))
    verdict = "PASS" if all(checks.values()) else ("PROMISING (not proven)" if core else "FAIL")
    return {
        "xirr_after_tax": x_at, "xirr_held": x_held, "xirr_after_tax_1p5x": x15, "nifty_xirr_after_tax": bx,
        "cagr_twr": tw["cagr"], "max_drawdown": tw["max_drawdown"], "nifty_max_drawdown": btw["max_drawdown"],
        "years": tw["years"], "monthly_excess": [m, lo, hi], "periods_excess": periods,
        "costs_rs": res["costs"], "tax_rs": res["tax_paid"], "delisted": res["delisted"],
        "held_value": res["held_value"], "after_tax_value": res["after_tax_value"],
        "invested": -sum(v for _, v in res["flows"]), "checks": checks, "verdict": verdict,
    }


VALIDATION_START, VALIDATION_END = date(2025, 7, 1), date(2026, 11, 26)  # last day the NIFTY series is held


def validate(a) -> int:
    """One-time validation: CONSISTENT if the variant's time-weighted return beats NIFTY over the window."""
    global END, FIRST_CONTRIBUTION
    END, FIRST_CONTRIBUTION = VALIDATION_END, VALIDATION_START
    dates, px = load(a.cm_dir, END)
    nifty, above = nifty_monthly(a.nifty, dates)
    mes = [me for me in month_ends(dates) if dates[me + 1] >= FIRST_CONTRIBUTION]
    unis = {me: scores_at(me, px) for me in mes}
    bench = benchmark(dates, nifty, mes)
    r = simulate(a.validate, dates, px, mes, unis, above)
    tw, bt = twr_stats(r["monthly"]), twr_stats(bench["monthly"])
    n = len(r["monthly"])
    total = math.prod(1 + x for _, x in r["monthly"]) - 1
    btotal = math.prod(1 + x for _, x in bench["monthly"]) - 1
    verdict = "CONSISTENT" if total > btotal else "NOT CONSISTENT"
    x_at = xirr(r["flows"], (dates[-1], r["after_tax_value"]))
    bx = xirr(bench["flows"], (dates[-1], bench["after_tax_value"]))
    rule = "=" * 100
    print(rule)
    print(f"PORTFOLIO DESK VALIDATION (ONE-TIME)  {a.validate}  SIP {VALIDATION_START}..{dates[-1]}  months {n}")
    print(rule)
    print(f"  time-weighted return {total:+.2%} vs NIFTY {btotal:+.2%}   max DD {tw['max_drawdown']:.1%} (NIFTY {bt['max_drawdown']:.1%})")
    print(f"  XIRR after tax {x_at:.2%} vs NIFTY SIP {bx:.2%}   invested Rs {-sum(v for _, v in r['flows']):,.0f}"
          f" -> Rs {r['after_tax_value']:,.0f} after tax; costs Rs {r['costs']:,.0f}, tax Rs {r['tax_paid']:,.0f}")
    print("  months " + " ".join(f"{d:%Y-%m}:{x:+.1%}/{dict(bench['monthly']).get(d, float('nan')):+.1%}" for d, x in r["monthly"]))
    print(f"  VALIDATION VERDICT: {verdict}")
    print(rule)
    if a.json:
        a.json.write_text(json.dumps({"variant": a.validate, "twr": total, "nifty_twr": btotal, "xirr_after_tax": x_at,
                                      "nifty_xirr": bx, "max_dd": tw["max_drawdown"], "verdict": verdict}, indent=1))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cm-dir", type=Path, required=True)
    ap.add_argument("--nifty", type=Path, required=True)
    ap.add_argument("--json", type=Path)
    ap.add_argument(
        "--validate",
        choices=VARIANTS,
        help="the one-time validation run (prereg): SIP from 2025-07-01 to 2026-11-30 for this variant only;"
        " --cm-dir must then hold the selection and the validation bhavcopies together",
    )
    a = ap.parse_args(argv)
    if a.validate:
        return validate(a)
    dates, px = load(a.cm_dir, END)
    nifty, above = nifty_monthly(a.nifty, dates)
    mes = [me for me in month_ends(dates) if dates[me + 1] >= FIRST_CONTRIBUTION]
    print(f"sessions {len(dates)} {dates[0]}..{dates[-1]}, shares {len(px)}, months {len(mes)}", flush=True)
    unis = {me: scores_at(me, px) for me in mes}
    print("universes built", flush=True)
    bench = benchmark(dates, nifty, mes)
    out = {}
    rule = "=" * 100
    print(rule)
    print(f"PORTFOLIO DESK STUDY  SIP Rs {CONTRIBUTION:,.0f}/month {FIRST_CONTRIBUTION}..{END}  validation data NOT used")
    print(rule)
    for v in VARIANTS:
        r = simulate(v, dates, px, mes, unis, above)
        r15 = simulate(v, dates, px, mes, unis, above, mult=1.5)
        ev = evaluate(v, r, r15, bench, dates[-1])
        out[v] = ev
        print(
            f"{v}\n  XIRR after tax {ev['xirr_after_tax']:.2%} (held {ev['xirr_held']:.2%}, 1.5x costs {ev['xirr_after_tax_1p5x']:.2%})"
            f"  vs NIFTY SIP {ev['nifty_xirr_after_tax']:.2%}\n"
            f"  TWR CAGR {ev['cagr_twr']:.2%}  max DD {ev['max_drawdown']:.1%} (NIFTY {ev['nifty_max_drawdown']:.1%})"
            f"  invested Rs {ev['invested']:,.0f} -> Rs {ev['after_tax_value']:,.0f} after tax\n"
            f"  costs Rs {ev['costs_rs']:,.0f}  tax Rs {ev['tax_rs']:,.0f}  delisted sales {ev['delisted']}\n"
            f"  monthly excess {ev['monthly_excess'][0]:+.3%} [{ev['monthly_excess'][1]:+.3%}, {ev['monthly_excess'][2]:+.3%}]"
            f"  periods " + "  ".join(f"{k} {x:+.3%}" for k, x in ev["periods_excess"].items())
        )
        print("  years " + " ".join(f"{y}:{x:+.0%}" for y, x in sorted(ev["years"].items())))
        print("  " + "  ".join(f"[{'x' if ok else ' '}] {k}" for k, ok in ev["checks"].items()))
        print(f"  => {ev['verdict']}", flush=True)
    bt = twr_stats(bench["monthly"])
    print(f"NIFTY 50 SIP: TWR CAGR {bt['cagr']:.2%}  max DD {bt['max_drawdown']:.1%}  years "
          + " ".join(f"{y}:{x:+.0%}" for y, x in sorted(bt["years"].items())))
    print(rule)
    if a.json:
        a.json.write_text(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
