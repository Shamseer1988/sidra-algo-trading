"""Scanner process entry point.

Handles continuous market-data streaming, candle aggregation, and paper strategy scanning.
"""

import asyncio
import contextlib
import time
from datetime import UTC, date, datetime

import structlog
from redis.asyncio import Redis

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.request_redis import CONNECTION_CHECKS
from app.db.session import SessionLocal
from app.services import exit_sweep_watch, watchlist_store
from app.services.broker_controls import load_broker_controls
from app.services.build_info import build_commit
from app.services.candle_aggregation import (
    CANDLE_SOURCE_KEY,
    CandleAggregationService,
    MarketCalculationPersistenceService,
)
from app.services.data_quality import MarketDataQualityService
from app.services.firstock.market_data import FirstockMarketDataService
from app.services.indicator_settings import IndicatorSettings, overlay
from app.services.indicator_settings import load as load_indicators
from app.services.infra_telemetry import publish_host_snapshot
from app.services.paper_execution import PaperOrderManager
from app.services.scanner_liveness import Liveness, keep_beating
from app.services.scanner_orchestration import PaperScannerOrchestrator
from app.services.trading_calendar import MARKET_TIMEZONE, TradingCalendar, load_trading_calendar
from app.services.universe import ranking_is_on as universe_ranking_is_on
from app.services.universe import refresh_time as universe_refresh_time
from app.services.universe import refresh_universe
from app.services.upstox_backfill import backfill_daily_history, backfill_today_candles
from app.services.upstox_instruments import InstrumentRefreshError, refresh_is_due, refresh_upstox_instruments
from app.services.upstox_market_data import UpstoxMarketDataService, feed_subscriptions
from app.services.upstox_oauth import UpstoxOAuthError, load_access_token
from app.services.worker_alerts import (
    ALERT_AFTER_FAILURES,
    alert_worker_degraded,
    alert_worker_giving_up,
    alert_worker_recovered,
)
from app.services.worker_supervision import WORKER_STATE_KEY, RestartBackoff, completed_task_detail

# Late enough that every 3 PM TIME exit has had its candles; before the close.
PAPER_EOD_SQUARE_OFF = "15:25"

# Consecutive failed iterations before the worker hands the process back to
# the supervisor. At the loop's 30-second ceiling this is about ten minutes of
# a worker that is achieving nothing -- long enough that a blip, a restarting
# Redis or a brief network stall is ridden out, short enough that a structural
# fault costs minutes rather than the four days it once did.
GIVE_UP_AFTER_FAILURES = 20


async def _publish_worker_state(redis: Redis, status: str, detail: str, restart_count: int) -> None:
    await redis.hset(
        WORKER_STATE_KEY,
        mapping={
            "status": status,
            "detail": detail,
            "restart_count": str(restart_count),
            "updated_at": datetime.now(UTC).isoformat(),
        },
    )


async def _announce_start(redis: Redis, logger) -> None:  # noqa: ANN001 - a structlog logger
    """Say the worker is up, and survive Redis not being ready to hear it.

    This was an unguarded await, and it sat above the loop's try, so the first
    thing the worker did was the one thing that could kill it outright. Redis
    answers every command with BusyLoadingError while it reads its dump back
    after a restart -- a condition it reports precisely because it is
    temporary -- and that error left run(), left asyncio.run(), and ended the
    process. Docker restarted it into a Redis that was still loading.

    Each restart costs far more than the announcement is worth: the worker
    re-runs the whole intraday backfill, twenty-eight instruments at a few
    seconds each, and until that finishes the newest candle it can see is
    minutes old -- so entries fire late in a clump and the exit manager
    refuses to judge a target it cannot measure. One position sat more than an
    hour past its target this way.

    Every other state publish is already either inside the loop's try or
    wrapped. This one is now too: a failure here is logged and the loop starts
    anyway, where the ordinary backoff will retry against Redis.
    """
    try:
        await _publish_worker_state(redis, "RUNNING", "Scanner worker supervisor started", 0)
    except Exception as exc:
        logger.warning("scanner.worker_state_announce_failed", error=f"{type(exc).__name__}: {exc}")


async def _catch_up_today(settings, persistence, **kwargs) -> None:  # noqa: ANN001, ANN003
    """Fetch today's candles once more beside the loop. Logs a failure, never raises it."""
    logger = structlog.get_logger("scanner")
    try:
        filled = await backfill_today_candles(settings, persistence, **kwargs)
        logger.info("scanner.market_data_catchup_backfill", candles=filled)
    except Exception as exc:  # noqa: BLE001
        logger.warning("scanner.market_data_catchup_failed", error=str(exc))


async def _cancel(task: asyncio.Task[None] | None) -> None:
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def run() -> None:
    # ``settings`` is rebound each session to an overlay carrying the stored
    # indicator periods; ``base_settings`` stays the environment underneath it.
    base_settings = get_settings()
    settings = base_settings
    configure_logging(settings.log_level)
    logger = structlog.get_logger("scanner")
    redis = Redis.from_url(str(settings.redis_url), decode_responses=True, **CONNECTION_CHECKS)
    market_data_task: asyncio.Task[None] | None = None
    aggregation: CandleAggregationService | None = None
    active_broker: str | None = None
    active_token: str | None = None
    market_data_started_at: float | None = None
    market_data_catchup_done = False
    catchup_task: asyncio.Task[None] | None = None
    active_persistence: MarketCalculationPersistenceService | None = None
    active_benchmark: str | None = None
    last_heartbeat = 0.0
    last_heartbeat_log = 0.0
    # The indicator periods now live in the database with the environment as a
    # fallback. Resolved per session rather than per loop: changing an EMA
    # period mid-session would give one day's data two meanings, and the candle
    # timeframe is what ticks are bucketed into, so changing that mid-session
    # corrupts the session instead of re-measuring it.
    indicators: IndicatorSettings | None = None
    indicators_session: date | None = None
    # The watchlist and benchmark saved in Strategies > Subscriptions, layered
    # over UPSTOX_SUBSCRIPTIONS. Resolved once a session like the indicator
    # periods, and re-read until 9:00 AM IST so a change made before the open
    # applies that morning. After 9:00 it waits for the next session: one
    # day's scan is never two different lists.
    active_watchlist: watchlist_store.SavedWatchlist | None = None
    watchlist_session: date | None = None
    last_watchlist_check = 0.0
    last_instrument_check = 0.0
    last_universe_refresh: object = None
    # The day the end-of-day paper square-off last ran, so it runs once.
    last_paper_square_off: object = None
    market_data_backoff = RestartBackoff()
    loop_backoff = RestartBackoff(maximum_seconds=30)
    # Whether the operator has been told the scanner stopped. Kept so the
    # recovery message is only sent to someone who got the alarm.
    degraded_alerted = False
    calendar = TradingCalendar.from_settings(settings)
    logger.info(
        "scanner.worker_started", mode=settings.application_mode, live_trading_enabled=settings.live_trading_enabled
    )
    await _announce_start(redis, logger)
    liveness = Liveness()
    heartbeat_task = asyncio.create_task(keep_beating(redis, liveness, logger), name="scanner-heartbeat")
    try:
        while True:
            try:
                now = time.monotonic()
                liveness.progressed()
                if now - last_heartbeat >= 30:
                    await publish_host_snapshot(
                        redis, "compute-scanner", "Proxmox VM 161 · Scanner", commit=build_commit()
                    )
                    # From this host, because the exit sweep runs on the NAS: if
                    # that process dies, nothing there can report it. Never raises.
                    await exit_sweep_watch.watch(redis, base_settings, calendar)
                    last_heartbeat = now

                requested_state = await redis.get("scanner:control_state") or "STOPPED"
                broker_controls = await load_broker_controls(redis)
                selected_broker = broker_controls.active_broker

                session_today = datetime.now(UTC).astimezone(MARKET_TIMEZONE).date()
                if indicators is None or indicators_session != session_today:
                    async with SessionLocal() as db:
                        resolved = await load_indicators(db, base_settings)
                        try:
                            calendar = await load_trading_calendar(db, base_settings)
                        except Exception:  # noqa: BLE001
                            calendar = TradingCalendar.from_settings(base_settings)
                    if indicators is not None and resolved != indicators:
                        # Saved during the previous session and taking effect
                        # now. Logged rather than silent: an operator comparing
                        # two sessions needs to know the measurement changed.
                        logger.info(
                            "scanner.indicator_settings_changed",
                            session=session_today.isoformat(),
                            **resolved.model_dump(),
                        )
                        # Rebuilt below, because the aggregator buckets ticks by
                        # the timeframe it was constructed with.
                        aggregation = None
                        active_broker = None
                    indicators = resolved
                    indicators_session = session_today

                local_now = datetime.now(UTC).astimezone(MARKET_TIMEZONE)
                pre_open = (local_now.hour, local_now.minute) < watchlist_store.PRE_OPEN_CUTOFF
                if watchlist_session != session_today or (pre_open and now - last_watchlist_check >= 60):
                    last_watchlist_check = now
                    async with SessionLocal() as db:
                        resolved_watchlist = await watchlist_store.load(db)
                    if watchlist_session is not None and resolved_watchlist != active_watchlist:
                        logger.info(
                            "scanner.watchlist_changed",
                            session=session_today.isoformat(),
                            shares=len(resolved_watchlist.instruments) if resolved_watchlist else None,
                            benchmark=resolved_watchlist.benchmark if resolved_watchlist else None,
                        )
                        # The feed is restarted on the new list (see the broker check below).
                        aggregation = None
                        active_broker = None
                    active_watchlist = resolved_watchlist
                    watchlist_session = session_today
                settings = overlay(watchlist_store.apply(base_settings, active_watchlist), indicators)

                if market_data_task and market_data_task.done():
                    detail = completed_task_detail(market_data_task)
                    if requested_state == "RUNNING":
                        delay = market_data_backoff.record_failure(now)
                        logger.warning(
                            "scanner.market_data_task_ended",
                            provider=active_broker,
                            detail=detail,
                            restart_in_seconds=delay,
                            restart_count=market_data_backoff.failures,
                        )
                        await _publish_worker_state(
                            redis,
                            "DEGRADED",
                            f"{detail}; retrying in {delay:g} seconds",
                            market_data_backoff.failures,
                        )
                    else:
                        market_data_backoff.reset()
                    market_data_task = None
                    aggregation = None
                    active_broker = None
                    market_data_started_at = None
                elif (
                    market_data_task
                    and market_data_started_at is not None
                    and now - market_data_started_at >= 60
                    and market_data_backoff.failures
                ):
                    market_data_backoff.reset()
                    await _publish_worker_state(redis, "RUNNING", "Market-data task is stable", 0)

                # Check for Upstox token changes or renewal
                current_token: str | None = None
                if selected_broker == "UPSTOX":
                    try:
                        current_token = await load_access_token(settings)
                    except UpstoxOAuthError:
                        current_token = None

                    if active_token != current_token and market_data_task:
                        logger.info("scanner.token_updated_reconnecting", provider=selected_broker)
                        market_data_task.cancel()
                        await asyncio.gather(market_data_task, return_exceptions=True)
                        market_data_task = None
                        aggregation = None
                        active_broker = None
                        market_data_started_at = None
                        market_data_backoff.reset()

                    if now - last_instrument_check >= 300:
                        last_instrument_check = now
                        try:
                            with liveness.long_step():
                                if await refresh_is_due(settings):
                                    refreshed = await refresh_upstox_instruments(settings)
                                    logger.info("scanner.upstox_instruments_refreshed", missing_keys=refreshed.missing_keys)
                        except InstrumentRefreshError as exc:
                            logger.warning("scanner.upstox_instruments_refresh_failed", error=str(exc))

                if requested_state == "RUNNING" and selected_broker != active_broker and market_data_task:
                    market_data_task.cancel()
                    await asyncio.gather(market_data_task, return_exceptions=True)
                    market_data_task = None
                    aggregation = None
                    active_broker = None
                    market_data_started_at = None
                    market_data_backoff.reset()

                if (
                    requested_state == "RUNNING"
                    and selected_broker != "NONE"
                    and market_data_task is None
                    and market_data_backoff.ready(now)
                ):
                    with liveness.long_step():
                        await _cancel(catchup_task)  # It belongs to the feed being replaced.
                        catchup_task = None
                        benchmark = (
                            settings.upstox_nifty_benchmark_key
                            if selected_broker == "UPSTOX"
                            else settings.nifty_benchmark_token
                        )
                        data_quality = MarketDataQualityService(settings, redis, calendar)
                        scanner = PaperScannerOrchestrator(settings, redis, benchmark, settings_cache_ttl_seconds=2.0)
                        persistence = MarketCalculationPersistenceService(
                            settings,
                            redis,
                            scanner.on_completed_candle,
                            benchmark,
                            data_quality=data_quality,
                            calendar=calendar,
                        )
                        aggregation = CandleAggregationService(
                            settings.candle_timeframe_seconds,
                            persistence.persist_completed,
                            calendar=calendar,
                            data_quality=data_quality,
                        )

                        # Daily candles first: the warm-up reads them once, and gaps and
                        # prior-day levels come from what it read. Fetched after it, the
                        # previous close stays a session old until the next restart.
                        if selected_broker == "UPSTOX":
                            try:
                                await backfill_daily_history(
                                    settings, persistence, access_token=current_token, benchmark_key=benchmark
                                )
                            except Exception as exc:
                                logger.warning("scanner.upstox_daily_backfill_failed", error=str(exc))

                        # Warm up rolling indicator engine in 3 batched SQL queries before live ticks arrive.
                        try:
                            today_session = datetime.now(UTC).astimezone(MARKET_TIMEZONE).date()
                            await persistence.warmup_session(today_session, feed_subscriptions(settings))
                        except Exception as exc:
                            logger.warning("scanner.rolling_warmup_failed", error=str(exc))

                        if selected_broker == "UPSTOX":
                            # Backfill today's intraday history so Opening Range & Indicators are ready immediately
                            try:
                                logger.info("scanner.starting_intraday_backfill", provider="UPSTOX")
                                await backfill_today_candles(
                                    settings,
                                    persistence,
                                    access_token=current_token,
                                    benchmark_key=benchmark,
                                    calendar=calendar,
                                )
                            except Exception as exc:
                                logger.warning("scanner.upstox_backfill_failed", error=str(exc))

                            service = UpstoxMarketDataService(
                                settings, redis, aggregation.consume, current_token, aggregation.observe_official
                            )
                            active_token = current_token
                        else:
                            service = FirstockMarketDataService(settings, redis, aggregation.consume)
                            logger.warning(
                                "scanner.no_intraday_backfill",
                                provider=selected_broker,
                                detail=(
                                    "This provider has no historical intraday backfill; the opening "
                                    "range and session indicators only become trustworthy once the live "
                                    "feed has covered the whole session. Until then the data-quality "
                                    "gate suppresses signals for instruments with missing candle buckets."
                                ),
                            )

                        market_data_task = asyncio.create_task(
                            service.run_forever(), name=f"{selected_broker.lower()}-feed"
                        )
                        market_data_started_at = now
                        market_data_catchup_done = selected_broker != "UPSTOX"
                        active_persistence = persistence
                        active_benchmark = benchmark
                        active_broker = selected_broker
                        logger.info("scanner.market_data_started", provider=selected_broker, benchmark=benchmark)
                elif requested_state != "RUNNING" and market_data_task and not market_data_task.done():
                    market_data_task.cancel()
                    await asyncio.gather(market_data_task, return_exceptions=True)
                    market_data_task = None
                    aggregation = None
                    active_broker = None
                    active_token = None
                    market_data_started_at = None
                    market_data_backoff.reset()
                    logger.info("scanner.market_data_stopped")
                elif requested_state == "RUNNING" and selected_broker == "NONE":
                    active_broker = None
                    active_token = None

                if aggregation is not None:
                    await aggregation.flush_expired()

                if (
                    not market_data_catchup_done
                    and market_data_task is not None
                    and not market_data_task.done()
                    and market_data_started_at is not None
                    and now - market_data_started_at >= 150
                    and active_persistence is not None
                ):
                    # A mid-session (re)start leaves a 1-2 candle seam: the intraday
                    # backfill lags the last closed minute, and the live feed only
                    # captures buckets after the websocket connects. Once the feed has
                    # been stable for a bit, re-run the (idempotent) intraday backfill
                    # to fill that gap before the data-quality gate locks the session.
                    # In its own task: five hundred requests take minutes, and this loop
                    # has to keep recording the quiet minutes that pass meanwhile.
                    market_data_catchup_done = True
                    catchup_task = asyncio.create_task(
                        _catch_up_today(
                            settings,
                            active_persistence,
                            access_token=current_token,
                            benchmark_key=active_benchmark,
                            calendar=calendar,
                        ),
                        name="intraday-catchup",
                    )

                if (
                    requested_state == "RUNNING"
                    and selected_broker == "UPSTOX"
                    and await universe_ranking_is_on(settings)
                ):
                    market_now = datetime.now(UTC)
                    market_status = calendar.status_at(market_now)
                    local_hhmm = market_now.astimezone(MARKET_TIMEZONE).strftime("%H:%M")
                    today = market_now.astimezone(MARKET_TIMEZONE).date()
                    # The saved time, not the environment's: this is read only
                    # while today's refresh is still pending, so it costs one
                    # query per loop before the ranking is built and none after.
                    if (
                        market_status.trading_day
                        and last_universe_refresh != today
                        and local_hhmm >= await universe_refresh_time(settings)
                    ):
                        try:
                            with liveness.long_step():
                                summary = await refresh_universe(settings, today)
                            last_universe_refresh = today
                            logger.info("scanner.universe_refreshed", **summary)
                        except Exception as exc:
                            logger.warning("scanner.universe_refresh_failed", error=str(exc))

                # Paper positions the 3 PM square-off could not reach (no candle
                # after 3 PM, or a TIME order only partly filled). Paper only:
                # it closes simulated positions and touches nothing at a broker.
                market_now = datetime.now(UTC)
                local_market = market_now.astimezone(MARKET_TIMEZONE)
                if (
                    last_paper_square_off != local_market.date()
                    and local_market.strftime("%H:%M") >= PAPER_EOD_SQUARE_OFF
                    and calendar.status_at(market_now).trading_day
                ):
                    last_paper_square_off = local_market.date()
                    try:
                        swept = await PaperOrderManager().square_off_session(local_market.date())
                        logger.info("scanner.paper_eod_square_off", positions=swept)
                    except Exception as exc:
                        logger.warning("scanner.paper_eod_square_off_failed", error=str(exc))

                if now - last_heartbeat_log >= 30:
                    logger.info("scanner.worker_heartbeat", status=requested_state, provider=active_broker)
                    if aggregation is not None:
                        logger.info(
                            "scanner.candle_source",
                            official=aggregation.official_count,
                            built=aggregation.built_count,
                        )
                        # For Diagnostics > Check today; gone soon after the feed stops.
                        await redis.hset(
                            CANDLE_SOURCE_KEY,
                            mapping={"official": aggregation.official_count, "built": aggregation.built_count},
                        )
                        await redis.expire(CANDLE_SOURCE_KEY, 120)
                    last_heartbeat_log = now

                if loop_backoff.failures and market_data_backoff.failures == 0:
                    # A prior iteration failed and published DEGRADED; the loop has since
                    # recovered and market-data is healthy, so clear the stale state.
                    with contextlib.suppress(Exception):
                        await _publish_worker_state(
                            redis, "RUNNING", "Scanner worker recovered after a transient error", 0
                        )
                if degraded_alerted:
                    # The operator was told this had stopped. Close it, or the
                    # next alarm is one they have learned to ignore.
                    await alert_worker_recovered(settings, after_failures=loop_backoff.failures)
                    degraded_alerted = False
                loop_backoff.reset()
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                delay = loop_backoff.record_failure()
                logger.exception("scanner.worker_iteration_failed", error=str(exc), retry_in_seconds=delay)
                if loop_backoff.failures == ALERT_AFTER_FAILURES:
                    # Once, on the way past, not every thirty seconds.
                    degraded_alerted = True
                    await alert_worker_degraded(settings, error=str(exc), failures=loop_backoff.failures)
                with contextlib.suppress(Exception):
                    await _publish_worker_state(
                        redis,
                        "DEGRADED",
                        f"Worker iteration failed: {type(exc).__name__}; retrying in {delay:g} seconds",
                        loop_backoff.failures,
                    )
                if loop_backoff.failures >= GIVE_UP_AFTER_FAILURES:
                    # Give the process back to the supervisor rather than
                    # retrying something structural forever.
                    #
                    # Retrying suits a blip. It does not suit a worker holding
                    # an engine built against an address that cannot work:
                    # that state is decided once, at import, so every one of
                    # these iterations was always going to fail the same way.
                    # The loop retried it every thirty seconds for four days,
                    # stored no candles, and placed no orders on three trading
                    # days. Exiting re-runs the startup that chose the address.
                    logger.error(
                        "scanner.worker_giving_up",
                        error=str(exc),
                        consecutive_failures=loop_backoff.failures,
                        detail="every iteration has failed; exiting so the supervisor restarts this process",
                    )
                    with contextlib.suppress(Exception):
                        await _publish_worker_state(
                            redis,
                            "DEGRADED",
                            f"{loop_backoff.failures} consecutive failures ({type(exc).__name__}); restarting",
                            loop_backoff.failures,
                        )
                    await alert_worker_giving_up(settings, error=str(exc), failures=loop_backoff.failures)
                    raise SystemExit(1) from exc
                await asyncio.sleep(delay)
    except asyncio.CancelledError:
        logger.info("scanner.worker_stopped")
        raise
    finally:
        if market_data_task and not market_data_task.done():
            market_data_task.cancel()
            await asyncio.gather(market_data_task, return_exceptions=True)
        await _cancel(catchup_task)
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(run())
