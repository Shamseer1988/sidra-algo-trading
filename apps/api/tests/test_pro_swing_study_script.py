"""pro_swing_study.py: research-only swing candidates C3-C5 on daily bhavcopy data."""

from __future__ import annotations

import ast
import gzip
import json
import math
import random
import sys
from array import array
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import pro_swing_study as ps  # noqa: E402


def series(closes, opens=None, lows=None, highs=None, vol=1000.0, start=0) -> ps.Series:
    s = ps.Series("X")
    opens = opens or closes
    for k, c in enumerate(closes):
        o = opens[k]
        s.di.append(start + k)
        s.o.append(o)
        s.c.append(c)
        s.h.append(highs[k] if highs else max(o, c) * 1.001)
        s.l.append(lows[k] if lows else min(o, c) * 0.999)
        s.pv.append(closes[k - 1] if k else c)
        s.v.append(vol)
    ps.prepare(s)
    return s


def test_no_application_imports():
    tree = ast.parse((SCRIPTS / "pro_swing_study.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("app")
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("app") for a in node.names)


def test_split_is_back_adjusted_both_ways():
    # 2:1 split on day 2: NSE previous close adjusted (100 -> 50)
    c = [100.0, 100.0, 50.0, 51.0]
    m = ps.adjustment_multipliers(array("d", c), array("d", c), array("d", [100, 100, 50, 50]))
    assert [round(a * b, 6) for a, b in zip(c, m, strict=True)] == [50, 50, 50, 51]
    # unadjusted previous close, but a -50% opening gap is a corporate action
    o = [100.0, 100.0, 50.0, 51.0]
    m = ps.adjustment_multipliers(array("d", o), array("d", c), array("d", [100, 100, 100, 50]))
    assert [round(a * b, 6) for a, b in zip(c, m, strict=True)] == [50, 50, 50, 51]
    # a normal -10% day is a real return
    c2 = [100.0, 90.0]
    m = ps.adjustment_multipliers(array("d", c2), array("d", c2), array("d", [100, 100]))
    assert list(m) == [1.0, 1.0]


def test_rolling_helpers():
    x = array("d", [1, 2, 3, 4, 5])
    assert list(ps.rolling_mean(x, 2))[1:] == [1.5, 2.5, 3.5, 4.5]
    lag = ps.rolling_mean(x, 2, lag=1)
    assert math.isnan(lag[1]) and lag[2] == 1.5
    assert list(ps.rolling_median(array("d", [5, 1, 3, 2]), 3))[2:] == [3, 2]
    assert list(ps.rolling_max(array("d", [1, 3, 2, 1]), 2))[1:] == [3, 3, 2]
    r = ps.wilder_rsi(array("d", [10, 9, 8, 7]))
    assert r[3] == 0.0


def test_indicators_never_look_ahead():
    rng = random.Random(3)
    closes = [100.0]
    for _ in range(299):
        closes.append(closes[-1] * (1 + 0.01 * rng.gauss(0, 1)))
    a = series(closes)
    b = series(closes[:250] + [c * 1.3 for c in closes[250:]])  # inside the band: no corporate action
    for name in ("sma50", "sma200", "hi252", "rsi2", "atr20", "vavg50", "ret126"):
        x, y = getattr(a, name), getattr(b, name)
        assert all((math.isnan(p) and math.isnan(q)) or p == pytest.approx(q) for p, q in zip(x[:250], y[:250], strict=True))


def test_simulate_stop_gap_and_max_hold():
    s = series([100, 100, 100, 100, 100], lows=[99, 99, 94, 99, 99])
    k, r = ps.simulate(s, 1, lambda e: 95.0, lambda k: False, 10, 0.0)
    assert k == 2 and r == pytest.approx(-0.05)
    g = series([100, 100, 90, 90], opens=[100, 100, 90, 90], lows=[99, 99, 89, 89])
    k, r = ps.simulate(g, 1, lambda e: 95.0, lambda k: False, 10, 0.0)
    assert k == 2 and r == pytest.approx(-0.10)  # gapped through: filled at the open
    h = series([100, 100, 101, 102, 103, 104])
    k, r = ps.simulate(h, 1, lambda e: None, lambda k: False, 3, 0.0)
    assert k == 3 and r == pytest.approx(0.02)  # entry session counts as 1
    assert ps.simulate(h, 1, lambda e: None, lambda k: False, 30, 0.0) is None  # unfinished


def test_exit_signal_fills_next_open():
    s = series([100, 100, 105, 106, 107], opens=[100, 100, 104, 108, 107])
    k, r = ps.simulate(s, 1, lambda e: None, lambda k: k == 2, 30, 0.0)
    assert k == 3 and r == pytest.approx(0.08)


def test_charges_and_slot():
    c = ps.charges(12_500, 12_500)
    assert 90 < c < 100  # Rs 40 brokerage + STT 25 + DP 21.83 + GST, stamp, fees: ~0.77% of Rs 12,500
    s = series([20_000.0] * 5)
    assert ps.run_one("C5_RSI2_PULLBACK", s, 1, 10) is None  # one share does not fit


def test_reaction_day():
    dates = [date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 4)]
    assert ps.reaction_day(dates, datetime(2024, 1, 2, 8, 0)) == 1
    assert ps.reaction_day(dates, datetime(2024, 1, 2, 11, 0)) == 1
    assert ps.reaction_day(dates, datetime(2024, 1, 2, 16, 0)) == 2
    assert ps.reaction_day(dates, datetime(2024, 1, 3, 9, 0)) == 2  # holiday -> next session
    assert ps.reaction_day(dates, datetime(2024, 1, 4, 17, 0)) is None


def test_c4_conditions():
    closes = [100.0] * 60 + [105.0]
    s = series(closes, lows=[99.0] * 60 + [100.0], highs=[101.0] * 60 + [105.5])
    s.v[60] = 5000.0
    s.vavg50 = ps.rolling_mean(s.v, 50, lag=1)
    assert ps.c4_conditions(s, 60) == pytest.approx(0.05)
    s.v[60] = 1500.0
    assert ps.c4_conditions(s, 60) is None


def test_month_block_ci_and_evaluate():
    d0 = date(2012, 1, 1)
    rng = random.Random(1)
    ts = []
    for k in range(400):
        d = d0 + timedelta(days=10 * k)
        net = 0.02 + rng.uniform(-0.01, 0.01)
        ts.append(ps.Trade("C3", "S", d, d, d, net, net, net, 5, [0.0], 1, 0.0))
    ev = ps.evaluate(ts)
    assert ev["pass"] and ev["ci_pct"][0] > 0
    ev = ps.evaluate(ts[:50])
    assert not ev["checks"]["n >= 100"]
    m, lo, hi = ps.month_block_ci([(d0, 1.0), (d0 + timedelta(days=40), 3.0)], 0.9, 1)
    assert m == 2.0 and 1.0 <= lo <= hi <= 3.0


def test_load_results_formats(tmp_path):
    (tmp_path / "fr.csv").write_text(
        '"COMPANY NAME","PERIOD ENDED","Exchange Dissemination Time"\n'
        '"Acme Limited","31-Dec-2019","05-Feb-2020 16:10:00"\n'
        '"Acme Limited","31-Dec-2019","06-Feb-2020 10:00:00"\n'
        '"Acme Limited","31-Mar-2019","05-Feb-2020 10:00:00"\n'
        '"Unknown Ltd","31-Dec-2019","05-Feb-2020 10:00:00"\n',
        encoding="utf-8",
    )
    (tmp_path / "if.csv").write_text(
        '"SYMBOL \n","QUARTER END DATE \n","TYPE OF SUBMISSION \n","EXCHANGE DISSEMINATION TIME \n"\n'
        '"BETA","31-MAR-2025","Original","10-May-2025 09:00:00"\n'
        '"BETA","31-MAR-2025","Revision","09-May-2025 09:00:00"\n'
        '"BETA","30-JUN-2025","Original","10-Aug-2025 09:00:00"\n',
        encoding="utf-8",
    )
    ev, meta = ps.load_results(tmp_path, {ps.norm("Acme Ltd"): "ACME"})
    assert ev["ACME"] == [datetime(2020, 2, 5, 16, 10)]
    assert ev["BETA"] == [datetime(2025, 5, 10, 9, 0)]  # revision ignored, validation-period filing dropped
    assert meta["late_dropped"] == 1 and meta["unmatched_names"] == 1


def test_end_to_end_synthetic(tmp_path, capsys):
    cm = tmp_path / "cm"
    cm.mkdir()
    rng = random.Random(5)
    syms = [f"S{k}" for k in range(30)]
    px = dict.fromkeys(syms, 100.0)
    d = date(2009, 1, 1)
    nifty = []
    lvl = 5000.0
    k = 0
    while d <= date(2011, 12, 31):
        if d.weekday() < 5:
            rows = ["symbol,series,isin,open,high,low,close,prevclose,value"]
            for i, s in enumerate(syms):
                prev = px[s]
                c = prev * (1 + rng.gauss(0.0008 * (i % 3), 0.02))
                px[s] = c
                rows.append(f"{s},EQ,X,{prev:.2f},{max(prev, c) * 1.01:.2f},{min(prev, c) * 0.99:.2f},{c:.2f},{prev:.2f},{rng.uniform(1e6, 5e6) * (i + 1):.0f}")
            with gzip.open(cm / f"{d.isoformat()}.csv.gz", "wt") as fh:
                fh.write("\n".join(rows))
            lvl *= 1.0005
            nifty.append([d.isoformat(), lvl, lvl, lvl, lvl])
            k += 1
        d += timedelta(days=1)
    (tmp_path / "nifty.json").write_text(json.dumps(nifty))
    res = tmp_path / "res"
    res.mkdir()
    (res / "fr.csv").write_text('"COMPANY NAME","PERIOD ENDED","Exchange Dissemination Time"\n"S1 Limited","30-Sep-2011","20-Oct-2011 17:00:00"\n')
    (tmp_path / "names.csv").write_text("SYMBOL,NAME OF COMPANY\nS1,S1 Limited\n")
    out = tmp_path / "r.json"
    rc = ps.main(
        ["--cm-dir", str(cm), "--nifty", str(tmp_path / "nifty.json"), "--results-dir", str(res),
         "--names", str(tmp_path / "names.csv"), "--json", str(out)]
    )
    assert rc == 0
    text = capsys.readouterr().out
    assert "PRO SWING STUDY" in text and "PASSED:" in text
    r = json.loads(out.read_text())
    assert set(r["candidates"]) == set(ps.CANDIDATES)
