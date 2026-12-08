"""trend_swing_study.py: research-only trend-following swing portfolio with costs and tax."""

from __future__ import annotations

import ast
import gzip
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import pro_swing_study as ps  # noqa: E402
import trend_swing_study as ts  # noqa: E402


def sessions(n: int, start: date = date(2009, 1, 1)) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def make(sym: str, rows: list[tuple[float, float, float, float]], value: float = 5e6, values=None) -> ps.Series:
    """rows: (open, high, low, close) per market day, no corporate actions."""
    s = ps.Series(sym)
    prev = rows[0][3]
    for k, (o, h, lo, c) in enumerate(rows):
        s.di.append(k)
        s.o.append(o)
        s.h.append(h)
        s.l.append(lo)
        s.c.append(c)
        s.pv.append(prev)
        s.v.append(values[k] if values else value)
        prev = c
    ts.prepare(s)
    return s


def flat_index(n: int) -> ts.Index:
    return ts.Index({k: 100.0 for k in range(n)}, {k: 100.0 for k in range(n)}, [True] * n, [0.0] * n)


def run_one(series: ts.ps.Series, dates, sigs, cand="T1_52W_BREAKOUT"):
    return ts.simulate(cand, dates, {series.sym: series}, None, flat_index(len(dates)), sigs, {}, start=dates[0])


def test_no_application_imports():
    tree = ast.parse((SCRIPTS / "trend_swing_study.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("app")
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("app") for a in node.names)


def test_charges_match_the_earlier_studies():
    assert ts.leg_charges(100_000, True) + ts.leg_charges(120_000, False) == pytest.approx(ps.charges(100_000, 120_000))


def test_tax_rules():
    assert ts.fy(date(2024, 3, 31)) == 2023 and ts.fy(date(2024, 4, 1)) == 2024
    assert ts.fy_tax(100_000, 0) == pytest.approx(20_000)
    assert ts.fy_tax(0, 225_000) == pytest.approx(12_500)
    assert ts.fy_tax(-50_000, 300_000) == pytest.approx(0.125 * 125_000)
    assert ts.fy_tax(50_000, -80_000) == pytest.approx(10_000)


def test_a_gap_through_the_stop_fills_at_the_open_and_size_is_capped_at_ten_percent():
    dates = sessions(305)
    rows = [(100.0, 101.0, 99.0, 100.0)] * 302 + [(80.0, 81.0, 79.0, 80.0)] * 3
    s = make("A", rows)
    sigs = {300: [ts.Signal("A", 300, 1.0, 1, stop_dist=5.0)]}  # 1% risk / Rs 5 would be Rs 2L: the 10% cap binds
    run = run_one(s, dates, sigs)
    [t] = run.trades
    assert t.reason == "stop" and t.exit == dates[302]
    fill = 100.0 * (1 + ts.SLIP_LIQUID)
    qty = int(0.10 * ts.CAPITAL / fill)
    assert t.net_rs == pytest.approx(
        qty * 80.0 * (1 - ts.SLIP_LIQUID)
        - ts.leg_charges(qty * 80.0 * (1 - ts.SLIP_LIQUID), False)
        - (qty * fill + ts.leg_charges(qty * fill, True)),
        rel=1e-6,
    )
    assert t.net_pct < -0.20


def test_the_chandelier_trail_lets_a_winner_run_then_exits_at_the_next_open():
    dates = sessions(400)
    rows = [(100.0, 101.0, 99.0, 100.0)] * 300
    px = 100.0
    for _ in range(60):  # steady rise: the trail follows it up
        px *= 1.01
        rows.append((px, px + 1, px - 1, px))
    rows.append((px, px + 1, px - 30, px - 25))  # a close far below the trail
    rows += [(px - 26, px - 25, px - 27, px - 26)] * (400 - len(rows))
    s = make("A", rows)
    run = run_one(s, dates, {300: [ts.Signal("A", 300, 1.0, 1, stop_dist=5.0)]})
    [t] = run.trades
    assert t.reason == "trail" and t.exit == dates[361]  # signal on 360's close, sold at 361's open
    assert t.net_pct > 0.4


def test_t1_needs_the_volume_surge():
    base = [100.0 + 0.2 * k for k in range(300)]
    rows = [(c, c + 0.5, c - 0.5, c) for c in base]
    quiet = make("Q", rows)
    loud = make("L", rows, values=[5e6] * 299 + [9e6])
    assert ts.t1_signal(quiet, 299) is None
    assert ts.t1_signal(loud, 299) == pytest.approx(base[299] / base[173] - 1)


def test_t3_wants_a_tight_base_then_a_breakout():
    rows = [(100.0 + 0.3 * k, 100.5 + 0.3 * k, 99.5 + 0.3 * k, 100.0 + 0.3 * k) for k in range(280)]
    top = rows[-1][3]
    rows += [(top, top + 0.2, top - 0.2, top)] * 20  # a flat, quiet base: daily range 0.4 against 1 before
    vals = [5e6] * 300 + [9e6]
    rows.append((top, top + 4, top, top + 3))  # breakout on volume
    s = make("V", rows, values=vals)
    got = ts.t3_signal(s, 300)
    assert got is not None and got[1] == pytest.approx(top - 0.2)
    loose = make("W", rows[:280] + [(top, top + 1, top - 1, top)] * 20 + rows[300:], values=vals)
    assert ts.t3_signal(loose, 300) is None  # ATR(10) not below 0.75 x ATR(50): no contraction


def test_no_entries_when_nifty_is_below_its_average():
    dates = sessions(300)
    rows = [(100.0 + 0.2 * k, 100.5 + 0.2 * k, 99.5 + 0.2 * k, 100.0 + 0.2 * k) for k in range(300)]
    s = make("L", rows, values=[5e6] * 299 + [9e6])
    index = flat_index(300)
    uni = [[("L", k, 1)] for k in range(300)]
    sigs, _ = ts.signals_for("T1_52W_BREAKOUT", dates, {"L": s}, uni, index)
    assert 299 in sigs
    index.up[299] = False
    sigs, _ = ts.signals_for("T1_52W_BREAKOUT", dates, {"L": s}, uni, index)
    assert 299 not in sigs


def test_end_to_end_synthetic(tmp_path, capsys, monkeypatch):
    cm = tmp_path / "cm"
    cm.mkdir()
    rng = random.Random(3)
    syms = [f"S{k}" for k in range(30)]
    px = dict.fromkeys(syms, 100.0)
    d = date(2008, 1, 1)
    nifty, lvl = [], 5000.0
    while d <= date(2011, 12, 31):
        if d.weekday() < 5:
            rows = ["symbol,series,isin,open,high,low,close,prevclose,value"]
            for i, s in enumerate(syms):
                prev = px[s]
                c = prev * (1 + rng.gauss(0.0008 * (i % 5), 0.015))
                px[s] = c
                v = rng.uniform(1e6, 9e6) * (3 if rng.random() < 0.05 else 1)
                rows.append(
                    f"{s},EQ,X,{prev:.2f},{max(prev, c) * 1.005:.2f},{min(prev, c) * 0.995:.2f},{c:.2f},{prev:.2f},{v:.0f}"
                )
            with gzip.open(cm / f"{d.isoformat()}.csv.gz", "wt") as fh:
                fh.write("\n".join(rows))
            lvl *= 1.0004
            nifty.append([d.isoformat(), lvl, lvl, lvl, lvl])
        d += timedelta(days=1)
    (tmp_path / "n.json").write_text(json.dumps(nifty))
    monkeypatch.setattr(ts, "SEL_START", date(2010, 1, 1))
    monkeypatch.setattr(ts, "SEL_END", date(2011, 12, 31))
    out = tmp_path / "r.json"
    assert (
        ts.main(["--cm-dir", str(cm), "--nifty", str(tmp_path / "n.json"), "--json", str(out), "--controls", "2"]) == 0
    )
    text = capsys.readouterr().out
    assert "TREND SWING STUDY" in text
    res = json.loads(out.read_text())
    assert set(res) == {"nifty", *ts.CANDIDATES}
    for cand in ts.CANDIDATES:
        ev = res[cand]
        assert ev["verdict"] in ("PASS", "PROMISING (not proven)", "FAIL")
        assert ev["stats"]["final_after_tax"] > 0
        assert ev["stats"]["avg_exposure"] <= 1.0  # no leverage
    assert any(res[c]["stats"]["trades"] > 0 for c in ts.CANDIDATES)


def test_data_after_the_period_end_is_never_loaded(tmp_path):
    cm = tmp_path / "cm"
    cm.mkdir()
    for d in (date(2025, 6, 30), date(2025, 7, 1)):
        with gzip.open(cm / f"{d.isoformat()}.csv.gz", "wt") as fh:
            fh.write("symbol,series,isin,open,high,low,close,prevclose,value\nA,EQ,X,1,1,1,1,1,1")
    dates, _ = ps.load_market(cm, ts.SEL_END)
    assert dates == [date(2025, 6, 30)]


def test_t4_takes_the_top_momentum_names_above_their_average_only():
    def rising(rate: float, last_drop: float = 0.0):
        closes = [100.0 * (1 + rate) ** k for k in range(300)]
        rows = [(c, c * 1.005, c * 0.995, c) for c in closes]
        if last_drop:
            # Opens at yesterday's close and falls during the day: a real fall, not a split.
            prev, c = closes[-2], closes[-1] * (1 - last_drop)
            rows[-1] = (prev, prev * 1.005, c * 0.995, c)
        return rows

    series = {
        "FAST": make("FAST", rising(0.004)),
        "SLOW": make("SLOW", rising(0.001)),
        "FLAT": make("FLAT", rising(0.0)),
        # Strongest 12-1 momentum, but its last close fell under SMA200: not taken.
        "CRASH": make("CRASH", rising(0.006, last_drop=0.6)),
    }
    members = [(sym, 299, k) for k, sym in enumerate(series, start=1)]
    got = ts.t4_signals(members, series)
    assert [g.sym for g in got] == ["FAST", "SLOW"]  # FLAT is not above its SMA200 either
    assert got[0].score == pytest.approx(series["FAST"].ac[278] / series["FAST"].ac[47] - 1)


def test_s3b_trades_only_the_top_200_and_needs_broad_strength():
    up = [(100.0 + 0.2 * k, 100.5 + 0.2 * k, 99.5 + 0.2 * k, 100.0 + 0.2 * k) for k in range(300)]
    down = [(200.0 - 0.2 * k, 200.5 - 0.2 * k, 199.5 - 0.2 * k, 200.0 - 0.2 * k) for k in range(300)]
    series = {"U1": make("U1", up), "U2": make("U2", up), "D1": make("D1", down)}
    uni = [[("U1", k, 1), ("U2", k, 250), ("D1", k, 3)] for k in range(300)]
    br = ts.breadth(series, uni)
    assert br[299] == pytest.approx(2 / 3)
    small, gated, _ = ts.s3b_inputs(series, uni, flat_index(300))
    assert [m[0] for m in small[299]] == ["U1", "D1"]  # rank 250 is outside the top 200
    assert gated.up[299]
    series["U2"] = make("U2", down)  # now only 1 of 3 is above its SMA200
    _, gated, _ = ts.s3b_inputs(series, uni, flat_index(300))
    assert not gated.up[299]


def test_s3b_variants_reuse_the_t2_and_t4_rules():
    assert ts.base("T2B_RS_BREADTH") == "T2_RS_LEADERS" and ts.base("T4B_MOM_BREADTH") == "T4_MOM_TREND"
    assert ts.ci_level("T2B_RS_BREADTH") == pytest.approx(0.975) and ts.ci_level("T2_RS_LEADERS") == pytest.approx(
        0.9875
    )
