"""rsx_swing_study.py: RSX-1 research study (regime OFF exit, drawdown brake) on synthetic data."""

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

import rsx_swing_study as rsx  # noqa: E402


def test_no_application_imports():
    tree = ast.parse((SCRIPTS / "rsx_swing_study.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("app")
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("app") for a in node.names)


def test_regime_state():
    assert rsx.regime_state(True, True, True) == rsx.ON
    assert rsx.regime_state(True, False, True) == rsx.CAUTION
    assert rsx.regime_state(False, True, False) == rsx.OFF
    assert rsx.regime_state(False, False, False) == rsx.OFF


def test_initial_stop_is_two_atr_but_never_more_than_eight_percent():
    assert rsx.initial_stop(100.0, 4.0) == pytest.approx(96.0)
    assert rsx.initial_stop(100.0, 20.0) == pytest.approx(92.0)


def test_brake_steps_up_at_once_and_down_only_on_recovery():
    b = rsx.Brake()
    assert b.update(0.02, rsx.ON) == 0
    assert b.update(0.06, rsx.ON) == 1
    assert b.update(0.09, rsx.ON) == 2
    assert b.update(0.12, rsx.OFF) == 3
    assert b.update(0.07, rsx.OFF) == 3  # not recovered: stays
    for _ in range(rsx.BRAKE_ON_STREAK - 1):
        assert b.update(0.07, rsx.ON) == 3
    assert b.update(0.07, rsx.ON) == 1  # 20 ON sessions and less than 8% down: half risk
    assert b.update(0.03, rsx.ON) == 0  # within 4% of the peak: normal


# ---------------------------------------------------------------- synthetic market, end to end


def sessions(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def write_market(root: Path, days: list[date], crash_from: date) -> tuple[Path, Path, Path]:
    """Two bhavcopy folders (split like cm_data/day and cm_data/val) and a NIFTY file; trend up, then a crash."""
    rng = random.Random(7)
    syms = [f"S{k:02d}" for k in range(40)]
    drift = {s: 0.0002 + 0.00005 * k for k, s in enumerate(syms)}
    price = {s: 100.0 + k for k, s in enumerate(syms)}
    day_dir, val_dir = root / "day", root / "val"
    day_dir.mkdir()
    val_dir.mkdir()
    nifty, level = [], 10_000.0
    cut = days[len(days) * 3 // 4]
    for d in days:
        crash = d >= crash_from
        folder = day_dir if d < cut else val_dir
        lines = ["SYMBOL,SERIES,DATE1,OPEN,HIGH,LOW,CLOSE,PREVCLOSE,TURNOVER"]
        for s in syms:
            prev = price[s]
            r = (-0.004 if crash else drift[s]) + rng.gauss(0, 0.012)
            c = max(5.0, prev * (1 + r))
            o = prev * (1 + rng.gauss(0, 0.003))
            h, lo = max(o, c) * 1.005, min(o, c) * 0.995
            lines.append(f"{s},EQ,{d},{o:.2f},{h:.2f},{lo:.2f},{c:.2f},{prev:.2f},{5e7 * (1 + syms.index(s)):.0f}")
            price[s] = c
        with gzip.open(folder / f"{d.isoformat()}.csv.gz", "wt") as fh:
            fh.write("\n".join(lines) + "\n")
        o = level
        level *= 1 + (-0.004 if crash else 0.0004) + rng.gauss(0, 0.006)
        nifty.append([d.isoformat(), o, max(o, level), min(o, level), level])
    npath = root / "NIFTY_day.json"
    npath.write_text(json.dumps(nifty))
    return day_dir, val_dir, npath


def test_end_to_end_on_synthetic_data(tmp_path, capsys):
    days = sessions(date(2008, 1, 1), date(2011, 6, 30))
    day_dir, val_dir, npath = write_market(tmp_path, days, crash_from=date(2011, 3, 1))
    out = rsx.run_period(
        [day_dir, val_dir], npath, "test", date(2010, 1, 1), date(2011, 6, 30), rsx.VARIANTS, n_controls=2
    )
    printed = capsys.readouterr().out
    assert "RSX-1 SWING STUDY" in printed
    for v in rsx.VARIANTS:
        st = out[v]["stats"]
        assert st["end"] == "2011-06-30"
        assert math.isfinite(st["final_after_tax"]) and st["final_after_tax"] > 0
        assert out[v]["verdict"] in ("PASS", "FAIL")
    v1 = out["V1_RSX"]
    assert v1["stats"]["trades"] > 0
    assert sum(v1["regime_days"].values()) == len(v1["curve"])
    assert "lead" in v1  # random-entry controls ran
    # the crash turns the regime OFF: RSX-1 sells everything, the no-OFF variant does not
    assert v1["regime_days"].get(rsx.OFF, 0) > 0
    if v1["stats"]["exit_reasons"]:
        assert "regime OFF" not in out["V3_RSX_NO_OFF"]["stats"]["exit_reasons"]
    assert out["V2_RSX_NO_BRAKE"]["brake_days"] == {}


def test_loader_refuses_nothing_after_the_end(tmp_path):
    days = sessions(date(2009, 1, 1), date(2009, 3, 31))
    day_dir, val_dir, _ = write_market(tmp_path, days, crash_from=date(2100, 1, 1))
    dates, series = rsx.load_market([day_dir, val_dir], date(2009, 2, 27))
    assert dates[-1] == date(2009, 2, 27)
    assert len(dates) == len(set(dates))
    assert all(len(s) == len(dates) for s in series.values())
