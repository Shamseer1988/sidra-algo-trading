"""Unified Paper vs. Live Execution Parity, Microstructure & Protective Audit (Part 6.3 & 6.4).

Strictly read-only: compares historical paper simulations against actual broker
fills on identical ``paper_signal_id`` records without ever mutating orders or
touching protected live execution logic.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls
from app.core.config import Settings
from app.db.models import ApplicationSetting, LiveOrderSubmission, PaperPosition, PaperSignal
from app.services.adaptive_execution import AdaptiveChaseConfig
from app.services.charges import intraday_charges
from app.services.orderbook_liquidity import summarise_live_spreads
from app.services.trading_symbols import resolve_script_names
from app.services.upstox_portfolio_streamer import read_portfolio_stream_status

ENTRY_ORDER_TYPES = frozenset({"LIMIT", "MARKET"})


def _dec(value: object) -> Decimal:
    return Decimal(str(value or 0))


async def build_execution_parity_report(
    session: AsyncSession,
    redis: Redis | None,
    settings: Settings,
) -> dict[str, Any]:
    """Assemble Part 6 execution parity, portfolio streamer, spread, and SL-M invariants report."""
    tc_row = await session.get(ApplicationSetting, TRADING_KEY)
    controls = TradingControls.model_validate(tc_row.value if tc_row else DEFAULT_TRADING_CONTROLS)
    paper_exec = await intraday_charges(session)

    # Pair filled live entries with their matching paper signal + paper position
    live_rows = (
        await session.execute(
            select(LiveOrderSubmission, PaperSignal, PaperPosition)
            .join(PaperSignal, PaperSignal.id == LiveOrderSubmission.paper_signal_id)
            .outerjoin(PaperPosition, PaperPosition.paper_signal_id == PaperSignal.id)
            .where(
                LiveOrderSubmission.average_fill_price.is_not(None),
                LiveOrderSubmission.filled_quantity > 0,
            )
            .order_by(LiveOrderSubmission.created_at.desc())
            .limit(500)
        )
    ).all()

    seen_signals: set[Any] = set()
    matched_rows: list[dict[str, Any]] = []
    live_shortfalls_bps: list[float] = []
    paper_shortfalls_bps: list[float] = []
    entry_deltas_bps: list[float] = []
    partial_fills = 0
    tokens: set[str] = set()

    for sub, sig, pos in live_rows:
        if (sub.canonical_order_type or "").upper() not in ENTRY_ORDER_TYPES:
            continue
        if sig.id in seen_signals:
            continue
        seen_signals.add(sig.id)

        sig_px = _dec(sig.entry_price)
        live_px = _dec(sub.average_fill_price)
        if sig_px <= 0 or live_px <= 0:
            continue

        is_long = sig.side.upper() == "LONG"
        live_adverse = (live_px - sig_px) if is_long else (sig_px - live_px)
        live_sf_bps = round(float((live_adverse / sig_px) * Decimal("10000")), 2)
        live_shortfalls_bps.append(live_sf_bps)

        if sub.quantity and sub.filled_quantity and sub.filled_quantity < sub.quantity:
            partial_fills += 1

        paper_px = _dec(pos.average_entry_price) if pos and pos.average_entry_price else None
        paper_sf_bps: float | None = None
        entry_delta_bps: float | None = None
        if paper_px and paper_px > 0:
            paper_adverse = (paper_px - sig_px) if is_long else (sig_px - paper_px)
            paper_sf_bps = round(float((paper_adverse / sig_px) * Decimal("10000")), 2)
            paper_shortfalls_bps.append(paper_sf_bps)
            entry_delta_bps = round(live_sf_bps - paper_sf_bps, 2)
            entry_deltas_bps.append(entry_delta_bps)

        tokens.add(sig.instrument_token)
        matched_rows.append(
            {
                "signal_id": str(sig.id),
                "session_date": sig.session_date.isoformat(),
                "instrument_token": sig.instrument_token,
                "script_name": sig.instrument_token,
                "strategy_version": sig.strategy_version,
                "side": sig.side,
                "requested_quantity": int(sub.quantity or sig.quantity or 0),
                "live_filled_quantity": int(sub.filled_quantity or 0),
                "signal_price": float(sig_px),
                "paper_entry_price": float(paper_px) if paper_px else None,
                "live_entry_price": float(live_px),
                "paper_shortfall_bps": paper_sf_bps,
                "live_shortfall_bps": live_sf_bps,
                "live_minus_paper_bps": entry_delta_bps,
                "paper_fees": float(pos.fees_total) if pos and pos.fees_total is not None else None,
                "paper_net_pnl": float(pos.total_pnl) if pos and pos.total_pnl is not None else None,
            }
        )

    names = await resolve_script_names(session, tokens) if tokens else {}
    for row in matched_rows:
        row["script_name"] = names.get(row["instrument_token"], row["instrument_token"])

    def _avg(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 2) if values else None

    portfolio_stream = await read_portfolio_stream_status(redis, limit=25)
    live_spreads = await summarise_live_spreads(redis, top_widest=10)

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "live_trading_enabled": settings.live_trading_enabled,
        "application_mode": settings.application_mode,
        "portfolio_streamer": portfolio_stream,
        "live_spreads": live_spreads,
        "microstructure_gates": {
            "max_cost_to_risk_percent": controls.max_cost_to_risk_percent,
            "max_entry_spread_bps": controls.max_entry_spread_bps,
            "min_orderbook_depth_multiple": controls.min_orderbook_depth_multiple,
        },
        "adaptive_chase_policy": AdaptiveChaseConfig().as_dict(),
        "protective_invariants": {
            "sl_order_type": "SL-M",
            "upstox_market_protection_percent": 2.0,
            "paper_stop_limit_band_percent": paper_exec.stop_limit_band_percent,
            "cancel_before_exit": True,
            "flatten_if_unprotected": True,
            "exit_sweep_interval_seconds": 60,
            "submission_recovery_interval_seconds": 120,
            "reconciliation_interval_seconds": 600,
            "market_order_fallback_on_limit_miss": False,
        },
        "parity_summary": {
            "matched_entries": len(matched_rows),
            "partial_fills": partial_fills,
            "avg_live_shortfall_bps": _avg(live_shortfalls_bps),
            "avg_paper_shortfall_bps": _avg(paper_shortfalls_bps),
            "avg_live_minus_paper_bps": _avg(entry_deltas_bps),
        },
        "recent_matched": matched_rows[:20],
    }
