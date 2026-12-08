"""Phase 4 unit tests: cost-aware risk-to-cost gate, capital scaling, governance, and infra telemetry."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TradingControls
from app.services import build_info
from app.services.charges import SwingChargeSettings
from app.services.cost_gate import capital_scaling_matrix, evaluate_cost_gate
from app.services.data_quality import DATA_QUALITY_PREFIX
from app.services.infra_telemetry import (
    INFRA_HOST_PREFIX,
    INFRA_UPS_KEY,
    SCANNER_HEARTBEAT_KEY,
    SCANNER_TELEMETRY_KEY,
    SWING_HEARTBEAT_KEY,
    collect_host_snapshot,
    read_infrastructure_snapshot,
)
from app.services.paper_execution import PaperExecutionControls
from app.services.settings_catalog import SPECS_BY_KEY
from app.services.strategy_governance import EVIDENCE_BY_FAMILY, classify_governance_status


class _FakeAsyncRedis:
    """Minimal async Redis stub for read_infrastructure_snapshot unit tests."""

    def __init__(self, values: dict[str, str], hashes: dict[str, dict[str, str]] | None = None) -> None:
        self._values = values
        self._hashes = hashes or {}

    async def info(self, _section: str) -> dict[str, int]:
        return {"used_memory": 12 * 1024 * 1024, "maxmemory": 384 * 1024 * 1024}

    async def get(self, key: str) -> str | None:
        return self._values.get(key)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self._hashes.get(key, {}))

    async def scan_iter(self, match: str = "*", count: int = 100):  # noqa: ARG002
        prefix = match.rstrip("*")
        for key in list(self._values):
            if key.startswith(prefix):
                yield key


# --- Cost-Aware Minimum Risk-to-Cost Gate ------------------------------------


def test_cost_gate_disabled_when_zero() -> None:
    controls = PaperExecutionControls()
    est = evaluate_cost_gate(
        entry_price=Decimal("500"),
        quantity=100,
        risk_amount=Decimal("250"),
        execution_controls=controls,
        max_cost_to_risk_percent=0.0,
    )
    assert est.allowed is True
    assert est.reason is None
    assert est.trade_value == Decimal("50000.00")
    # 0.5% stop notional -> statutory + 4 bps slippage > 25% of ₹250 risk
    assert est.cost_to_risk_percent > Decimal("25.00")


def test_cost_gate_blocks_tight_stop_cost_trap_and_allows_wider_stop() -> None:
    controls = PaperExecutionControls()
    # Tight 0.5% stop on ₹50k capital (₹250 risk -> ₹50,000 notional): blocked at 12%
    tight = evaluate_cost_gate(
        entry_price=Decimal("1000"),
        quantity=50,
        risk_amount=Decimal("250"),
        execution_controls=controls,
        max_cost_to_risk_percent=12.0,
    )
    assert tight.allowed is False
    assert tight.reason is not None
    assert "Cost-to-risk gate" in tight.reason
    assert tight.cost_to_risk_percent > Decimal("25.00")

    # 1.5% stop (gap-fade-vwap-v1 floor) on ₹50k capital (₹250 risk -> ~₹16,667 notional): passes 12%
    wide = evaluate_cost_gate(
        entry_price=Decimal("1000"),
        quantity=16,
        risk_amount=Decimal("240"),
        execution_controls=controls,
        max_cost_to_risk_percent=12.0,
    )
    assert wide.allowed is True
    assert wide.reason is None
    assert wide.cost_to_risk_percent < Decimal("12.00")


def test_capital_scaling_shows_brokerage_cap_benefit_at_5l() -> None:
    matrix = capital_scaling_matrix(PaperExecutionControls(), SwingChargeSettings())
    intraday = matrix["intraday"]
    at_50k = next(r for r in intraday if r["capital"] == 50_000 and r["risk_percent"] == 0.50 and r["stop_percent"] == 0.8)
    at_5l = next(r for r in intraday if r["capital"] == 500_000 and r["risk_percent"] == 0.50 and r["stop_percent"] == 0.8)
    # ₹20/leg cap compresses cost/1R substantially at ₹5L vs ₹50k
    assert at_50k["passes_12pct_gate"] is False
    assert at_5l["passes_12pct_gate"] is True
    assert at_5l["cost_to_risk_percent"] < at_50k["cost_to_risk_percent"]

    # Swing delivery fixed charges (brokerage ₹40 + DP ₹20 + GST) crush ₹125 risk at ₹50k/0.25%
    swing_50k_025 = next(
        r for r in matrix["swing_delivery"] if r["capital"] == 50_000 and r["risk_percent"] == 0.25
    )
    assert swing_50k_025["cost_to_risk_percent"] > 50.0


def test_trading_controls_includes_cost_gate_and_catalog_spec() -> None:
    controls = TradingControls.model_validate(DEFAULT_TRADING_CONTROLS)
    assert controls.max_cost_to_risk_percent == 0.0
    assert "max_cost_to_risk_percent" in SPECS_BY_KEY
    assert SPECS_BY_KEY["max_cost_to_risk_percent"].unit == "PERCENT"


# --- Strategy Governance Classification --------------------------------------


def test_governance_classification_taxonomy() -> None:
    # Proven FAIL strategy switched OFF -> SUSPENDED
    status, val_req = classify_governance_status(
        runtime_mode="OFF",
        audit_classification="SUSPEND",
        study_verdict="FAIL",
        forward_closed_trades=12,
    )
    assert status == "SUSPENDED"
    assert val_req is False

    # CONSISTENT strategy running in PAPER with <100 forward trades -> PAPER ACTIVE + validation_required
    status, val_req = classify_governance_status(
        runtime_mode="PAPER",
        audit_classification="PAPER ONLY",
        study_verdict="CONSISTENT",
        forward_closed_trades=14,
    )
    assert status == "PAPER ACTIVE"
    assert val_req is True

    # Once >=100 forward trades gathered -> validation_required clears
    status, val_req = classify_governance_status(
        runtime_mode="PAPER",
        audit_classification="PAPER ONLY",
        study_verdict="CONSISTENT",
        forward_closed_trades=105,
    )
    assert status == "PAPER ACTIVE"
    assert val_req is False

    # Unproven / IMPROVE strategy in paper -> RESEARCH
    status, val_req = classify_governance_status(
        runtime_mode="PAPER",
        audit_classification="IMPROVE",
        study_verdict="FAIL",
        forward_closed_trades=1,
    )
    assert status == "RESEARCH"
    assert val_req is True

    # All 12 audited strategy families exist in the registry map
    for expected in (
        "orb-retest-v1",
        "vwap-pullback-v1",
        "ema-momentum-v1",
        "rs-pullback-v1",
        "cpr-breakout-v1",
        "sip-momentum-v1",
        "results-orb-v1",
        "gap-fade-vwap-v1",
        "swing-trend-pullback-v1",
        "swing-base-breakout-v1",
        "V1_MOM20",
        "V2_MOMLV20",
    ):
        assert expected in EVIDENCE_BY_FAMILY


# --- Infrastructure & UPS Telemetry ------------------------------------------


@pytest.mark.asyncio
async def test_infra_telemetry_graceful_when_empty() -> None:
    snap = collect_host_snapshot("nas", "Synology NAS · Core", commit="8ecbfde")
    assert snap["role"] == "nas"
    assert snap["cpu_count"] >= 1

    result = await read_infrastructure_snapshot(redis=None, session=None)
    assert result["ups"]["available"] is False
    assert result["scanner_telemetry"]["available"] is False
    assert result["data_quality"]["total"] == 0
    assert len(result["hosts"]) == 1


@pytest.mark.asyncio
async def test_infra_telemetry_aggregates_workers_dq_and_ups() -> None:
    now_iso = datetime.now(UTC).isoformat()
    fake_redis = _FakeAsyncRedis(
        values={
            f"{INFRA_HOST_PREFIX}compute-scanner": json.dumps(
                {
                    "role": "compute-scanner",
                    "label": "Proxmox VM 161 · Scanner",
                    "hostname": "sidra-compute",
                    "cpu_count": 4,
                    "load_1m": 0.15,
                    "mem_used_mb": 420.0,
                    "mem_total_mb": 4096.0,
                    "mem_used_percent": 10.3,
                    "commit": "8ecbfde",
                    "observed_at": now_iso,
                }
            ),
            SCANNER_HEARTBEAT_KEY: now_iso,
            SWING_HEARTBEAT_KEY: now_iso,
            SCANNER_TELEMETRY_KEY: json.dumps(
                {
                    "tracked_instruments": 200,
                    "candles_processed": 75000,
                    "synthetic_updates": 412,
                    "out_of_order_rebuilds": 0,
                    "avg_compute_ms": 0.19,
                    "max_compute_ms": 1.18,
                    "updated_at": now_iso,
                }
            ),
            f"{DATA_QUALITY_PREFIX}NSE_EQ|1": json.dumps(
                {
                    "state": "GOOD",
                    "allows_signals": True,
                    "no_trade_minutes": 4,
                    "missing_data_minutes": 0,
                    "synthetic_candles": 4,
                    "stale_feed_minutes": 0,
                    "invalid_candles": 0,
                }
            ),
            f"{DATA_QUALITY_PREFIX}NSE_EQ|2": json.dumps(
                {
                    "state": "DEGRADED",
                    "allows_signals": True,
                    "no_trade_minutes": 2,
                    "missing_data_minutes": 1,
                    "synthetic_candles": 2,
                    "stale_feed_minutes": 1,
                    "invalid_candles": 0,
                }
            ),
            INFRA_UPS_KEY: json.dumps(
                {
                    "ups_status": "OL",
                    "battery_charge": 100,
                    "ups_load": 13,
                    "battery_runtime_s": 320,
                    "proxmox_nut_connected": True,
                    "target_online": True,
                    "wake_pending": False,
                    "observed_at": now_iso,
                }
            ),
        },
        hashes={"firstock:connection_state": {"status": "CONNECTED", "detail": "Upstox V3 connected"}},
    )
    result = await read_infrastructure_snapshot(redis=fake_redis, session=None)  # type: ignore[arg-type]
    assert len(result["hosts"]) == 2
    assert result["scanner_telemetry"]["available"] is True
    assert result["scanner_telemetry"]["avg_compute_ms"] == 0.19
    assert result["data_quality"]["total"] == 2
    assert result["data_quality"]["good"] == 1
    assert result["data_quality"]["degraded"] == 1
    assert result["data_quality"]["no_trade_minutes"] == 6
    assert result["data_quality"]["synthetic_candles"] == 6
    assert result["data_quality"]["missing_data_minutes"] == 1
    assert result["ups"]["available"] is True
    assert result["ups"]["battery_charge"] == 100
    assert result["ups"]["proxmox_nut_connected"] is True


# --- Verify-Deployment Remote Workers Flag -----------------------------------


def test_verify_deployment_accepts_remote_offloaded_workers() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "verify_deployment.py"
    spec = importlib.util.spec_from_file_location("verify_deployment_p4_test", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    commit = "a" * 40
    source = "b" * 64
    answers = {
        "api": json.dumps({"commit": commit, "source_fingerprint": source}),
        "web": json.dumps({"commit": commit}),
        "scanner-worker": None,
        "swing-worker": None,
        "research-worker": None,
    }
    verdict = module.evaluate(
        commit,
        source,
        lambda svc, _cmd: answers.get(svc),
        build_info,
        optional_services=("research-worker", "scanner-worker", "swing-worker"),
    )
    assert verdict.state == module.OK
