"""Unified Strategy Governance, Research Evidence & Paper/Live Comparison model.

Implements Part 4, Part 5, Part 12, and Part 13 honesty guarantees:
- Strictly separates Backtest Selection, Sealed Holdout, Forward Paper, and
  Actual Live performance — never blending simulated and real-money P&L.
- Excludes voided corporate-action split artifacts (``exit_reason == 'corporate action'``)
  from swing paper net P&L while reporting them explicitly.
- Classifies every strategy from actual runtime state and pre-registered
  research verdicts using the Part 13 status taxonomy:
  ``LIVE DISABLED``, ``PAPER ACTIVE``, ``RESEARCH``, ``SUSPENDED``,
  ``VALIDATION REQUIRED``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls, _stored_strategies
from app.core.config import Settings
from app.db.models import ApplicationSetting, PortfolioBook, PortfolioRun, SwingPaperPosition
from app.services import portfolio_desk, portfolio_runner, research_studies, swing_paper, trade_history
from app.services.charges import intraday_charges, swing_charges
from app.services.cost_gate import capital_scaling_matrix
from app.services.desks import INTRADAY_DESK, desk_allows_live

FORWARD_VALIDATION_TRADES = 100
HISTORY_EPOCH = date(2025, 1, 1)


@dataclass(frozen=True)
class StrategyEvidenceMeta:
    """Canonical mapping from strategy family to its pre-registered study record."""

    study_id: str | None
    audit_classification: str  # RETAIN | PAPER ONLY | IMPROVE | SUSPEND | RETIRE | RESEARCH REQUIRED
    selection_summary: str
    holdout_summary: str
    rationale: str


EVIDENCE_BY_FAMILY: dict[str, StrategyEvidenceMeta] = {
    "orb-retest-v1": StrategyEvidenceMeta(
        study_id="other-intraday-6m-2026-11-18",
        audit_classification="RETIRE",
        selection_summary="FAIL: -₹50/trade (905 trades), walk-forward -0.096R (DSR 0)",
        holdout_summary="Sealed FAIL",
        rationale="Gross-negative across 905-trade backtest, paper, and actual live sessions.",
    ),
    "vwap-pullback-v1": StrategyEvidenceMeta(
        study_id="other-intraday-6m-2026-11-18",
        audit_classification="SUSPEND",
        selection_summary="FAIL: -₹38/trade (6m study; IS -₹13.9k, OOS +₹3.5k on 118 trades)",
        holdout_summary="None",
        rationale="Gross-negative in actual live trading and FAIL in 6-month sweep.",
    ),
    "ema-momentum-v1": StrategyEvidenceMeta(
        study_id="other-intraday-6m-2026-11-18",
        audit_classification="SUSPEND",
        selection_summary="FAIL: -₹50/trade (200 trades), walk-forward -0.067R",
        holdout_summary="Sealed FAIL",
        rationale="Backtest FAIL; actual live charges averaged ₹32.51/trade (~0.13R drag).",
    ),
    "rs-pullback-v1": StrategyEvidenceMeta(
        study_id="watchlist-swap-2026-11-17",
        audit_classification="SUSPEND",
        selection_summary="FAIL: -₹42/trade (2,389 trades); setup study -0.124R",
        holdout_summary="Sealed FAIL",
        rationale="Marginal gross edge (+₹8.37/trade live) wiped out by ~₹24.47/trade intraday charges.",
    ),
    "cpr-breakout-v1": StrategyEvidenceMeta(
        study_id="cpr-breakout-2026-11-18",
        audit_classification="SUSPEND",
        selection_summary="FAIL: -₹42 to -₹87/trade (0.5% stop pushes charges to ~0.26R)",
        holdout_summary="None",
        rationale="Tight 0.5% stop inflates notional and cost drag (~₹52.6/trade in paper).",
    ),
    "sip-momentum-v1": StrategyEvidenceMeta(
        study_id="edge-scan-2026-12-01",
        audit_classification="RESEARCH REQUIRED",
        selection_summary="Unproven: positive Nov 27 replay, 5m scan inconclusive (-0.87R)",
        holdout_summary="Sealed (unused)",
        rationale="Requires 1m Parquet/DuckDB + CPCV validation before active deployment.",
    ),
    "results-orb-v1": StrategyEvidenceMeta(
        study_id="results-day-orb-2026-12-01",
        audit_classification="PAPER ONLY",
        selection_summary="897 trades: +0.061R net (CI crossed 0)",
        holdout_summary="CONSISTENT (592 tr): +0.008R [-0.056, +0.073], +0.075R over normal days",
        rationale="Catalyst edge confirmed over normal days; net near breakeven. Collect >=100 paper trades.",
    ),
    "gap-fade-vwap-v1": StrategyEvidenceMeta(
        study_id="gap-fade-vwap-2026-12-07",
        audit_classification="PAPER ONLY",
        selection_summary="1,315 trades: +0.0746R net (t=3.04, 99% CI [+0.011, +0.135], DSR 0.968)",
        holdout_summary="CONSISTENT (740 tr): +0.0087R net (gross +0.0663R, cost 0.0576R, beat random by +0.0265R)",
        rationale="CONSISTENT - PAPER ONLY. Baseline frozen; do not tune on sealed holdout. Needs >=100 paper trades.",
    ),
    "gap-fade-5m-v1": StrategyEvidenceMeta(
        study_id="gap-fade-5m-2026-12-16",
        audit_classification="PAPER ONLY",
        selection_summary="904 trades Jan 2023 - May 2026: +0.062R net (CI +0.017 to +0.106); +0.011R at 8 bps",
        holdout_summary="Jun-Nov 2026 not yet opened",
        rationale="Passed its selection test only. Forward paper trades before anything else.",
    ),
    "swing-trend-pullback-v1": StrategyEvidenceMeta(
        study_id="trend-swing-2026-12-03",
        audit_classification="IMPROVE",
        selection_summary="2y NAS OOS: 40 trades, -₹33/trade after charges (+₹87 gross); trend-swing DD -52%/-56%",
        holdout_summary="Sealed FAIL",
        rationale="Gross edge exists before delivery costs; candidate for Phase 6 RS Swing 2-10 pre-registered study.",
    ),
    "swing-base-breakout-v1": StrategyEvidenceMeta(
        study_id="nifty200-swing-2026-11-29",
        audit_classification="SUSPEND",
        selection_summary="FAIL: 3 OOS trades (-₹354/trade); NIFTY 200 breakout did not beat random long",
        holdout_summary="Sealed FAIL",
        rationale="No statistical edge over random long entries in NIFTY 200 studies.",
    ),
    "V1_MOM20": StrategyEvidenceMeta(
        study_id="portfolio-desk-2026-12-02",
        audit_classification="RETAIN",
        selection_summary="2010-25: 16.64% true after-tax CAGR (18.6% SIP XIRR) vs 10.81% NIFTY (-40.2% max DD)",
        holdout_summary="CONSISTENT (17m val): +21.5% SIP vs +1.3% NIFTY; superseded by V3_SHARPE_MOM20",
        rationale="Baseline validated desk; V3_SHARPE_MOM20 improves CAGR +1.93%/yr and cuts max DD by 9%.",
    ),
    "V2_MOMLV20": StrategyEvidenceMeta(
        study_id="alpha-campaign-19y-2026-12-08",
        audit_classification="RETAIN",
        selection_summary="19y survivorship-free (2010-25): 16.81% after-tax CAGR (+6.00%), Sharpe 1.07, MaxDD -23.7%, DSR 0.995, Rs 50k 14.51%",
        holdout_summary="PASS (17m sealed): +7.66% (+5.35% CAGR) vs +1.78% NIFTY, MaxDD -14.5%",
        rationale="Highest-Sharpe, low-drawdown companion validated across 15.5y selection + sealed holdout. Paper active.",
    ),
    "V3_SHARPE_MOM20": StrategyEvidenceMeta(
        study_id="alpha-campaign-19y-2026-12-08",
        audit_classification="RETAIN",
        selection_summary="19y survivorship-free (2010-25): 18.57% after-tax CAGR (+7.76%), Sharpe 0.88, MaxDD -31.2%, DSR 0.976, CPCV PBO 0.289, 3/3 5y eras",
        holdout_summary="PASS (17m sealed): +41.47% (27.75% CAGR) vs +1.78% NIFTY, Sharpe 1.29, MaxDD -13.1%, Rs 50k +27.92%",
        rationale="Flagship validated volatility-adjusted momentum desk (max 4/sector); statistically significant excess CI in both selection and holdout.",
    ),
    "V4_COMPACT_MOMLV12": StrategyEvidenceMeta(
        study_id="alpha-campaign-19y-2026-12-08",
        audit_classification="RETAIN",
        selection_summary="19y survivorship-free (2010-25): 15.27% after-tax CAGR (Rs 50k 14.58%, 0.69% fee drag), Sharpe 1.02, MaxDD -23.7%, DSR 0.993",
        holdout_summary="PASS (17m sealed): +7.23% (+5.05% CAGR) vs +1.78% NIFTY, lowest MaxDD -11.8%",
        rationale="Retail small-capital (Rs 50k-2L) concentrated low-drawdown desk (12 stocks, max 2/sector). Paper active.",
    ),
}


def classify_governance_status(
    *,
    runtime_mode: str,
    audit_classification: str,
    study_verdict: str | None,
    forward_closed_trades: int,
) -> tuple[str, bool]:
    """Return (Part 13 primary status badge, validation_required flag).

    Primary badge is one of: ``PAPER ACTIVE``, ``RESEARCH``, ``SUSPENDED``,
    ``VALIDATION REQUIRED``. ``LIVE DISABLED`` is tracked explicitly alongside
    every strategy whenever live execution is off.
    """
    validation_required = forward_closed_trades < FORWARD_VALIDATION_TRADES
    mode = runtime_mode.upper()

    if audit_classification in {"SUSPEND", "RETIRE"} and mode == "OFF":
        return "SUSPENDED", False
    if audit_classification in {"SUSPEND", "RETIRE"} and mode != "OFF":
        return "VALIDATION REQUIRED", True
    if mode == "OFF":
        return "RESEARCH", validation_required
    if study_verdict in {"PASS", "CONSISTENT", "PROMISING"} or audit_classification in {"RETAIN", "PAPER ONLY"}:
        return "PAPER ACTIVE", validation_required
    return "RESEARCH", validation_required


def _empty_ledger() -> dict[str, Any]:
    return {
        "trades": 0,
        "closed_trades": 0,
        "open_trades": 0,
        "wins": 0,
        "losses": 0,
        "win_rate_percent": None,
        "gross_pnl": 0.0,
        "charges": 0.0,
        "net_pnl": 0.0,
        "average_r": None,
        "voided_trades": 0,
    }


def _summary_to_ledger(row: trade_history.StrategySummary | None) -> dict[str, Any]:
    if row is None:
        return _empty_ledger()
    closed = row.wins + row.losses + row.scratches
    return {
        "trades": row.trades,
        "closed_trades": closed,
        "open_trades": row.open_trades,
        "wins": row.wins,
        "losses": row.losses,
        "win_rate_percent": float(row.win_rate_percent) if row.win_rate_percent is not None else None,
        "gross_pnl": float(row.gross_pnl),
        "charges": float(row.charges),
        "net_pnl": float(row.net_pnl),
        "average_r": float(row.average_r) if row.average_r is not None else None,
        "voided_trades": 0,
    }


async def build_strategy_governance(session: AsyncSession, settings: Settings) -> dict[str, Any]:
    """Assemble full strategy governance, evidence comparison, and capital-scaling matrix."""
    studies_by_id = {study.id: study for study in research_studies.registry()}

    tc_row = await session.get(ApplicationSetting, TRADING_KEY)
    controls = TradingControls.model_validate(tc_row.value if tc_row else DEFAULT_TRADING_CONTROLS)
    intraday_exec = await intraday_charges(session)
    swing_exec = await swing_charges(session)

    live_locked_off = (
        settings.application_mode != "LIVE"
        or not settings.live_trading_enabled
        or controls.execution_approval_mode == "DISABLED"
    )

    # 1. Load canonical intraday live vs. paper records from trade_history (never blended!)
    today = datetime.now(UTC).date()
    records = await trade_history.load_trades(session, HISTORY_EPOCH, today, execution_mode="ALL")
    by_family_mode: dict[tuple[str, str], trade_history.StrategySummary] = {
        (row.strategy, row.execution_mode): row for row in trade_history.summarise_strategies(records)
    }

    # 2. Load intraday strategy configurations
    stored_intraday = await _stored_strategies(session)
    entries: list[dict[str, Any]] = []

    for item in stored_intraday.values():
        family = item.strategy_type
        meta = EVIDENCE_BY_FAMILY.get(family)
        study = studies_by_id.get(meta.study_id) if meta and meta.study_id else None
        runtime_mode = "OFF" if not item.enabled else ("LIVE" if item.live_orders else "PAPER")
        paper_ledger = _summary_to_ledger(by_family_mode.get((family, "PAPER")))
        live_ledger = _summary_to_ledger(by_family_mode.get((family, "LIVE")))
        audit_cls = meta.audit_classification if meta else "RESEARCH REQUIRED"
        gov_status, val_req = classify_governance_status(
            runtime_mode=runtime_mode,
            audit_classification=audit_cls,
            study_verdict=study.verdict if study else None,
            forward_closed_trades=paper_ledger["closed_trades"],
        )
        entries.append(
            {
                "id": item.id,
                "name": item.name,
                "family": family,
                "desk": "intraday",
                "runtime_mode": runtime_mode,
                "live_status": "LIVE DISABLED"
                if (live_locked_off or not item.live_orders or not desk_allows_live(controls, INTRADAY_DESK))
                else "LIVE ENABLED",
                "governance_status": gov_status,
                "validation_required": val_req,
                "audit_classification": audit_cls,
                "study_id": study.id if study else (meta.study_id if meta else None),
                "study_verdict": study.verdict if study else None,
                "holdout_status": study.holdout if study else "none",
                "selection_summary": meta.selection_summary if meta else "No registered study yet.",
                "holdout_summary": meta.holdout_summary if meta else "None",
                "rationale": meta.rationale if meta else "Unclassified strategy configuration.",
                "forward_paper": paper_ledger,
                "actual_live": live_ledger,
                "forward_target_trades": FORWARD_VALIDATION_TRADES,
            }
        )

    # 3. Load swing strategies and aggregate swing_paper_positions (excluding voided corporate actions!)
    swing_modes = await swing_paper.swing_modes(session)
    swing_rows = list((await session.scalars(select(SwingPaperPosition))).all())
    swing_by_family: dict[str, list[SwingPaperPosition]] = {}
    for row in swing_rows:
        swing_by_family.setdefault(row.strategy_version, []).append(row)

    for family, mode in swing_modes.items():
        meta = EVIDENCE_BY_FAMILY.get(family)
        study = studies_by_id.get(meta.study_id) if meta and meta.study_id else None
        rows = swing_by_family.get(family, [])
        paper_ledger = _empty_ledger()
        r_multiples: list[Decimal] = []
        for pos in rows:
            if pos.status == swing_paper.OPEN:
                paper_ledger["open_trades"] += 1
                paper_ledger["trades"] += 1
            elif pos.status == swing_paper.CLOSED:
                if (pos.exit_reason or "").strip().lower() == swing_paper.VOID_REASON:
                    paper_ledger["voided_trades"] += 1
                    continue
                paper_ledger["trades"] += 1
                paper_ledger["closed_trades"] += 1
                gross = Decimal(str(pos.gross_pnl or 0))
                chg = Decimal(str(pos.charges or 0))
                net = Decimal(str(pos.net_pnl or 0))
                paper_ledger["gross_pnl"] += float(gross)
                paper_ledger["charges"] += float(chg)
                paper_ledger["net_pnl"] += float(net)
                if net > 0:
                    paper_ledger["wins"] += 1
                elif net < 0:
                    paper_ledger["losses"] += 1
                risk = Decimal(str(pos.risk_amount or 0))
                if risk > 0:
                    r_multiples.append(net / risk)
        if paper_ledger["closed_trades"] > 0:
            paper_ledger["win_rate_percent"] = round(
                (paper_ledger["wins"] / paper_ledger["closed_trades"]) * 100.0, 2
            )
            paper_ledger["gross_pnl"] = round(paper_ledger["gross_pnl"], 2)
            paper_ledger["charges"] = round(paper_ledger["charges"], 2)
            paper_ledger["net_pnl"] = round(paper_ledger["net_pnl"], 2)
        if r_multiples:
            paper_ledger["average_r"] = round(float(sum(r_multiples) / len(r_multiples)), 2)

        audit_cls = meta.audit_classification if meta else "RESEARCH REQUIRED"
        gov_status, val_req = classify_governance_status(
            runtime_mode=mode,
            audit_classification=audit_cls,
            study_verdict=study.verdict if study else None,
            forward_closed_trades=paper_ledger["closed_trades"],
        )
        entries.append(
            {
                "id": family,
                "name": swing_paper.SWING_NAMES.get(family, family),
                "family": family,
                "desk": "swing",
                "runtime_mode": mode,
                "live_status": "LIVE DISABLED",
                "governance_status": gov_status,
                "validation_required": val_req,
                "audit_classification": audit_cls,
                "study_id": study.id if study else (meta.study_id if meta else None),
                "study_verdict": study.verdict if study else None,
                "holdout_status": study.holdout if study else "none",
                "selection_summary": meta.selection_summary if meta else swing_paper.SWING_EVIDENCE.get(family, ""),
                "holdout_summary": meta.holdout_summary if meta else "None",
                "rationale": meta.rationale if meta else swing_paper.PAPER_STATUS,
                "forward_paper": paper_ledger,
                "actual_live": _empty_ledger(),
                "forward_target_trades": FORWARD_VALIDATION_TRADES,
            }
        )

    # 4. Load Portfolio Desk books (V1_MOM20, V2_MOMLV20)
    p_settings = await portfolio_runner.portfolio_settings(session)
    books = {
        book.id: book
        for book in (await session.scalars(select(PortfolioBook).order_by(PortfolioBook.id))).all()
    }
    runs_by_book: dict[str, list[PortfolioRun]] = {}
    for run in (await session.scalars(select(PortfolioRun))).all():
        runs_by_book.setdefault(run.book_id, []).append(run)

    for variant_id, variant in portfolio_desk.VARIANTS.items():
        meta = EVIDENCE_BY_FAMILY.get(variant_id)
        study = studies_by_id.get(meta.study_id) if meta and meta.study_id else None
        active = p_settings.enabled and variant_id in p_settings.variants
        runtime_mode = "PAPER" if active else "OFF"
        book = books.get(variant_id)
        book_runs = runs_by_book.get(variant_id, [])
        paper_ledger = _empty_ledger()
        paper_ledger["trades"] = len(book_runs)
        paper_ledger["closed_trades"] = len(book_runs)
        if book is not None:
            paper_ledger["charges"] = float(book.charges_paid)
        audit_cls = meta.audit_classification if meta else "PAPER ONLY"
        gov_status, val_req = classify_governance_status(
            runtime_mode=runtime_mode,
            audit_classification=audit_cls,
            study_verdict=study.verdict if study else None,
            forward_closed_trades=len(book_runs),
        )
        started_note = (
            f"Book started {book.started_on.isoformat()} ({len(book_runs)} monthly runs completed)."
            if book is not None
            else "Book not initialized yet."
        )
        entries.append(
            {
                "id": variant_id,
                "name": variant.name,
                "family": variant_id,
                "desk": "portfolio",
                "runtime_mode": runtime_mode,
                "live_status": "LIVE DISABLED",
                "governance_status": gov_status,
                "validation_required": val_req,
                "audit_classification": audit_cls,
                "study_id": study.id if study else None,
                "study_verdict": study.verdict if study else variant.evidence,
                "holdout_status": study.holdout if study else "spent",
                "selection_summary": meta.selection_summary if meta else variant.note,
                "holdout_summary": meta.holdout_summary if meta else variant.evidence,
                "rationale": f"{meta.rationale} {started_note}" if meta else started_note,
                "forward_paper": paper_ledger,
                "actual_live": _empty_ledger(),
                "forward_target_trades": 12,  # 12 monthly rebalances for portfolio desk
            }
        )

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "live_trading_locked_off": live_locked_off,
        "application_mode": settings.application_mode,
        "live_trading_enabled": settings.live_trading_enabled,
        "execution_approval_mode": controls.execution_approval_mode,
        "max_cost_to_risk_percent": controls.max_cost_to_risk_percent,
        "strategies": entries,
        "capital_scaling": capital_scaling_matrix(intraday_exec, swing_exec),
    }
