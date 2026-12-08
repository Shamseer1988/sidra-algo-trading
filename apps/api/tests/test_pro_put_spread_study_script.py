"""pro_put_spread_study.py: research-only C6, NIFTY weekly put credit spread."""

from __future__ import annotations

import ast
import math
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import pro_put_spread_study as pp  # noqa: E402


def test_no_application_imports():
    tree = ast.parse((SCRIPTS / "pro_put_spread_study.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("app")
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("app") for a in node.names)


def _rows():
    e = "2024-03-07"
    return {
        (e, 21500.0, "PE"): (30.0, 100.0),
        (e, 21400.0, "PE"): (18.0, 100.0),
        (e, 21600.0, "PE"): (45.0, 100.0),
        (e, 22600.0, "CE"): (25.0, 100.0),
        (e, 22700.0, "CE"): (15.0, 100.0),
    }


def test_put_spread_strike_choice_and_expiry_otm():
    spot, vix = 22000.0, 16.0
    s = vix / 100 * math.sqrt(5 / 252)  # ~2.25% -> 21505
    t = pp.spread_trade(_rows(), "2024-03-07", spot, vix, 22100.0, "PE")
    assert t["short"] == 21500 and t["long"] == 21400 and t["credit"] == pytest.approx(12.0)
    expect = (12.0 - 2 * pp.SLIP) * pp.LOT - pp.fees([(30.0, True), (18.0, False)])
    assert t["pnl"] == pytest.approx(expect)
    assert spot * (1 - s) == pytest.approx(21505, abs=10)


def test_put_spread_max_loss_when_crashed():
    t = pp.spread_trade(_rows(), "2024-03-07", 22000.0, 16.0, 21000.0, "PE")
    loss = (12.0 - 100.0 - 2 * pp.SLIP) * pp.LOT
    assert t["pnl"] < loss  # minus fees and exercise STT
    assert t["pnl"] > loss - 500


def test_stress_costs_lower_pnl_and_missing_leg():
    a = pp.spread_trade(_rows(), "2024-03-07", 22000.0, 16.0, 22100.0, "PE")
    b = pp.spread_trade(_rows(), "2024-03-07", 22000.0, 16.0, 22100.0, "PE", mult=1.5)
    assert b["pnl"] < a["pnl"]
    rows = _rows()
    del rows[("2024-03-07", 21400.0, "PE")]
    assert pp.spread_trade(rows, "2024-03-07", 22000.0, 16.0, 22100.0, "PE") is None
