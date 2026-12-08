"""Dynamic scan-universe selection.

The ranking function is pure and deterministic: given the same daily candles and
controls it always produces the same ordered candidate list. The database refresh
wrapper reads persisted daily candles and the current session's first minute, ranks
the streamed instruments, and stores the result in ``scan_universe``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import structlog
from sqlalchemy import delete, select

from app.core.config import Settings
from app.db.models import MarketCandle, ScanUniverseEntry
from app.db.session import SessionLocal
from app.services.candle_aggregation import DAILY_TIMEFRAME_SECONDS, _as_completed
from app.services.market_calculations import CompletedCandle, atr
from app.services.trading_calendar import MARKET_TIMEZONE
from app.services.upstox_market_data import configured_subscriptions

logger = structlog.get_logger("universe")

MIN_DAILY_CANDLES = 6


async def ranking_is_on(settings: Settings) -> bool:
    """Whether the daily ranking should run, per the saved controls.

    One function, because three callers used to ask the environment
    separately: the scanner's per-candle gate, the pre-open job that builds
    the ranking, and the screen that reports whether it is on. Turning the
    switch on in one place and not the others would leave a screen saying
    "ranked" over a scanner watching everything, or a gate filtering against a
    ranking nothing had built.
    """
    stored = await _stored_controls()
    value = getattr(stored, "universe_enabled", None)
    return bool(value) if value is not None else bool(settings.universe_enabled)


async def refresh_time(settings: Settings) -> str:
    """When today's ranking is built, per the saved controls. IST, "HH:MM".

    Same shape as ``ranking_is_on`` above, and for the same reason: the
    environment is consulted only when the controls cannot be read at all. A
    time that lives in two places is a time that can disagree with itself, and
    this one decides whether the filter exists before the first entry.
    """
    stored = await _stored_controls()
    value = getattr(stored, "universe_refresh_time", None)
    return str(value) if value else str(settings.universe_refresh_time)


async def configured_universe_size(settings: Settings) -> int:
    """Saved target size for the dynamic scan universe, else ``settings.universe_size``."""
    return _whole(await _stored_controls(), "universe_size", settings.universe_size)


def _whole(stored: object | None, key: str, fallback: int) -> int:
    """A saved count, or the environment's. Zero is not a size anybody means."""
    value = getattr(stored, key, None) if stored is not None else None
    try:
        saved = int(value) if value is not None else 0
    except (TypeError, ValueError):
        saved = 0
    return saved if saved > 0 else int(fallback)


def _bound(stored: object | None, key: str, fallback: float) -> Decimal:
    """A saved bound, or the environment's, with zero meaning unbounded."""
    value = getattr(stored, key, None) if stored is not None else None
    try:
        saved = Decimal(str(value)) if value is not None else Decimal("0")
    except (ArithmeticError, TypeError, ValueError):
        saved = Decimal("0")
    return saved if saved > 0 else Decimal(str(fallback))


@dataclass(frozen=True)
class UniverseControls:
    size: int
    min_avg_turnover: Decimal
    min_price: Decimal
    max_price: Decimal
    min_atr_percent: Decimal
    max_atr_percent: Decimal

    @classmethod
    def from_settings(cls, settings: Settings, stored: object | None = None) -> UniverseControls:
        """Environment values, overridden by whatever the operator saved.

        The whole universe now lives in the trading controls, for the reason
        the price band moved there first: which shares are worth scanning is an
        ordinary trading decision, not a deployment constant: a share price is
        what decides whether a risk budget can be spent in whole shares. On a
        ₹10,000 account risking ₹100, a ₹4,777 share buys one, and one share
        spends half the budget and earns half the target. That is a judgement
        an operator changes between sessions, and it was reachable only by
        editing ``.env`` and restarting.

        Zero means "no bound", which is how a deployment that has never opened
        the setting keeps exactly the behaviour it had. The environment value
        is the fallback rather than the other way round, so a saved setting
        always wins and an unset one changes nothing.
        """
        return cls(
            size=_whole(stored, "universe_size", settings.universe_size),
            min_avg_turnover=_bound(stored, "universe_min_avg_turnover", settings.universe_min_avg_turnover),
            min_price=_bound(stored, "universe_min_share_price", settings.universe_min_price),
            max_price=_bound(stored, "universe_max_share_price", settings.universe_max_price),
            min_atr_percent=_bound(stored, "universe_min_atr_percent", settings.universe_min_atr_percent),
            max_atr_percent=_bound(stored, "universe_max_atr_percent", settings.universe_max_atr_percent),
        )


@dataclass(frozen=True)
class UniverseCandidate:
    instrument_token: str
    eligible: bool
    rejection_reason: str | None
    score: float
    rank: int
    selected: bool
    components: dict[str, float]
    metrics: dict[str, float]


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def _instrument_metrics(daily: list[CompletedCandle], session_open: Decimal | None) -> dict[str, float] | str:
    """Return raw metrics, or a rejection reason string when the instrument cannot be judged."""
    ordered = sorted(daily, key=lambda candle: candle.opened_at)
    if len(ordered) < MIN_DAILY_CANDLES:
        return "Insufficient daily history"
    prior_close = ordered[-1].close
    if prior_close <= 0:
        return "Invalid prior close"
    turnovers = [candle.close * candle.volume for candle in ordered[-20:]]
    avg_turnover = sum(turnovers, start=Decimal("0")) / Decimal(len(turnovers))
    daily_atr_value = atr(ordered, min(14, len(ordered) - 1))
    atr_percent = (daily_atr_value / prior_close * Decimal("100")) if daily_atr_value else Decimal("0")
    gap_percent = ((session_open - prior_close) / prior_close * Decimal("100")) if session_open else Decimal("0")
    lookback = ordered[-6].close if len(ordered) >= 6 else ordered[0].close
    trend_percent = ((prior_close / lookback) - Decimal("1")) * Decimal("100") if lookback > 0 else Decimal("0")
    return {
        "prior_close": float(prior_close),
        "avg_turnover": float(avg_turnover),
        "atr_percent": float(atr_percent),
        "gap_percent": float(gap_percent),
        "trend_percent": float(trend_percent),
        "daily_candles": float(len(ordered)),
    }


def _gate_reason(metrics: dict[str, float], controls: UniverseControls) -> str | None:
    if metrics["avg_turnover"] < float(controls.min_avg_turnover):
        return "Below liquidity floor"
    if not (float(controls.min_price) <= metrics["prior_close"] <= float(controls.max_price)):
        return "Outside price band"
    if not (float(controls.min_atr_percent) <= metrics["atr_percent"] <= float(controls.max_atr_percent)):
        return "Outside volatility band"
    return None


def _gap_score(abs_gap: float) -> float:
    if abs_gap <= 0.3:
        return 60.0
    if abs_gap <= 2.5:
        return 100.0
    if abs_gap <= 5.0:
        return _clamp(100.0 - (abs_gap - 2.5) * 28.0)
    return 20.0


def rank_universe(
    daily_by_instrument: dict[str, list[CompletedCandle]],
    session_open_by_instrument: dict[str, Decimal] | None,
    controls: UniverseControls,
) -> list[UniverseCandidate]:
    """Rank streamed instruments by a liquidity / volatility / gap / momentum composite."""
    session_opens = session_open_by_instrument or {}
    raw: dict[str, dict[str, float]] = {}
    rejected: dict[str, str] = {}
    for token, daily in daily_by_instrument.items():
        result = _instrument_metrics(daily, session_opens.get(token))
        if isinstance(result, str):
            rejected[token] = result
            continue
        reason = _gate_reason(result, controls)
        if reason:
            rejected[token] = reason
            continue
        raw[token] = result

    turnovers = sorted(metrics["avg_turnover"] for metrics in raw.values())
    sweet_spot = (
        float(controls.min_atr_percent) + (float(controls.max_atr_percent) - float(controls.min_atr_percent)) * 0.35
    )
    band_half = max(float(controls.max_atr_percent) - sweet_spot, sweet_spot - float(controls.min_atr_percent), 0.1)

    scored: list[UniverseCandidate] = []
    for token, metrics in raw.items():
        percentile = (
            100.0 * (turnovers.index(metrics["avg_turnover"]) / (len(turnovers) - 1)) if len(turnovers) > 1 else 100.0
        )
        liquidity = _clamp(percentile)
        volatility = _clamp(100.0 * (1.0 - abs(metrics["atr_percent"] - sweet_spot) / band_half))
        gap = _gap_score(abs(metrics["gap_percent"]))
        trend = _clamp(40.0 + abs(metrics["trend_percent"]) * 6.0)
        composite = round(liquidity * 0.30 + volatility * 0.25 + gap * 0.25 + trend * 0.20, 2)
        scored.append(
            UniverseCandidate(
                instrument_token=token,
                eligible=True,
                rejection_reason=None,
                score=composite,
                rank=0,
                selected=False,
                components={
                    "liquidity": round(liquidity, 2),
                    "volatility": round(volatility, 2),
                    "gap": round(gap, 2),
                    "trend": round(trend, 2),
                },
                metrics={key: round(value, 4) for key, value in metrics.items()},
            )
        )

    scored.sort(key=lambda candidate: (-candidate.score, candidate.instrument_token))
    ranked = [
        UniverseCandidate(
            instrument_token=candidate.instrument_token,
            eligible=True,
            rejection_reason=None,
            score=candidate.score,
            rank=index + 1,
            selected=index < controls.size,
            components=candidate.components,
            metrics=candidate.metrics,
        )
        for index, candidate in enumerate(scored)
    ]
    offset = len(ranked)
    for order, (token, reason) in enumerate(sorted(rejected.items())):
        ranked.append(
            UniverseCandidate(
                instrument_token=token,
                eligible=False,
                rejection_reason=reason,
                score=0.0,
                rank=offset + order + 1,
                selected=False,
                components={"liquidity": 0.0, "volatility": 0.0, "gap": 0.0, "trend": 0.0},
                metrics={},
            )
        )
    return ranked


async def _daily_candles(session, token: str, limit: int) -> list[CompletedCandle]:
    rows = await session.scalars(
        select(MarketCandle)
        .where(MarketCandle.instrument_token == token, MarketCandle.timeframe_seconds == DAILY_TIMEFRAME_SECONDS)
        .order_by(MarketCandle.opened_at.desc())
        .limit(limit)
    )
    return [_as_completed(row) for row in rows.all()]


async def _session_open(session, token: str, session_date: date, timeframe_seconds: int) -> Decimal | None:
    """The session's first intraday candle, for the gap the ranking scores.

    The timeframe was the literal 60 until now, which was right only while
    every intraday candle was a minute long. On any other setting no row
    matches, so the gap is missing for every instrument -- and a missing gap is
    not an error here, it is a quarter of the composite score silently scored
    as nothing. The scanner would go on choosing a universe, badly.
    """
    row = await session.scalar(
        select(MarketCandle)
        .where(
            MarketCandle.instrument_token == token,
            MarketCandle.timeframe_seconds == timeframe_seconds,
            MarketCandle.session_date == session_date,
        )
        .order_by(MarketCandle.opened_at.asc())
        .limit(1)
    )
    return row.open if row else None


async def _stored_controls():  # noqa: ANN202 - the settings model, imported late to avoid a cycle
    """The operator's saved trading controls, or None if they cannot be read.

    None rather than a raise: a universe that refuses to rebuild because a
    settings row is missing is a scanner that watches nothing all day, which is
    a far worse failure than falling back to the environment's bounds.
    """
    try:
        from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls
        from app.db.models import ApplicationSetting

        async with SessionLocal() as session:
            row = await session.get(ApplicationSetting, TRADING_KEY)
        return TradingControls.model_validate(row.value if row else DEFAULT_TRADING_CONTROLS)
    except Exception:  # noqa: BLE001
        logger.warning("universe.controls_unreadable_using_environment")
        return None


async def refresh_universe(settings: Settings, session_date: date | None = None) -> dict:
    """Rebuild ``scan_universe`` for the given session from persisted daily candles."""
    target = session_date or datetime.now(MARKET_TIMEZONE).date()
    controls = UniverseControls.from_settings(settings, await _stored_controls())
    benchmark = settings.upstox_nifty_benchmark_key
    candidates = [token for token in configured_subscriptions(settings) if token != benchmark]
    if not candidates:
        logger.warning("universe.refresh_skipped_no_candidates")
        return {"session_date": target.isoformat(), "candidates": 0, "selected": 0, "eligible": 0}

    async with SessionLocal() as session:
        daily_by_instrument = {
            token: await _daily_candles(session, token, settings.daily_history_sessions) for token in candidates
        }
        session_open_by_instrument = {
            token: await _session_open(session, token, target, settings.candle_timeframe_seconds)
            for token in candidates
        }
        ranked = rank_universe(daily_by_instrument, session_open_by_instrument, controls)

        await session.execute(delete(ScanUniverseEntry).where(ScanUniverseEntry.session_date == target))
        session.add_all(
            ScanUniverseEntry(
                session_date=target,
                instrument_token=candidate.instrument_token,
                rank=candidate.rank,
                score=Decimal(str(candidate.score)),
                selected=candidate.selected,
                eligible=candidate.eligible,
                rejection_reason=candidate.rejection_reason,
                liquidity_score=Decimal(str(candidate.components["liquidity"])),
                volatility_score=Decimal(str(candidate.components["volatility"])),
                gap_score=Decimal(str(candidate.components["gap"])),
                trend_score=Decimal(str(candidate.components["trend"])),
                metrics=candidate.metrics,
            )
            for candidate in ranked
        )
        await session.commit()

    selected = sum(candidate.selected for candidate in ranked)
    eligible = sum(candidate.eligible for candidate in ranked)
    logger.info(
        "universe.refreshed",
        session_date=target.isoformat(),
        candidates=len(candidates),
        eligible=eligible,
        selected=selected,
    )
    return {
        "session_date": target.isoformat(),
        "candidates": len(candidates),
        "eligible": eligible,
        "selected": selected,
        "built_at": datetime.now(UTC).isoformat(),
    }
