"""portfolio_desk_study.py: research-only monthly portfolio desk with SIP, costs and tax."""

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

import portfolio_desk_study as pd  # noqa: E402


def test_no_application_imports():
    tree = ast.parse((SCRIPTS / "portfolio_desk_study.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("app")
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("app") for a in node.names)


def test_tax_rules():
    assert pd.fy(date(2024, 3, 31)) == 2023 and pd.fy(date(2024, 4, 1)) == 2024
    assert pd.fy_tax(100_000, 0) == pytest.approx(20_000)
    assert pd.fy_tax(0, 225_000) == pytest.approx(12_500)  # 12.5% above the 1.25L exemption
    assert pd.fy_tax(-50_000, 300_000) == pytest.approx(0.125 * 125_000)  # ST loss offsets LT gain
    assert pd.fy_tax(50_000, -80_000) == pytest.approx(10_000)  # LT loss does not offset ST gain


def test_xirr_simple():
    flows = [(date(2020, 1, 1), -100.0)]
    assert pd.xirr(flows, (date(2021, 1, 1), 110.0)) == pytest.approx(0.10, abs=1e-3)


def test_buy_sell_and_realized_gain():
    b = pd.Book(cash=100_000.0)
    assert b.buy("X", 50_000, 100.0, 50.0, date(2020, 1, 1), 1.0)  # adjusted price half the raw (later 2:1 split)
    assert b.units("X") == pytest.approx(int((50_000 - pd.leg_charges(50_000, True)) / 100.1) * 2.0)
    basis = b.lots["X"][0].basis
    b.sell("X", 60.0, date(2020, 6, 1), 1.0)  # +20% in adjusted terms, short term
    st, lt = b.realized[2020]
    assert lt == 0 and st == pytest.approx(b.cash - (100_000 - basis) - basis, rel=1e-9)
    assert st > 0.18 * basis


def test_ranking_variants():
    uni = {"A": (0.5, 0.03, 1), "B": (0.1, 0.01, 2), "C": (0.3, 0.02, 3)}
    assert pd.ranking("V1_MOM20", uni) == ["A", "C", "B"]
    assert pd.ranking("V4_LOWVOL20", uni) == ["B", "C", "A"]
    assert pd.ranking("V2_MOMLV20", uni) == ["A", "B", "C"]  # all three sum to 1.0: tie broken by name
    assert set(pd.ranking("V2_MOMLV20", uni)) == {"A", "B", "C"}


def test_end_to_end_synthetic(tmp_path, capsys, monkeypatch):
    cm = tmp_path / "cm"
    cm.mkdir()
    rng = random.Random(2)
    syms = [f"S{k}" for k in range(25)]
    px = dict.fromkeys(syms, 100.0)
    d = date(2008, 6, 1)
    nifty = []
    lvl = 5000.0
    while d <= date(2011, 6, 30):
        if d.weekday() < 5:
            rows = ["symbol,series,isin,open,high,low,close,prevclose,value"]
            for i, s in enumerate(syms):
                prev = px[s]
                c = prev * (1 + rng.gauss(0.0004 * (i % 5), 0.015))
                px[s] = c
                rows.append(f"{s},EQ,X,{prev:.2f},{max(prev, c):.2f},{min(prev, c):.2f},{c:.2f},{prev:.2f},{rng.uniform(1e6, 9e6):.0f}")
            with gzip.open(cm / f"{d.isoformat()}.csv.gz", "wt") as fh:
                fh.write("\n".join(rows))
            lvl *= 1.0003
            nifty.append([d.isoformat(), lvl, lvl, lvl, lvl])
        d += timedelta(days=1)
    (tmp_path / "n.json").write_text(json.dumps(nifty))
    monkeypatch.setattr(pd, "END", date(2011, 6, 30))
    out = tmp_path / "r.json"
    assert pd.main(["--cm-dir", str(cm), "--nifty", str(tmp_path / "n.json"), "--json", str(out)]) == 0
    text = capsys.readouterr().out
    assert "PORTFOLIO DESK STUDY" in text
    res = json.loads(out.read_text())
    assert set(res) == set(pd.VARIANTS)
    for v in res.values():
        assert v["invested"] == pytest.approx(18 * pd.CONTRIBUTION)
        assert v["after_tax_value"] > 0
