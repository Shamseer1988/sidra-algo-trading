"""Zero-submission shadow-mode comparison APIs."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy import func, select

from app.api.deps import AppSettings, CurrentUser, DbSession
from app.core.request_redis import request_redis
from app.db.models import ShadowOrder
from app.services.adaptive_execution import (
    AdaptiveChaseConfig,
    QuoteTick,
    simulate_adaptive_limit_chase,
    simulate_static_limit,
)
from app.services.execution_parity import build_execution_parity_report

router = APIRouter(prefix="/shadow", tags=["Shadow mode"])


class ShadowOrderResponse(BaseModel):
    id: str
    instrument_token: str
    side: str
    intended_quantity: int
    intended_price: float
    comparison_status: str
    paper_fill_price: float | None
    price_delta: float | None
    observed_at: datetime
    compared_at: datetime | None


class ShadowSummary(BaseModel):
    intended_orders: int
    compared_orders: int
    awaiting_paper_fill: int
    average_price_delta: float
    broker_submissions: int = 0


@router.get("/orders", response_model=list[ShadowOrderResponse])
async def orders(_: CurrentUser, session: DbSession) -> list[ShadowOrderResponse]:
    rows = list((await session.scalars(select(ShadowOrder).order_by(ShadowOrder.created_at.desc()).limit(250))).all())
    return [_row(item) for item in rows]


@router.get("/summary", response_model=ShadowSummary)
async def summary(_: CurrentUser, session: DbSession) -> ShadowSummary:
    total = int(await session.scalar(select(func.count(ShadowOrder.id))) or 0)
    compared = int(
        await session.scalar(
            select(func.count(ShadowOrder.id)).where(
                ShadowOrder.comparison_status.in_(["COMPARED", "PARTIALLY_COMPARED"])
            )
        )
        or 0
    )
    awaiting = int(
        await session.scalar(
            select(func.count(ShadowOrder.id)).where(ShadowOrder.comparison_status == "AWAITING_PAPER_FILL")
        )
        or 0
    )
    average = await session.scalar(
        select(func.avg(ShadowOrder.price_delta)).where(ShadowOrder.price_delta.is_not(None))
    )
    return ShadowSummary(
        intended_orders=total,
        compared_orders=compared,
        awaiting_paper_fill=awaiting,
        average_price_delta=float(average or 0),
    )


def _row(item: ShadowOrder) -> ShadowOrderResponse:
    return ShadowOrderResponse(
        id=str(item.id),
        instrument_token=item.instrument_token,
        side=item.side,
        intended_quantity=item.intended_quantity,
        intended_price=float(item.intended_price),
        comparison_status=item.comparison_status,
        paper_fill_price=float(item.paper_fill_price) if item.paper_fill_price is not None else None,
        price_delta=float(item.price_delta) if item.price_delta is not None else None,
        observed_at=item.observed_at,
        compared_at=item.compared_at,
    )


class QuoteTickInput(BaseModel):
    offset_seconds: float = Field(ge=0, le=300)
    bid: float = Field(gt=0)
    ask: float = Field(gt=0)
    bid_qty: int = Field(ge=0)
    ask_qty: int = Field(ge=0)
    ltp: float | None = Field(default=None, gt=0)


class AdaptiveChasePreviewRequest(BaseModel):
    side: str = Field(pattern="^(LONG|SHORT|BUY|SELL)$")
    quantity: int = Field(gt=0, le=100_000)
    signal_price: float = Field(gt=0)
    stop_price: float = Field(gt=0)
    quotes: list[QuoteTickInput] = Field(min_length=1, max_length=200)
    initial_offset_bps: float = Field(default=2.0, ge=0, le=50)
    step_bps: float = Field(default=3.0, ge=0, le=50)
    max_reprices: int = Field(default=3, ge=0, le=10)
    reprice_interval_seconds: float = Field(default=5.0, gt=0, le=60)
    max_chase_seconds: float = Field(default=20.0, gt=0, le=120)
    max_drift_bps: float = Field(default=15.0, ge=0, le=100)
    max_drift_r: float = Field(default=0.12, ge=0, le=0.5)


@router.get("/execution-parity")
async def execution_parity(settings: AppSettings, _: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Part 6 execution parity, Upstox Portfolio Streamer status, live spreads, and SL-M invariants."""
    redis = request_redis(settings.redis_url)
    try:
        try:
            await redis.ping()
            active_redis: Redis | None = redis
        except Exception:
            active_redis = None
        return await build_execution_parity_report(session, active_redis, settings)
    finally:
        await redis.aclose()


@router.post("/adaptive-chase-preview")
async def adaptive_chase_preview(body: AdaptiveChasePreviewRequest, _: CurrentUser) -> dict[str, Any]:
    """Pure shadow simulation comparing static single-shot LIMIT vs bounded adaptive limit chase."""
    ticks = [
        QuoteTick(
            offset_seconds=q.offset_seconds,
            bid=Decimal(str(q.bid)),
            ask=Decimal(str(q.ask)),
            bid_qty=q.bid_qty,
            ask_qty=q.ask_qty,
            ltp=Decimal(str(q.ltp)) if q.ltp is not None else None,
        )
        for q in body.quotes
    ]
    cfg = AdaptiveChaseConfig(
        initial_offset_bps=body.initial_offset_bps,
        step_bps=body.step_bps,
        max_reprices=body.max_reprices,
        reprice_interval_seconds=body.reprice_interval_seconds,
        max_chase_seconds=body.max_chase_seconds,
        max_drift_bps=body.max_drift_bps,
        max_drift_r=body.max_drift_r,
        allow_market_fallback=False,
    )
    adaptive = simulate_adaptive_limit_chase(
        side=body.side,
        quantity=body.quantity,
        signal_price=body.signal_price,
        stop_price=body.stop_price,
        quotes=ticks,
        config=cfg,
    )
    static = simulate_static_limit(
        side=body.side,
        quantity=body.quantity,
        signal_price=body.signal_price,
        stop_price=body.stop_price,
        quotes=ticks,
    )
    return {
        "policy": cfg.as_dict(),
        "adaptive": adaptive.as_dict(),
        "static_baseline": static.as_dict(),
    }
