"""Phase 6 Quantitative Research Engine tests (Parquet/DuckDB, CPCV/PBO, PIT/CA, Studies).

Pure isolated tests (temp directories only, zero operational Postgres writes, zero external
network calls, zero broker credentials).
"""

from __future__ import annotations

import csv
import gzip
import importlib.util
import json
import math
import random
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import research_statistics as rstats
from app.services.research_corporate_actions import (
    DailyBhavBar,
    build_point_in_time_universe,
    detect_corporate_actions,
    validate_pit_and_corporate_actions,
)
from app.services.research_parquet import (
    DuckDBResearchEngine,
    benchmark_csv_vs_parquet,
    convert_bhavcopy_to_parquet,
    convert_minute_dataset_to_parquet,
    list_parquet_datasets,
    verify_parquet_manifest,
)

# ---------------------------------------------------------------------------
# 1. Versioned Apache Parquet Lake & DuckDB Engine
# ---------------------------------------------------------------------------


def _write_gz_csv(path: Path, header: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


# The Parquet lake runs on the research VM, whose image installs the ``research``
# extra (pyarrow, duckdb). The NAS API image does not, and should not carry
# ~100 MB of libraries it never uses, so these two tests skip there instead of
# failing ``scripts/run-tests.sh``. CI installs the extra and still runs them.
requires_parquet = pytest.mark.skipif(
    importlib.util.find_spec("pyarrow") is None or importlib.util.find_spec("duckdb") is None,
    reason="needs the research extra (pyarrow, duckdb); installed on the research VM and in CI",
)


@requires_parquet
def test_parquet_minute_conversion_manifest_tamper_and_duckdb_benchmark(tmp_path: Path):
    src = tmp_path / "research_data" / "mini-1m"
    pq_root = tmp_path / "parquet"

    # Two instruments across two months, including a duplicate timestamp that must be dropped
    rows_jan = [
        ["2024-01-02T09:15:00+05:30", "100.0", "101.5", "99.5", "101.0", "5000"],
        ["2024-01-02T09:15:00+05:30", "100.0", "101.5", "99.5", "101.0", "5000"],  # duplicate
        ["2024-01-02T09:16:00+05:30", "101.0", "102.0", "100.5", "101.8", "4200"],
        ["2024-01-03T09:15:00+05:30", "102.0", "103.0", "101.5", "102.5", "6100"],
    ]
    rows_feb = [
        ["2024-02-01T09:15:00+05:30", "105.0", "106.0", "104.5", "105.5", "7000"],
    ]
    _write_gz_csv(
        src / "NSE_EQ_INE002A01018" / "2024-01.csv.gz",
        ["at", "open", "high", "low", "close", "volume"],
        rows_jan,
    )
    _write_gz_csv(
        src / "NSE_EQ_INE002A01018" / "2024-02.csv.gz",
        ["at", "open", "high", "low", "close", "volume"],
        rows_feb,
    )
    _write_gz_csv(
        src / "NSE_INDEX_Nifty_50" / "2024-01.csv.gz",
        ["at", "open", "high", "low", "close", "volume"],
        [
            ["2024-01-02T09:15:00+05:30", "21700.0", "21750.0", "21680.0", "21720.0", "0"],
            ["2024-01-02T15:29:00+05:30", "21740.0", "21760.0", "21710.0", "21755.0", "0"],
        ],
    )

    manifest = convert_minute_dataset_to_parquet("mini-1m", src, pq_root)
    assert manifest["row_count"] == 6  # duplicate dropped cleanly
    assert manifest["instrument_count"] == 2
    assert manifest["min_date"] == "2024-01-02"
    assert manifest["max_date"] == "2024-02-01"
    assert len(manifest["dataset_sha256"]) == 64

    # Manifest verification passes cleanly
    check = verify_parquet_manifest(pq_root / "mini-1m")
    assert check["valid"] is True
    assert check["checked_files"] == 2

    listed = list_parquet_datasets(pq_root)
    assert len(listed) == 1 and listed[0]["dataset_name"] == "mini-1m"

    # DuckDB read-only query + daily aggregation
    with DuckDBResearchEngine(pq_root) as engine:
        bars = engine.query_bars("mini-1m", ["NSE_EQ|INE002A01018"], date(2024, 1, 1), date(2024, 1, 31))
        assert len(bars) == 3
        daily = engine.query_daily_from_minute("mini-1m", "NSE_INDEX|Nifty 50", date(2024, 1, 1), date(2024, 1, 31))
        assert len(daily) == 1
        assert daily[0][0] == "2024-01-02"
        assert daily[0][1] == pytest.approx(21700.0)
        assert daily[0][4] == pytest.approx(21755.0)

    # Benchmark compares CSV vs DuckDB/Parquet with exact row parity
    bench = benchmark_csv_vs_parquet(
        src, pq_root, "mini-1m", ["NSE_EQ|INE002A01018", "NSE_INDEX|Nifty 50"], date(2024, 1, 1), date(2024, 2, 28)
    )
    assert bench.rows_match is True
    assert bench.parquet_rows == 6

    # Tampering with a Parquet file must fail SHA-256 verification
    part = pq_root / "mini-1m" / "year=2024" / "month=02" / "bars.parquet"
    part.write_bytes(part.read_bytes() + b"corrupt")
    tampered = verify_parquet_manifest(pq_root / "mini-1m")
    assert tampered["valid"] is False
    assert any(m.startswith("sha_mismatch:") for m in tampered["mismatches"])


@requires_parquet
def test_bhavcopy_parquet_and_duckdb_pit_top_universe(tmp_path: Path):
    bhav_dir = tmp_path / "bhavcopy"
    pq_root = tmp_path / "parquet"
    header = ["symbol", "series", "isin", "open", "high", "low", "close", "prevclose", "value"]

    base = date(2024, 1, 1)
    for d_off in range(10):
        day = base + timedelta(days=d_off)
        _write_gz_csv(
            bhav_dir / f"{day.isoformat()}.csv.gz",
            header,
            [
                ["BIGCAP", "EQ", "INE001A01001", "500", "510", "495", "505", "500", "500000000"],
                ["MIDCAP", "EQ", "INE002A01002", "120", "125", "118", "122", "120", "150000000"],
                ["PENNY", "EQ", "INE003A01003", "15", "16", "14", "15", "15", "900000000"],  # below Rs 50
            ],
        )

    manifest = convert_bhavcopy_to_parquet(bhav_dir, pq_root)
    assert manifest["row_count"] == 30
    assert verify_parquet_manifest(pq_root / "nse-bhavcopy-daily")["valid"] is True

    with DuckDBResearchEngine(pq_root) as engine:
        top = engine.query_pit_top_universe(date(2024, 1, 10), top_n=5, lookback_sessions=10, min_price=50.0, min_sessions=5)
        assert [row[1] for row in top] == ["BIGCAP", "MIDCAP"]


# ---------------------------------------------------------------------------
# 2. CPCV, PBO, Circular Moving-Block Bootstrap, Monte Carlo, Multi-Regime
# ---------------------------------------------------------------------------


def test_cpcv_splits_respect_purge_and_embargo():
    splits = rstats.cpcv_splits(8, 2, purge_groups=1, embargo_groups=1)
    assert len(splits) == math.comb(8, 2)  # 28 combinations
    for train_blocks, test_blocks in splits:
        train_set = set(train_blocks)
        test_set = set(test_blocks)
        assert train_set.isdisjoint(test_set)
        for t in test_set:
            assert (t - 1) not in train_set  # purged
            assert (t + 1) not in train_set  # embargoed


def test_cpcv_pbo_distinguishes_true_skill_from_overfitted_noise():
    # True skill matrix: variant 0 genuinely positive in every block; others zero/negative
    rng = random.Random(42)
    skill_matrix = []
    for v in range(6):
        mu = 0.65 if v == 0 else -0.15
        blocks = [[mu + rng.gauss(0, 0.35) for _ in range(25)] for _ in range(8)]
        skill_matrix.append(blocks)
    skill_res = rstats.combinatorial_purged_cv(skill_matrix, n_test_groups=2, embargo_groups=1)
    assert skill_res["available"] is True
    assert skill_res["n_splits"] == 28
    assert skill_res["pbo"] <= 0.10
    assert skill_res["overfit_risk"] == "LOW"

    # Pure random noise across 12 variants -> high overfitting probability
    rng2 = random.Random(99)
    noise_matrix = [[[rng2.gauss(0.0, 1.0) for _ in range(20)] for _ in range(8)] for _ in range(12)]
    noise_res = rstats.combinatorial_purged_cv(noise_matrix, n_test_groups=2, embargo_groups=1)
    assert noise_res["available"] is True
    assert noise_res["pbo"] >= 0.35


def test_block_bootstrap_monte_carlo_and_multi_regime():
    # Deterministic reproducible circular block bootstrap
    vals = [0.8, -0.5, 1.2, -0.4, 0.9, 0.6, -0.8, 1.4, 0.3, -0.2] * 8
    ci1 = rstats.block_bootstrap_interval(vals, block_size=4, resamples=500, seed=1234)
    ci2 = rstats.block_bootstrap_interval(vals, block_size=4, resamples=500, seed=1234)
    assert ci1 == ci2
    assert ci1["low"] < ci1["high"]

    # Monte Carlo risk-tier scaling: 0.50% risk must have strictly larger % DD than 0.25% risk
    tiers = rstats.capital_risk_sizing_comparison(vals, risk_levels=(0.25, 0.50), simulations=500, seed=1234)
    dd_25 = tiers["risk_0.25pct"]["p95_max_dd_pct"]
    dd_50 = tiers["risk_0.50pct"]["p95_max_dd_pct"]
    assert dd_50 > dd_25 > 0

    # Multi-regime classifier & breakdown
    start = date(2023, 1, 1)
    bench = [(start + timedelta(days=i), 18000.0 + i * 10.0, 18005.0 + i * 10.0) for i in range(220)]
    breadth = {d: 0.70 for d, _, _ in bench}
    regimes = rstats.classify_daily_market_regimes(bench, breadth_above_sma200=breadth)
    last_day = bench[-1][0]
    assert regimes[last_day]["trend"] == "BULL_TREND"
    assert regimes[last_day]["breadth"] == "STRONG_BREADTH"

    sample_trades = [
        SimpleNamespace(session_date=bench[210][0], realized_r=1.2),
        SimpleNamespace(session_date=bench[215][0], realized_r=-0.5),
    ]
    breakdown = rstats.multi_regime_breakdown(sample_trades, regimes)
    assert breakdown["trend"]["BULL_TREND"]["trades"] == 2
    assert breakdown["direction"]["UP"]["trades"] == 2


# ---------------------------------------------------------------------------
# 3. Automated Corporate-Actions & Point-in-Time Constituent Validation
# ---------------------------------------------------------------------------


def test_corporate_actions_detector_and_pit_survivorship_validator():
    bars: list[DailyBhavBar] = []
    d0 = date(2024, 1, 1)
    # 5 days pre-split at ~1000, then 2:1 split on day 5 (NSE adjusts prevclose to 500), plus rename on day 7
    for i in range(10):
        day = d0 + timedelta(days=i)
        sym = "OLDNAME" if i < 7 else "NEWNAME"
        if i < 5:
            bars.append(DailyBhavBar(day, sym, "INE999A01001", 1000.0, 1010.0, 990.0, 1000.0, 1000.0, 2e8))
        elif i == 5:
            # 2:1 split ex-date: NSE prevclose drops from 1000 -> 500
            bars.append(DailyBhavBar(day, sym, "INE999A01001", 502.0, 510.0, 498.0, 505.0, 500.0, 2e8))
        else:
            prev_c = 505.0 if i == 6 else 510.0
            bars.append(DailyBhavBar(day, sym, "INE999A01001", 505.0, 515.0, 500.0, 510.0, prev_c, 2e8))

    # Add a delisted stock that disappears after day 6 (must still appear in PIT before day 6!)
    delisted = [
        DailyBhavBar(d0 + timedelta(days=i), "DELISTEDCO", "INE888A01002", 200.0, 205.0, 195.0, 200.0, 200.0, 4e8)
        for i in range(6)
    ]

    bars_by_isin = {"INE999A01001": bars, "INE888A01002": delisted}
    actions, renames, mults = detect_corporate_actions(bars_by_isin)
    assert len(actions) == 1
    assert actions[0].classification == "SPLIT_2_FOR_1_OR_BONUS_1_FOR_1"
    assert actions[0].confidence == "EXACT_EXCHANGE_PREVCLOSE"
    assert actions[0].price_factor == pytest.approx(2.0)

    # Back-adjusted pre-split close matches post-split scale (1000 * 0.5 == 500)
    assert bars[4].close * mults["INE999A01001"][4] == pytest.approx(500.0)
    assert bars[5].close * mults["INE999A01001"][5] == pytest.approx(505.0)

    # Rename tracked cleanly
    assert len(renames) == 1
    assert (renames[0].old_symbol, renames[0].new_symbol) == ("OLDNAME", "NEWNAME")

    # PIT universe includes DELISTEDCO before delisting and flags survivorship gap vs static list
    pit = build_point_in_time_universe(bars_by_isin, top_n=2, lookback_sessions=3, min_price=50.0, min_history_sessions=3)
    assert date(2024, 1, 5) in pit
    pit_syms_day5 = [sym for _isin, sym, _v, _r in pit[date(2024, 1, 5)]]
    assert "DELISTEDCO" in pit_syms_day5

    audit = validate_pit_and_corporate_actions(pit, static_symbols={"NEWNAME"}, detected_actions=actions, renames=renames)
    assert audit["survivorship_audit"]["pit_only_symbols_count"] >= 1
    assert audit["corporate_actions_audit"]["missing_exact_actions_from_db"] == 1


# ---------------------------------------------------------------------------
# 4. Study Simulator Invariants (Overnight Gap-Through Stop & Delivery Costs)
# ---------------------------------------------------------------------------


def test_swing_simulator_models_overnight_gap_through_stop_and_delivery_fees():
    import sys

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import phase6_studies as p6

    d0 = date(2024, 6, 1)
    raw_bars = []
    # Build 35 quiet days at 100, signal on idx 30, entry idx 31 open=100, then idx 32 gaps down to 85 (below 95 stop!)
    for i in range(35):
        day = d0 + timedelta(days=i)
        if i == 32:
            raw_bars.append(DailyBhavBar(day, "TESTCO", "INE000T01001", 85.0, 88.0, 84.0, 86.0, 100.0, 2e8))
        else:
            raw_bars.append(DailyBhavBar(day, "TESTCO", "INE000T01001", 100.0, 101.0, 99.0, 100.0, 100.0, 2e8))

    series_map = p6.build_adjusted_series({"INE000T01001": raw_bars}, {"INE000T01001": [1.0] * 35})
    trade = p6.simulate_long_swing_trade(
        series_map["INE000T01001"],
        30,
        stop_pct=0.05,
        target_rr=2.5,
        max_hold_days=5,
        capital=500_000.0,
    )
    assert trade is not None
    assert trade.exit_reason == "STOP_GAP_OPEN"
    assert trade.gap_through_stop is True
    assert trade.exit_price < 86.0  # filled at gap-down open, NOT optimistic 95 stop!
    assert float(trade.realized_r) < -2.5  # >2.5R loss due to overnight gap + fees
    assert float(trade.fees_total) > 60.0  # brokerage + STT + DP + GST included


def test_study_c_review_keeps_gap_fade_forward_untouched(tmp_path: Path):
    import sys

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import phase6_studies as p6

    fwd = tmp_path / "forward" / "gap-fade"
    fwd.mkdir(parents=True)
    (fwd / "done.txt").write_text("2026-12-04\n", encoding="utf-8")
    (fwd / "ledger.csv").write_text("day,variant,symbol,net_r\n", encoding="utf-8")
    review = p6.run_study_c_gap_fade_review(tmp_path)
    assert review["holdout_reoptimized"] is False
    assert review["live_orders"] is False
    assert review["gap_fade_forward_py_untouched"] is True
    assert review["evening_forward_desk"]["closed_trades"] == 0
    assert json.dumps(review)  # JSON-serializable
