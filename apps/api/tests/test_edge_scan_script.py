"""edge_scan.py: research-only scan of pre-registered intraday rules on 5-minute CSVs."""

from __future__ import annotations

import ast
import gzip
import json
import math
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import edge_scan as es  # noqa: E402


def make_day(session: date, closes: list[float], vol: float = 1000.0, spread: float = 0.1) -> es.Day:
    d = es.Day(session)
    prev = closes[0]
    for i, c in enumerate(closes):
        d.o[i] = prev
        d.c[i] = c
        d.h[i] = max(prev, c) + spread
        d.lo[i] = min(prev, c) - spread
        d.v[i] = vol
        prev = c
    return d


def flat(session: date, price: float = 100.0, vol: float = 1000.0) -> es.Day:
    return make_day(session, [price] * es.NBARS, vol)


def test_no_application_imports():
    tree = ast.parse((SCRIPTS / "edge_scan.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("app")
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("app") for a in node.names)


def test_bar_indices():
    assert es.bar(9, 15) == 0 and es.B_0930 == 3 and es.B_1455 == 68 and es.B_1510 == 71 and es.B_1300 == 45


def test_loader_drops_holdout_and_out_of_range(tmp_path):
    rows = []
    for d in (date(2025, 6, 30), date(2025, 7, 1)):
        for i in range(es.NBARS):
            m = 9 * 60 + 15 + 5 * i
            rows.append(f"{d.isoformat()}T{m // 60:02d}:{m % 60:02d},100,101,99,100,10")
    p = tmp_path / "X.csv.gz"
    with gzip.open(p, "wt") as fh:
        fh.write("\n".join(rows))
    days = es.load_file(p, date(2025, 1, 1), date(2025, 12, 31))
    assert [d.session for d in days] == [date(2025, 6, 30)]


def test_main_refuses_holdout(tmp_path):
    assert es.main(["--data-dir", str(tmp_path), "--universe", str(tmp_path / "u.json"), "--to", "2025-07-01"]) == 2


def test_stop_and_gap_through():
    d = flat(date(2024, 1, 2))
    d.lo[10] = 98.0  # touches a 1% stop
    assert es.simulate(d, 5, 1, 100.0, 99.0, 68, False) == 99.0
    g = flat(date(2024, 1, 2))
    g.o[10], g.h[10], g.lo[10], g.c[10] = 97.0, 97.5, 96.5, 97.0  # opens through
    assert es.simulate(g, 5, 1, 100.0, 99.0, 68, False) == 97.0
    s = flat(date(2024, 1, 2))
    s.h[10] = 102.0
    assert es.simulate(s, 5, -1, 100.0, 101.0, 68, False) == 101.0


def test_exit_at_flat_bar_close():
    closes = [100.0 + 0.01 * i for i in range(es.NBARS)]
    d = make_day(date(2024, 1, 2), closes, spread=0.0)
    assert es.simulate(d, 5, 1, d.o[5], 90.0, es.B_1455, False) == pytest.approx(closes[es.B_1455])


def test_features_use_only_prior_sessions():
    days = [flat(date(2024, 1, 1) + timedelta(days=k), vol=1000.0) for k in range(25)]
    days[-1].v = [5000.0] * es.NBARS
    f = es.features(days, es.Cfg())
    assert f[-1].rvol15 == pytest.approx(5.0)
    assert f[-2].rvol15 == pytest.approx(1.0)
    assert f[-1].prev_close == 100.0


def _orb_day(session, vol=3000.0):
    closes = [100.0, 100.2, 100.1] + [100.1] * 5 + [101.5] + [101.6] * (es.NBARS - 9)
    return make_day(session, closes, vol=vol, spread=0.05)


def test_s1_fires_with_volume_only():
    cfg = es.Cfg()
    f = es.Feat(rvol15=3.0)
    hit = es.detect_s1(_orb_day(date(2024, 1, 2)), f, cfg)
    assert hit and hit[0] == 1 and hit[1] == 9
    assert es.detect_s1(_orb_day(date(2024, 1, 2)), es.Feat(rvol15=1.0), cfg) is None


def test_s2_stop_entry_direction_and_tight_stop():
    d = make_day(date(2024, 1, 2), [101.0, 101.0, 102.0] + [102.0] * (es.NBARS - 3), spread=0.0)
    d.o[0] = 100.0
    d.h[0] = 101.0
    f = es.Feat(atr=4.0)
    side, j, entry, pct, stop_order = es.detect_s2(d, f, es.Cfg())
    assert side == 1 and stop_order and entry == pytest.approx(101.0)
    assert pct == pytest.approx(max(0.4 / 101.0, 0.002))


def test_s4_needs_nr7():
    d = make_day(date(2024, 1, 2), [100.0] * 5 + [103.0] * (es.NBARS - 5), spread=0.0)
    f = es.Feat(atr=2.0, prev_high=102.0, prev_low=98.0, nr7=False)
    assert es.detect_s4(d, f, es.Cfg()) is None
    f.nr7 = True
    side, j, *_ = es.detect_s4(d, f, es.Cfg())
    assert side == 1 and j == 6


@pytest.mark.parametrize("seed", range(5))
def test_no_lookahead_after_entry(seed):
    """Scrambling bars after the entry bar never changes the entry decision."""
    cfg = es.Cfg()
    base = _orb_day(date(2024, 1, 2))
    f = es.Feat(rvol15=3.0, atr=2.0, prev_high=100.5, prev_low=99.0, nr7=True, prev_close=100.0, rvol5=2.0)
    for det in (es.detect_s1, es.detect_s4):
        hit = det(base, f, cfg)
        assert hit is not None
        j = hit[1]
        rng = random.Random(seed)
        other = _orb_day(date(2024, 1, 2))
        for i in range(j + 1, es.NBARS):
            x = 100 + rng.uniform(-3, 3)
            other.o[i] = other.c[i] = x
            other.h[i], other.lo[i] = x + 0.5, x - 0.5
        assert det(other, f, cfg)[:4] == hit[:4]


def test_s3_selection_top_and_bottom():
    cfg = es.Cfg()
    d = date(2024, 1, 2)
    ts = [es.Trade("S3_PM_TREND", f"L{k}", d, 1, 45, 100, 100, 0.01, 0, 0, rank=1 + k) for k in range(5)]
    ts += [es.Trade("S3_PM_TREND", f"S{k}", d, -1, 45, 100, 100, 0.01, 0, 0, rank=-1 - k) for k in range(5)]
    pick = es.select("S3_PM_TREND", ts, cfg, None)
    assert sorted(t.symbol for t in pick) == ["L2", "L3", "L4", "S2", "S3", "S4"]


def test_s1_excludes_watchlist():
    d = date(2024, 1, 2)
    ts = [es.Trade("S1_ORB_RVOL_CLOSE", s, d, 1, 9, 100, 100, 0.01, 0, 0) for s in ("A", "B")]
    assert [t.symbol for t in es.select("S1_ORB_RVOL_CLOSE", ts, es.Cfg(), {"A"})] == ["B"]


def test_baseline_never_uses_the_event_session():
    days = [flat(date(2024, 1, 1) + timedelta(days=k), price=100.0 + k) for k in range(30)]
    t = es.make_trade("X", "S", days[10], 1, 9, days[10].o[9], 0.01, es.B_1455, False)
    draws = []
    for s in range(20):
        draws += es.baseline(t, days, 10, es.B_1455, es.Cfg(), random.Random(s))
    assert draws and all(math.isfinite(x) for x in draws)
    # flat days: gross 0, so every draw is just minus the cost
    assert all(x < 0 for x in draws)


def test_costs_are_the_live_schedule():
    t = es.make_trade("X", "S", flat(date(2024, 1, 2)), 1, 9, 100.0, 0.008, es.B_1455, False)
    assert 0.0013 < t.cost < 0.0016
    assert t.net_r == pytest.approx(-t.cost / 0.008)


def test_index_costs():
    assert 12 < es.index_cost_bps(0, 50_000.0, 1.0) < 14
    assert 2 < es.futures_cost_bps() < 5


def test_evaluate_pass_rule():
    d0 = date(2022, 4, 1)
    rng = random.Random(1)
    good = [(d0 + timedelta(days=k % 1000), 0.5 + rng.uniform(-0.2, 0.2)) for k in range(400)]
    ev = es.evaluate(good, good, good, 7)
    assert ev["pass"]
    ev = es.evaluate(good[:50], good[:50], good[:50], 7)
    assert not ev["checks"]["n >= 100"]


def test_end_to_end_synthetic(tmp_path, capsys):
    data = tmp_path / "5m"
    data.mkdir()
    universe = []
    start = date(2022, 1, 3)
    for s in range(4):
        sym = f"S{s}"
        universe.append([f"NSE_EQ|INE{s:09d}", sym, "X"])
        rng = random.Random(s)
        rows = []
        px = 100.0
        for k in range(200):
            d = start + timedelta(days=k)
            if d.weekday() >= 5:
                continue
            for i in range(es.NBARS):
                m = 9 * 60 + 15 + 5 * i
                o = px
                px = max(10.0, px * (1 + rng.gauss(0, 0.003)))
                v = rng.uniform(500, 5000) * (4 if i < 3 and k % 7 == 0 else 1)
                rows.append(
                    f"{d.isoformat()}T{m // 60:02d}:{m % 60:02d},{o:.2f},{max(o, px) + 0.05:.2f},{min(o, px) - 0.05:.2f},{px:.2f},{v:.0f}"
                )
        with gzip.open(data / f"{sym}.csv.gz", "wt") as fh:
            fh.write("\n".join(rows))
    (tmp_path / "u.json").write_text(json.dumps(universe))
    out = tmp_path / "r.json"
    rc = es.main(
        [
            "--data-dir",
            str(data),
            "--universe",
            str(tmp_path / "u.json"),
            "--to",
            "2022-07-15",
            "--jobs",
            "1",
            "--json",
            str(out),
            "--trades-csv",
            str(tmp_path / "t.csv"),
        ]
    )
    assert rc == 0
    text = capsys.readouterr().out
    assert "EDGE SCAN" in text and "PASSED:" in text
    res = json.loads(out.read_text())
    assert set(res["families"]) >= {"S1_ORB_RVOL_CLOSE", "S2_SIP_ORB", "S3_PM_TREND", "S4_NR7_BREAKOUT"}
