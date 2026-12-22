"""Rule and book tests for the MFS-3 / QMOM study (synthetic data; no database, no lake)."""

from __future__ import annotations

import math
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import alpha_discovery_19y as A  # noqa: E402
import mfs3_qmom_study as F  # noqa: E402
import smv1_tsr1_study as S  # noqa: E402

DAY = date(2020, 1, 1)


def test_information_discreteness_prefers_steady_winners():
    steady = [100 * 1.001**i for i in range(260)]
    assert F.information_discreteness(steady, 255) == pytest.approx(-1.0)
    jump = [100 - 0.01 * i for i in range(200)] + [200 - 0.01 * i for i in range(60)]
    assert F.information_discreteness(jump, 255) > 0.9
    falling = [100 * 0.999**i for i in range(260)]
    assert F.information_discreteness(falling, 255) == pytest.approx(-1.0)
    assert F.information_discreteness(steady, 251) is None


def test_information_discreteness_ignores_the_last_21_sessions():
    a = [100 * 1.001**i for i in range(260)]
    b = a[:235] + [a[234] * 0.9**k for k in range(1, 26)]
    assert F.information_discreteness(a, 255) == F.information_discreteness(b, 255)


def test_high_ratio_uses_252_closes():
    ac = [500.0] + [100.0] * 251 + [90.0]
    assert F.high_ratio(ac, 252) == pytest.approx(0.9)
    assert F.high_ratio(ac, 251) == pytest.approx(0.2)


def test_qmom_is_the_mean_of_three_percentiles():
    s = F.qmom_scores({"a": 3, "b": 2, "c": 1}, {"a": -1, "b": 0, "c": 1}, {"a": 0.5, "b": 1.0, "c": 0.9})
    assert s["a"] == pytest.approx(2 / 3) and s["b"] == pytest.approx(2 / 3) and s["c"] == pytest.approx(1 / 6)


@pytest.mark.parametrize("vols", [{"M": 0.2, "V": 0.12, "G": 0.15}, {"M": 0.9, "V": 0.1, "G": 0.5},
                                  {"M": 0.1, "V": 0.9, "G": 0.9}, {"M": 0.0, "V": 0.0, "G": 0.0}])
def test_weights_sum_to_one_inside_limits(vols):
    w = F.sleeve_weights(vols)
    assert sum(w.values()) == pytest.approx(1.0, abs=1e-9)
    assert all(F.LIMITS[k][0] - 1e-9 <= w[k] <= F.LIMITS[k][1] + 1e-9 for k in w)


def test_weights_follow_inverse_vol_when_no_limit_binds():
    w = F.sleeve_weights({"M": 0.15, "V": 0.15, "G": 0.20})
    assert w["M"] == pytest.approx(w["V"]) and w["M"] / w["G"] == pytest.approx(4 / 3)


def test_band_is_more_than_five_points():
    t = {"M": 0.35, "V": 0.35, "G": 0.30}
    assert not F.off_target({"M": 0.40, "V": 0.32, "G": 0.28}, t)
    assert F.off_target({"M": 0.41, "V": 0.31, "G": 0.28}, t)


def test_turn_sessions():
    ds = [date(2024, 1, 1) + timedelta(days=i) for i in range(60)]
    ds = [d for d in ds if d.weekday() < 5]
    opens, closes = F.turn_sessions(ds)
    assert date(2024, 1, 26) in {ds[i] for i in opens}
    assert {date(2024, 1, 3), date(2024, 2, 5)} == {ds[i] for i in closes}


def test_names_after_keeps_buys_and_sells():
    picks = [f"p{i}" for i in range(20)]
    held = ["p0", "old", "kept"]
    sells, kept, new = F.names_after(held, picks, {*picks, "kept"})
    assert sells == ["old"] and kept == ["p0", "kept"]
    assert new == picks[1:19]


def test_partial_sale_is_whole_shares_and_fifo():
    b = F.Book(cm=1.0)
    b.cash["M"] = 100_000.0
    b.buy("M", "X", 50_000, 100.0, 50.0, DAY)  # adjusted price is half the raw price
    before = b.lots["M"]["X"][0].units
    b.sell("M", "X", 0.5, 100.0, 50.0, DAY + timedelta(days=400))
    sold = before - b.lots["M"]["X"][0].units
    shares = sold * 50.0 / 100.0
    assert shares == pytest.approx(round(shares)) and b.realized[2020][0] == 0.0 and b.realized[2020][1] < 0
    n = len(b.trades)
    b.sell("M", "X", 0.01, 100.0, 50.0, DAY)
    assert len(b.trades) == n  # under Rs 1,000: skipped


def test_etf_charges_stt():
    b = F.Book(cm=1.0)
    b.asset = "GOLD"
    gold_sell = b.etf_charges(100_000, is_buy=False)
    assert gold_sell == pytest.approx(A.delivery_leg_charges(100_000, is_buy=False) - 100.0)
    b.asset = "NIFTY"
    assert b.etf_charges(100_000, is_buy=False) == pytest.approx(gold_sell + 1.0)
    b.full_stt = True
    assert b.etf_charges(100_000, is_buy=False) == pytest.approx(gold_sell + 100.0)


# --------------------------------------------------------------------------- a small synthetic market


def make_world(seed: int = 1, shock_after: int | None = None) -> F.World:
    rng = random.Random(seed)
    dates, d = [], date(2008, 1, 1)
    while d <= date(2011, 12, 30):
        if d.weekday() < 5:
            dates.append(d)
        d += timedelta(days=1)
    n = len(dates)

    def path(mu: float, sd: float) -> tuple[list[float], list[float]]:
        o, c, p = [], [], 100.0
        for i in range(n):
            r = rng.gauss(mu, sd)
            if shock_after is not None and i > shock_after:
                r = -r * 3
            op = p * (1 + r / 4)
            p *= 1 + r
            o.append(op)
            c.append(p)
        return o, c

    px = {}
    for j in range(60):
        o, c = path(0.0004 + 0.00002 * j, 0.008 + 0.0003 * j)
        px[f"INE{j:03d}"] = A.StockPx(f"INE{j:03d}", f"S{j:03d}", list(range(n)), o, c, o, c, [1e8 + j] * n)
    for key, sym, mu in (("INFG", "GOLDBEES", 0.0002), ("INFN", "NIFTYBEES", 0.0003)):
        o, c = path(mu, 0.009)
        px[key] = A.StockPx(key, sym, list(range(n)), o, c, o, c, [1e8] * n)
    month_end = {i for i in range(n) if i + 1 == n or dates[i + 1].month != dates[i].month}
    m = S.Market(dates, px, {k: S.Series(p.ac) for k, p in px.items()}, [100.0] * n, month_end, set(), gold="INFG")
    eq = {k: p for k, p in px.items() if not k.startswith("INF")}
    for t in sorted(month_end):
        uni, _ = A.compute_monthly_universe(t, eq)
        if uni:
            order = sorted(uni, key=lambda k: (-uni[k].sharpe_mom, uni[k].symbol))
            m.months[t] = S.MonthEnd(order, {k: i for i, k in enumerate(order, 1)}, {k: uni[k].sector for k in order})
    return F.World(m, F.build_lists(m), "INFN", *F.turn_sessions(dates))


@pytest.fixture(scope="module")
def world():
    return make_world()


@pytest.fixture(autouse=True)
def short_period(monkeypatch):
    monkeypatch.setitem(S.PERIODS, "selection", (date(2009, 1, 1), date(2011, 12, 31)))


@pytest.mark.parametrize("prm", F.VARIANTS, ids=lambda p: p.name)
@pytest.mark.parametrize("capital", [500_000.0, 50_000.0])
def test_every_variant_runs_with_sane_books(world, prm, capital):
    r = F.simulate(world, prm, "selection", capital)
    assert math.isfinite(r["cagr_after_tax"]) and -1 < r["max_dd"] <= 0 and r["trades"] > 0
    assert 0.3 < r["invested"] <= 1.0
    if capital == 500_000.0:
        assert r["invested"] > 0.9
    if prm.multi:
        assert r["sleeve_moves"] >= 1 and 0.10 < r["avg_weights"]["G"] < 0.42


def test_free_trading_keeps_money_constant_at_flat_prices(world, monkeypatch):
    """With no charges, slippage, yield or tax and flat prices, NAV must not move at all."""
    monkeypatch.setattr(A, "delivery_leg_charges", lambda value, *, is_buy: 0.0)
    monkeypatch.setattr(S, "etf_leg_charges", lambda value, *, is_buy: 0.0)
    for name in ("SLIP_STOCK", "SLIP_ETF", "LIQ_YIELD"):
        monkeypatch.setattr(S, name, 0.0)
    monkeypatch.setattr(F, "NIFTY_ETF_STT", 0.0)
    n = len(world.m.dates)
    flat = {k: A.StockPx(k, p.symbol, p.di, [100.0] * n, [100.0] * n, [100.0] * n, [100.0] * n, p.v)
            for k, p in world.m.px.items()}
    m = S.Market(world.m.dates, flat, world.m.series, world.m.nclose, world.m.month_end, set(), world.m.months,
                 gold="INFG")
    w = F.World(m, world.lists, "INFN", world.open_turn, world.close_turn)
    r = F.simulate(w, F.M3, "selection", 500_000.0)
    assert r["final"] == pytest.approx(500_000.0) and r["max_dd"] == pytest.approx(0.0, abs=1e-9)


def test_no_look_ahead():
    """Prices after a day cannot change NAV up to that day."""
    cut = 700
    a, b = make_world(), make_world(shock_after=cut)
    seen = []
    for w in (a, b):
        real = S.summarise
        got = {}

        def grab(m, prm, period, capital, cm, navs, *rest, _got=got):
            _got["navs"] = navs
            return real(m, prm, period, capital, cm, navs, *rest)

        S.summarise = grab
        try:
            F.simulate(w, F.M3, "selection", 500_000.0)
        finally:
            S.summarise = real
        seen.append(got["navs"])
    k = cut - next(i for i, d in enumerate(a.m.dates) if d >= date(2009, 1, 1))
    assert seen[0][: k + 1] == seen[1][: k + 1]
    assert seen[0][k + 5] != seen[1][k + 5]


def test_m3_holds_niftybees_only_inside_the_window(world):
    m2 = F.simulate(world, F.M2, "selection", 500_000.0)
    m3 = F.simulate(world, F.M3, "selection", 500_000.0)
    full = F.simulate(world, F.M3_STT, "selection", 500_000.0)
    assert m3["etf_trades"] > m2["etf_trades"]
    assert full["fees"] > m3["fees"]


@pytest.mark.skipif(sys.platform == "win32", reason="fork only")
def test_parallel_runs_equal_serial_runs(world):
    jobs = [(p, "selection", c, 1.0) for p in (F.Q1, F.M3) for c in (500_000.0, 50_000.0)]
    assert F.run_jobs(world, jobs, 2) == F.run_jobs(world, jobs, 1)


def test_pruning_unused_instruments_changes_nothing():
    a, b = make_world(), make_world()
    b.m.px["INE_UNUSED"] = b.m.px["INE000"]
    b.m.series["INE_UNUSED"] = b.m.series["INE000"]
    F.prune(b.m, {k for mo in b.m.months.values() for k in mo.order} | {b.m.gold, b.nifty_etf})
    assert "INE_UNUSED" not in b.m.px
    assert F.simulate(a, F.M3, "selection", 500_000.0) == F.simulate(b, F.M3, "selection", 500_000.0)
