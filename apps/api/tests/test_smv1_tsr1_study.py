"""Pure-rule tests for the 19y loader stitching and the SMV-1 / TSR-1 study (no database, no lake)."""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import alpha_discovery_19y as A  # noqa: E402
import smv1_tsr1_study as S  # noqa: E402

D = date.fromisoformat


# --------------------------------------------------------------------------- stitching


def test_pre_2011_symbol_run_joins_its_isin_run():
    runs = {("RELIANCE", ""): (D("2008-01-01"), D("2011-06-21")),
            ("RELIANCE", "INE002A01018"): (D("2011-06-22"), D("2026-11-30"))}
    m = A.stitch_runs(runs)
    assert m[("RELIANCE", "")] == m[("RELIANCE", "INE002A01018")] == "INE002A01018"


def test_isin_change_on_same_symbol_joins_and_keys_by_latest_isin():
    runs = {("ABC", ""): (D("2008-01-01"), D("2011-06-21")),
            ("ABC", "INE111A01011"): (D("2011-06-22"), D("2015-03-10")),
            ("ABC", "INE111A01029"): (D("2015-03-12"), D("2026-11-30"))}
    m = A.stitch_runs(runs)
    assert set(m.values()) == {"INE111A01029"}


def test_shared_isin_joins_across_symbol_change():
    runs = {("INFOSYSTCH", "INE009A01021"): (D("2011-06-22"), D("2011-06-28")),
            ("INFY", "INE009A01021"): (D("2011-06-29"), D("2026-11-30")),
            ("INFOSYSTCH", ""): (D("2008-01-01"), D("2011-06-21"))}
    assert set(A.stitch_runs(runs).values()) == {"INE009A01021"}


def test_rename_table_joins_two_isinless_runs():
    runs = {("OLDCO", ""): (D("2008-01-01"), D("2009-05-14")),
            ("NEWCO", ""): (D("2009-05-15"), D("2010-12-31"))}
    assert A.stitch_runs(runs)[("OLDCO", "")] != A.stitch_runs(runs)[("NEWCO", "")]
    m = A.stitch_runs(runs, [("OLDCO", "NEWCO", D("2009-05-15"))])
    assert m[("OLDCO", "")] == m[("NEWCO", "")] == "SYM:NEWCO"


def test_rename_outside_window_or_overlapping_does_not_join():
    runs = {("OLDCO", ""): (D("2008-01-01"), D("2009-05-14")),
            ("NEWCO", ""): (D("2009-05-15"), D("2010-12-31"))}
    m = A.stitch_runs(runs, [("OLDCO", "NEWCO", D("2009-07-15"))])
    assert m[("OLDCO", "")] != m[("NEWCO", "")]
    overlap = {("OLDCO", ""): (D("2008-01-01"), D("2009-05-20")),
               ("NEWCO", ""): (D("2009-05-15"), D("2010-12-31"))}
    m = A.stitch_runs(overlap, [("OLDCO", "NEWCO", D("2009-05-15"))])
    assert m[("OLDCO", "")] != m[("NEWCO", "")]


def test_same_symbol_after_long_gap_is_a_different_instrument():
    runs = {("XYZ", ""): (D("2008-01-01"), D("2009-01-01")),
            ("XYZ", "INE999Z01010"): (D("2012-01-01"), D("2026-11-30"))}
    m = A.stitch_runs(runs)
    assert m[("XYZ", "")] == "SYM:XYZ" and m[("XYZ", "INE999Z01010")] == "INE999Z01010"


def test_stitch_rows_rekeys_and_keeps_larger_value_on_duplicate_day():
    rows = [
        ("2011-06-20", "ABC", "", 10, 11, 9, 10, 10, 100.0),
        ("2011-06-21", "ABC", "INE111A01011", 10, 11, 9, 10.5, 10, 100.0),
        ("2011-06-21", "ABCN", "INE111A01011", 10, 11, 9, 10.4, 10, 50.0),
        ("2011-06-22", "ABCN", "INE111A01011", 10, 11, 9, 11, 10.5, 100.0),
    ]
    out, joined = A.stitch_rows(rows, [])
    assert joined == 2
    assert [r[2] for r in out] == ["INE111A01011"] * 3
    assert [r[0] for r in out] == ["2011-06-20", "2011-06-21", "2011-06-22"]
    assert out[1][6] == 10.5  # the 100-value row won on 21 Jun


def test_load_renames_parses_nse_format(tmp_path):
    f = tmp_path / "s.csv"
    f.write_text("NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n"
                 "Infosys Limited,INFOSYSTCH ,INFY,29-JUN-2011\nBad,X,Y,notadate\n", encoding="latin-1")
    assert A.load_renames(f) == [("INFOSYSTCH", "INFY", D("2011-06-29"))]


def test_committed_rename_table_loads():
    rn = A.load_renames()
    assert len(rn) > 1000 and ("INFOSYSTCH", "INFY", D("2011-06-29")) in rn


# --------------------------------------------------------------------------- rules


def test_target_count_formula_clamp_and_crash_cap():
    assert S.target_count(S.A1, 0.15, crash=False) == 20
    assert S.target_count(S.A1, 0.30, crash=False) == 10
    assert S.target_count(S.A1, 0.20, crash=False) == 15
    assert S.target_count(S.A1, 0.80, crash=False) == 6
    assert S.target_count(S.A1, 0.05, crash=False) == 20
    assert S.target_count(S.A1, 0.15, crash=True) == 10
    assert S.target_count(S.A2, 0.15, crash=True) == 20
    assert S.target_count(S.A1, 0.0, crash=False) == 20


def test_gold_choice_rules():
    liq = S.liq_accrual(182)
    assert S.gold_choice(S.B1, True, 0.10, liq) == "GOLD"
    assert S.gold_choice(S.B1, True, 0.01, liq) == "LIQ"
    assert S.gold_choice(S.B1, False, 0.20, liq) == "LIQ"
    assert S.gold_choice(S.B2, True, 0.20, liq) == "LIQ"
    gs = S.NEIGHBOURS[-1]
    assert gs.sleeve_b == "GOLD_SMA" and S.gold_choice(gs, True, 0.0, liq) == "GOLD"


def test_rebalance_band():
    assert not S.needs_rebalance(0.76, S.B1) and not S.needs_rebalance(0.64, S.B1)
    assert S.needs_rebalance(0.78, S.B1) and S.needs_rebalance(0.62, S.B1)
    assert not S.needs_rebalance(0.5, S.A1)


def test_etf_charges_drop_only_stt():
    v = 100_000.0
    assert S.etf_leg_charges(v, is_buy=True) == pytest.approx(A.delivery_leg_charges(v, is_buy=True) - 100.0)
    assert S.etf_leg_charges(v, is_buy=False) == pytest.approx(A.delivery_leg_charges(v, is_buy=False) - 100.0)


def test_sector_picks_caps_and_kept_counts():
    order = ["a1", "a2", "a3", "a4", "a5", "u1", "u2", "b1"]
    sec = {**{f"a{i}": "BANK" for i in range(1, 6)}, "u1": "UNMAPPED_U1", "u2": "UNMAPPED_U2", "b1": "IT"}
    assert S.sector_picks(order, sec, 4, 20) == ["a1", "a2", "a3", "a4", "u1", "u2", "b1"]
    assert S.sector_picks(order, sec, 4, 20, {"BANK": 3}, {"a1"}) == ["a2", "u1", "u2", "b1"]
    assert S.sector_picks(order, sec, 4, 2) == ["a1", "a2"]


def test_variant_family_has_13_trials_and_slots():
    assert len(S.VARIANTS) + len(S.NEIGHBOURS) == S.TRIALS == 13
    assert S.B1.w_a / S.B1.top_n == pytest.approx(0.035)


# --------------------------------------------------------------------------- book


def test_liquidbees_relabel_is_free_and_redeem_is_short_term():
    b = S.Book(cm=1.0, cash_a=100_000.0)
    b.subscribe_liq("A", 100_000.0)
    assert b.cash_a == 0 and 99_000 < b.liq["A"] < 100_000
    fees = b.fees
    moved = b.relabel_liq("A", "B", 30_000.0)
    assert moved == 30_000.0 and b.fees == fees
    assert b.liq_basis["A"] + b.liq_basis["B"] == pytest.approx(100_000.0)
    b.accrue(365)
    b.redeem_liq("B", 1e12, D("2020-01-01"))
    assert b.liq["B"] == 0 and b.cash_b > 31_000
    st, lt = b.realized[A.fy_of(D("2020-01-01"))]
    assert st > 0 and lt == 0


def _market(days: int = 320) -> S.Market:
    dates = [D("2018-01-01") + timedelta(days=i) for i in range(days)]
    px = {}
    for key, drift in (("UP", 0.003), ("FLAT", 0.0005), ("DOWN", -0.001)):
        c = [100.0]
        for i in range(1, days):
            c.append(c[-1] * (1 + drift + (0.01 if i % 2 else -0.01)))
        px[key] = A.StockPx(key=key, symbol=key, di=list(range(days)), o=c[:], c=c[:], ao=c[:], ac=c[:],
                            v=[1e8] * days)
    series = {k: S.Series(p.ac) for k, p in px.items()}
    return S.Market(dates, px, series, [100.0] * days, set(), set())


def test_trims_sell_lowest_scores_down_to_target():
    m = _market()
    t = 300
    assert S.trims(m, ["UP", "FLAT", "DOWN"], 3, t) == []
    assert S.trims(m, ["UP", "FLAT", "DOWN"], 1, t) == ["DOWN", "FLAT"]


def test_basket_sigma_uses_max_of_21_and_63():
    m = _market()
    sig = m.basket_sigma(["UP"], 300)
    assert sig == pytest.approx(0.01 * (252 ** 0.5), rel=0.05)
