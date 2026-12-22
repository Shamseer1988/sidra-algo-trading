"""V3G (V3 + a fixed GOLDBEES sleeve) and V3-C12 (12 shares, twice a year). RESEARCH ONLY.

Rules and gates: docs/research/v3g-c12-prereg-2026-12-22.md (committed before this file). Reads the
lake read-only; no database, no broker, no orders. Book, prices, transfers, tax and measures come
from mfs3_qmom_study and smv1_tsr1_study, unchanged.

    python scripts/v3g_c12_study.py --out /out/v3g.json --smv1-json /out/smv1.json \
        --smvm-json /out/smvm.json --mfs3-json /out/mfs3.json
"""

from __future__ import annotations

import argparse
import bisect
import gc
import json
import multiprocessing
import pickle
import sys
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alpha_discovery_19y as A  # noqa: E402
import mfs3_qmom_study as F  # noqa: E402
import smv1_tsr1_study as S  # noqa: E402

from app.services import research_statistics as rstats  # noqa: E402

BAND = 0.07
TRIALS = 163


@dataclass(frozen=True)
class Params:
    name: str
    stocks: float = 1.0  # the rest is GOLDBEES
    top_n: int = 20
    hold_rank: int = 40
    cap: int = 4
    months: tuple[int, ...] = tuple(range(1, 13))
    topup_min: float = 100.0  # V3's own minimum
    topup_slot: float = 0.0


B0 = Params("B0")
V3G = tuple(Params(f"V3G-{int(100 * x)}", stocks=x) for x in (0.70, 0.60, 0.50))
C12 = Params("C12", top_n=12, hold_rank=36, cap=3, months=(6, 12), topup_min=1_000.0, topup_slot=0.10)
C12G = Params("C12G", stocks=0.60, top_n=12, hold_rank=36, cap=3, months=(6, 12), topup_min=1_000.0, topup_slot=0.10)
VARIANTS = (B0, *V3G, C12, C12G)
STUDY = tuple(p.name for p in VARIANTS[1:])


@dataclass
class CostBook(F.Book):
    """The MFS-3 book, also adding up charges plus slippage: value given up at each fill."""

    costs: float = 0.0

    def _units(self, s: str, key: str) -> float:
        return sum(lt.units for lt in self.lots[s].get(key, ()))

    def buy(self, s, key, budget, raw, adj, when):
        cash, units = self.cash[s], self._units(s, key)
        done = super().buy(s, key, budget, raw, adj, when)
        self.costs += cash - self.cash[s] - (self._units(s, key) - units) * adj
        return done

    def sell(self, s, key, frac, raw, adj, when, **kw):
        cash, units = self.cash[s], self._units(s, key)
        super().sell(s, key, frac, raw, adj, when, **kw)
        self.costs += (units - self._units(s, key)) * adj - (self.cash[s] - cash)

    def etf_buy(self, raw, adj, when):
        cash, units = self.cash["G"], sum(lt.units for lt in self.etf_lots)
        super().etf_buy(raw, adj, when)
        self.costs += cash - self.cash["G"] - (sum(lt.units for lt in self.etf_lots) - units) * adj

    def etf_sell(self, frac, adj, when):
        cash, units = self.cash["G"], sum(lt.units for lt in self.etf_lots)
        super().etf_sell(frac, adj, when)
        self.costs += (units - sum(lt.units for lt in self.etf_lots)) * adj - (self.cash["G"] - cash)


def names_after(held: list[str], picks: list[str], keep: set[str], top_n: int) -> tuple[list[str], list[str]]:
    """(sells, new)."""
    kept = [k for k in held if k in keep]
    return [k for k in held if k not in keep], [k for k in picks if k not in kept][: max(0, top_n - len(kept))]


def month_orders(w: F.World, prm: Params, book: CostBook, t: int) -> F.Orders | None:
    mo = w.m.months.get(t)
    if mo is None or (book.lots["M"] and w.m.dates[t].month not in prm.months):
        return None
    o = F.Orders()
    picks = S.sector_picks(mo.order, mo.sector, prm.cap, prm.top_n)
    o.sells["M"], o.buys["M"] = names_after(list(book.lots["M"]), picks, set(mo.order[: prm.hold_rank]), prm.top_n)
    if prm.stocks < 1.0:
        target = {"M": prm.stocks, "G": 1.0 - prm.stocks}
        nav = w.nav(book, t)
        if nav > 0 and F.off_target({s: w.value(book, s, t, at_open=False) / nav for s in target}, target, BAND):
            o.weights = target
    return o


def buy_stocks(w: F.World, prm: Params, book: CostBook, new: list[str], t: int) -> None:
    d = w.m.dates[t]
    slot = w.value(book, "M", t, at_open=True) / prm.top_n
    for key in new:
        k = w.m.px[key].at(t)
        if k is not None and key not in book.lots["M"] and len(book.lots["M"]) < prm.top_n:
            book.buy("M", key, slot, w.m.px[key].o[k], w.m.px[key].ao[k], d)
    held = sorted((sum(lt.units for lt in lots) * w.price(key, t, at_open=True)[1], key)
                  for key, lots in book.lots["M"].items())
    for val, key in held:
        k = w.m.px[key].at(t)
        spend = min(slot - val, book.cash["M"])
        if k is not None and spend > max(prm.topup_min, prm.topup_slot * slot):
            book.buy("M", key, spend, w.m.px[key].o[k], w.m.px[key].ao[k], d)


def simulate(w: F.World, prm: Params, period: str, capital: float, cm: float = 1.0) -> dict:
    m = w.m
    F.TOP_N = prm.top_n  # F.transfer keeps cash for new names at one slot each
    start, end = S.PERIODS[period]
    s0 = bisect.bisect_left(m.dates, start)
    e = bisect.bisect_right(m.dates, end) - 1
    book = CostBook(cm=cm, asset="GOLD")
    book.cash["M"] = capital
    pending: F.Orders | None = None
    navs: list[float] = []
    invested: list[float] = []
    gold_w: list[float] = []
    moves = 0
    prev_fy = None
    for t in range(s0, e + 1):
        d = m.dates[t]
        o, pending = pending, None
        if o:
            for key in o.sells["M"]:
                raw, adj = w.price(key, t, at_open=True)
                book.sell("M", key, 1.0, raw, adj, d)
        fy = A.fy_of(d)
        if prev_fy is not None and fy > prev_fy:
            due = A.fy_tax(*book.realized.pop(prev_fy, [0.0, 0.0]))
            if due > 0:
                F.pay_tax(w, book, due, t)
        prev_fy = fy
        if o:
            if o.weights:
                F.transfer(w, book, o, t)
                moves += 1
            buy_stocks(w, prm, book, o.buys["M"], t)
            if o.weights:
                book.etf_buy(*w.etf_price(book, t, at_open=True), d)
        nav = w.nav(book, t)
        navs.append(nav)
        if book.lots["M"]:
            invested.append(1 - sum(book.cash.values()) / nav)
            gold_w.append(w.value(book, "G", t, at_open=False) / nav)
        if t < e and t in m.month_end:
            pending = month_orders(w, prm, book, t)
    pre_liq = navs[-1]
    last = m.dates[e]
    for key in list(book.lots["M"]):
        raw, adj = w.price(key, e, at_open=False)
        book.sell("M", key, 1.0, raw, adj, last)
    book.etf_sell(1.0, w.etf_price(book, e, at_open=False)[1], last)
    due = sum(A.fy_tax(st, lt) for st, lt in book.realized.values())
    book.tax += due
    out = S.summarise(m, prm, period, capital, cm, navs, sum(book.cash.values()) - due, pre_liq, book, s0, e)
    years = (last - m.dates[s0]).days / 365.25
    out["cost_pa"] = book.costs / years / (sum(navs) / len(navs))
    out["invested"] = sum(invested) / max(1, len(invested))
    out["avg_gold"] = sum(gold_w) / max(1, len(gold_w))
    out["sleeve_moves"] = moves
    return out


_WORLD: F.World | None = None


def _run(job: tuple) -> dict:
    return simulate(_WORLD, *job)


def run_jobs(w: F.World, jobs: list[tuple], procs: int) -> list[dict]:
    global _WORLD
    _WORLD = w
    if procs <= 1:
        return [_run(j) for j in jobs]
    gc.freeze()
    with multiprocessing.get_context("fork").Pool(procs) as pool:
        return pool.map(_run, jobs, chunksize=1)


def pct(x: float) -> str:
    return S.pct(x).strip()


def v3g_gates(sel: dict, val: dict, b_sel: dict, b_val: dict) -> list[tuple[str, bool, str]]:
    return [
        ("1 sel CAGR >= NIFTY+2", sel["cagr_after_tax"] >= sel["nifty_cagr"] + 0.02,
         f"{pct(sel['cagr_after_tax'])} vs {pct(sel['nifty_cagr'] + 0.02)}"),
        ("2 sel DD <= 24%", sel["max_dd"] >= -0.24, pct(sel["max_dd"])),
        ("3 val DD <= 24%", val["max_dd"] >= -0.24, pct(val["max_dd"])),
        ("4 sel MAR > V3", (sel["mar"] or 0) > (b_sel["mar"] or 0), f"{sel['mar'] or 0:.2f} vs {b_sel['mar'] or 0:.2f}"),
        ("5 val MAR > V3", (val["mar"] or 0) > (b_val["mar"] or 0), f"{val['mar'] or 0:.2f} vs {b_val['mar'] or 0:.2f}"),
        ("6 val CAGR > NIFTY", val["cagr_after_tax"] > val["nifty_cagr"],
         f"{pct(val['cagr_after_tax'])} vs {pct(val['nifty_cagr'])}"),
    ]


def c12_gates(sel: dict, val: dict) -> list[tuple[str, bool, str]]:
    out = []
    for i, (label, r) in enumerate((("sel", sel), ("val", val)), start=1):
        out.append((f"{i} {label} CAGR >= NIFTY+2", r["cagr_after_tax"] >= r["nifty_cagr"] + 0.02,
                    f"{pct(r['cagr_after_tax'])} vs {pct(r['nifty_cagr'] + 0.02)}"))
    for i, (label, r) in enumerate((("sel", sel), ("val", val)), start=3):
        out.append((f"{i} {label} costs < 1%/yr", r["cost_pa"] < 0.01, pct(r["cost_pa"])))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet-dir", type=Path, default=Path("/app/parquet_lake"))
    ap.add_argument("--nifty-json", type=Path, default=Path("/app/research_events/NIFTY_day.json"))
    ap.add_argument("--data-dir", type=Path, default=Path("/app/research_data"))
    for name in ("smv1", "smvm", "mfs3"):
        ap.add_argument(f"--{name}-json", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--procs", type=int, default=4)
    a = ap.parse_args(argv)
    t0 = time.time()
    family = {f"SMV1:{k}": v for k, v in F.series_from_json(a.smv1_json).items()}
    family |= {f"SMVM:{k}": v for k, v in F.series_from_json(a.smvm_json).items()}
    family |= {f"MFS3:{r['variant']}": r["monthly_rets"] for r in json.loads(a.mfs3_json.read_text())["runs"]
               if r["variant"] in F.STUDY and r["period"] == "selection" and r["capital"] == 500_000
               and r["cost_mult"] == 1.0}
    b0, alpha = F.in_child(F.run_alpha_family, a.parquet_dir, a.nifty_json, a.data_dir)
    for label, r, want in zip(("2010-01..2025-06", "2009-01..2019-12"), b0, ((17.97, 31.85), (17.97, 26.07)),
                              strict=True):
        p = r["portfolio"]
        print(f"B0 reproduction {label}: CAGR {p['cagr_pct']}% DD -{p['max_dd_pct']}% (expected {want[0]} / -{want[1]})",
              flush=True)
        if abs(p["cagr_pct"] - want[0]) > 0.005 or abs(p["max_dd_pct"] - want[1]) > 0.005:
            raise SystemExit("B0 does not reproduce: stopping, as pre-registered")
    family |= {f"ALPHA:{k}": v for k, v in alpha.items()}
    if len(family) != 32:
        raise SystemExit(f"expected 32 earlier series, got {len(family)}")

    cache = a.out.with_suffix(".world.pkl")  # this script's own file
    if not cache.is_file():
        child = multiprocessing.get_context("fork").Process(
            target=F.prepare_world, args=(a.parquet_dir, a.nifty_json, a.data_dir, cache.with_suffix(".tmp")))
        child.start()
        child.join()
        if child.exitcode != 0:
            raise SystemExit(f"market load failed ({child.exitcode})")
        cache.with_suffix(".tmp").rename(cache)
    with cache.open("rb") as fh:
        w = pickle.load(fh)
    grid = [(c, 1.0) for c in S.CAPITALS] + [(500_000.0, 1.5), (500_000.0, 2.0)]
    jobs = [(p, per, c, cm) for p in VARIANTS for per in S.PERIODS
            for c, cm in grid + ([(200_000.0, 1.5), (200_000.0, 2.0)] if p.top_n == 12 else [])]
    runs = run_jobs(w, jobs, a.procs)
    print(f"{len(runs)} runs done ({time.time() - t0:.0f}s)", flush=True)

    def get(v: str, per: str, c: float = 500_000.0, cm: float = 1.0) -> dict:
        return next(r for r in runs if (r["variant"], r["period"], r["capital"], r["cost_mult"]) == (v, per, c, cm))

    own = {v: get(v, "selection")["monthly_rets"] for v in STUDY}
    pbo_all, pbo_own = F.pbo_of(family | own), F.pbo_of(own)
    print("=" * 128)
    print(f"{'variant':8s} {'period':10s} {'capital':>8s} {'cost':>4s} {'CAGR':>8s} {'NIFTY':>8s} {'maxDD':>8s} {'MAR':>5s} "
          f"{'trades':>6s} {'win%':>5s} {'charges':>9s} {'cost/yr':>7s} {'tax':>9s} {'ETF':>4s} {'moves':>5s} {'invest':>7s} {'gold':>6s}")
    for r in runs:
        print(f"{r['variant']:8s} {r['period']:10s} {r['capital']:>8,.0f} {r['cost_mult']:>4.1f} {pct(r['cagr_after_tax']):>8s} "
              f"{pct(r['nifty_cagr']):>8s} {pct(r['max_dd']):>8s} {r['mar'] or 0:5.2f} {r['trades']:6d} {r['win_pct']:5.1f} "
              f"{r['fees']:>9,.0f} {pct(r['cost_pa']):>7s} {r['tax']:>9,.0f} {r['etf_trades']:4d} {r['sleeve_moves']:5d} "
              f"{pct(r['invested']):>7s} {pct(r['avg_gold']):>6s}")
    print("-" * 128)
    print(f"PBO {len(family) + len(own)} series: {pbo_all.get('pbo')}; this study's 5 only: {pbo_own.get('pbo')} (information)")
    verdicts = {}
    for v in ("B0", *STUDY):
        sel, val = get(v, "selection"), get(v, "validation")
        dsr = rstats.deflated_sharpe(sel["monthly_rets"], trials=TRIALS)["dsr"]
        subs = {**sel["subperiods"], **val["subperiods"]}
        print(f"{v}: DSR({TRIALS}) {dsr}; " + "; ".join(f"{k} {pct(x)} vs {pct(y)}" for k, (x, y) in subs.items())
              + f"; Feb-Jun 2020 DD {pct(val['dd_feb_jun_2020'])}")
        if v == "B0":
            continue
        gates = (v3g_gates(sel, val, get("B0", "selection"), get("B0", "validation")) if v.startswith("V3G")
                 else c12_gates(get(v, "selection", 200_000.0), get(v, "validation", 200_000.0)))
        verdicts[v] = {"dsr": dsr, "gates": gates}
        for name, ok, detail in gates:
            print(f"   [{'x' if ok else ' '}] {name:24s} {detail}")
        print(f"   => {v} {'PASS' if all(g[1] for g in gates) else 'FAIL'} ({sum(g[1] for g in gates)}/{len(gates)})")
    for r in runs:
        r.pop("daily_rets", None)
    a.out.write_text(json.dumps({"b0_reproduction": b0, "runs": runs, "pbo_all": pbo_all, "pbo_own": pbo_own,
                                 "verdicts": verdicts, "as_of": date.today()}, indent=1, default=str))
    print(f"wrote {a.out} ({time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
