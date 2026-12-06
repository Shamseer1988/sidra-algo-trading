"""The pre-registered rules of the regime filter study (docs/research/regime-filter-prereg-2026-12-06.md)."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "regime_filter_study.py"
spec = importlib.util.spec_from_file_location("regime_filter_study", SCRIPT)
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


def period(off: float, on: float, on_15: float, n_on: int, n_off: int | None = None) -> dict:
    return {"off": [off] * (n_off or n_on * 2), "on": [on] * n_on, "on_15": [on_15] * n_on}


def years(on_wins: int, losses: int = 0) -> dict:
    rows = {}
    for index in range(on_wins):
        rows[2022 + index] = {"off": [-0.1] * 20, "on": [0.1] * 12}
    for index in range(losses):
        rows[2022 + on_wins + index] = {"off": [0.2] * 20, "on": [-0.1] * 12}
    return rows


def run(discovery, confirmation, by_year):
    return study.verdict({"discovery": discovery, "confirmation": confirmation}, by_year)


def test_the_thresholds_are_the_pre_registered_ones():
    assert study.MIN_TRADES == {"discovery": 100, "confirmation": 30}
    assert study.MIN_LIFT_R == 0.05
    assert (study.YEAR_MIN_TRADES, study.MIN_YEARS) == (10, 3)
    assert len(study.STRATEGIES) == 7
    assert {"vwap-pullback-default", "ema-momentum-default"} <= set(study.STRATEGIES)


def test_all_four_rules_pass():
    outcome, notes = run(period(-0.05, 0.10, 0.02, 120), period(-0.02, 0.08, 0.01, 40), years(4, 1))
    assert outcome == "PASS" and len(notes) == 4


def test_cutting_losses_without_turning_a_profit_is_less_loss_only():
    outcome, _ = run(period(-0.20, -0.05, -0.08, 120), period(-0.15, -0.05, -0.07, 40), years(5))
    assert outcome == "LESS LOSS ONLY"


@pytest.mark.parametrize("n_discovery,n_confirmation", [(99, 40), (120, 29)])
def test_too_few_trades_draws_no_conclusion(n_discovery, n_confirmation):
    outcome, _ = run(period(-0.05, 0.2, 0.1, n_discovery), period(-0.05, 0.2, 0.1, n_confirmation), years(5))
    assert outcome == "TOO FEW TRADES"


def test_a_lift_in_one_period_only_fails():
    outcome, _ = run(period(-0.05, 0.10, 0.05, 120), period(0.05, 0.08, 0.03, 40), years(5))
    assert outcome == "FAIL"


def test_two_losing_years_fail_consistency():
    outcome, notes = run(period(-0.05, 0.10, 0.05, 120), period(-0.05, 0.10, 0.05, 40), years(3, 2))
    assert outcome == "FAIL" and notes[3].endswith("-> NO")


def test_fewer_than_three_counted_years_fail_consistency():
    outcome, _ = run(period(-0.05, 0.10, 0.05, 120), period(-0.05, 0.10, 0.05, 40), years(2))
    assert outcome == "FAIL"


def test_net_r_charges_scale():
    assert study.net_r(100, 20, 200, 1.0) == pytest.approx(0.4)
    assert study.net_r(100, 20, 200, 1.5) == pytest.approx(0.35)
