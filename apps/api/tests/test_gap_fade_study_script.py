"""gap_fade_study.py: the pre-registered gap fade rule on hand-made 5-minute bars."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import gap_fade_study as gf  # noqa: E402
import recovery_study as rs  # noqa: E402


def day_bars(first=(102.0, 102.5, 101.0, 101.2, 5000.0), path=None, volume=1000.0) -> rs.Bars:
    """First bar as given; later bars step through `path` (each opens at the previous close)."""
    b = rs.empty_bars()
    b[0][0], b[1][0], b[2][0], b[3][0], b[4][0] = first
    prev = first[3]
    for k, p in enumerate(path or [first[3]] * (rs.NBARS - 1), start=1):
        if k >= rs.NBARS:
            break
        b[0][k], b[1][k], b[2][k], b[3][k], b[4][k] = prev, max(prev, p), min(prev, p), p, volume
        prev = p
    return b


HISTORY = [1000.0] * 20  # first-bar volume base 1000, so 5000 is 5x


def test_first_bar_signal_needs_gap_red_and_volume():
    f = gf.first_bar(day_bars(), 100.0, HISTORY)
    assert f.direction == "up" and f.red and abs(f.vol_ratio - 5.0) < 1e-9 and f.signal
    # green first candle
    assert not gf.first_bar(day_bars(first=(102.0, 102.5, 101.0, 102.3, 5000.0)), 100.0, HISTORY).signal
    # ordinary volume
    assert not gf.first_bar(day_bars(first=(102.0, 102.5, 101.0, 101.2, 3000.0)), 100.0, HISTORY).signal
    # gap under 1%
    assert gf.first_bar(day_bars(first=(100.5, 100.8, 100.0, 100.1, 5000.0)), 100.0, HISTORY).direction == ""
    # gap down, red, heavy
    down = gf.first_bar(day_bars(first=(98.0, 98.2, 97.0, 97.3, 5000.0)), 100.0, HISTORY)
    assert down.direction == "down" and down.signal


def test_short_history_and_price_band_refuse():
    f = gf.first_bar(day_bars(), 100.0, HISTORY[:19])
    assert f.vol_ratio is None and not f.signal and not f.control_eligible
    near = gf.first_bar(day_bars(first=(104.0, 104.6, 103.0, 103.2, 5000.0)), 100.0, HISTORY)  # 5% band at 105
    assert near.near_band and not near.signal and not near.control_eligible


def test_control_is_same_gap_without_the_filter():
    green = gf.first_bar(day_bars(first=(102.0, 102.5, 101.0, 102.3, 5000.0)), 100.0, HISTORY)
    assert green.control_eligible and not green.signal
    assert not gf.first_bar(day_bars(), 100.0, HISTORY).control_eligible


def falling(to: float, at: int = 6, n: int = rs.NBARS - 1) -> list[float]:
    """Drift from 101.2 down to `to` by bar `at`, flat afterwards."""
    return [101.2 + (to - 101.2) * min(k, at) / at for k in range(1, n + 1)]


def test_target_hit_after_the_break():
    # trigger 101.0, stop 102.5, R 1.5, 2R target 98.0
    s = gf.simulate_short(day_bars(path=falling(97.5)), 2.0)
    assert s.reason == "TARGET" and s.entry == 101.0 and s.exit == 98.0 and s.entry_bar >= 1
    s15 = gf.simulate_short(day_bars(path=falling(97.5)), 1.5)
    assert s15.exit == 101.0 - 1.5 * 1.5


def test_no_break_by_10_30_is_no_trade():
    path = [101.5] * (rs.NBARS - 1)
    path[gf.LAST_ENTRY_BAR + 2] = 100.0  # breaks only after 10:30
    assert gf.simulate_short(day_bars(path=path), 2.0) is None


def test_stop_and_gap_through_the_stop():
    path = falling(100.5, at=3)
    path[10] = 103.0  # rallies through the 102.5 stop
    s = gf.simulate_short(day_bars(path=path), 2.0)
    assert s.reason == "STOP" and s.exit == 102.5
    b = day_bars(path=falling(100.5, at=3))
    b[0][10], b[1][10], b[2][10], b[3][10] = 103.2, 103.5, 103.0, 103.1  # opens above the stop
    assert gf.simulate_short(b, 2.0).exit == 103.2


def test_entry_bar_touching_the_stop_is_a_stop():
    b = day_bars(path=falling(100.5, at=3))
    b[1][1] = 102.6  # the bar that breaks the low also traded above the stop
    s = gf.simulate_short(b, 2.0)
    assert s.entry_bar == 1 and s.reason == "STOP"


def test_gap_open_below_the_trigger_fills_at_the_open_and_time_exit():
    b = day_bars(path=[100.8] * (rs.NBARS - 1))
    b[0][1] = 100.9  # opens under the 101.0 trigger
    b[0][gf.EXIT_BAR] = 100.0
    s = gf.simulate_short(b, 2.0)
    assert s.entry == 100.9 and s.reason == "TIME" and s.exit == 100.0


def test_wide_stop_is_traded_with_a_small_quantity():
    s = gf.simulate_short(day_bars(first=(110.0, 112.0, 101.0, 101.2, 5000.0), path=falling(99.0)), 2.0)
    assert s.reason in {"STOP", "TARGET", "TIME"} and s.stop - s.entry == 11.0
    assert int(gf.RISK_RS / 11.0) == 68  # 68 shares, about Rs 6,900 notional


def test_short_pricing_and_notional_cap():
    t = gf.price_short(gf.Short(1, 100.0, 101.0, 98.0, "TARGET"), 50, date(2023, 1, 2), "A", "X")
    assert abs(t.gross_r - 2.0) < 1e-9 and t.cost_r > 0 and t.pnl_rs < 1500  # 750 shares, 2R = Rs 1,500 before costs
    tiny = gf.price_short(gf.Short(1, 1000.0, 1000.5, 999.0, "TARGET"), 50, date(2023, 1, 2), "A", "X")
    # Rs 750 / 0.5 = 1500 shares would be Rs 15 lakh notional; capped at Rs 1 lakh = 100 shares
    assert abs(tiny.pnl_rs + tiny.cost_rs - 100 * 1.0) < 1e-6


def obs(d, key, signal, entry_bar=2, vol=6.0, direction="up", reason="TIME", triggered=True):
    first = gf.First(0.02 if direction == "up" else -0.02, direction, signal, vol if signal else 1.0, False)
    short = gf.Short(entry_bar, 100.0, 101.0, 99.5, reason) if triggered else None
    parts = ("A_FADE_2R", "B_FADE_1_5R") if direction == "up" else ("C_DOWN_2R",)
    return gf.Obs(d, key, 10, first, {p: short for p in parts})


def test_pick_top_five_by_relative_volume_and_untriggered_uses_a_slot():
    d = date(2023, 3, 1)
    day = [obs(d, f"S{k}", True, entry_bar=10 - k, vol=6.0 + k) for k in range(6)]  # S5 strongest
    day[4] = obs(d, "S4", True, vol=10.0, triggered=False)  # second strongest never breaks its low
    day += [obs(d, f"C{k}", False) for k in range(10)] + [obs(d, "CX", False, triggered=False)]
    rule, control, counts = gf.pick(day, variants=("A_FADE_2R",))
    assert [t.key for t in rule["A_FADE_2R"]] == ["S5", "S3", "S2", "S1"]  # S0 is sixth, never placed
    assert counts["A_FADE_2R"]["not_triggered"] == 1 and counts["A_FADE_2R"]["signals"] == 6
    assert len(control["A_FADE_2R"]) == 4 * gf.CONTROL_DRAWS
    assert all(t.key.startswith("C") and t.key != "CX" for t in control["A_FADE_2R"])


def test_combo_pools_up_and_down():
    d = date(2023, 3, 1)
    day = [obs(d, "UP", True, entry_bar=3), obs(d, "DN", True, entry_bar=2, direction="down")]
    day += [obs(d, "CU", False), obs(d, "CD", False, direction="down")]
    rule, _control, _counts = gf.pick(day, variants=(gf.COMBO, "C_DOWN_2R"))
    assert [t.key for t in rule[gf.COMBO]] == ["DN", "UP"]
    assert [t.key for t in rule["C_DOWN_2R"]] == ["DN"]


def test_equity_stats():
    trades = [rs.Trade(date(2023, 1, 2), "A", "X", 1, 1.0, 0.0, 10_000.0, 0.0, 0.01, "TARGET")]
    trades.append(rs.Trade(date(2023, 1, 3), "A", "X", 1, -1.0, 0.0, -5_000.0, 0.0, 0.01, "STOP"))
    e = gf.equity_stats(trades, date(2023, 1, 1), date(2024, 1, 1))
    assert abs(e["final"] - 105_000.0) < 1e-6 and abs(e["max_drawdown"] - (105_000 / 110_000 - 1)) < 1e-9
    assert abs(e["cagr"] - 0.05) < 0.001


def test_four_variants_share_the_bonferroni_level():
    assert len(gf.ALL_VARIANTS) == 4 and abs(gf.CI_LEVEL - 0.9875) < 1e-12


def test_previous_close_comes_from_the_same_candle_file():
    d0, d1, d2 = date(2023, 3, 1), date(2023, 3, 2), date(2023, 3, 3)
    candles = {d0: day_bars(), d2: day_bars()}
    candles[d0][3][rs.NBARS - 1] = None  # a missing last bar falls back to the last close there is
    sessions = {d1: d0, d2: d1}
    assert gf.candle_prev_close(candles, d1, sessions) == 101.2
    # no candles on the session immediately before: no previous close, not an older one
    assert gf.candle_prev_close(candles, d2, sessions) is None


def test_trade_talks_rules_volume_5x_and_square_off_15_15():
    assert gf.VOL_MULT == 5.0 and gf.EXIT_BAR == rs.bar_index(15, 15)
    assert gf.TOP_N == 5 and gf.LAST_ENTRY_BAR == rs.bar_index(12, 10) and gf.RISK_RS == 750.0
    assert not gf.first_bar(day_bars(first=(102.0, 102.5, 101.0, 101.2, 4900.0)), 100.0, HISTORY).signal


def test_universe_is_top_500_by_20_day_mean_value(tmp_path):
    import gzip

    folder = tmp_path / "day"
    folder.mkdir()
    days = [date(2022, 1, 3) + __import__("datetime").timedelta(days=k) for k in range(25)]
    for n, d in enumerate(days):
        with gzip.open(folder / f"{d.isoformat()}.csv.gz", "wt") as f:
            f.write("symbol,series,isin,open,high,low,close,prevclose,value\n")
            f.write(f"STEADY,EQ,INS,100,100,100,100,99,{5e8}\n")
            # one huge day lifts the 20-day MEAN above STEADY (a median would ignore it)
            f.write(f"SPIKE,EQ,INP,100,100,100,100,99,{1e11 if n == 21 else 1e8}\n")
    files = rs.bhav_files(str(folder), None, days[-1])
    universe, _symbols = gf.build_universe(files, days[20], days[-1])
    assert universe.days[0] == days[20] and "INS" in universe.members[days[20]]
    assert universe.members[days[21]]["INS"][0] == 1  # the spike is not counted until the day after
    assert universe.members[days[22]]["INP"][0] == 1
