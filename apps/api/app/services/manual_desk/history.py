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

import asyncio
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.parse import quote

import httpx
import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import ApplicationSetting, CorporateEvent, MarketCandle
from app.db.session import SessionLocal
from app.services import swing_tools
from app.services.manual_desk import config, universe
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from app.services.swing_data import (
    ADJUSTING_EVENTS,
    AUTO_MIN_FACTOR,
    FACTOR_TOLERANCE,
    MIN_SUSPICIOUS_JUMP,
    REQUEST_PAUSE_SECONDS,
    STANDARD_FACTORS,
    backfill_daily_range,
    parse_daily_row,
)
from app.services.trading_calendar import TradingCalendar, runtime_calendar
from app.services.upstox_backfill import DAILY_TIMEFRAME_SECONDS

logger = structlog.get_logger("manual_desk.history")

HISTORY_KEY = "manual_desk_history"
MIN_SESSIONS = 250
HISTORY_DAYS = 730
# A day or two without a trade is a quiet share; more is missing data.
MAX_MISSING = 5
STALE_AFTER = timedelta(hours=2)
# The close that Upstox gives for today is the exchange's final one well before this.
TODAY_FINAL_AFTER = time(18, 0)
RECENT_DAYS = 12
# An analysis of only part of the market would look like one of all of it.
MAX_UNREAD_SHARE = 0.2
TODAY_URL = "https://api.upstox.com/v3/historical-candle/intraday/{key}/days/1"
PAST_DAYS_URL = "https://api.upstox.com/v3/historical-candle/{key}/days/1/{to_date}/{from_date}"
# A ticket is checked at every keystroke; Upstox is asked at most once a minute for each share.
PRICE_KEPT = timedelta(seconds=60)
_prices: dict[str, tuple[datetime, CompletedCandle]] = {}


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


async def last_session(settings: Settings, now: datetime) -> date:
    """The latest session whose closing prices can be had, or the reason there is none to use yet.

    From the open until the evening the answer is a refusal, not the day before:
    ideas made then would rest on prices the market has already left behind.
    """
    calendar, day = await runtime_calendar(settings), now.date()
    if (session := calendar.session_for(day)) is not None and now.time() >= session.regular_open:
        if now.time() < max(TODAY_FINAL_AFTER, session.post_market_close):
            raise HistoryError("Today's closing prices are ready after 6:00 PM. Run the analysis then.")
        return day
    return _session_before(calendar, day)


def _session_before(calendar: TradingCalendar, day: date) -> date:
    for back in range(1, RECENT_DAYS):
        if calendar.session_for(day - timedelta(days=back)) is not None:
            return day - timedelta(days=back)
    raise HistoryError(f"No trading day before {day:%d %b %Y} is known. Check the NSE holiday list in Settings.")


def with_recent(bars: list[CompletedCandle], recent: Sequence[CompletedCandle]) -> list[CompletedCandle]:
    """Stored candles followed by the newer ones ``recent_candles`` fetched."""
    return bars + [bar for bar in recent if not bars or bar.session_date > bars[-1].session_date]


async def recent_candles(settings: Settings, day: date, now: datetime) -> dict[str, list[CompletedCandle]]:
    """The daily candles up to ``day`` that are not stored yet, for the index and every share.

    The app stores a day only the next morning, because Upstox's history has no
    candle for today until after midnight; today's comes from its intraday
    endpoint. **Nothing here is stored.** The swing worker plans a day as soon as
    that day's candles are in ``market_candles``, so writing them in the evening
    would change when, and on what, that desk plans.
    """
    benchmark = settings.upstox_nifty_benchmark_key
    async with SessionLocal() as session:
        shares = await universe.shares(session, settings, await config.load(session))
    tokens = [share.instrument_token for share in shares]
    index, missing = await unstored(settings, [benchmark], day, now)
    if missing:
        raise HistoryError(f"Upstox has not given the closing prices of {day:%d %b} yet.")
    found, missing = await unstored(settings, tokens, day, now)
    vix, _ = await unstored(settings, [settings.upstox_india_vix_key], day, now)  # shown when there, never required
    found |= vix
    logger.info("manual_desk.recent_prices", day=day.isoformat(), fetched=len(found), missing=len(missing))
    if len(missing) > MAX_UNREAD_SHARE * len(tokens):
        raise HistoryError(f"The prices of {day:%d %b} are missing for {len(missing)} of {len(tokens)} shares.")
    return index | found


async def unstored(
    settings: Settings, tokens: Sequence[str], day: date, now: datetime
) -> tuple[dict[str, list[CompletedCandle]], list[str]]:
    """The candles up to ``day`` missing from the database, and the shares with none for ``day`` at all."""
    async with SessionLocal() as session:
        stored = dict(
            (
                await session.execute(
                    select(MarketCandle.instrument_token, func.max(MarketCandle.session_date))
                    .where(
                        MarketCandle.timeframe_seconds == DAILY_TIMEFRAME_SECONDS,
                        MarketCandle.session_date >= day - timedelta(days=RECENT_DAYS),
                        MarketCandle.instrument_token.in_(tokens),
                    )
                    .group_by(MarketCandle.instrument_token)
                )
            ).all()
        )
    is_today = day == now.date()
    before = _session_before(await runtime_calendar(settings), day) if is_today else day
    found: dict[str, list[CompletedCandle]] = {}

    def has_day(token: str) -> bool:
        last = stored.get(token)
        return (last is not None and last >= day) or any(bar.session_date == day for bar in found.get(token, ()))

    async with httpx.AsyncClient(timeout=20.0, headers={"Accept": "application/json"}) as http:
        for wanted in (tokens, tokens):  # a share that failed is asked once more
            for token in wanted:
                if has_day(token) or token in found:
                    continue
                since = stored.get(token, day - timedelta(days=RECENT_DAYS)) + timedelta(days=1)
                try:
                    found[token] = await _read(http, token, since, before, day if is_today else None)
                except (httpx.HTTPError, ValueError) as exc:
                    logger.warning("manual_desk.price_unread", instrument=token, error=type(exc).__name__)
    return found, [token for token in tokens if not has_day(token)]


async def _read(
    http: httpx.AsyncClient, token: str, since: date, before: date, today: date | None
) -> list[CompletedCandle]:
    """One share's daily candles from ``since`` to ``before``, and ``today``'s when asked for."""
    key, urls = quote(token, safe=""), []
    if since <= before:
        urls.append(PAST_DAYS_URL.format(key=key, to_date=before, from_date=since))
    if today:
        urls.append(TODAY_URL.format(key=key))
    bars = {}
    for url in urls:
        response = await http.get(url)
        response.raise_for_status()
        for row in (response.json().get("data") or {}).get("candles") or []:
            bar = parse_daily_row(row, token)
            if bar is not None and since <= bar.session_date <= (today or before):
                bars[bar.session_date] = bar
        await asyncio.sleep(REQUEST_PAUSE_SECONDS)
    return [bars[at] for at in sorted(bars)]


async def last_price(token: str, now: datetime) -> CompletedCandle | None:
    """The newest daily candle Upstox gives for one share; in market hours, today's as it stands now."""
    kept = _prices.get(token)
    if kept and now - kept[0] < PRICE_KEPT:
        return kept[1]
    today = now.date()
    try:
        async with httpx.AsyncClient(timeout=10.0, headers={"Accept": "application/json"}) as http:
            bars = await _read(http, token, today - timedelta(days=RECENT_DAYS), today - timedelta(days=1), today)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("manual_desk.price_unread", instrument=token, error=type(exc).__name__)
        return None
    if not bars:
        return None
    _prices[token] = (now, bars[-1])
    return bars[-1]
