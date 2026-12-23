"""Reconstruction of the "TT 5 Star Wealth Engine" type of strategy. RESEARCH ONLY: files in, report out.

Rules and gates: docs/research/tt-wealth-engine-prereg-2026-12-24.md (committed before this file). Needs numpy and the
matrices written by tt_wealth_cache.py.

    python tt_wealth_study.py --cache DIR --out result.json
"""

import argparse
import bisect
import json
import math
import multiprocessing
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date
from itertools import product
from pathlib import Path

import numpy as np

CAPITAL = 1_000_000.0
LIQ = 0.06
PARKS = ("GOLDBEES", "SILVERBEES", "MON100", "NIFTYBEES")
WINDOWS = {"P": (date(2016, 12, 1), date(2026, 11, 30)), "U": (date(2009, 2, 1), date(2016, 11, 30))}
POSTER = {2017: 55.0, 2018: -1.2, 2019: 3.4, 2020: 47.0, 2021: 111.9, 2022: 6.1, 2023: 77.6, 2024: 54.2, 2025: 17.9,
          2026: 59.5}


@dataclass(frozen=True)
class Cfg:
    n: int = 10
    exit: str = "sma"  # sma | trail | rank
    market: str = "breadth"  # none | breadth | nifty
    rotate: bool = True
    weekly: bool = True

    @property
    def name(self) -> str:
        return f"N{self.n}/{self.exit}/{self.market}/{'rotate' if self.rotate else 'liquid'}/{'week' if self.weekly else 'month'}"


PRIMARY = Cfg()
GRID = tuple(Cfg(*x) for x in product((5, 10, 15), ("sma", "trail", "rank"), ("none", "breadth", "nifty"), (False, True),
                                      (True, False)))


def charges(value: float, *, buy: bool, etf: bool) -> float:
    """alpha_discovery_19y.delivery_leg_charges; no STT on ETFs."""
    if value <= 0:
        return 0.0
    levy = value * (0.00297 + 0.0001 + 0.0001) / 100
    return (20 + (0 if etf else value * 0.001) + levy + 0.18 * (20 + levy) + (value * 0.00015 if buy else 21.83))


def fy_tax(st: float, lt: float) -> float:
    if st < 0:
        lt, st = lt + st, 0.0
    return 0.20 * st + 0.125 * max(lt - 125_000, 0.0)


@dataclass
class Info:
    order: list[int]  # eligible shares, best score first
    breadth_ok: bool
    nifty_ok: bool
    park: int | None


class World:
    def __init__(self, days, symbols, ao, ac, value, locked, raw, nifty, is_etf) -> None:
        self.days, self.symbols, self.nifty = days, symbols, np.asarray(nifty, float)
        self.ao, self.value, self.locked, self.is_etf = ao, value, locked, is_etf
        self.traded = np.isfinite(ac)
        idx = np.where(self.traded, np.arange(len(days))[:, None], 0)
        np.maximum.accumulate(idx, axis=0, out=idx)
        self.last = idx
        self.px = np.take_along_axis(ac, idx, axis=0)  # last known close; NaN before the first
        self.raw = np.take_along_axis(raw, idx, axis=0)
        self.week, self.month = set(), set()
        for i, d in enumerate(days):
            nxt = days[i + 1] if i + 1 < len(days) else None
            if nxt is None or nxt.isocalendar()[:2] != d.isocalendar()[:2]:
                self.week.add(i)
            if nxt is None or nxt.month != d.month:
                self.month.add(i)
        self.sma100 = self.mean(100)
        self.sma200 = self.mean(200)
        self.liquid_rank = np.full(ac.shape[1], 9999)
        self.info: dict[int, Info] = {}
        self.rank_at: dict[int, np.ndarray] = {}

    def mean(self, n: int) -> np.ndarray:
        filled = np.nan_to_num(self.px)
        cs = np.cumsum(filled, axis=0)
        out = np.full_like(cs, np.nan)
        out[n - 1] = cs[n - 1] / n
        out[n:] = (cs[n:] - cs[:-n]) / n
        seen = np.cumsum(np.isfinite(self.px), axis=0)
        out[seen < n] = np.nan
        return out

    def decide(self, t: int) -> Info:
        got = self.info.get(t)
        if got:
            return got
        px, now = self.px, self.px[t]
        ok = (~self.is_etf) & self.traded[t] & (self.raw[t] >= 20) & np.isfinite(px[t - 252])
        ok &= self.traded[t - 251 : t + 1].sum(0) >= 230
        cand = np.flatnonzero(ok)
        med = np.median(self.value[t - 125 : t + 1][:, cand], axis=0)
        cand = cand[np.argsort(-med, kind="stable")][:500]
        rank = np.full(px.shape[1], 9999)
        rank[cand] = np.arange(1, len(cand) + 1)
        r6, r12 = now[cand] / px[t - 126][cand], now[cand] / px[t - 252][cand]
        score = r6.argsort().argsort() + r12.argsort().argsort()
        above = now[cand] > self.sma200[t][cand]
        high = px[t - 251 : t + 1][:, cand].max(0)
        good = above & (now[cand] >= 0.8 * high)
        order = [int(cand[i]) for i in np.argsort(-score, kind="stable") if good[i]]
        best, park = 0.03, None
        for sym in PARKS:
            k = self.symbols.get(sym)
            if k is None or not np.isfinite(px[t - 200][k]) or not np.isfinite(self.sma200[t][k]):
                continue
            r = now[k] / px[t - 126][k] - 1
            if now[k] > self.sma200[t][k] and r > best:
                best, park = r, k
        info = Info(order, bool(above.mean() >= 0.5), bool(self.nifty[t] > self.nifty[t - 199 : t + 1].mean()), park)
        self.info[t], self.rank_at[t] = info, rank
        return info


def simulate(w: World, cfg: Cfg, window: tuple[date, date], *, tax: bool = False, cost: float = 1.0, seed: int | None = None,
             banned: frozenset = frozenset()) -> dict:
    s, e = bisect.bisect_left(w.days, window[0]), bisect.bisect_right(w.days, window[1]) - 1
    rng = np.random.default_rng(seed) if seed is not None else None
    cash, park, liquid = CAPITAL, None, 0.0
    lots: dict[int, list[list]] = {}  # instrument -> [units, basis, day]
    top: dict[int, float] = {}
    pnl: dict[int, float] = defaultdict(float)
    gains: dict[int, list[float]] = {}
    navs, stock_share, bought, sold_n = [], [], 0.0, 0
    pending, sells, last_rank = None, set(), None
    fy = None

    def slip(k: int) -> float:
        return cost * (0.0005 if w.is_etf[k] else 0.0010 if last_rank is not None and last_rank[k] <= 200 else 0.0025)

    def book(day: date, gain: float, held: int) -> None:
        g = gains.setdefault(day.year if day.month >= 4 else day.year - 1, [0.0, 0.0])
        g[held > 365] += gain

    def sell(k: int, frac: float, price: float, t: int) -> None:
        nonlocal cash, sold_n
        frac = min(1.0, frac)
        gross = sum(x[0] for x in lots[k]) * frac * price * (1 - slip(k))
        got = gross - charges(gross, buy=False, etf=bool(w.is_etf[k])) * cost
        units = sum(x[0] for x in lots[k])
        for x in lots[k]:
            gain = got * x[0] / units - x[1] * frac
            pnl[k] += gain
            book(w.days[t], gain, (w.days[t] - w.days[x[2]]).days)
            x[0] *= 1 - frac
            x[1] *= 1 - frac
        cash += got
        sold_n += not w.is_etf[k]
        if frac >= 1.0:
            del lots[k]
            top.pop(k, None)

    def buy(k: int, budget: float, t: int) -> None:
        nonlocal cash, bought
        budget = min(budget, cash)
        if budget < 1000:
            return
        gross = budget - charges(budget, buy=True, etf=bool(w.is_etf[k])) * cost
        lots.setdefault(k, []).append([gross / (w.ao[t][k] * (1 + slip(k))), budget, t])
        cash -= budget
        if not w.is_etf[k]:
            top[k] = w.ao[t][k]
            bought += budget

    def open_price(k: int, t: int) -> float:
        return w.ao[t][k] if w.traded[t][k] else w.px[t][k]

    def total(t: int, at_open: bool) -> float:
        return cash + liquid + sum(sum(x[0] for x in v) * (open_price(k, t) if at_open else w.px[t][k])
                                   for k, v in lots.items())

    def raise_cash(need: float, t: int) -> None:
        """From LIQUIDBEES, then the parked ETF, then every share pro rata (taxes only)."""
        nonlocal cash, liquid
        short = need - cash
        if short > 0 and liquid > 0:
            x = min(liquid, short * 1.002 + 50)
            liquid -= x
            cash += x * (1 - 0.0005 * cost)
            short = need - cash
        if short > 0 and park in lots and can(park, t):
            v = sum(x[0] for x in lots[park]) * open_price(park, t)
            sell(park, (short * 1.005 + 60) / v, open_price(park, t), t)

    def can(k: int, t: int) -> bool:
        return bool(w.traded[t][k]) and not (w.locked[t][k] > 0)

    def decide(t: int):
        nonlocal last_rank
        info = w.decide(t)
        last_rank = w.rank_at[t]
        held = [k for k in lots if not w.is_etf[k]]
        if cfg.exit == "sma":
            out = {k for k in held if not w.px[t][k] >= w.sma100[t][k]}
        elif cfg.exit == "trail":
            out = {k for k in held if w.px[t][k] < 0.8 * top[k]}
        else:
            out = set(held) - set(info.order[: 3 * cfg.n])
        ok = {"none": True, "breadth": info.breadth_ok, "nifty": info.nifty_ok}[cfg.market]
        new = []
        if ok:
            order = info.order if rng is None else [info.order[i] for i in rng.permutation(len(info.order))]
            new = [k for k in order if k not in held and k not in banned][: max(0, cfg.n - len(held) + len(out))]
        return out, new, info.park if cfg.rotate else None

    pending = decide(s - 1)
    for t in range(s, e + 1):
        d = w.days[t]
        liquid *= (1 + LIQ) ** ((d - w.days[t - 1]).days / 365)
        if pending:
            sells |= pending[0]
        for k in list(sells):
            if k not in lots:
                sells.discard(k)
            elif can(k, t):
                sell(k, 1.0, w.ao[t][k], t)
                sells.discard(k)
        for k in [k for k in lots if t - w.last[t][k] > 20]:  # stopped trading: out at 20% under the last price
            sell(k, 1.0, 0.8 * w.px[t][k], t)
        this_fy = d.year if d.month >= 4 else d.year - 1
        if tax and fy is not None and this_fy > fy:
            due = fy_tax(*gains.pop(fy, [0.0, 0.0]))
            raise_cash(due, t)
            if cash < due:
                held = [k for k in lots if can(k, t)]
                v = sum(sum(x[0] for x in lots[k]) * w.ao[t][k] for k in held)
                f = (due - cash) * 1.01 / v if v else 0
                for k in held:
                    sell(k, f, w.ao[t][k], t)
            cash -= due
        fy = this_fy
        if pending:
            new = [k for k in pending[1] if can(k, t) and k not in lots]
            new = new[: max(0, cfg.n - sum(not w.is_etf[k] for k in lots))]
            slot = total(t, True) / cfg.n
            if new:
                raise_cash(slot * len(new), t)
                each = min(slot, cash / len(new))
                for k in new:
                    buy(k, each, t)
            if pending[2] != park and (park not in lots or can(park, t)):
                if park in lots:
                    sell(park, 1.0, w.ao[t][park], t)
                park = pending[2]
            pending = None
        idle = cash + (liquid if park is not None else 0)
        if idle > 0.01 * total(t, True):
            if park is not None and can(park, t):
                cash += liquid * (1 - 0.0005 * cost)
                liquid = 0.0
                buy(park, cash, t)
            elif park is None:
                liquid += cash * (1 - 0.0005 * cost)
                cash = 0.0
        nav = total(t, False)
        navs.append(nav)
        stock_share.append(sum(sum(x[0] for x in v) * w.px[t][k] for k, v in lots.items() if not w.is_etf[k]) / nav)
        for k in top:
            top[k] = max(top[k], w.px[t][k])
        if t < e and t in (w.week if cfg.weekly else w.month):
            pending = decide(t)
    if tax:
        for k in list(lots):
            sell(k, 1.0, w.px[e][k], e)
        navs[-1] = cash + liquid - sum(fy_tax(*g) for g in gains.values())
    return measure(w, s, e, np.array(navs), np.array(stock_share), bought, sold_n, pnl)


def measure(w: World, s: int, e: int, nav: np.ndarray, share: np.ndarray, bought: float, sold: int, pnl: dict) -> dict:
    years = (w.days[e] - w.days[s]).days / 365.25
    path = np.concatenate(([CAPITAL], nav))
    peak = np.maximum.accumulate(path)
    daily = path[1:] / path[:-1] - 1
    month_nav, year_nav = {}, {}
    for t, v in zip(range(s, e + 1), nav, strict=True):
        month_nav[(w.days[t].year, w.days[t].month)] = v
        year_nav[w.days[t].year] = v
    m = np.array([CAPITAL, *month_nav.values()])
    mr = m[1:] / m[:-1] - 1
    ys, prev = {}, CAPITAL
    for y, v in year_nav.items():
        ys[y] = 100 * (v / prev - 1)
        prev = v
    cagr = (nav[-1] / CAPITAL) ** (1 / years) - 1
    dd = float((path / peak - 1).min())
    worst = int(daily.argmin())
    return {"cagr": float(cagr), "dd": dd, "calmar": float(cagr / -dd) if dd else 0.0, "final": float(nav[-1]),
            "sharpe": float(mr.mean() / mr.std(ddof=1) * math.sqrt(12)), "win_months": float((mr > 0).mean()), "years": ys,
            "worst_day": (str(w.days[s + worst]), float(daily[worst])), "in_stocks": float(share.mean()),
            "turns": float(bought / years / nav.mean()), "sales": sold,
            "best3": [int(k) for k in sorted((k for k in pnl if not w.is_etf[k]), key=lambda k: -pnl[k])[:3]],
            "nav": [float(x) for x in nav]}


def nifty_line(w: World, window) -> tuple[float, float]:
    s, e = bisect.bisect_left(w.days, window[0]), bisect.bisect_right(w.days, window[1]) - 1
    x = w.nifty[s - 1 : e + 1]
    return float((x[-1] / x[0]) ** (365.25 / (w.days[e] - w.days[s]).days) - 1), float((x / np.maximum.accumulate(x) - 1).min())


def load(folder: Path) -> World:
    meta = json.loads((folder / "meta.json").read_text())
    shape = (len(meta["keys"]), len(meta["days"]))
    a = {n: np.fromfile(folder / f"{n}.f64").reshape(shape).T.copy() for n in ("ao", "ac", "value", "locked", "raw")}
    symbols = {sym: i for i, (key, sym) in enumerate(meta["keys"]) if key.startswith("INF")}
    is_etf = np.array([key.startswith("INF") for key, _ in meta["keys"]])
    w = World([date.fromisoformat(d) for d in meta["days"]], symbols, a["ao"], a["ac"], a["value"], a["locked"], a["raw"],
              meta["nifty"], is_etf)
    w.names = [sym for _, sym in meta["keys"]]
    return w


def selfcheck() -> None:
    """Synthetic checks (the API test image has no numpy, so these run before every study run)."""
    rng = np.random.default_rng(1)
    days, d = [], date(2015, 1, 1)
    while len(days) < 900:
        if d.weekday() < 5:
            days.append(d)
        d = date.fromordinal(d.toordinal() + 1)
    window = (days[300], days[-1])

    def make(shock=None, flat=False):
        r = np.random.default_rng(2).normal(0.0008, 0.02, (900, 42))
        if shock:
            r[shock:] *= -1
        ac = np.full((900, 42), 100.0) if flat else 100 * np.exp(np.cumsum(r, axis=0))
        ao = np.vstack([ac[:1], ac[:-1]])
        etf = np.array([False] * 40 + [True] * 2)
        return World(days, {"GOLDBEES": 40, "NIFTYBEES": 41}, ao, ac, np.full((900, 42), 1e8) * rng.uniform(1, 1.0001),
                     np.zeros((900, 42)), ac.copy(), ac[:, 41], etf)

    cfgs = [PRIMARY, Cfg(5, "trail", "none", False, False), Cfg(5, "rank", "nifty", True, True)]
    for cfg in cfgs:
        a, b = simulate(make(), cfg, window), simulate(make(shock=600), cfg, window)
        assert a["nav"][:300] == b["nav"][:300] and a["nav"] != b["nav"], "look-ahead"
        assert simulate(make(), cfg, window, cost=3)["final"] < a["final"], "costs do not cost"
        assert simulate(make(), cfg, window, tax=True)["final"] < a["final"], "tax does not cost"
        assert a["sales"] > 0
    free = simulate(make(flat=True), Cfg(5, "sma", "none", False, True), window, cost=0)
    years = (days[-1] - days[299]).days / 365
    assert abs(free["final"] / (CAPITAL * (1 + LIQ) ** years) - 1) < 0.002, "flat market does not earn the liquid yield"
    held = make()
    held.locked[:] = 1
    idle = simulate(held, PRIMARY, window)
    assert idle["sales"] == 0 and idle["in_stocks"] == 0, "filled on a locked day"
    print("self-check passed")


_W: World | None = None


def _run(job):
    cfg, win, kw = job
    return simulate(_W, cfg, WINDOWS[win], **kw)


def main() -> int:
    global _W
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--procs", type=int, default=6)
    a = ap.parse_args()
    selfcheck()
    w = _W = load(a.cache)
    for t in sorted(w.week | w.month | {bisect.bisect_left(w.days, x[0]) - 1 for x in WINDOWS.values()}):
        if t >= 252:
            w.decide(t)
    ctx = multiprocessing.get_context("fork")
    with ctx.Pool(a.procs) as pool:
        jobs = [(c, win, {}) for c in GRID for win in WINDOWS]
        res = {(j[0], j[1]): r for j, r in zip(jobs, pool.map(_run, jobs, chunksize=2), strict=True)}

        def rmse(c: Cfg) -> float:
            y = res[(c, "P")]["years"]
            return math.sqrt(np.mean([(y[k] - v) ** 2 for k, v in POSTER.items()]))

        replica = min(GRID, key=rmse)
        best = max(GRID, key=lambda c: res[(c, "P")]["cagr"])
        focus = list(dict.fromkeys((PRIMARY, replica, best)))
        extra = [(c, win, kw) for c in focus for win in WINDOWS
                 for kw in ({"tax": True}, {"tax": True, "cost": 3.0}, {"cost": 3.0},
                            {"banned": frozenset(res[(c, win)]["best3"])})]
        extra += [(c, win, {"tax": True, "seed": i}) for c in focus for win in WINDOWS for i in range(40)]
        more = dict(zip([(c, win, tuple(sorted(kw.items()))) for c, win, kw in extra], pool.map(_run, extra, chunksize=2),
                        strict=True))
    out = {"nifty": {win: nifty_line(w, WINDOWS[win]) for win in WINDOWS}, "grid": [], "focus": {}}
    p = lambda x: f"{100 * x:6.1f}%"  # noqa: E731
    print("NIFTY", {k: (p(v[0]), p(v[1])) for k, v in out["nifty"].items()})
    print(f"\n{'variant':34s} {'P cagr':>7s} {'P dd':>7s} {'U cagr':>7s} {'U dd':>7s} {'rmse':>6s} {'turns':>5s} {'instk':>6s}")
    for c in sorted(GRID, key=lambda c: -res[(c, "P")]["cagr"]):
        x, u = res[(c, "P")], res[(c, "U")]
        print(f"{c.name:34s} {p(x['cagr'])} {p(x['dd'])} {p(u['cagr'])} {p(u['dd'])} {rmse(c):6.1f} {x['turns']:5.1f} {p(x['in_stocks'])}")
        out["grid"].append({**asdict(c), "rmse": rmse(c), **{f"{win}_{k}": r[k] for win, r in (("P", x), ("U", u))
                                                            for k in ("cagr", "dd", "sharpe", "turns", "in_stocks")}})
    pc, uc = (np.array([res[(c, win)]["cagr"] for c in GRID]) for win in ("P", "U"))
    out["rank_corr"] = float(np.corrcoef(pc.argsort().argsort(), uc.argsort().argsort())[0, 1])
    print(f"\nmedian CAGR P {p(np.median(pc))} U {p(np.median(uc))}; P at 39%+: {(pc >= 0.39).sum()} of {len(GRID)}; "
          f"DD -16.1% or better in P: {sum(res[(c, 'P')]['dd'] >= -0.161 for c in GRID)}; "
          f"rank correlation of CAGR between windows {out['rank_corr']:+.2f}")
    for c in focus:
        tag = "+".join(n for n, x in (("PRIMARY", PRIMARY), ("REPLICA", replica), ("BEST-IN-P", best)) if x == c)
        print(f"\n=== {tag}: {c.name}  (rmse to poster {rmse(c):.1f})")
        rec = out["focus"][tag] = {"cfg": asdict(c)}
        for win in WINDOWS:
            r = res[(c, win)]
            get = lambda _win=win, _c=c, **kw: more[(_c, _win, tuple(sorted(kw.items())))]  # noqa: E731
            net, x3, x3t = get(tax=True), get(cost=3.0), get(tax=True, cost=3.0)
            no3 = get(banned=frozenset(r["best3"]))
            rnd = sorted(get(tax=True, seed=i)["cagr"] for i in range(40))
            med = (rnd[19] + rnd[20]) / 2
            nc = out["nifty"][win][0]
            print(f" {win}: pre-tax {p(r['cagr'])} dd {p(r['dd'])} calmar {r['calmar']:.2f} sharpe {r['sharpe']:.2f} months+ "
                  f"{p(r['win_months'])} Rs {r['final'] / 1e5:.1f}L | after tax {p(net['cagr'])} dd {p(net['dd'])} | 3x cost {p(x3['cagr'])} "
                  f"(after tax {p(x3t['cagr'])}) | without 3 best {p(no3['cagr'])} {[w.names[k] for k in r['best3']]} | random median "
                  f"{p(med)} ({p(rnd[0])} to {p(rnd[-1])}) beats {sum(net['cagr'] > z for z in rnd)}/40 | worst day {r['worst_day']} | "
                  f"turns {r['turns']:.1f} in stocks {p(r['in_stocks'])} sales {r['sales']}")
            print("    years " + " ".join(f"{y}:{v:+.0f}%" for y, v in r["years"].items()))
            rec[win] = {k: v for k, v in r.items() if k != "nav"} | {
                "tax_cagr": net["cagr"], "tax_dd": net["dd"], "x3": x3["cagr"], "x3_tax": x3t["cagr"], "no3": no3["cagr"],
                "random_median": med, "random_range": (rnd[0], rnd[-1])}
        nifty = {win: out["nifty"][win][0] for win in WINDOWS}
        gates = [("1 P after-tax CAGR >= NIFTY+2", rec["P"]["tax_cagr"] >= nifty["P"] + 0.02),
                 ("2 U after-tax CAGR >= NIFTY+2", rec["U"]["tax_cagr"] >= nifty["U"] + 0.02),
                 ("3 P DD no worse than -25%", rec["P"]["tax_dd"] >= -0.25), ("4 U DD no worse than -25%", rec["U"]["tax_dd"] >= -0.25),
                 ("5 above random median, both", all(rec[x]["tax_cagr"] > rec[x]["random_median"] for x in WINDOWS)),
                 ("6 above NIFTY at 3x costs, both", all(rec[x]["x3_tax"] > nifty[x] for x in WINDOWS))]
        rec["gates"] = gates
        for n, ok in gates:
            print(f"   [{'x' if ok else ' '}] {n}")
        nav = np.array(res[(c, "P")]["nav"])
        s = bisect.bisect_left(w.days, WINDOWS["P"][0])
        at = lambda d, _s=s: bisect.bisect_right(w.days, d) - 1 - _s  # noqa: E731
        print(f"   4 Jun 2024 {p(nav[at(date(2024, 6, 4))] / nav[at(date(2024, 6, 3))] - 1)}; 29 Jan-6 Feb 2026 "
              f"{p(nav[at(date(2026, 2, 6))] / nav[at(date(2026, 1, 29))] - 1)}")
    a.out.write_text(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
