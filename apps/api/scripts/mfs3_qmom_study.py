"""MFS-3 (three-sleeve portfolio) and QMOM (quality momentum) study. RESEARCH ONLY.

Rules, periods, trials and gates: docs/research/mfs3-qmom-prereg-2026-12-22.md (committed before
this file). Reads the nse-bhavcopy-19y lake through DuckDB, read-only; no database, no broker, no
orders. Market loading, universe, charges, tax and measures come from alpha_discovery_19y and
smv1_tsr1_study, unchanged.

    python scripts/mfs3_qmom_study.py --out /out/mfs3.json --smv1-json /out/smv1.json \
        --smvm-json /out/smvm.json
"""

from __future__ import annotations

import argparse
import bisect
import gc
import json
import math
import multiprocessing
import pickle
import sys
import time
from array import array
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alpha_discovery_19y as A  # noqa: E402
import smv1_tsr1_study as S  # noqa: E402

from app.services import research_statistics as rstats  # noqa: E402

TOP_N, HOLD_RANK, SECTOR_CAP = 20, 40, 4
VOL_WINDOW = 126
LIMITS = {"M": (0.25, 0.50), "V": (0.25, 0.50), "G": (0.15, 0.35)}
BAND = 0.05
MIN_PART = 1_000.0  # smallest partial sale, top-up or ETF buy
TOPUP_SLOT = 0.10
NIFTY_ETF_STT = 0.00001  # equity ETF delivery: 0.001%, seller only
TRIALS_ALL, TRIALS_DAILY, TRIALS_STUDY = 158, 71, 4
QUARTER_MONTHS = (3, 6, 9, 12)


@dataclass(frozen=True)
class Params:
    name: str
    score: str = "V3"  # V3 | QMOM
    multi: bool = False  # three sleeves
    turn: bool = False  # M3: LIQUIDBEES -> NIFTYBEES around the turn of the month
    full_stt: bool = False  # information only: 0.1% a side on NIFTYBEES


B0 = Params("B0")
Q1 = Params("Q1", score="QMOM")
M1 = Params("M1", multi=True)
M2 = Params("M2", score="QMOM", multi=True)
M3 = Params("M3", score="QMOM", multi=True, turn=True)
M3_STT = Params("M3_fullSTT", score="QMOM", multi=True, turn=True, full_stt=True)
VARIANTS = (B0, Q1, M1, M2, M3)
STUDY = ("Q1", "M1", "M2", "M3")
GATED = ("M1", "M2", "M3")


# --------------------------------------------------------------------------- pure rules


def information_discreteness(ac: list[float], i: int) -> float | None:
    """sign(12-1 return) x (down-day share - up-day share), daily returns t-251 .. t-21."""
    if i < 252 or ac[i - 252] <= 0:
        return None
    ret = ac[i - 21] / ac[i - 252] - 1.0
    up = sum(ac[k] > ac[k - 1] for k in range(i - 251, i - 20))
    down = sum(ac[k] < ac[k - 1] for k in range(i - 251, i - 20))
    sign = (ret > 0) - (ret < 0)
    return sign * (down - up) / 231.0


def high_ratio(ac: list[float], i: int) -> float:
    return ac[i] / max(ac[max(0, i - 251) : i + 1])


def qmom_scores(sharpe: dict[str, float], disc: dict[str, float], high: dict[str, float]) -> dict[str, float]:
    a = A._pct_rank(sharpe)
    b = A._pct_rank({k: -v for k, v in disc.items()})
    c = A._pct_rank(high)
    return {k: (a[k] + b[k] + c[k]) / 3.0 for k in sharpe}


def sleeve_weights(vols: dict[str, float], limits: dict[str, tuple[float, float]] | None = None) -> dict[str, float]:
    """Weights proportional to 1/vol, clipped to the limits, one common factor, summing to 1."""
    limits = limits or LIMITS
    inv = {k: 1.0 / max(v, 1e-6) for k, v in vols.items()}

    def clipped(x: float) -> dict[str, float]:
        return {k: min(limits[k][1], max(limits[k][0], x * inv[k])) for k in inv}

    lo, hi = 0.0, max(limits[k][1] / inv[k] for k in inv)
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if sum(clipped(mid).values()) < 1.0:
            lo = mid
        else:
            hi = mid
    return clipped(hi)


def off_target(now: dict[str, float], target: dict[str, float], band: float = BAND) -> bool:
    return any(abs(now.get(k, 0.0) - w) > band + 1e-12 for k, w in target.items())


def turn_sessions(dates: list[date]) -> tuple[set[int], set[int]]:
    """(4th-last session of each month, 3rd session of each month)."""
    months: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, d in enumerate(dates):
        months[(d.year, d.month)].append(i)
    return ({v[-4] for v in months.values() if len(v) >= 8}, {v[2] for v in months.values() if len(v) >= 8})


# --------------------------------------------------------------------------- monthly lists


@dataclass
class Lists:
    picks: dict[str, list[str]]  # score name -> 20 sector-capped picks
    keep: dict[str, set[str]]  # score name -> top 40
    lv: list[str]  # positive 252-session return, lowest volatility first


def build_lists(m: S.Market) -> dict[int, Lists]:
    out = {}
    for t, mo in m.months.items():
        idx = {k: m.idx(k, t) for k in mo.order}
        sharpe = {k: m.series[k].sharpe_mom(idx[k]) for k in mo.order}
        disc = {k: information_discreteness(m.px[k].ac, idx[k]) for k in mo.order}
        high = {k: high_ratio(m.px[k].ac, idx[k]) for k in mo.order}
        score = qmom_scores(sharpe, disc, high)
        qorder = sorted(mo.order, key=lambda k: (-score[k], m.px[k].symbol))
        positive = [k for k in mo.order if m.px[k].ac[idx[k]] > m.px[k].ac[idx[k] - 252]]
        lv = sorted(positive, key=lambda k: (m.series[k].vol(idx[k], 252), m.px[k].symbol))
        out[t] = Lists({"V3": S.sector_picks(mo.order, mo.sector, SECTOR_CAP, TOP_N),
                        "QMOM": S.sector_picks(qorder, mo.sector, SECTOR_CAP, TOP_N)},
                       {"V3": set(mo.order[:HOLD_RANK]), "QMOM": set(qorder[:HOLD_RANK])}, lv)
    return out


# --------------------------------------------------------------------------- book


@dataclass
class Book:
    cm: float
    full_stt: bool = False
    cash: dict[str, float] = field(default_factory=lambda: {"M": 0.0, "V": 0.0, "G": 0.0})
    lots: dict[str, dict[str, list[S.Lot]]] = field(default_factory=lambda: {"M": {}, "V": {}})
    asset: str = "LIQ"  # what the gold sleeve holds: GOLD | LIQ | NIFTY
    etf_lots: list[S.Lot] = field(default_factory=list)  # GOLDBEES or NIFTYBEES
    liq: float = 0.0
    liq_basis: float = 0.0
    realized: dict[int, list[float]] = field(default_factory=dict)
    fees: float = 0.0
    tax: float = 0.0
    trades: list[float] = field(default_factory=list)
    etf_trades: int = 0

    def realize(self, lots: list[S.Lot], units: float, proceeds: float, when: date) -> tuple[list[S.Lot], float]:
        bucket = self.realized.setdefault(A.fy_of(when), [0.0, 0.0])
        rem, keep, gains = units, [], 0.0
        for lt in lots:
            take = min(lt.units, rem)
            if take <= 1e-12:
                keep.append(lt)
                continue
            rem -= take
            basis = lt.basis * take / lt.units
            gain = proceeds * take / units - basis
            gains += gain
            bucket[0 if (when - lt.bought).days <= 365 else 1] += gain
            if lt.units - take > 1e-9 * lt.units:
                keep.append(S.Lot(lt.units - take, lt.basis - basis, lt.bought))
        return keep, gains

    # -- shares
    def buy(self, s: str, key: str, budget: float, raw: float, adj: float, when: date) -> bool:
        budget = min(budget, self.cash[s])
        if budget <= 0 or raw <= 0 or adj <= 0:
            return False
        slip = 1 + S.SLIP_STOCK * self.cm
        n = int((budget - A.delivery_leg_charges(budget, is_buy=True) * self.cm) // (raw * slip))
        if n <= 0:
            return False
        gross = n * raw * slip
        ch = A.delivery_leg_charges(gross, is_buy=True) * self.cm
        self.cash[s] -= gross + ch
        self.fees += ch
        self.lots[s].setdefault(key, []).append(S.Lot(n * raw / adj, gross + ch, when))
        return True

    def sell(self, s: str, key: str, frac: float, raw: float, adj: float, when: date, *,
             minimum: float = MIN_PART, round_up: bool = False) -> None:
        lots = self.lots[s].get(key)
        if not lots or frac <= 0 or raw <= 0 or adj <= 0:
            return
        total = sum(lt.units for lt in lots)
        units = total
        if frac < 0.999:
            shares = total * adj / raw * frac
            n = math.ceil(shares) if round_up else math.floor(shares)
            units = min(total, n * raw / adj)
            if units <= 0 or units * adj < minimum:
                return
        gross = units * adj * (1 - S.SLIP_STOCK * self.cm)
        ch = A.delivery_leg_charges(gross, is_buy=False) * self.cm
        self.cash[s] += gross - ch
        self.fees += ch
        keep, gain = self.realize(lots, units, gross - ch, when)
        self.trades.append(gain)
        if keep and units < total:
            self.lots[s][key] = keep
        else:
            self.lots[s].pop(key)

    # -- the gold sleeve's ETF
    def etf_charges(self, value: float, *, is_buy: bool) -> float:
        ch = S.etf_leg_charges(value, is_buy=is_buy)
        if self.asset == "NIFTY":
            ch += value * 0.001 if self.full_stt else (0.0 if is_buy else value * NIFTY_ETF_STT)
        return ch * self.cm

    def etf_buy(self, raw: float, adj: float, when: date) -> None:
        budget = self.cash["G"]
        if budget < MIN_PART:
            return
        slip = 1 + S.SLIP_ETF * self.cm
        if self.asset == "LIQ":
            ch = self.etf_charges(budget, is_buy=True)
            self.liq += (budget - ch) / slip
            self.liq_basis += budget
            self.cash["G"] = 0.0
        else:
            n = int((budget - self.etf_charges(budget, is_buy=True)) // (raw * slip)) if raw > 0 else 0
            if n <= 0:
                return
            gross = n * raw * slip
            ch = self.etf_charges(gross, is_buy=True)
            self.cash["G"] -= gross + ch
            self.etf_lots.append(S.Lot(n * raw / adj, gross + ch, when))
        self.fees += ch
        self.etf_trades += 1

    def etf_sell(self, frac: float, adj: float, when: date) -> None:
        frac = min(1.0, frac)
        if frac <= 0:
            return
        if self.asset == "LIQ":
            if self.liq <= 1e-6:
                return
            gross = self.liq * frac * (1 - S.SLIP_ETF * self.cm)
            ch = self.etf_charges(gross, is_buy=False)
            basis = self.liq_basis * frac
            self.realized.setdefault(A.fy_of(when), [0.0, 0.0])[0] += gross - ch - basis
            self.liq *= 1 - frac
            self.liq_basis -= basis
        else:
            total = sum(lt.units for lt in self.etf_lots)
            if total <= 0 or adj <= 0:
                return
            units = total * frac
            gross = units * adj * (1 - S.SLIP_ETF * self.cm)
            ch = self.etf_charges(gross, is_buy=False)
            self.etf_lots, _gain = self.realize(self.etf_lots, units, gross - ch, when)
            if frac >= 1.0:
                self.etf_lots = []
        self.cash["G"] += gross - ch
        self.fees += ch
        self.etf_trades += 1


# --------------------------------------------------------------------------- prices and values


@dataclass
class World:
    m: S.Market
    lists: dict[int, Lists]
    nifty_etf: str
    open_turn: set[int]
    close_turn: set[int]

    def price(self, key: str, t: int, *, at_open: bool) -> tuple[float, float]:
        """(raw, adjusted): today's open if asked for and traded, else the last close."""
        p = self.m.px[key]
        if at_open:
            k = p.at(t)
            if k is not None and p.o[k] > 0:
                return p.o[k], p.ao[k]
        k = p.last_on_or_before(t)
        return (p.c[k], p.ac[k]) if k is not None else (0.0, 0.0)

    def etf_price(self, book: Book, t: int, *, at_open: bool) -> tuple[float, float]:
        if book.asset == "LIQ":
            return 1.0, 1.0
        return self.price(self.m.gold if book.asset == "GOLD" else self.nifty_etf, t, at_open=at_open)

    def value(self, book: Book, s: str, t: int, *, at_open: bool) -> float:
        if s == "G":
            held = book.liq if book.asset == "LIQ" else (
                sum(lt.units for lt in book.etf_lots) * self.etf_price(book, t, at_open=at_open)[1])
        else:
            held = self.stock_value(book, s, t, at_open=at_open)
        return book.cash[s] + held

    def stock_value(self, book: Book, s: str, t: int, *, at_open: bool) -> float:
        return sum(sum(lt.units for lt in lots) * self.price(key, t, at_open=at_open)[1]
                   for key, lots in book.lots[s].items())

    def nav(self, book: Book, t: int, *, at_open: bool = False) -> float:
        return sum(self.value(book, s, t, at_open=at_open) for s in ("M", "V", "G"))

    def basket_vol(self, keys: list[str], t: int) -> float:
        cols = [self.m.day_rets(k) for k in keys]
        if not cols or t < VOL_WINDOW:
            return 0.0
        return S.annual_vol([sum(c[d] for c in cols) / len(cols) for d in range(t - VOL_WINDOW + 1, t + 1)])


# --------------------------------------------------------------------------- orders


@dataclass
class Orders:
    sells: dict[str, list[str]] = field(default_factory=lambda: {"M": [], "V": []})
    buys: dict[str, list[str]] = field(default_factory=lambda: {"M": [], "V": []})
    checked: set[str] = field(default_factory=set)
    gold: str | None = None
    weights: dict[str, float] | None = None  # set only when the sleeves must be moved


def names_after(held: list[str], picks: list[str], keep: set[str]) -> tuple[list[str], list[str], list[str]]:
    """(sells, kept, new) for one stock sleeve."""
    kept = [k for k in held if k in keep]
    new = [k for k in picks if k not in kept][: max(0, TOP_N - len(kept))]
    return [k for k in held if k not in keep], kept, new


def month_orders(w: World, prm: Params, book: Book, t: int) -> Orders | None:
    ls = w.lists.get(t)
    if ls is None:
        return None
    o = Orders()
    names = {}
    o.sells["M"], kept, o.buys["M"] = names_after(list(book.lots["M"]), ls.picks[prm.score], ls.keep[prm.score])
    names["M"] = kept + o.buys["M"]
    o.checked.add("M")
    if not prm.multi:
        return o
    held = list(book.lots["V"])
    if not held or w.m.dates[t].month in QUARTER_MONTHS:
        o.sells["V"], kept, o.buys["V"] = names_after(held, ls.lv[:TOP_N], set(ls.lv[:HOLD_RANK]))
        names["V"] = kept + o.buys["V"]
        o.checked.add("V")
    else:
        names["V"] = held
    k = w.m.idx(w.m.gold, t)
    o.gold = "GOLD" if k is not None and w.m.series[w.m.gold].above_sma200(k) else "LIQ"
    target = sleeve_weights({"M": w.basket_vol(names["M"], t), "V": w.basket_vol(names["V"], t),
                             "G": w.basket_vol([w.m.gold], t)})
    nav = w.nav(book, t)
    if nav > 0 and off_target({s: w.value(book, s, t, at_open=False) / nav for s in target}, target):
        o.weights = target
    return o


def pay_tax(w: World, book: Book, due: float, t: int) -> None:
    d = w.m.dates[t]
    book.tax += due

    def short() -> float:
        return due - sum(book.cash.values())

    held = w.value(book, "G", t, at_open=True) - book.cash["G"]
    if short() > 0 and held > 0:
        book.etf_sell((short() * 1.01 + 60.0 * book.cm) / held, w.etf_price(book, t, at_open=True)[1], d)
    if short() > 0:
        eq = sum(w.stock_value(book, s, t, at_open=True) for s in ("M", "V"))
        frac = min(1.0, short() * 1.03 / max(eq, 1.0))
        for s in ("M", "V"):
            for key in list(book.lots[s]):
                if short() <= 0:
                    break
                raw, adj = w.price(key, t, at_open=True)
                book.sell(s, key, frac, raw, adj, d, minimum=0.0, round_up=True)
    pool = sum(x for x in book.cash.values() if x > 0)
    for s in book.cash:
        if book.cash[s] > 0 and pool > 0:
            book.cash[s] -= due * book.cash[s] / pool


def transfer(w: World, book: Book, o: Orders, t: int) -> None:
    """Move money between sleeves to the target weights at today's open."""
    d = w.m.dates[t]
    nav = w.nav(book, t, at_open=True)
    gap = {s: o.weights[s] * nav - w.value(book, s, t, at_open=True) for s in o.weights}
    pool = 0.0
    for s, g in gap.items():
        if g >= 0:
            continue
        excess = -g
        if s == "G":
            held = w.value(book, s, t, at_open=True) - book.cash[s]
            if excess > book.cash[s] and held > 0:
                book.etf_sell((excess - book.cash[s]) / held, w.etf_price(book, t, at_open=True)[1], d)
        else:
            want = excess + len(o.buys[s]) * o.weights[s] * nav / TOP_N - book.cash[s]
            held = w.stock_value(book, s, t, at_open=True)
            if want > 0 and held > 0:
                for key in list(book.lots[s]):
                    raw, adj = w.price(key, t, at_open=True)
                    book.sell(s, key, min(1.0, want / held), raw, adj, d)
        move = min(excess, book.cash[s])
        book.cash[s] -= move
        pool += move
    need = sum(g for g in gap.values() if g > 0)
    for s, g in gap.items():
        if g > 0 and need > 0:
            book.cash[s] += pool * g / need


def buy_sleeve(w: World, book: Book, s: str, new: list[str], t: int) -> None:
    d = w.m.dates[t]
    slot = w.value(book, s, t, at_open=True) / TOP_N
    for key in new:
        k = w.m.px[key].at(t)
        if k is not None and key not in book.lots[s] and len(book.lots[s]) < TOP_N:
            book.buy(s, key, slot, w.m.px[key].o[k], w.m.px[key].ao[k], d)
    held = sorted((sum(lt.units for lt in lots) * w.price(key, t, at_open=True)[1], key)
                  for key, lots in book.lots[s].items())
    for val, key in held:
        k = w.m.px[key].at(t)
        spend = min(slot - val, book.cash[s])
        if k is not None and spend >= max(MIN_PART, TOPUP_SLOT * slot):
            book.buy(s, key, spend, w.m.px[key].o[k], w.m.px[key].ao[k], d)


def switch_etf(w: World, book: Book, to: str, t: int, *, at_open: bool, buy: bool = True) -> None:
    d = w.m.dates[t]
    book.etf_sell(1.0, w.etf_price(book, t, at_open=at_open)[1], d)
    book.asset = to
    if buy:
        book.etf_buy(*w.etf_price(book, t, at_open=at_open), d)


# --------------------------------------------------------------------------- simulation


def simulate(w: World, prm: Params, period: str, capital: float, cm: float = 1.0) -> dict:
    m = w.m
    start, end = S.PERIODS[period]
    s0 = bisect.bisect_left(m.dates, start)
    e = bisect.bisect_right(m.dates, end) - 1
    book = Book(cm=cm, full_stt=prm.full_stt)
    book.cash["M"] = capital
    pending: Orders | None = None
    navs: list[float] = []
    invested: list[float] = []
    weights: list[dict[str, float]] = []
    moves = 0
    prev_fy = None
    for t in range(s0, e + 1):
        d = m.dates[t]
        if t > s0:
            book.liq *= 1 + S.LIQ_YIELD * (d - m.dates[t - 1]).days / 365.0
        o, pending = pending, None
        if o:
            for s in ("M", "V"):
                for key in o.sells[s]:
                    raw, adj = w.price(key, t, at_open=True)
                    book.sell(s, key, 1.0, raw, adj, d)
            if o.gold == "GOLD" and book.asset != "GOLD" or o.gold == "LIQ" and book.asset == "GOLD":
                switch_etf(w, book, o.gold, t, at_open=True, buy=False)
        fy = A.fy_of(d)
        if prev_fy is not None and fy > prev_fy:
            due = A.fy_tax(*book.realized.pop(prev_fy, [0.0, 0.0]))
            if due > 0:
                pay_tax(w, book, due, t)
        prev_fy = fy
        if o:
            if o.weights:
                transfer(w, book, o, t)
                moves += 1
            for s in ("M", "V"):
                if s in o.checked or o.weights:
                    buy_sleeve(w, book, s, o.buys[s], t)
            if prm.multi:
                book.etf_buy(*w.etf_price(book, t, at_open=True), d)
        if prm.turn and t in w.open_turn and book.asset == "LIQ" and book.liq > 0:
            switch_etf(w, book, "NIFTY", t, at_open=True)
        if prm.turn and t in w.close_turn and book.asset == "NIFTY":
            switch_etf(w, book, "LIQ", t, at_open=False)
        nav = w.nav(book, t)
        navs.append(nav)
        if book.lots["M"]:
            invested.append(1 - sum(book.cash.values()) / nav)
        if t < e and t in m.month_end:
            if prm.multi and book.lots["M"]:
                weights.append({s: w.value(book, s, t, at_open=False) / nav for s in ("M", "V", "G")})
            pending = month_orders(w, prm, book, t)
    pre_liq = navs[-1]
    last = m.dates[e]
    for s in ("M", "V"):
        for key in list(book.lots[s]):
            raw, adj = w.price(key, e, at_open=False)
            book.sell(s, key, 1.0, raw, adj, last)
    book.etf_sell(1.0, w.etf_price(book, e, at_open=False)[1], last)
    due = sum(A.fy_tax(st, lt) for st, lt in book.realized.values())
    book.tax += due
    out = S.summarise(m, prm, period, capital, cm, navs, sum(book.cash.values()) - due, pre_liq, book, s0, e)
    out["invested"] = sum(invested) / max(1, len(invested))
    out["sleeve_moves"] = moves
    out["avg_weights"] = {s: sum(x[s] for x in weights) / len(weights) for s in ("M", "V", "G")} if weights else None
    return out


_WORLD: World | None = None  # set just before the fork, so the workers share one loaded market


def _run_job(job: tuple[Params, str, float, float]) -> dict:
    return simulate(_WORLD, *job)


def run_jobs(w: World, jobs: list[tuple[Params, str, float, float]], procs: int) -> list[dict]:
    """Independent runs, in job order; forked workers share the market read-only."""
    global _WORLD
    _WORLD = w
    if procs <= 1:
        return [_run_job(j) for j in jobs]
    gc.freeze()
    with multiprocessing.get_context("fork").Pool(procs) as pool:
        return pool.map(_run_job, jobs, chunksize=1)


# --------------------------------------------------------------------------- earlier trials for PBO


def run_alpha_family(parquet_dir: Path, nifty_json: Path, data_dir: Path) -> tuple[list[dict], dict[str, list[float]]]:
    """B0 reproduction (as smv1_tsr1_study.run_b0) and the alpha campaign's 7 rules over the selection window."""
    with A.DuckDBResearchEngine(parquet_dir, memory_limit="3GB", threads=4) as engine:
        dates, px = A.load_19y_market(engine, A.SEL_END, stitch=True)
        nifty, ab200 = A.load_nifty_19y(nifty_json, engine, data_dir, A.SEL_END)
    reb = [(i, i + 1) for i in range(len(dates) - 1) if dates[i + 1].month != dates[i].month]
    unis = {sig: A.compute_monthly_universe(sig, px) for sig, ex in reb if dates[ex] >= date(2009, 1, 1)}

    def go(variant: str, a: date, b: date) -> dict:
        return A.simulate_portfolio_variant(variant, dates, px, nifty, ab200, unis, reb, start_date=a, end_date=b,
                                            initial_capital=500_000.0, cost_mult=1.0)

    sel = S.PERIODS["selection"]
    b0 = [go("P3_SHARPE_MOM_SECCAP20", date(2010, 1, 1), date(2025, 6, 30)), go("P3_SHARPE_MOM_SECCAP20", *sel)]
    series = {}
    for v in ("P1_MOM20_BASE", "P2_MOMLV20_BASE", "P3_SHARPE_MOM_SECCAP20", "P4_DUAL_SHARPE_MOM20",
              "P5_SECTOR_ROTATION_15", "P6_COMPACT_SHARPE_MOM10", "P7_COMPACT_MOMLV12"):
        series[v] = [float(x) for x in go(v, *sel)["_monthly_rets"]]
    out = [{k: v for k, v in r.items() if not k.startswith("_")} for r in b0]
    del px, unis
    gc.collect()
    return out, series


def in_child(fn, *args):
    """Run ``fn`` in a forked child, so the memory of its market load goes back to the machine."""
    with multiprocessing.get_context("fork").Pool(1) as pool:
        return pool.apply(fn, args)


def prune(m: S.Market, keep: set[str]) -> None:
    """Drop instruments that were in no month-end universe (they can never be held); compact the rest."""
    for key in [k for k in m.px if k not in keep]:
        del m.px[key], m.series[key]
    for p in m.px.values():
        p.di = array("l", p.di)
        for name in ("o", "c", "ao", "ac", "v"):
            setattr(p, name, array("d", getattr(p, name)))
        m.series[p.key].ac = p.ac
    gc.collect()


def prepare_world(parquet_dir: Path, nifty_json: Path, data_dir: Path, cache: Path) -> None:
    m = S.load_market(parquet_dir, nifty_json, data_dir)
    etfs = [k for k, p in m.px.items() if p.symbol == "NIFTYBEES"]
    if not etfs:
        raise SystemExit("NIFTYBEES missing from the lake: stopping, as pre-registered")
    nb = max(etfs, key=lambda k: len(m.px[k].di))
    if m.dates[m.px[nb].di[0]] > date(2008, 1, 31):
        raise SystemExit("NIFTYBEES does not start in January 2008: stopping, as pre-registered")
    lists = build_lists(m)
    prune(m, {k for mo in m.months.values() for k in mo.order} | {m.gold, nb})
    with cache.open("wb") as fh:
        pickle.dump(World(m, lists, nb, *turn_sessions(m.dates)), fh, protocol=5)


def series_from_json(path: Path) -> dict[str, list[float]]:
    data = json.loads(path.read_text())
    return {r["variant"]: r["monthly_rets"] for r in data["runs"] + data["neighbours"]
            if r["period"] == "selection" and r["capital"] == 500_000 and r["cost_mult"] == 1.0}


def pbo_of(series: dict[str, list[float]]) -> dict:
    lengths = {len(v) for v in series.values()}
    if len(lengths) != 1:
        raise SystemExit(f"PBO series differ in length: { {k: len(v) for k, v in series.items()} }")
    return rstats.combinatorial_purged_cv([S.blocks(v) for v in series.values()], n_test_groups=5, embargo_groups=1)


# --------------------------------------------------------------------------- report


def gates_for(sel: dict, val: dict, sel15: dict, dsr: float | None, pbo: float | None) -> list[tuple[str, bool, str]]:
    p = lambda x: S.pct(x).strip()  # noqa: E731
    return [
        ("1 sel CAGR >= NIFTY+3", sel["cagr_after_tax"] >= sel["nifty_cagr"] + 0.03,
         f"{p(sel['cagr_after_tax'])} vs {p(sel['nifty_cagr'] + 0.03)}"),
        ("2 sel DD <= 18%", sel["max_dd"] >= -0.18, p(sel["max_dd"])),
        ("3 sel MAR >= 0.8", (sel["mar"] or 0) >= 0.8, f"{sel['mar'] or 0:.2f}"),
        ("4 val CAGR > NIFTY", val["cagr_after_tax"] > val["nifty_cagr"],
         f"{p(val['cagr_after_tax'])} vs {p(val['nifty_cagr'])}"),
        ("5 val DD <= 20%", val["max_dd"] >= -0.20, p(val["max_dd"])),
        ("6 1.5x costs > NIFTY", sel15["cagr_after_tax"] > sel15["nifty_cagr"],
         f"{p(sel15['cagr_after_tax'])} vs {p(sel15['nifty_cagr'])}"),
        ("7 DSR >= 0.90", dsr is not None and dsr >= 0.90, str(dsr)),
        ("8 PBO < 0.35", pbo is not None and pbo < 0.35, str(pbo)),
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet-dir", type=Path, default=Path("/app/parquet_lake"))
    ap.add_argument("--nifty-json", type=Path, default=Path("/app/research_events/NIFTY_day.json"))
    ap.add_argument("--data-dir", type=Path, default=Path("/app/research_data"))
    ap.add_argument("--smv1-json", type=Path, required=True)
    ap.add_argument("--smvm-json", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--procs", type=int, default=4)
    a = ap.parse_args(argv)
    t0 = time.time()
    family = {f"SMV1:{k}": v for k, v in series_from_json(a.smv1_json).items()}
    family |= {f"SMVM:{k}": v for k, v in series_from_json(a.smvm_json).items()}
    if len(family) != 21:
        raise SystemExit(f"expected 13 + 8 earlier series, got {len(family)}: {sorted(family)}")

    b0, alpha = in_child(run_alpha_family, a.parquet_dir, a.nifty_json, a.data_dir)
    for label, r, want in zip(("2010-01..2025-06", "2009-01..2019-12"), b0, ((17.97, 31.85), (17.97, 26.07)),
                              strict=True):
        p = r["portfolio"]
        print(f"B0 reproduction {label}: CAGR {p['cagr_pct']}% DD -{p['max_dd_pct']}% (expected {want[0]} / -{want[1]})",
              flush=True)
        if abs(p["cagr_pct"] - want[0]) > 0.005 or abs(p["max_dd_pct"] - want[1]) > 0.005:
            raise SystemExit("B0 does not reproduce: stopping, as pre-registered")
    family |= {f"ALPHA:{k}": v for k, v in alpha.items()}

    cache = a.out.with_suffix(".world.pkl")  # this script's own file
    if not cache.is_file():
        child = multiprocessing.get_context("fork").Process(
            target=prepare_world, args=(a.parquet_dir, a.nifty_json, a.data_dir, cache.with_suffix(".tmp")))
        child.start()
        child.join()
        if child.exitcode != 0:
            raise SystemExit(f"market load failed ({child.exitcode})")
        cache.with_suffix(".tmp").rename(cache)
    with cache.open("rb") as fh:
        w = pickle.load(fh)
    print(f"{len(w.m.px)} instruments ever in a universe, {w.m.dates[0]}..{w.m.dates[-1]}, {len(w.lists)} month-ends "
          f"({time.time() - t0:.0f}s)", flush=True)

    jobs = [(prm, period, c, cm) for prm in VARIANTS for period in S.PERIODS
            for c, cm in [(c, 1.0) for c in S.CAPITALS] + [(500_000.0, 1.5), (500_000.0, 2.0)]]
    jobs += [(M3_STT, period, 500_000.0, 1.0) for period in S.PERIODS]
    runs = run_jobs(w, jobs, a.procs)
    print(f"  {len(runs)} runs done ({time.time() - t0:.0f}s)", flush=True)

    def get(v: str, period: str, c: float = 500_000.0, cm: float = 1.0) -> dict:
        return next(r for r in runs if (r["variant"], r["period"], r["capital"], r["cost_mult"]) == (v, period, c, cm))

    own = {v: get(v, "selection")["monthly_rets"] for v in STUDY}
    pbo_all, pbo_own = pbo_of(family | own), pbo_of(own)

    print("=" * 124)
    print(f"{'variant':10s} {'period':10s} {'capital':>8s} {'cost':>4s} {'CAGR':>8s} {'NIFTY':>8s} {'maxDD':>8s} {'MAR':>6s}"
          f" {'trades':>6s} {'win%':>5s} {'fees':>9s} {'tax':>10s} {'ETF':>4s} {'moves':>5s} {'invest':>7s}  sleeves M/V/G")
    for r in runs:
        aw = r["avg_weights"]
        print(f"{r['variant']:10s} {r['period']:10s} {r['capital']:>8,.0f} {r['cost_mult']:>4.1f} "
              f"{S.pct(r['cagr_after_tax']):>8s} {S.pct(r['nifty_cagr']):>8s} {S.pct(r['max_dd']):>8s} {r['mar'] or 0:6.2f} "
              f"{r['trades']:6d} {r['win_pct']:5.1f} {r['fees']:>9,.0f} {r['tax']:>10,.0f} {r['etf_trades']:4d} "
              f"{r['sleeve_moves']:5d} {S.pct(r['invested']):>7s}  "
              + ("/".join(f"{100 * aw[s]:.0f}" for s in ("M", "V", "G")) if aw else "-"))
    print("-" * 124)
    print(f"PBO all {len(family) + len(own)} series: {pbo_all.get('pbo')} ({pbo_all.get('n_splits')} splits); "
          f"this study's 4 only: {pbo_own.get('pbo')}")
    verdicts = {}
    for v in ("B0", *STUDY):
        sel, val = get(v, "selection"), get(v, "validation")
        dsr = {n: rstats.deflated_sharpe(sel["monthly_rets"], trials=n)["dsr"]
               for n in (TRIALS_ALL, TRIALS_DAILY, TRIALS_STUDY)}
        subs = {**sel["subperiods"], **val["subperiods"]}
        print(f"{v}: DSR {dsr}; " + "; ".join(f"{k} {S.pct(x).strip()} vs {S.pct(y).strip()}" for k, (x, y) in subs.items()))
        verdicts[v] = {"dsr": dsr}
        if v in GATED:
            gates = gates_for(sel, val, get(v, "selection", cm=1.5), dsr[TRIALS_ALL], pbo_all.get("pbo"))
            verdicts[v]["gates"] = gates
            for name, ok, detail in gates:
                print(f"   [{'x' if ok else ' '}] {name:24s} {detail}")
            print(f"   => {v} {'PASS' if all(g[1] for g in gates) else 'FAIL'} ({sum(g[1] for g in gates)}/{len(gates)})")
    for r in runs:
        r.pop("daily_rets", None)
    a.out.write_text(json.dumps({"b0_reproduction": b0, "runs": runs, "pbo_all": pbo_all, "pbo_own": pbo_own,
                                 "verdicts": verdicts}, indent=1, default=str))
    print(f"wrote {a.out} ({time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
