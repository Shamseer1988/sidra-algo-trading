"""The swing desk's paper worker: fetch the day's candles, run the evening, report.

Runs as its own service (``swing-worker``), apart from the intraday scanner, so
nothing it does can slow or stop the scanner. It does nothing at all while:

* the swing desk is switched off in Settings (it is off by default) and no paper
  position is left to manage -- switched off, it still manages open positions
  to their exits, but cancels waiting plans and makes no new ones;
* the market is open (09:00-15:40 IST on a weekday) -- it never competes with
  the intraday desk for the database or the broker's rate limit.

Otherwise, every 15 minutes it:

1. fetches the last ten days of daily candles for the NIFTY 200 and the index,
   at most once an hour, and today's only after 18:00 IST, because a daily
   candle fetched too soon after the close may not be final -- and the backfill
   never overwrites a day it has stored;
2. processes every trading day with an index candle that it has not processed
   yet, oldest first, through ``swing_paper.run_evening`` (paper only), and only
   once the universe's candles for that day are in: the scanner also stores the
   index's, so the index alone does not mean the day is ready;
3. sends that evening's summary to Telegram, marked PAPER ONLY.

It can place no order. It builds no order request, and the live risk engine
refuses every swing order regardless.
"""

import asyncio
from datetime import UTC, datetime, time, timedelta

import structlog
from redis.asyncio import Redis
from sqlalchemy import select

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.request_redis import CONNECTION_CHECKS
from app.db.models import ApplicationSetting, CorporateEvent, SwingPaperPosition
from app.db.session import SessionLocal
from app.services.charges import swing_cost_model
from app.services.desks import SWING_DESK, desk_allows_paper
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.swing_data import (
    adjust_for_events,
    adjustments,
    backfill_daily_range,
    confirmed_adjustments_many,
    load_adjusted_daily,
    load_daily_many,
)
from app.services.swing_paper import (
    EveningReport,
    day_is_complete,
    days_to_process,
    last_processed,
    mark_processed,
    missing_for_day,
    move_to_new_codes,
    paper_strategies,
    run_evening,
    summary_message,
)
from app.services.swing_settings import swing_rules
from app.services.swing_universe import nifty200

TRADING_KEY = "trading_controls"
POLL_SECONDS = 900
FETCH_EVERY_SECONDS = 3600
HISTORY_DAYS = 460  # enough calendar days for 200 sessions of warm-up plus the relative-strength lookback
TODAY_FINAL_AFTER = time(18, 0)


def market_quiet(now: datetime) -> bool:
    """A weekday between 09:00 and 15:40 IST: the swing desk keeps out of the way."""
    return now.weekday() < 5 and time(9, 0) <= now.time() <= time(15, 40)


def last_final_day(now: datetime):  # noqa: ANN201
    """The latest day whose daily candle can be trusted as final."""
    return now.date() if now.time() >= TODAY_FINAL_AFTER else now.date() - timedelta(days=1)


async def swing_enabled() -> bool:
    """Whether the paper desk plans new trades: the desk is on, and not Live only."""
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, TRADING_KEY)
    return desk_allows_paper(row.value if row and isinstance(row.value, dict) else {}, SWING_DESK)


async def live_active() -> bool:
    """Whether the live swing desk is on, or still holds a position it must manage."""
    from app.services import swing_live

    async with SessionLocal() as session:
        if (await swing_live.live_settings(session)).enabled:
            return True
        return bool(swing_live.open_positions(await swing_live.book(session) or {}))


async def positions_held() -> bool:
    """Whether a paper position is still open, or a plan is still waiting to be bought or cancelled."""
    async with SessionLocal() as session:
        found = await session.scalar(
            select(SwingPaperPosition.id).where(SwingPaperPosition.status.in_(("OPEN", "PLANNED"))).limit(1)
        )
    return found is not None


async def refresh(settings, logger, now: datetime) -> bool:  # noqa: ANN001
    """Fetch recent daily candles. False when there was no token to fetch them with."""
    from app.services.upstox_oauth import load_access_token

    token = await load_access_token(settings)
    if not token:
        logger.warning("swing.refresh_skipped_no_token")
        return False
    to_date = last_final_day(now)
    tokens = [settings.upstox_nifty_benchmark_key] + [member.instrument_token for member in nifty200()]
    if await v3g_enabled():
        from app.services.portfolio_gold import GOLD_TOKEN

        tokens.append(GOLD_TOKEN)
    report = await backfill_daily_range(tokens, to_date - timedelta(days=10), to_date, access_token=token)
    logger.info("swing.refreshed", stored=report.total_stored, failures=len(report.failures))
    return True


class NotReady(Exception):
    """A day's candles are not all in. Carries what ran before it."""

    def __init__(self, reports: list[EveningReport], detail: dict) -> None:
        super().__init__(str(detail))
        self.reports = reports
        self.detail = detail


async def process(settings, now: datetime, *, new_entries: bool = True) -> list[EveningReport]:  # noqa: ANN001
    members = nifty200()
    sectors = {member.instrument_token: member.industry for member in members}
    symbols = {member.instrument_token: member.symbol for member in members}
    since = now.date() - timedelta(days=HISTORY_DAYS)
    final = last_final_day(now)
    async with SessionLocal() as session:
        benchmark = [
            bar
            for bar in await load_adjusted_daily(session, settings.upstox_nifty_benchmark_key, from_date=since)
            if bar.session_date <= final
        ]
        days = days_to_process([bar.session_date for bar in benchmark], await last_processed(session))
        # Chosen in the UI; read once per run so an evening uses one consistent set.
        strategies = await paper_strategies(session)
        # Settings > Charges, also read once per run.
        costs = await swing_cost_model(session)
        # Settings > Swing trading, also read once per run.
        rules = await swing_rules(session, strategies)
        if not days:
            return []
        # Raw candles, and the splits and bonuses in them: confirmed ones and, for
        # this paper desk, suspected ones (``swing_data.adjustments``). Adjusted per
        # evening below, so a catch-up run never sees a split before its day.
        raw = await load_daily_many(session, [member.instrument_token for member in members], from_date=since)
        confirmed = await confirmed_adjustments_many(session, raw)
        splits = {token: found for token, bars in raw.items() if (found := adjustments(bars, confirmed[token]))}
        events = list(
            (
                await session.scalars(
                    select(CorporateEvent).where(CorporateEvent.ex_date >= since, CorporateEvent.confirmed.is_(True))
                )
            ).all()
        )
    traded = {token: {bar.session_date for bar in bars} for token, bars in raw.items()}
    index_days = [bar.session_date for bar in benchmark]
    reports = []
    for day in days:
        # Asked again for each day, because the day before may have opened one.
        async with SessionLocal() as session:
            moved = await move_to_new_codes(session, day)
            await session.commit()
            needed = list(
                (
                    await session.scalars(
                        select(SwingPaperPosition.instrument_token).where(
                            SwingPaperPosition.status.in_(("OPEN", "PLANNED"))
                        )
                    )
                ).all()
            )
        if not day_is_complete(day, index_days, traded, needed):
            # Stop here rather than skip it: a later day run first would be run without this one.
            present, expected, absent = missing_for_day(day, index_days, traded, needed)
            raise NotReady(
                reports, {"day": day.isoformat(), "candles": present, "expected": expected, "held_missing": len(absent)}
            )
        # Each evening sees only what was known that evening.
        known = {token: [e for e in found if e.ex_date <= day] for token, found in splits.items()}
        seen = {
            token: adjust_for_events([bar for bar in bars if bar.session_date <= day], known.get(token, ()))
            for token, bars in raw.items()
        }
        index = [bar for bar in benchmark if bar.session_date <= day]
        async with SessionLocal() as session:
            report = await run_evening(
                session,
                day,
                universe=seen,
                benchmark=index,
                sectors=sectors,
                symbols=symbols,
                events=events,
                new_entries=new_entries,
                rules=rules,
                costs=costs,
                adjustments=known,
            )
            report.restated.extend(moved)
            await mark_processed(session, day)
            await session.commit()
        reports.append(report)
        await live_evening(
            settings,
            now,
            day,
            seen=seen,
            index=index,
            sectors=sectors,
            symbols=symbols,
            events=events,
            rules=rules,
            report=report,
            logger=structlog.get_logger("swing"),
        )
    return reports


async def live_evening(settings, now: datetime, day, *, seen, index, sectors, symbols, events, rules, report, logger):  # noqa: ANN001, PLR0913
    """The live swing desk's evening (``swing_live.run_evening``), after the paper desk's for the same day.

    Holdings are managed on every processed day; a plan is made only for the
    next session still to come. A failure here never stops the paper desk.
    """
    from app.services import swing_live
    from app.services.swing_paper import RESULTS_AVOID_DAYS, RESULTS_EXIT_DAYS, results_due, swing_modes
    from app.services.swing_strategies import STRATEGIES, Series
    from app.services.trading_calendar import runtime_calendar

    try:
        if not await live_active():
            return  # off and holding nothing: the paper desk's evening is all there is
        calendar = await runtime_calendar(settings)
    except Exception:
        logger.exception("swing.live_evening_failed", day=day.isoformat())
        return
    next_session = None
    for ahead in range(1, 12):
        candidate = day + timedelta(days=ahead)
        if calendar.session_for(candidate) is not None:
            next_session = candidate
            break
    if next_session is not None and next_session < now.date():
        next_session = None  # a catch-up day: its session is already gone
    series = {token: Series.of(bars) for token, bars in seen.items() if bars}
    position_of = {token: {bar.session_date: i for i, bar in enumerate(s.bars)} for token, s in series.items()}
    try:
        async with SessionLocal() as session:
            modes = await swing_modes(session)
            live = {name: fn for name, fn in STRATEGIES.items() if modes.get(name) == "LIVE"}
            plan = await swing_live.run_evening(
                session,
                day,
                next_session=next_session,
                series=series,
                position_of=position_of,
                bench_close={bar.session_date: float(bar.close) for bar in index},
                regime_ok=report.regime_ok,
                sectors=sectors,
                symbols=symbols,
                results_soon=results_due(events, day, RESULTS_EXIT_DAYS),
                avoid=results_due(events, day, RESULTS_AVOID_DAYS),
                strategies=live,
                paper_rules=rules,
            )
            await session.commit()
            book_value = await swing_live.book(session)
    except Exception:
        logger.exception("swing.live_evening_failed", day=day.isoformat())
        return
    if next_session is not None:
        text = swing_live.evening_message(plan, book_value)
        if text:
            await swing_live.announce(settings, text)


async def portfolio_enabled() -> bool:
    """The paper desk, the V3G paper book or the live desk needs the daily candles."""
    from app.services.portfolio_live import live_settings
    from app.services.portfolio_runner import portfolio_settings

    async with SessionLocal() as session:
        if (await portfolio_settings(session)).enabled:
            return True
        if await v3g_enabled():
            return True
        return (await live_settings(session)).enabled


async def v3g_enabled() -> bool:
    from app.services.portfolio_gold_runner import v3g_settings

    async with SessionLocal() as session:
        return (await v3g_settings(session)).enabled


async def run_v3g(settings, now: datetime) -> dict:  # noqa: ANN001
    """The V3G 70/30 paper book's due month, paper only (``app.services.portfolio_gold_runner``)."""
    from app.services.portfolio_gold_runner import run_due

    async with SessionLocal() as session:
        costs = await swing_cost_model(session)
    return await run_due(
        SessionLocal, settings.upstox_nifty_benchmark_key, nifty200(), last_final_day(now), costs, now.date()
    )


async def paper_portfolio_enabled() -> bool:
    from app.services.portfolio_runner import portfolio_settings

    async with SessionLocal() as session:
        return (await portfolio_settings(session)).enabled


async def run_portfolio(settings, now: datetime) -> dict:  # noqa: ANN001
    """The monthly portfolio desk's due months, paper only (``app.services.portfolio_runner``)."""
    from app.services.portfolio_runner import run_due

    async with SessionLocal() as session:
        costs = await swing_cost_model(session)
    return await run_due(
        SessionLocal, settings.upstox_nifty_benchmark_key, nifty200(), last_final_day(now), costs, now.date()
    )


async def announce(settings, report: EveningReport, logger) -> None:  # noqa: ANN001
    """The evening summary, on the bot saved in Settings > Connections (else ``.env``).

    Until 9 Dec 2026 this sent with the ``.env`` token, which went stale when the
    bot token was rotated on the Connections screen: every summary since was
    refused by Telegram (401) while every other alert, already on the saved
    token, still arrived.
    """
    from app.services.telegram import TelegramNotificationService
    from app.services.telegram_config import configured_settings

    try:
        effective = await configured_settings(settings)
        if not effective.telegram_is_configured:
            return
        await TelegramNotificationService(effective).send_message(summary_message(report), parse_mode="HTML")
    except Exception as exc:  # noqa: BLE001 - a missed message never stops the desk
        logger.warning("swing.telegram_failed", error=f"{type(exc).__name__}: {exc}")


HEARTBEAT_KEY = "swing:heartbeat"
HEARTBEAT_SECONDS = 60
HEARTBEAT_EXPIRY_SECONDS = 180


async def _host_telemetry(settings) -> None:  # noqa: ANN001
    """Publish VM host resource telemetry separately so heartbeat() stays single-purpose."""
    from app.services.build_info import build_commit
    from app.services.infra_telemetry import publish_host_snapshot

    redis = Redis.from_url(str(settings.redis_url), decode_responses=True, **CONNECTION_CHECKS)
    try:
        while True:
            await publish_host_snapshot(redis, "compute-swing", "Proxmox VM 161 · Swing", commit=build_commit())
            await asyncio.sleep(HEARTBEAT_SECONDS)
    finally:
        await redis.aclose()


async def heartbeat(settings, logger) -> None:  # noqa: ANN001
    """Say "still running" every minute, for /health/workers and the monitor that polls it.

    Its own task because the cycle sleeps fifteen minutes and an evening fetch can
    run long: a heartbeat written only by the cycle would go quiet on a healthy
    worker. This proves the process is up; the cycle logs its own failures. A Redis
    blip is logged and retried, never raised: it must not stop the worker it reports on.
    """
    redis = Redis.from_url(str(settings.redis_url), decode_responses=True, **CONNECTION_CHECKS)
    try:
        while True:
            try:
                await redis.set(HEARTBEAT_KEY, datetime.now(UTC).isoformat(), ex=HEARTBEAT_EXPIRY_SECONDS)
            except Exception:
                logger.warning("swing.heartbeat_failed")
            await asyncio.sleep(HEARTBEAT_SECONDS)
    finally:
        await redis.aclose()


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger = structlog.get_logger("swing")
    logger.info("swing.worker_started", paper_only=True)
    # Held in a local for the life of run(): an unreferenced task can be garbage-collected.
    beat = asyncio.create_task(heartbeat(settings, logger))
    telemetry_task = asyncio.create_task(_host_telemetry(settings))
    logger.debug("swing.heartbeat_started", task=beat.get_name(), telemetry_task=telemetry_task.get_name())
    last_fetch: float | None = None  # None: fetch at the next look
    loop = asyncio.get_running_loop()
    while True:
        try:
            now = datetime.now(MARKET_TIMEZONE)
            enabled = await swing_enabled()
            # Off stops new plans, never the positions already held: those are
            # still managed to their exits, and waiting plans are cancelled.
            swing_active = enabled or await positions_held() or await live_active()
            # The monthly portfolio desk shares the daily candles and the quiet hours.
            portfolio_active = await portfolio_enabled()
            if not market_quiet(now) and (swing_active or portfolio_active):
                due = last_fetch is None or loop.time() - last_fetch >= FETCH_EVERY_SECONDS
                # Only a fetch that happened starts the hour: with no token yet,
                # the next look is in fifteen minutes.
                if due and await refresh(settings, logger, now):
                    last_fetch = loop.time()
                waiting = None
                try:
                    reports = await process(settings, now, new_entries=enabled) if swing_active else []
                except NotReady as not_ready:
                    reports, waiting = not_ready.reports, not_ready.detail
                for report in reports:
                    logger.info(
                        "swing.evening_processed",
                        day=report.day.isoformat(),
                        filled=len(report.filled),
                        closed=len(report.closed),
                        planned=len(report.planned),
                        regime_ok=report.regime_ok,
                    )
                    await announce(settings, report, logger)
                if waiting:
                    logger.warning("swing.waiting_for_candles", **waiting)
                    # The day exists at the broker: look again next time round, not in an hour.
                    last_fetch = None
                if portfolio_active and await paper_portfolio_enabled():
                    try:
                        outcome = await run_portfolio(settings, now)
                        if outcome.get("waiting"):
                            logger.warning("portfolio.waiting", **outcome["waiting"])
                            last_fetch = None
                    except Exception:
                        # A portfolio failure never stops the swing desk's evening.
                        logger.exception("portfolio.cycle_failed")
                if portfolio_active and await v3g_enabled():
                    try:
                        outcome = await run_v3g(settings, now)
                        if outcome.get("waiting"):
                            logger.warning("portfolio.v3g_waiting", **outcome["waiting"])
                            last_fetch = None
                    except Exception:
                        # Its own try: a V3G failure never stops the swing desk or the paper desk.
                        logger.exception("portfolio.v3g_cycle_failed")
        except Exception:
            logger.exception("swing.worker_cycle_failed")
        await asyncio.sleep(POLL_SECONDS)


if __name__ == "__main__":
    asyncio.run(run())
