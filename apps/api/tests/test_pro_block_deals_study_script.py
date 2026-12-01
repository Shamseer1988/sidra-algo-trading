"""pro_block_deals_study.py: research-only C2, E1 mechanics on block-deal days."""

from __future__ import annotations

import ast
import sys
from datetime import date, datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import pro_block_deals_study as pb  # noqa: E402


def test_no_application_imports():
    tree = ast.parse((SCRIPTS / "pro_block_deals_study.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("app")
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("app") for a in node.names)


def test_load_deals_dedups_and_respects_range(tmp_path):
    (tmp_path / "b.csv").write_text(
        "Date ,Symbol ,Security Name ,Client Name ,Buy / Sell \n"
        "05-APR-2022,ABC,Abc Ltd,X,BUY\n"
        "05-APR-2022,ABC,Abc Ltd,Y,SELL\n"
        "30-JUN-2025,ABC,Abc Ltd,X,BUY\n"
        "01-JUL-2025,ABC,Abc Ltd,X,BUY\n"
        "01-JAN-2022,XYZ,Xyz Ltd,X,BUY\n",
        encoding="utf-8",
    )
    ev, meta = pb.load_deals(tmp_path, date(2022, 4, 1), date(2025, 6, 30))
    assert ev == {"ABC": [datetime(2022, 4, 5, 16, 0), datetime(2025, 6, 30, 16, 0)]}
    assert meta["deal_days"] == 2


def test_refuses_validation_period(tmp_path):
    args = ["--deals-dir", str(tmp_path), "--universe", str(tmp_path / "u.json"), "--data-dir", str(tmp_path)]
    assert pb.main([*args, "--to", "2025-07-01"]) == 2
