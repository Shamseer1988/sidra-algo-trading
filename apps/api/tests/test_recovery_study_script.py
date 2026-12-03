"""recovery_study.py: the pre-registered Intraday Recovery rule on hand-made 5-minute bars."""

from __future__ import annotations

import gzip
import sys
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import recovery_study as rs  # noqa: E402

T1100 = rs.end_bar((11, 0))  # bar 10:55-11:00


def bars_from(path: list[float], volume: float = 1000.0) -> rs.Bars:
    """One bar per price: opens at the previous price, closes at this one."""
    b = rs.empty_bars()
    prev = path[0]
    for k, p in enumerate(path[: rs.NBARS]):
        b[0][k], b[1][k], b[2][k], b[3][k], b[4][k] = prev, max(prev, p), min(prev, p), p, volume
        prev = p
    return b


def recovering_day(low: float = 97.0, low_bar: int = 3, top: float = 102.5, n: int = rs.NBARS) -> list[float]:
    """Dip to `low` at `low_bar`, then a steady climb to `top` by 11:00 and flat after."""
    path = [100.0] * n
    for k in range(1, low_bar):
        path[k] = 100.0 - (100.0 - low) * k / low_bar
    path[low_bar] = low
    for k in range(low_bar + 1, T1100 + 1):
        path[k] = low + (top - low) * (k - low_bar) / (T1100 - low_bar)
    for k in range(T1100 + 1, n):
        path[k] = top
    return path


def test_check_times_read_the_bar_that_ends_at_t():
    assert rs.end_bar((10, 30)) == 14 and rs.end_bar((11, 30)) == 26 and rs.EXIT_BAR == 69


def test_a_strong_recovery_above_vwap_signals():
    look = rs.look_at(bars_from(recovering_day()), 100.0, T1100)
    assert look.signal and look.low == 97.0 and abs(look.recovery - (102.5 / 97 - 1)) < 1e-9


def test_each_condition_refuses_on_its_own():
    # not enough recovery
    assert rs.look_at(bars_from(recovering_day(low=99.8, top=101.5)), 100.0, T1100).why == "recovery"
    # recovered but not past yesterday's close + 1%
    assert rs.look_at(bars_from(recovering_day(low=96.0, top=100.5)), 100.0, T1100).why == "change"
    # the low was made inside the last 30 minutes
    path = recovering_day()
    path[T1100 - 3] = 96.0
    assert rs.look_at(bars_from(path), 100.0, T1100).why == "low_too_recent"
    # the day's high is within 1% of the 5% band (105)
    path = recovering_day()
    path[1] = 104.2
    assert rs.look_at(bars_from(path), 100.0, T1100).why == "price_band"


def test_below_vwap_refuses():
    # most of the volume traded high early, so the VWAP sits above the 11:00 close
    path = recovering_day()
    b = bars_from(path)
    b[0][1], b[1][1], b[2][1], b[3][1], b[4][1] = 100.0, 103.5, 103.0, 103.4, 1e7
    look = rs.look_at(b, 100.0, T1100)
    assert not look.signal and look.why in {"vwap", "price_band"}
    b[1][1] = 103.2  # keep it off the band so only the VWAP is in play
    assert rs.look_at(b, 100.0, T1100).why == "vwap"


def test_missing_check_bar_is_no_look():
    b = bars_from(recovering_day())
    b[3][T1100] = None
    assert rs.look_at(b, 100.0, T1100) is None


def test_time_exit_at_the_15_00_open():
    b = bars_from(recovering_day(low=98.0))
    b[0][rs.EXIT_BAR] = 104.0
    fill = rs.simulate(b, T1100, 98.0)
    assert fill.reason == "TIME" and fill.entry == 102.5 and fill.exit == 104.0
    assert abs(fill.stop - 98.0 * 0.999) < 1e-9


def test_stop_fills_at_the_stop_or_the_gap_open():
    path = recovering_day(low=98.0)
    path[40] = 96.0  # falls through the stop in one bar that opened above it
    fill = rs.simulate(bars_from(path), T1100, 98.0)
    assert fill.reason == "STOP" and fill.exit == 98.0 * 0.999
    b = bars_from(recovering_day(low=98.0))
    b[0][40], b[1][40], b[2][40], b[3][40] = 95.0, 95.5, 94.8, 95.2  # opens below the stop
    assert rs.simulate(b, T1100, 98.0).exit == 95.0


def test_a_stop_more_than_five_percent_away_skips_the_trade():
    fill = rs.simulate(bars_from(recovering_day(low=90.0, top=102.5)), T1100, 90.0)
    assert fill is None


def test_costs_slippage_depends_on_rank():
    fill = rs.Fill(100.0, 97.0, 103.0, "TIME")
    top = rs.price(fill, 50, date(2023, 1, 2), "T1100", "A")
    rest = rs.price(fill, 350, date(2023, 1, 2), "T1100", "A")
    assert abs(top.gross_r - 1.0) < 1e-9 and rest.cost_r > top.cost_r > 0
    assert int(rs.RISK_RS / 3.0) == 166  # 166 shares for Rs 500 risk at Rs 3 a share


def obs(day, key, rec, signal, fill=rs.Fill(100.0, 97.0, 101.0, "TIME"), rank=10, variant="T1100"):
    return rs.Obs(day, variant, key, rank, rec, signal, fill)


def test_top_three_by_recovery_and_a_matched_control():
    d = date(2023, 3, 1)
    day = [obs(d, f"S{k}", 0.03 + k / 100, True) for k in range(5)] + [obs(d, f"C{k}", 0.0, False) for k in range(10)]
    rule, control, counts = rs.pick(day)
    assert [t.key for t in rule["T1100"]] == ["S4", "S3", "S2"]
    assert len(control["T1100"]) == 3 * rs.CONTROL_DRAWS and all(t.key.startswith("C") for t in control["T1100"])
    assert counts["T1100"]["signals"] == 5


def test_a_skipped_top_signal_is_not_replaced_by_the_fourth():
    d = date(2023, 3, 1)
    day = [obs(d, "S0", 0.09, True, fill=None)] + [obs(d, f"S{k}", 0.03 + k / 100, True) for k in range(1, 5)]
    rule, _control, counts = rs.pick(day)
    assert [t.key for t in rule["T1100"]] == ["S4", "S3"] and counts["T1100"]["skipped"] == 1


def test_verdict_and_promising():
    ok = {k: True for k in ("1_trades", "2_mean_ci", "3_lead_ci", "4_subperiods", "5_costs_1_5x")}
    assert rs.verdict(ok, 0.1, 0.1) == "PASS"
    assert rs.verdict({**ok, "2_mean_ci": False}, 0.05, 0.1) == "PROMISING"
    assert rs.verdict({**ok, "2_mean_ci": False}, -0.05, 0.1) == "FAIL"
    assert rs.verdict({**ok, "2_mean_ci": False, "3_lead_ci": False}, 0.05, 0.05) == "FAIL"
    assert rs.verdict({**ok, "1_trades": False}, 0.1, 0.1) == "FAIL"


def test_bootstrap_brackets_the_mean_and_the_lead():
    trades = []
    for m in range(1, 13):
        for k in range(10):
            trades.append(rs.Trade(date(2023, m, 2), "T", "A", 1, 0.3 if k % 2 else -0.1, 0.0, 0.0, 0.0, 0.03, "TIME"))
    point, lo, hi = rs.bootstrap(trades, None, lambda t: t.net())
    assert abs(point - 0.1) < 1e-9 and lo <= point <= hi
    lead, lo2, _hi2 = rs.bootstrap(trades, trades, lambda t: t.net())
    assert abs(lead) < 1e-9 and lo2 <= 0


def test_universe_ranks_by_median_value_to_the_day_before(tmp_path):
    folder = tmp_path / "day"
    folder.mkdir()
    days = [date(2022, 1, 3 + k) for k in range(5)] + [date(2022, 1, 10 + k) for k in range(5)]
    old_history = rs.HISTORY
    rs.HISTORY = 3
    try:
        for n, d in enumerate(days):
            with gzip.open(folder / f"{d.isoformat()}.csv.gz", "wt") as f:
                f.write("symbol,series,isin,open,high,low,close,prevclose,value\n")
                f.write(f"BIG,EQ,INBIG,100,100,100,100,99,{1e9}\n")
                f.write(f"SMALL,EQ,INSMALL,100,100,100,100,99,{1e6}\n")
                f.write(f"CHEAP,EQ,INCHEAP,10,10,10,10,10,{5e9}\n")
                f.write(f"LATE,EQ,INLATE,100,100,100,100,99,{1e10 if n >= 7 else 1}\n")
        files = rs.bhav_files(str(folder), None, date(2022, 1, 14))
        universe, symbols = rs.build_universe(files, date(2022, 1, 10), date(2022, 1, 14))
    finally:
        rs.HISTORY = old_history
    first = universe.members[date(2022, 1, 10)]
    assert first["INBIG"][0] == 1 and first["INSMALL"][0] == 2 and "INCHEAP" not in first
    assert first["INBIG"][1] == 99.0 and symbols["BIG"] == "INBIG"
    # LATE trades big from the 12th: the 3-session median to the day before lifts it only on the 14th
    assert universe.members[date(2022, 1, 13)]["INLATE"][0] == 3
    assert universe.members[date(2022, 1, 14)]["INLATE"][0] == 1


def test_read_candles_keeps_the_window_only(tmp_path):
    path = tmp_path / "X.csv.gz"
    with gzip.open(path, "wt") as f:
        f.write("2025-06-30T09:15,10,11,9,10.5,100\n2025-07-01T09:15,10,11,9,10.5,100\n2025-06-30T15:30,1,1,1,1,1\n")
    out = rs.read_candles(str(path), date(2022, 4, 1), date(2025, 6, 30))
    assert list(out) == [date(2025, 6, 30)] and out[date(2025, 6, 30)][3][0] == 10.5
