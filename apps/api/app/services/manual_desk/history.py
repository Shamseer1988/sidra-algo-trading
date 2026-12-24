"""Is there enough daily price history to judge a share, and fetch it where there is not.

A 200-day average and a 52-week high need about a year of sessions. On 24 Dec
2026 roughly 300 of the 506 watchlist shares had daily candles only from October.

**The fetch runs in the API on the NAS**, like the swing desk's
(``swing_tools``): it writes ``market_candles``, which the research VM's database
role may only read. It is refused from 9:00 AM to 3:35 PM on weekdays and while a
swing job runs, uses Upstox's public endpoint with no account token, asks only
for shares that need it, and never rewrites a day already stored.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import ApplicationSetting, CorporateEvent, MarketCandle
from app.db.session import SessionLocal
from app.services import swing_tools
from app.services.manual_desk import config, universe
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.swing_data import (
    ADJUSTING_EVENTS,
    AUTO_MIN_FACTOR,
    FACTOR_TOLERANCE,
    MIN_SUSPICIOUS_JUMP,
    STANDARD_FACTORS,
    backfill_daily_range,
)
from app.services.upstox_backfill import DAILY_TIMEFRAME_SECONDS

logger = structlog.get_logger("manual_desk.history")

HISTORY_KEY = "manual_desk_history"
MIN_SESSIONS = 250
HISTORY_DAYS = 730
# A day or two without a trade is a quiet share; more is missing data.
MAX_MISSING = 5
STALE_AFTER = timedelta(hours=2)
# Upstox's daily candle for today is final by then; the swing worker waits for the same hour.
TODAY_FINAL_AFTER = time(18, 0)
TOP_UP_DAYS = 12


class HistoryError(RuntimeError):
    pass


@dataclass(frozen=True)
class ShareHistory:
    sessions: int
    first: date | None
    last: date | None
    status: str  # ready, short, gaps, stale, empty


def judge(sessions: int, first: date | None, last: date | None, reference: list[date]) -> str:
    """``reference`` is the index's own trading days, oldest first."""
    if not sessions or first is None or last is None:
        return "empty"
    if reference and last < reference[-1]:
        return "stale"
    if sessions < MIN_SESSIONS:
        return "short"
    return "gaps" if sum(day >= first for day in reference) - sessions > MAX_MISSING else "ready"


def _start(today: date) -> date:
    return today - timedelta(days=HISTORY_DAYS)


async def histories(session: AsyncSession, tokens: list[str], benchmark: str, today: date) -> dict[str, ShareHistory]:
    daily = (MarketCandle.timeframe_seconds == DAILY_TIMEFRAME_SECONDS, MarketCandle.session_date >= _start(today))
    reference = list(
        (
            await session.scalars(
                select(MarketCandle.session_date)
                .where(*daily, MarketCandle.instrument_token == benchmark)
                .order_by(MarketCandle.session_date)
            )
        ).all()
    )
    rows = await session.execute(
        select(
            MarketCandle.instrument_token,
            func.count(),
            func.min(MarketCandle.session_date),
            func.max(MarketCandle.session_date),
        )
        .where(*daily, MarketCandle.instrument_token.in_(tokens))
        .group_by(MarketCandle.instrument_token)
    )
    found = {token: (count, first, last) for token, count, first, last in rows.all()}
    return {
        token: ShareHistory(count, first, last, judge(count, first, last, reference))
        for token in tokens
        for count, first, last in [found.get(token, (0, None, None))]
    }


async def suspected_splits(session: AsyncSession, tokens: list[str], today: date) -> list[dict]:
    """Overnight drops shaped like a split or bonus, found by the database rather than by loading every candle."""
    previous = (
        func.lag(MarketCandle.close)
        .over(partition_by=MarketCandle.instrument_token, order_by=MarketCandle.session_date)
        .label("previous")
    )
    bars = (
        select(MarketCandle.instrument_token, MarketCandle.session_date, MarketCandle.open, previous)
        .where(
            MarketCandle.timeframe_seconds == DAILY_TIMEFRAME_SECONDS,
            MarketCandle.session_date >= _start(today),
            MarketCandle.instrument_token.in_(tokens),
        )
        .subquery()
    )
    drops = await session.execute(
        select(bars)
        .where(bars.c.open > 0, bars.c.previous >= bars.c.open * MIN_SUSPICIOUS_JUMP)
        .order_by(bars.c.session_date.desc())
    )
    confirmed = {
        (token, ex_date)
        for token, ex_date in (
            await session.execute(
                select(CorporateEvent.instrument_token, CorporateEvent.ex_date).where(
                    CorporateEvent.instrument_token.in_(tokens),
                    CorporateEvent.event_type.in_(ADJUSTING_EVENTS),
                    CorporateEvent.confirmed.is_(True),
                )
            )
        ).all()
    }
    found = []
    for token, day, opened, before in drops.all():
        jump = before / opened
        nearest = min(STANDARD_FACTORS, key=lambda factor, jump=jump: abs(jump - factor))
        if abs(jump - nearest) / nearest > FACTOR_TOLERANCE:
            continue
        known = (token, day) in confirmed
        found.append(
            {
                "symbol": universe.describe(token).symbol,
                "ex_date": day,
                "previous_close": float(before),
                "open": float(opened),
                "factor": float(nearest),
                "confirmed": known,
                "adjusted": known or nearest >= AUTO_MIN_FACTOR,
            }
        )
    return found


def _is_running(job: dict[str, Any] | None) -> bool:
    if not job or job.get("status") != "running":
        return False
    return datetime.now(UTC) - datetime.fromisoformat(job["started_at"]) < STALE_AFTER


async def job_state(session: AsyncSession) -> dict[str, Any] | None:
    row = await session.get(ApplicationSetting, HISTORY_KEY)
    job = dict(row.value) if row is not None and row.value else None
    if job and job["status"] == "running" and not _is_running(job):
        return {**job, "status": "failed", "detail": "Stopped without finishing (the server restarted). Fetch again."}
    return job


async def data_view(session: AsyncSession, settings: Settings) -> dict:
    today = datetime.now(MARKET_TIMEZONE).date()
    shares = await universe.shares(session, settings, await config.load(session))
    tokens = [share.instrument_token for share in shares]
    history = await histories(session, tokens, settings.upstox_nifty_benchmark_key, today)
    counts = Counter(item.status for item in history.values())
    return {
        "shares": len(shares),
        "minimum_sessions": MIN_SESSIONS,
        "counts": {name: counts.get(name, 0) for name in ("ready", "short", "gaps", "stale", "empty")},
        "unknown_sector": sorted(share.symbol for share in shares if share.sector == universe.UNKNOWN_SECTOR),
        "not_ready": [
            {"symbol": share.symbol, "sector": share.sector, **vars(history[share.instrument_token])}
            for share in shares
            if history[share.instrument_token].status != "ready"
        ],
        "splits": await suspected_splits(session, tokens, today),
        "market_hours": swing_tools.market_hours(),
        "job": await job_state(session),
    }


async def claim(session: AsyncSession) -> None:
    """Mark a fetch as running, or refuse. The caller commits."""
    if swing_tools.market_hours():
        raise HistoryError(swing_tools.MARKET_HOURS_REFUSAL)
    for job in (await swing_tools.jobs(session)).values():
        if job["status"] in ("queued", "running"):
            raise HistoryError("A swing desk fetch or backtest is running. Fetch when it has finished.")
    row = await session.get(ApplicationSetting, HISTORY_KEY, with_for_update=True)
    if row is not None and _is_running(row.value):
        raise HistoryError("A fetch is already running. Wait for it to finish.")
    value = {
        "status": "running",
        "started_at": datetime.now(UTC).isoformat(),
        "finished_at": None,
        "detail": "Fetching daily candles. This takes about 5 to 10 minutes.",
    }
    if row is None:
        session.add(ApplicationSetting(key=HISTORY_KEY, value=value))
    else:
        row.value = value


async def _finish(status: str, detail: str) -> None:
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, HISTORY_KEY)
        if row is not None:
            row.value = {
                **row.value,
                "status": status,
                "detail": detail[:500],
                "finished_at": datetime.now(UTC).isoformat(),
            }
            await session.commit()


async def fetch(settings: Settings) -> None:
    """The background half. ``claim`` must have succeeded."""
    try:
        today = datetime.now(MARKET_TIMEZONE).date()
        async with SessionLocal() as session:
            shares = await universe.shares(session, settings, await config.load(session))
            tokens = [share.instrument_token for share in shares]
            history = await histories(session, tokens, settings.upstox_nifty_benchmark_key, today)
        wanted = [token for token in tokens if history[token].status != "ready"]
        report = await backfill_daily_range(wanted, _start(today), today - timedelta(days=1), access_token=None)
        detail = f"{report.total_stored:,} new daily candles stored for {len(wanted)} shares."
        if report.failures:
            detail += f" {len(report.failures)} could not be read in full; fetch again to fill only what is missing."
        await _finish("failed" if report.failures and not report.total_stored else "done", detail)
    except Exception as exc:  # noqa: BLE001 - recorded for the screen, never raised into the API
        logger.exception("manual_desk.history_failed")
        await _finish("failed", f"{type(exc).__name__}: {exc}")


async def top_up(settings: Settings, now: datetime | None = None) -> int:
    """Store today's daily candle in the evening, for the index and every share still without it.

    The app's own watchlist job stores it only the next morning. Asks for nothing
    more once the index shows the exchange was closed, and never raises for a
    share that failed: that share is left out of the day's analysis as out of date.
    """
    now = (now or datetime.now(MARKET_TIMEZONE)).astimezone(MARKET_TIMEZONE)
    today, benchmark = now.date(), settings.upstox_nifty_benchmark_key
    if now.time() < TODAY_FINAL_AFTER or today.weekday() >= 5:
        return 0
    since = today - timedelta(days=TOP_UP_DAYS)
    stored = (await backfill_daily_range([benchmark], since, today, access_token=None)).total_stored
    async with SessionLocal() as session:
        shares = await universe.shares(session, settings, await config.load(session))
        tokens = [share.instrument_token for share in shares]
        have = set(
            (
                await session.scalars(
                    select(MarketCandle.instrument_token).where(
                        MarketCandle.timeframe_seconds == DAILY_TIMEFRAME_SECONDS,
                        MarketCandle.session_date == today,
                        MarketCandle.instrument_token.in_([*tokens, benchmark]),
                    )
                )
            ).all()
        )
    wanted = [token for token in tokens if token not in have]
    if benchmark not in have or not wanted:
        return stored
    report = await backfill_daily_range(wanted, since, today, access_token=None)
    logger.info("manual_desk.topped_up", shares=len(wanted), failed=len(report.failures))
    return stored + report.total_stored
