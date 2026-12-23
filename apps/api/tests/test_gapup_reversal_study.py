"""Rule tests for the Gap-Up Reversal v1 study (pure functions; no files, no database)."""

import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import gapup_reversal_study as G  # noqa: E402


def setup(isin="A", minute=10, exit_=(98.5, 2, 60), **kw):
    s = G.Setup(isin, 20240102, 6.0, 0.02, 0.6, 0.01, 1e7, False, False, minute, 100.0, 101.0, 100.1,
                {k: exit_ for k in G.EXITS}, 100, 1.0)
    for k, v in kw.items():
        setattr(s, k, v)
    s.score = kw.get("score", G.score(s))
    return s


def names(day, rule, industry=None):
    return [s.isin for s in G.pick(day, rule, industry or {})]


def test_score_is_zero_to_100_and_rises_with_volume():
    low, high = setup(rvol=5.0), setup(rvol=20.0)
    assert G.score(high) - G.score(low) == pytest.approx(100 * 25 / 90)
    best = setup(rvol=50, body=1.0, gap=0.08, rank=1, width=0.01)
    assert G.score(best) == pytest.approx(100)


def test_first_come_cap_of_three():
    day = [setup(x, m) for x, m in (("D", 40), ("A", 10), ("C", 30), ("B", 20))]
    assert names(day, G.R0) == ["A", "B", "C"]


def test_shortlist_is_fixed_at_0920_and_never_refilled():
    day = [setup("A", 10, score=1), setup("B", None, score=90), setup("C", 50, score=80)]
    assert names(day, replace(G.R0, shortlist=2)) == ["C"]


def test_no_chase_and_industry_and_band():
    assert names([setup("A", low=100.6)], replace(G.R0, max_slip=0.005)) == []
    assert names([setup("A", low=100.4)], replace(G.R0, max_slip=0.005)) == ["A"]
    day = [setup("A", 10), setup("B", 20), setup("C", 30)]
    assert names(day, replace(G.R0, one_per_industry=True), {"A": "BANK", "B": "BANK"}) == ["A", "C"]
    assert names([setup("A", near_app=True)], G.R0) == []
    assert names([setup("A", near_app=True)], replace(G.R0, band="off")) == ["A"]


def test_pause_needs_two_losses_already_closed():
    rule = replace(G.R0, pause=True)
    loss = (101.0, 1, 25)
    a, b = setup("A", 10, loss), setup("B", 12, loss)
    assert names([a, b, setup("C", 30)], rule) == ["A", "B"]
    assert names([a, b, setup("C", 20)], rule) == ["A", "B", "C"]
    assert names([a, setup("B", 12, (98.5, 2, 26)), setup("C", 30)], rule) == ["A", "B", "C"]


def test_quantity_limits():
    assert G.quantity(setup()) == 750
    assert G.quantity(setup(stop=100.5)) == 1000
    assert G.quantity(setup(first_volume=5000)) == 100


def test_net_is_gross_less_costs():
    win = setup()
    r, rupees, gross = G.net(win, G.R0)
    assert gross == pytest.approx(1.5) and r < 1.5 and rupees == pytest.approx(r * 750)
    assert G.net(win, G.R0, slip=0, cost=0)[0] == pytest.approx(1.5)
    assert G.net(win, G.R0, cost=1.5)[0] < r


def test_bands():
    assert G.own_band([100, 101, 100]) == 0.02 and G.own_band([100, 104, 100]) == 0.05
    assert G.own_band([100, 130]) is None
    assert G.near(104.9, 102, 100, 0.05) and not G.near(104.9, 102, 100, 0.10) and not G.near(104.9, 102, 100, None)


def test_measure_and_rank_corr():
    m = G.measure([setup("A"), setup("B", 11, (101.0, 1, 30))], G.R0, [202401])
    assert m["n"] == 2 and m["win"] == 50 and m["years"][2024][0] == 2
    assert G.rank_corr([1, 2, 3], [2, 4, 9]) == pytest.approx(1)
