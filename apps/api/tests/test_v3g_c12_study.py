"""Rule and book tests for the V3G / V3-C12 study (synthetic data; no database, no lake)."""

from __future__ import annotations

import math
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alpha_discovery_19y as A  # noqa: E402
import mfs3_qmom_study as F  # noqa: E402
import smv1_tsr1_study as S  # noqa: E402
import v3g_c12_study as V  # noqa: E402
from test_mfs3_qmom_study import make_world  # noqa: E402


@pytest.fixture(scope="module")
def world():
    return make_world()


@pytest.fixture(autouse=True)
def short_period(monkeypatch):
    monkeypatch.setitem(S.PERIODS, "selection", (date(2009, 1, 1), date(2011, 12, 31)))
    monkeypatch.setattr(F, "TOP_N", 20)  # simulate() sets it per run; restore it for the other test files


def test_variants_match_the_request():
    assert [(p.stocks, p.top_n, p.hold_rank, p.cap) for p in V.V3G] == [(x, 20, 40, 4) for x in (0.7, 0.6, 0.5)]
    assert (V.C12.top_n, V.C12.hold_rank, V.C12.cap, V.C12.months, V.C12.stocks) == (12, 36, 3, (6, 12), 1.0)
    assert V.C12G.stocks == 0.60 and V.BAND == 0.07


def test_names_after():
    assert V.names_after(["a", "x"], ["a", "b", "c"], {"a", "b", "c"}, 2) == (["x"], ["b"])


@pytest.mark.parametrize("prm", V.VARIANTS, ids=lambda p: p.name)
def test_runs_are_sane(world, prm):
    r = V.simulate(world, prm, "selection", 500_000.0)
    assert math.isfinite(r["cagr_after_tax"]) and r["trades"] > 0 and r["invested"] > 0.9
    assert 0 < r["cost_pa"] < 0.05
    assert abs(r["avg_gold"] - (1 - prm.stocks)) < 0.08


def test_v3g_weights_stay_near_the_band(world, monkeypatch):
    seen = []
    real = V.month_orders

    def spy(w, prm, book, t):
        if book.lots["M"]:
            seen.append((w.value(book, "G", t, at_open=False) / w.nav(book, t), real(w, prm, book, t)))
            return seen[-1][1]
        return real(w, prm, book, t)

    monkeypatch.setattr(V, "month_orders", spy)
    V.simulate(world, V.V3G[1], "selection", 500_000.0)
    assert len(seen) > 20
    for g, o in seen:
        assert (o.weights is not None) == (abs(g - 0.40) > 0.07 + 1e-12)


def test_c12_trades_only_in_january_july_and_the_first_build(world, monkeypatch):
    days = set()
    real = V.CostBook.buy

    def spy(self, s, key, budget, raw, adj, when):
        done = real(self, s, key, budget, raw, adj, when)
        if done:
            days.add(when)
        return done

    monkeypatch.setattr(V.CostBook, "buy", spy)
    V.simulate(world, V.C12, "selection", 500_000.0)
    assert {d.month for d in sorted(days)[1:]} <= {1, 7} and len(days) >= 3


def test_costs_are_zero_when_trading_is_free_and_money_is_conserved(world, monkeypatch):
    monkeypatch.setattr(A, "delivery_leg_charges", lambda value, *, is_buy: 0.0)
    monkeypatch.setattr(S, "etf_leg_charges", lambda value, *, is_buy: 0.0)
    monkeypatch.setattr(S, "SLIP_STOCK", 0.0)
    monkeypatch.setattr(S, "SLIP_ETF", 0.0)
    r = V.simulate(world, V.V3G[1], "selection", 500_000.0)
    assert r["cost_pa"] == pytest.approx(0.0, abs=1e-9)
    n = len(world.m.dates)
    flat = {k: A.StockPx(k, p.symbol, p.di, *([100.0] * n for _ in range(4)), p.v) for k, p in world.m.px.items()}
    m = S.Market(world.m.dates, flat, world.m.series, world.m.nclose, world.m.month_end, set(), world.m.months, gold="INFG")
    w = F.World(m, world.lists, "INFN", world.open_turn, world.close_turn)
    for prm in V.VARIANTS:
        assert V.simulate(w, prm, "selection", 500_000.0)["final"] == pytest.approx(500_000.0)


def test_costs_equal_charges_plus_slippage(world):
    with_slip = V.simulate(world, V.B0, "selection", 500_000.0)
    years = (world.m.dates[-1] - date(2009, 1, 1)).days / 365.25
    assert with_slip["cost_pa"] * years * 500_000 > with_slip["fees"] * 0.5
    b = V.CostBook(cm=1.0, asset="GOLD")
    b.cash["M"] = b.cash["G"] = 100_000.0
    b.buy("M", "X", 50_000, 100.0, 100.0, date(2020, 1, 1))
    b.sell("M", "X", 1.0, 100.0, 100.0, date(2020, 1, 2))
    b.etf_buy(50.0, 50.0, date(2020, 1, 1))
    b.etf_sell(1.0, 50.0, date(2020, 1, 2))
    assert b.costs == pytest.approx(200_000.0 - sum(b.cash.values()))


def test_no_look_ahead(monkeypatch):
    cut, paths, real = 700, [], S.summarise
    for w in (make_world(), make_world(shock_after=cut)):
        monkeypatch.setattr(S, "summarise", lambda m, prm, per, cap, cm, navs, *r: (paths.append(navs), real(m, prm, per, cap, cm, navs, *r))[1])
        V.simulate(w, V.V3G[1], "selection", 500_000.0)
        k = cut - next(i for i, d in enumerate(w.m.dates) if d >= date(2009, 1, 1))
    assert paths[0][: k + 1] == paths[1][: k + 1] and paths[0][k + 5] != paths[1][k + 5]


@pytest.mark.skipif(sys.platform == "win32", reason="fork only")
def test_parallel_equals_serial(world):
    jobs = [(p, "selection", 500_000.0, 1.0) for p in (V.B0, V.C12, V.V3G[2])]
    assert V.run_jobs(world, jobs, 2) == V.run_jobs(world, jobs, 1)
