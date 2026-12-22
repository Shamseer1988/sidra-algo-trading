"""Candidate C (SMV-M) study script: pure rules and the tax book. No database, no lake."""

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import smv_m_study as S  # noqa: E402


def test_target_count_scales_with_volatility_and_clamps():
    assert S.target_count(15, 0.18, 0.12, 0.10) == 15  # 22.5 -> clamp 15
    assert S.target_count(15, 0.18, 0.20, 0.30) == 9  # 15*0.18/0.30 = 9
    assert S.target_count(15, 0.18, 0.80, 0.60) == 5  # 3.4 -> clamp 5
    assert S.target_count(12, 0.18, 0.18, 0.10) == 12


def test_calendar_flags_mark_last_session_of_month_and_week():
    dates = [date(2024, 1, 29), date(2024, 1, 30), date(2024, 1, 31), date(2024, 2, 1), date(2024, 2, 2),
             date(2024, 2, 5)]
    month_end, week_end = S.calendar_flags(dates)
    assert month_end == {2, 5}
    assert week_end == {4, 5}


def test_score_skips_the_last_month_and_divides_by_volatility():
    ac = [100.0 * (1.001 ** i) * (1.01 if i % 2 else 0.99) for i in range(300)]
    s = S.Series(ac)
    i = 299
    rets = [ac[i - 21] / ac[i - n] - 1 for n in (63, 126, 252)]
    assert s.score(i) == pytest.approx(sum(rets) / 3 / s.vol(i, 252))
    assert s.score(200) is None


def test_filters_need_trend_near_high_and_ten_percent_a_year():
    rising = S.Series([100.0 * 1.001**i for i in range(300)])
    assert rising.passes_filters(299)
    flat = S.Series([100.0 + (i % 2) * 0.01 for i in range(300)])
    assert not flat.passes_filters(299)  # 252-day return < 10%
    crashed = S.Series([100.0 * 1.002**i for i in range(280)] + [60.0] * 20)
    assert not crashed.passes_filters(299)  # below SMA200 and > 25% off the high


def test_sma_and_vol_from_prefix_sums():
    s = S.Series([float(i) for i in range(1, 301)])
    assert s.sma(299, 200) == pytest.approx(sum(range(101, 301)) / 200)
    assert s.sma(100, 200) is None


def test_switch_goes_off_only_with_both_conditions_and_back_after_two_weeks():
    sw = S.Switch()
    assert sw.update(90, 100, 0.50) is None  # below SMA but breadth fine
    assert sw.update(110, 100, 0.30) is None  # breadth weak but above SMA
    assert sw.update(90, 100, 0.30) == "OFF"
    assert sw.update(105, 100, 0.30) is None  # one week above
    assert sw.update(95, 100, 0.30) is None  # streak broken
    assert sw.update(105, 100, 0.30) is None
    assert sw.update(106, 100, 0.30) == "ON"
    assert sw.on


def test_book_fifo_tax_buckets_and_trade_record():
    book = S.Book(cash=100_000.0, cm=1.0)
    d0 = date(2020, 4, 10)
    book.buy("X", 50_000.0, 100.0, 100.0, 0.001, d0)
    assert book.lots["X"] and book.cash >= 50_000 and book.lots["X"][0].basis <= 50_000
    book.sell("X", 0.5, 120.0, 0.001, d0 + timedelta(days=100))
    book.sell("X", 1.0, 130.0, 0.001, d0 + timedelta(days=400))
    st, lt = book.realized[2020][0], book.realized[2021][1]
    assert st > 0 and lt > 0
    assert len(book.trades) == 2 and all(g > 0 for g in book.trades)
    assert "X" not in book.lots


def test_liquid_etf_accrues_and_sells_back_to_cash():
    book = S.Book(cash=100_000.0, cm=1.0)
    book.buy_etf("LIQ", 0.0, 0.0, date(2020, 1, 1))
    assert book.etf == "LIQ" and book.cash == 0
    book.liq_value *= 1.06
    book.sell_etf(0.0, date(2021, 1, 2))
    assert book.etf is None and book.cash > 100_000.0 and book.trades == []


def test_drawdown_and_cagr():
    assert S.max_drawdown([100, 120, 90, 130, 117]) == pytest.approx(-0.25)
    assert S.cagr(100, 121, int(365.25 * 2)) == pytest.approx(0.10, abs=1e-3)


def test_stitch_joins_isin_changes_symbol_renames_and_pre_2011_rows():
    runs = {
        ("GOLDBEES", ""): ("2008-01-01", "2011-06-21"),
        ("GOLDBEES", "INF732E01102"): ("2011-06-22", "2019-12-19"),
        ("GOLDBEES", "INF204KB17I5"): ("2019-12-20", "2026-11-30"),
        ("OLDNAME", "INE000A01011"): ("2010-01-01", "2015-05-01"),
        ("NEWNAME", "INE000A01011"): ("2015-05-04", "2026-11-30"),
        ("REUSED", "INE111A01011"): ("2009-01-01", "2010-01-01"),
        ("REUSED", "INE222A01011"): ("2014-01-01", "2020-01-01"),
    }
    m = S.stitch(runs)
    assert len({m[k] for k in runs if k[0] == "GOLDBEES"}) == 1
    assert m[("GOLDBEES", "")] == "INF204KB17I5"
    assert m[("OLDNAME", "INE000A01011")] == m[("NEWNAME", "INE000A01011")]
    assert m[("REUSED", "INE111A01011")] != m[("REUSED", "INE222A01011")]  # years apart: not joined


def test_stitch_does_not_join_overlapping_runs_of_one_symbol():
    runs = {("X", "INE1"): ("2010-01-01", "2012-01-01"), ("X", "INE2"): ("2011-06-01", "2013-01-01")}
    m = S.stitch(runs)
    assert m[("X", "INE1")] != m[("X", "INE2")]
