"""gap_fade_forward.py: the forward paper desk's pure parts (no network)."""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import gap_fade_forward as fw  # noqa: E402
import recovery_study as rs  # noqa: E402

DAY = date(2026, 12, 4)


def bars(first, path, volume=1000.0) -> rs.Bars:
    b = rs.empty_bars()
    b[0][0], b[1][0], b[2][0], b[3][0], b[4][0] = first
    prev = first[3]
    for k, p in enumerate(path, start=1):
        b[0][k], b[1][k], b[2][k], b[3][k], b[4][k] = prev, max(prev, p), min(prev, p), p, volume
        prev = p
    return b


def flat(close: float, volume: float = 1000.0) -> rs.Bars:
    return bars((close, close, close, close, volume), [close] * (rs.NBARS - 1))


def test_bar_time():
    assert fw.bar_time(0) == "09:15" and fw.bar_time(2) == "09:25" and fw.bar_time(rs.NBARS - 1) == "15:25"


def test_fetch_ranges_today_uses_intraday_and_history_in_chunks():
    r = fw.fetch_ranges(None, DAY, DAY)
    assert r[-1] == ("intraday", DAY, DAY)
    hist = [x for x in r if x[0] == "hist"]
    assert hist[0][1] == DAY - timedelta(days=fw.HISTORY_DAYS) and hist[-1][2] == DAY - timedelta(days=1)
    assert all((hi - lo).days <= 27 for _k, lo, hi in hist)


def test_fetch_ranges_only_what_is_missing():
    assert fw.fetch_ranges(DAY - timedelta(days=1), DAY, DAY) == [("intraday", DAY, DAY)]
    assert fw.fetch_ranges(DAY, DAY, DAY) == []
    # a past day comes from the historical endpoint, from the day after the last one held
    later = DAY + timedelta(days=3)
    assert fw.fetch_ranges(DAY, later, later + timedelta(days=1)) == [("hist", DAY + timedelta(days=1), later)]


def test_candle_lines_sorted_and_inside_the_session():
    payload = {
        "data": {
            "candles": [
                ["2026-12-04T09:20:00+05:30", 2, 3, 1, 2.5, 10, 0],
                ["2026-12-04T09:15:00+05:30", 1, 2, 1, 2, 20, 0],
                ["2026-12-04T15:30:00+05:30", 9, 9, 9, 9, 0, 0],
            ]
        }
    }
    assert fw.candle_lines(payload) == ["2026-12-04T09:15,1,2,1,2,20", "2026-12-04T09:20,2,3,1,2.5,10"]
    assert fw.candle_lines({"data": {"candles": []}}) == [] and fw.candle_lines({}) == []


def history(n: int = 20, volume: float = 1000.0) -> dict[date, rs.Bars]:
    return {DAY - timedelta(days=n - k): flat(100.0, volume) for k in range(n)}


def test_one_session_end_to_end():
    # PARAS-like: gap +2%, red first bar on 10x volume, breaks its low at 09:25, then the stop
    path = [101.2, 100.8] + [101.0] * 10 + [103.0] + [101.0] * (rs.NBARS - 14)
    fade = {**history(), DAY: bars((102.0, 102.5, 101.0, 101.2, 10_000.0), path)}
    quiet = {**history(), DAY: flat(100.0)}  # no gap
    candles = {"INFADE": fade, "INQUIET": quiet, "INNONE": history()}
    days = sorted(fade)
    prev_session = dict(zip(days[1:], days[:-1], strict=True))
    members = {"INFADE": (5, 100.0), "INQUIET": (6, 100.0), "INNONE": (7, 100.0)}
    obs, why = fw.day_obs(DAY, members, candles, prev_session)
    assert why == {"signal": 1, "no_candles": 1} and [o.key for o in obs] == ["INFADE"]
    trades, setups = fw.day_rows(DAY, obs, {"INFADE": "PARAS"})
    a = [t for t in trades if t["variant"] == fw.PRIMARY]
    assert len(a) == 1 and a[0]["symbol"] == "PARAS" and a[0]["entry_time"] == "09:25"
    assert a[0]["reason"] == "STOP" and a[0]["entry"] == 101.0 and a[0]["exit"] == 102.5
    assert a[0]["net_r"] < -1.0  # -1R gross, then costs
    assert {t["variant"] for t in trades} == {"A_FADE_2R", "B_FADE_1_5R", "D_COMBO_2R"}
    assert setups == [
        {
            "day": "2026-12-04",
            "direction": "up",
            "position": 1,
            "placed": True,
            "symbol": "PARAS",
            "isin": "INFADE",
            "rank": 5,
            "gap_pct": 2.0,
            "rel_vol": 10.0,
            "sell_below": 101.0,
            "stop": 102.5,
            "triggered": True,
            "entry_time": "09:25",
        }
    ]


def test_summary_and_the_decision_rule():
    rows = [{"variant": fw.PRIMARY, "net_r": "0.5", "pnl_rs": "300", "day": f"d{k}"} for k in range(60)]
    rows += [{"variant": fw.PRIMARY, "net_r": "-0.4", "pnl_rs": "-300", "day": f"e{k}"} for k in range(40)]
    s = fw.summarise(rows)[fw.PRIMARY]
    assert s["trades"] == 100 and abs(s["mean_net_r"] - 0.14) < 1e-9 and s["decision"].startswith("PASS")
    assert abs(s["rupees"] - 6000) < 1e-9 and s["days"] == 100
    weak = fw.summarise(rows[:50] + rows[60:] + rows[60:70])[fw.PRIMARY]  # 50 up, 50 down: mean +0.05R
    assert weak["trades"] == 100 and weak["mean_minus_2se"] < 0 and weak["decision"].startswith("FAIL")
    assert fw.summarise(rows[:10])[fw.PRIMARY]["decision"] == "COLLECTING"
    assert fw.summarise([])["C_DOWN_2R"]["trades"] == 0


def test_today_waits_for_the_close():
    from datetime import datetime

    assert not fw.session_over(datetime(2026, 12, 4, 14, 0, tzinfo=fw.IST))
    assert fw.session_over(datetime(2026, 12, 4, 15, 35, tzinfo=fw.IST))
    assert fw.session_over(datetime(2026, 12, 4, 13, 10, tzinfo=fw.timezone.utc))  # 18:40 IST
