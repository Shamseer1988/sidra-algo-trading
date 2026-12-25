"""APScheduler-powered morning Upstox token renewal.

Schedules a CronTrigger job at **08:30 AM IST, Monday–Friday** that:
  1. Checks the NSE TradingCalendar to skip exchange holidays.
  2. Runs the headless auto-login flow (``perform_auto_login``).
  3. Logs the result to the ``audit_logs`` table.
  4. Sends a Telegram notification on success or failure.

The scheduler is attached to the FastAPI lifespan so it starts with the
API container and shuts down cleanly.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from html import escape

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.core.config import Settings
from app.db.models import AuditLog
from app.db.session import SessionLocal
from app.services.trading_calendar import MARKET_TIMEZONE, TradingCalendar, load_trading_calendar
from app.services.upstox_auto_auth import UpstoxAutoAuthError, perform_auto_login

logger = structlog.get_logger("scheduler")
_active_scheduler: AsyncIOScheduler | None = None


def active_scheduler() -> AsyncIOScheduler | None:
    """Return the running process-wide APScheduler instance, if started."""
    return _active_scheduler


# Redis key that surfaces the last auto-auth result to the status API
AUTO_AUTH_STATUS_KEY = "upstox:auto_auth:last_result"


async def _effective_calendar(settings: Settings, fallback: TradingCalendar) -> TradingCalendar:
    """Resolve DB-stored calendar overrides on top of .env settings, falling back cleanly if DB is stubbed."""
    try:
        async with SessionLocal() as session:
            return await load_trading_calendar(session, settings)
    except Exception:  # noqa: BLE001
        return fallback


async def _persist_audit(event_type: str, metadata: dict) -> None:
    """Write an audit-log row for the auto-auth attempt."""
    try:
        async with SessionLocal() as session:
            session.add(
                AuditLog(
                    user_id=None,
                    event_type=event_type,
                    metadata_json=metadata,
                )
            )
            await session.commit()
    except Exception:
        logger.exception("scheduler.audit_write_failed")


async def _active_account_label() -> str:
    """Which Upstox account the alert is about: "Account 1" or "Account 2" (Settings > Connections)."""
    from app.services import upstox_accounts

    try:
        return upstox_accounts.LABELS[await upstox_accounts.active_account()]
    except Exception:  # noqa: BLE001 - an alert must still go out
        logger.warning("scheduler.active_account_unreadable")
        return "UNKNOWN (active account record unreadable)"


async def send_auto_auth_telegram_alert(
    settings: Settings,
    trigger: str,
    success: bool,
    expires_at: str | datetime | None = None,
    error: str | None = None,
    account_label: str | None = None,
) -> None:
    """Send a rich Telegram alert with detailed status of Upstox session renewal.

    ``account_label`` names the account when it is not the active one (the swing
    desk's own); None means the active account, as before.
    """
    try:
        from zoneinfo import ZoneInfo

        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective_settings = await configured_settings(settings)
        if not effective_settings.telegram_is_configured:
            logger.debug("scheduler.telegram_skipped_not_configured")
            return

        ist = ZoneInfo("Asia/Kolkata")
        now_ist = datetime.now(UTC).astimezone(ist).strftime("%d-%b-%Y %I:%M:%S %p")

        mobile = settings.upstox_mobile_number
        masked_mobile = f"{mobile[:3]}****{mobile[-3:]}" if mobile and len(mobile) >= 6 else "N/A"
        account_label = account_label or await _active_account_label()

        if success:
            exp_str = "Unknown"
            if expires_at:
                if isinstance(expires_at, str):
                    exp_dt = datetime.fromisoformat(expires_at).astimezone(ist)
                else:
                    exp_dt = expires_at.astimezone(ist)
                exp_str = exp_dt.strftime("%d-%b-%Y %I:%M:%S %p")

            text = (
                "🔔 <b>UPSTOX SESSION RENEWAL</b>\n\n"
                "✅ <b>Status:</b> Success\n"
                f"⚙️ <b>Trigger:</b> {trigger}\n"
                f"⏰ <b>Renewed At:</b> {now_ist} IST\n"
                f"📅 <b>Token Expires:</b> {exp_str} IST\n"
                f"🏦 <b>Upstox account:</b> {account_label}\n"
                f"📱 <b>Mobile:</b> {masked_mobile}\n"
                "🔐 <b>Auth:</b> TOTP + 2FA PIN (Automated)\n\n"
                "🟢 <i>Market scanner feed is ready for the session.</i>"
            )
        else:
            text = (
                "🚨 <b>UPSTOX SESSION RENEWAL FAILED</b>\n\n"
                "❌ <b>Status:</b> Failed\n"
                f"⚙️ <b>Trigger:</b> {trigger}\n"
                f"⏰ <b>Attempted At:</b> {now_ist} IST\n"
                f"🏦 <b>Upstox account:</b> {account_label}\n"
                f"📱 <b>Mobile:</b> {masked_mobile}\n"
                f"⚠️ <b>Error:</b> <code>{error or 'Unknown error'}</code>\n\n"
                "👉 <i>Please renew access manually from the Settings panel.</i>"
            )

        tg = TelegramNotificationService(effective_settings)
        await tg.send_message(text, parse_mode="HTML")
        logger.info("scheduler.telegram_alert_sent", trigger=trigger, success=success)
    except Exception as exc:
        logger.warning("scheduler.telegram_alert_failed", error=str(exc))


async def run_upstox_auto_renewal(
    settings: Settings,
    calendar: TradingCalendar,
    trigger: str = "Scheduled (08:30 AM IST)",
    account: str | None = None,
) -> dict | None:
    """Execute the morning token renewal if today is a trading day.

    Returns the renewal metadata dict on success, or None if skipped/failed.
    """
    from app.services import upstox_accounts

    label = upstox_accounts.LABELS.get(account) if account else None
    now_utc = datetime.now(UTC)
    market_status = calendar.status_at(now_utc)

    if not market_status.trading_day:
        logger.info(
            "scheduler.auto_renewal_skipped",
            reason=market_status.reason,
            date=now_utc.date().isoformat(),
        )
        return None

    logger.info("scheduler.auto_renewal_starting", trigger=trigger, date=now_utc.date().isoformat())

    try:
        result = await perform_auto_login(settings, account)
        await _persist_audit(
            "scheduler.upstox_auto_auth_success",
            {
                "expires_at": result["expires_at"],
                "renewed_at": result["renewed_at"],
                "trigger": trigger,
            },
        )
        await send_auto_auth_telegram_alert(
            settings=settings,
            account_label=label,
            trigger=trigger,
            success=True,
            expires_at=result["expires_at"],
        )
        logger.info("scheduler.auto_renewal_completed", expires_at=result["expires_at"])
        return result
    except UpstoxAutoAuthError as exc:
        error_msg = str(exc)
        await _persist_audit("scheduler.upstox_auto_auth_failed", {"error": error_msg, "trigger": trigger})
        await send_auto_auth_telegram_alert(
            settings=settings,
            account_label=label,
            trigger=trigger,
            success=False,
            error=error_msg,
        )
        logger.error("scheduler.auto_renewal_failed", error=error_msg)
        return None
    except Exception as exc:
        error_msg = f"{type(exc).__name__}: {exc}"
        await _persist_audit("scheduler.upstox_auto_auth_error", {"error": error_msg, "trigger": trigger})
        await send_auto_auth_telegram_alert(
            settings=settings,
            account_label=label,
            trigger=trigger,
            success=False,
            error=error_msg,
        )
        logger.exception("scheduler.auto_renewal_unexpected_error")
        return None


async def _publish_status_to_redis(settings: Settings, status_data: dict) -> None:
    """Store last auto-auth result in Redis for the status API."""
    try:
        from redis.asyncio import Redis

        redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
        try:
            import json

            await redis.set(AUTO_AUTH_STATUS_KEY, json.dumps(status_data), ex=86400)
        finally:
            await redis.aclose()
    except Exception:
        logger.warning("scheduler.redis_status_publish_failed")


def _make_fyers_refresh_job(settings: Settings, calendar: TradingCalendar):
    """08:25 IST on trading days: renew the Fyers access token from the refresh token and the PIN.

    Silent unless Fyers is set up with the morning refresh on (Settings >
    Connections). Login only: no order path reads the Fyers token yet. Tells
    Telegram how it went, and warns two days before the refresh token runs out,
    when a manual login is due.
    """

    async def _job() -> None:
        from app.services import fyers_auth
        from app.services.credential_store import effective_settings

        today = datetime.now(UTC).astimezone(MARKET_TIMEZONE).date()
        effective_cal = await _effective_calendar(settings, calendar)
        if effective_cal.session_for(today) is None:
            return
        effective = await effective_settings(settings)
        if not effective.fyers_auto_refresh_is_configured:
            logger.info("scheduler.fyers_refresh_not_configured")
            return
        try:
            expires_at = await fyers_auth.refresh_access_token(effective)
        except fyers_auth.FyersAuthError as exc:
            await _persist_audit("scheduler.fyers_refresh_failed", {"error": str(exc)})
            await _send_alert(settings, f"🚨 <b>FYERS TOKEN REFRESH FAILED</b>\n\n⚠️ {exc}")
            return
        await _persist_audit("scheduler.fyers_refreshed", {"expires_at": expires_at.isoformat()})
        lines = [
            "🔔 <b>FYERS TOKEN REFRESH</b>\n",
            "✅ <b>Status:</b> Success",
            f"📅 <b>Token Expires:</b> {expires_at.astimezone(MARKET_TIMEZONE):%d-%b-%Y %I:%M %p} IST",
        ]
        refresh_until = await fyers_auth.valid_until(fyers_auth.REFRESH_ROW)
        if refresh_until and refresh_until - datetime.now(UTC) < timedelta(days=2):
            lines.append(
                f"⚠️ The refresh token runs out {refresh_until.astimezone(MARKET_TIMEZONE):%d-%b %I:%M %p} IST. "
                "Log in to Fyers from Settings > Connections before then."
            )
        await _send_alert(settings, "\n".join(lines))

    return _job


async def _send_alert(settings: Settings, text: str) -> None:
    try:
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        if effective.telegram_is_configured:
            await TelegramNotificationService(effective).send_message(text, parse_mode="HTML")
    except Exception as exc:  # noqa: BLE001 - an alert failure never fails the job
        logger.warning("scheduler.alert_failed", error=str(exc))


def _make_job_func(settings: Settings, calendar: TradingCalendar):
    """Return the coroutine that APScheduler will call on each trigger."""

    async def _job() -> None:
        # Read at run time, so credentials entered in Settings > Connections
        # apply from the next morning without a restart. Nothing saved there
        # means the .env values, exactly as before.
        from app.services.credential_store import effective_settings

        effective = await effective_settings(settings)
        effective_cal = await _effective_calendar(settings, calendar)
        if not effective.upstox_auto_auth_is_configured:
            logger.info("scheduler.auto_renewal_not_configured")
        else:
            result = await run_upstox_auto_renewal(effective, effective_cal)
            status_data = {
                "last_run_at": datetime.now(UTC).isoformat(),
                "success": result is not None,
                "expires_at": result["expires_at"] if result else None,
                "error": None if result else "See audit logs for details",
            }
            await _publish_status_to_redis(settings, status_data)
        # The swing desk's own account, when it trades on the one that is not
        # active. After the active account, and separately: a failure here is
        # that account's alone and never touches the intraday login above.
        await _renew_swing_account(settings, effective_cal)

    return _job


async def _renew_swing_account(settings: Settings, calendar: TradingCalendar) -> None:
    """Log in the other Upstox account, on a day a desk needs it for real orders. Never raises.

    Runs after the market data account's login and apart from it: whatever
    happens here is this account's alone.
    """
    from app.services import upstox_accounts
    from app.services.credential_store import account_settings
    from app.services.live_execution_gateway import upstox_accounts_in_use

    try:
        if not calendar.status_at(datetime.now(UTC)).trading_day:
            return
        async with SessionLocal() as session:
            accounts = await upstox_accounts_in_use(session)
        for account in accounts[1:]:
            label = upstox_accounts.LABELS[account]
            trigger = f"Scheduled (08:30 AM IST), live orders {label}"
            named = await account_settings(settings, account)
            if not named.upstox_auto_auth_is_configured:
                logger.info("scheduler.auto_renewal_not_configured", account=account)
                await send_auto_auth_telegram_alert(
                    settings=named,
                    trigger=trigger,
                    success=False,
                    error="Auto-login is not set up for this account (Settings > Connections).",
                    account_label=label,
                )
                continue
            await run_upstox_auto_renewal(named, calendar, trigger=trigger, account=account)
    except Exception:  # noqa: BLE001 - the active account's login has already run
        logger.exception("scheduler.swing_account_renewal_failed")


def _make_broker_figures_job(settings: Settings):
    """Fetch the broker's own figures for the session that just ended.

    Skips itself on a day this system placed no live orders, which is what
    makes it harmless on a paper-only deployment: there is nothing at the
    broker to reconcile against, and asking would only produce an empty report
    and an audit entry nobody needs.

    Read-only at the broker. The client it uses has no method that can place,
    modify or cancel an order.
    """

    async def _job() -> None:
        from sqlalchemy import select

        from app.db.models import LiveOrderSubmission
        from app.db.session import SessionLocal
        from app.services import broker_day_figures, live_fills
        from app.services.live_execution_gateway import upstox_token_for
        from app.services.trade_counter import LIVE_PLACED_STATUSES, session_bounds_utc
        from app.services.upstox_orders import UpstoxError, UpstoxReportClient, UpstoxSession

        session_date = datetime.now(UTC).astimezone(MARKET_TIMEZONE).date()
        start, end = session_bounds_utc(session_date)
        async with SessionLocal() as db:
            placed = await db.scalar(
                select(LiveOrderSubmission.id)
                .where(
                    LiveOrderSubmission.created_at >= start,
                    LiveOrderSubmission.created_at < end,
                    LiveOrderSubmission.status.in_(LIVE_PLACED_STATUSES),
                )
                .limit(1)
            )
        if placed is None:
            logger.info("scheduler.broker_figures_skipped", reason="no live orders today", date=str(session_date))
            return

        # The account the intraday desk's orders go to: the figures are that account's.
        async with SessionLocal() as db:
            token = await upstox_token_for(settings, db)
        if not token:
            logger.warning("scheduler.broker_figures_skipped", reason="no upstox access token")
            await _persist_audit("scheduler.broker_figures_skipped", {"reason": "no_access_token"})
            return

        # Before the figures, the fills. The recorder inside reconciliation only
        # runs while the deployment is armed and the exchange is open, so an
        # activation that lapsed in the afternoon would leave that afternoon's
        # trades priced by the simulator for good. This catches them once, after
        # the close, while the order book still holds the day.
        try:
            async with SessionLocal() as db:
                recorded = await live_fills.sweep_session_fills(settings, db, session_date)
            if recorded:
                logger.info("scheduler.fills_swept", date=str(session_date), submissions=recorded)
        except Exception as error:  # noqa: BLE001 - the figures fetch is the job; this is a bonus
            logger.warning("scheduler.fills_sweep_failed", error=str(error))

        client = UpstoxReportClient(settings, UpstoxSession(access_token=token))
        try:
            async with SessionLocal() as db:
                report = await broker_day_figures.sync_days(db, client, session_date, session_date)
                await db.commit()
        except UpstoxError as error:
            logger.warning("scheduler.broker_figures_failed", error=str(error))
            await _persist_audit("scheduler.broker_figures_failed", {"error": str(error)})
            return

        logger.info(
            "scheduler.broker_figures_recorded",
            date=str(session_date),
            recorded=report.recorded,
            requests=report.requests,
        )

    return _job


# Far enough back to cover a long weekend and a public holiday either side of
# it, and no further. A day the broker has not settled within a week is a day
# somebody has to look at; asking about it every morning forever is not a fix.
SETTLEMENT_LOOKBACK_DAYS = 7


# How long a submission must have existed before a scheduled pass asks the
# broker about it. A PREPARED row is written one line before the order is sent,
# so looking immediately would be asking about an order that is still in flight
# and counting the miss against a budget of three attempts.
# Kept as a name because the scheduler reads it, but owned by the module that
# decides what "in flight" means, so the gate and this sweep cannot disagree.
from app.services.live_order_recovery import IN_FLIGHT_SECONDS as RESOLUTION_SETTLE_SECONDS  # noqa: E402


def _make_submission_recovery_job(settings: Settings):
    """Resolve submissions whose outcome was never learned.

    An UNKNOWN is the one state that cannot be left alone: until it is settled
    there may be a live order, and therefore live exposure, that nothing else in
    this system knows about. ``live_order_recovery`` has always been able to
    answer the question -- it looks our own client order id up in the broker's
    book -- and until now nothing called it except an operator clicking a
    button. On an unattended deployment that is not a recovery path, it is a
    notification that trading has stopped: the readiness gate counts an
    unresolved submission as blocking, so one ambiguous order ended the trading
    day until somebody noticed.

    Read-only at the broker, through the report adapter: resolving an uncertain
    order must never be able to place or cancel anything, or one uncertain order
    becomes two certain ones.

    Resolved against the broker each order was sent to rather than the one
    currently selected. Looking for it in the wrong order book would find
    nothing and escalate an order that is sitting there plainly visible.
    """

    async def _job() -> None:
        from app.db.session import SessionLocal
        from app.services.desks import normalise_desk
        from app.services.live_approval import expire_stale_approvals
        from app.services.live_execution_gateway import BrokerNotSelectedError, live_report_adapter
        from app.services.live_order_recovery import NEEDS_REVIEW, RESOLVED_PLACED, pending_resolution
        from app.services.live_order_recovery import resolve_submission as resolve

        if settings.application_mode != "LIVE" or not settings.live_trading_enabled:
            return

        before = datetime.now(UTC) - timedelta(seconds=RESOLUTION_SETTLE_SECONDS)
        escalated: list[str] = []
        resolved: list[str] = []
        async with SessionLocal() as db:
            expired = await expire_stale_approvals(db) if hasattr(db, "scalars") else 0
            rows = await pending_resolution(db, before=before)
            if not rows:
                if expired:
                    await db.commit()
                    logger.info("scheduler.stale_approvals_expired", count=expired)
                return
            for record in rows:
                try:
                    adapter = await live_report_adapter(
                        settings, db, record.broker or None, desk=normalise_desk(record.desk)
                    )
                except BrokerNotSelectedError as error:
                    logger.warning("scheduler.recovery_no_broker", error=str(error))
                    continue
                except Exception as error:  # noqa: BLE001 - one bad row must not stop the rest
                    # Deliberately before resolve(): a broker we cannot log in to
                    # has told us nothing about the order, and spending one of
                    # three attempts on that would escalate a resolvable
                    # submission for a reason that has nothing to do with it.
                    logger.warning("scheduler.recovery_login_failed", error=str(error))
                    continue
                result = await resolve(adapter, record)
                if result.status == RESOLVED_PLACED:
                    resolved.append(f"{record.trading_symbol} ({', '.join(result.broker_order_numbers)})")
                elif result.status == NEEDS_REVIEW:
                    escalated.append(f"{record.trading_symbol}: {result.detail}")
            await db.commit()

        logger.info(
            "scheduler.submission_recovery_ran",
            considered=len(rows),
            resolved=len(resolved),
            escalated=len(escalated),
        )
        if escalated:
            await _persist_audit("scheduler.submission_escalated", {"submissions": escalated})
        # Only the escalations are announced. A submission that resolved itself
        # is the machinery working, and an alert for every one of those is how
        # an operator learns to stop reading them -- while an escalation stops
        # live trading until a person acts, which is the one thing they cannot
        # find out from a container log.
        if escalated:
            await _announce_recovery(settings, escalated)

    return _job


async def _announce_recovery(settings: Settings, escalated: list[str]) -> None:
    """Tell the operator that an order needs them. Never raises."""
    try:
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        if not effective.telegram_is_configured:
            return
        lines = "\n".join(f"\u2022 {item}" for item in escalated)
        text = (
            "\U0001f6a8 <b>ORDER NEEDS REVIEW</b>\n\n"
            f"{lines}\n\n"
            "<i>Live trading is blocked until this is resolved. Check the broker's order book, "
            "then clear it on the Live readiness screen.</i>"
        )
        await TelegramNotificationService(effective).send_message(text, parse_mode="HTML")
    except Exception:  # noqa: BLE001 - an alert must not become a second failure
        logger.exception("scheduler.recovery_announce_failed")


def _make_settlement_catchup_job(settings: Settings):
    """Pick up the charges the evening pass was too early to see.

    Upstox publishes a session's charges after settlement, which is usually
    after the 18:00 fetch has already run and been handed a zero. ``settled_
    charges`` correctly refuses to record a zero as a cost, so without this the
    day keeps the realised figure, never gets a cost, and stays that way for
    good -- the broker's own screen and ours disagreeing forever over a number
    that was available the next morning.

    Runs before the open so it never competes with trading for the shared
    per-user rate limit, and spends nothing at all unless something is actually
    outstanding: no stored token, or no day in the window missing its charges,
    and it makes no request.
    """

    async def _job() -> None:
        from app.db.session import SessionLocal
        from app.services import broker_day_figures
        from app.services.live_execution_gateway import upstox_token_for
        from app.services.upstox_orders import UpstoxError, UpstoxReportClient, UpstoxSession

        today = datetime.now(UTC).astimezone(MARKET_TIMEZONE).date()
        begin = today - timedelta(days=SETTLEMENT_LOOKBACK_DAYS)

        async with SessionLocal() as db:
            # Two ways a day can still be outstanding, and the second is the
            # one 14 October fell into: a row whose charges have not settled,
            # or no row at all because the evening pass asked the broker before
            # it had settled the session and got nothing back. Asking only the
            # first question left that day's charges unfetched for good.
            waiting = await broker_day_figures.dates_awaiting_charges(db, begin, today)
            waiting |= await broker_day_figures.dates_missing_snapshot(db, begin, today)
        if not waiting:
            logger.info("scheduler.settlement_catchup_skipped", reason="nothing outstanding")
            return

        # The account the intraday desk's orders go to: the figures are that account's.
        async with SessionLocal() as db:
            token = await upstox_token_for(settings, db)
        if not token:
            logger.warning("scheduler.settlement_catchup_skipped", reason="no upstox access token")
            return

        client = UpstoxReportClient(settings, UpstoxSession(access_token=token))
        try:
            async with SessionLocal() as db:
                report = await broker_day_figures.sync_days(db, client, begin, today)
                await db.commit()
        except UpstoxError as error:
            logger.warning("scheduler.settlement_catchup_failed", error=str(error))
            await _persist_audit("scheduler.settlement_catchup_failed", {"error": str(error)})
            return

        logger.info(
            "scheduler.settlement_catchup_ran",
            waiting=len(waiting),
            recorded=report.recorded,
            skipped=len(report.days_skipped),
            requests=report.requests,
        )

    return _job


def calendar_note(calendar: TradingCalendar, now: datetime | None = None) -> str | None:
    """The calendar warning to add to the morning message, or None when there is none.

    Only WARNING produces a note. CRITICAL needs none here: on those days the
    open itself refuses at the calendar step, and that refusal is already the
    message the operator receives.
    """
    from app.services.trading_calendar import CalendarCoverageState

    today = (now or datetime.now(UTC)).astimezone(MARKET_TIMEZONE).date()
    coverage = calendar.coverage(today)
    if coverage.state == CalendarCoverageState.WARNING:
        return coverage.detail
    return None


async def send_session_open_alert(settings: Settings, result, *, calendar_warning: str | None = None) -> None:
    """Tell the operator what the scheduled open did, especially when it did nothing.

    A refusal is the message that matters most: an unattended system that
    declined to arm looks exactly like one that armed fine, right up until the
    day ends with no trades and nobody knows why.

    ``calendar_warning`` is appended when next year's NSE calendar is missing
    and the year end is near. It is sent even when session-open alerts are
    muted: it is the one notice that stands between the operator and a silent
    stop on 1 January.
    """
    try:
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        if not effective.telegram_is_configured:
            return

        ist = datetime.now(UTC).astimezone(MARKET_TIMEZONE).strftime("%d-%b-%Y %I:%M %p")
        if result.opened:
            # Optional only when the session actually opened. A session that did
            # NOT open is the morning's most important message -- it means
            # nothing will trade today -- and the branch below is never muted.
            from app.db.session import SessionLocal
            from app.services.notification_settings import wants

            async with SessionLocal() as session:
                if not await wants(session, "session_open_alerts") and not calendar_warning:
                    return
            expiry = (
                result.expires_at.astimezone(MARKET_TIMEZONE).strftime("%I:%M %p") if result.expires_at else "unknown"
            )
            text = (
                "\u2705 <b>Live session open</b>\n\n"
                f"\U0001f550 {ist} IST\n"
                f"\U0001f4dd {result.detail}\n"
                f"\u23f3 Activation expires <b>{expiry} IST</b>\n\n"
                "<i>Real orders can now be placed. Disarm at any time to stop.</i>"
            )
        else:
            findings = "".join(f"\n  \u2022 {item}" for item in result.findings[:5] if item)
            text = (
                "\u26d4 <b>Live session NOT opened</b>\n\n"
                f"\U0001f550 {ist} IST\n"
                f"\U0001f6d1 Stopped at: <b>{result.step}</b>\n"
                f"\U0001f4dd {result.detail}{findings}\n\n"
                "<i>Nothing is armed and the scanner was not started. "
                "No orders can be placed until this is resolved.</i>"
            )
        if calendar_warning:
            text += f"\n\n\U0001f4c5 <b>Calendar:</b> {calendar_warning}"
        await TelegramNotificationService(effective).send_message(text, parse_mode="HTML")
    except Exception as exc:
        logger.warning("scheduler.session_open_alert_failed", error=str(exc))


def _make_session_open_job(settings: Settings, calendar: TradingCalendar):
    """Reconcile, arm and start the scanner for today, or refuse and report.

    Scheduled after the 08:30 token renewal rather than alongside it: the
    reconcile needs a broker session, and two jobs racing for one would make
    the failure mode depend on which finished first.
    """

    async def _job() -> None:
        from app.services.live_session_open import open_live_session

        effective_cal = await _effective_calendar(settings, calendar)
        try:
            result = await open_live_session(settings, effective_cal)
        except Exception as exc:
            logger.exception("scheduler.session_open_unexpected_error")
            await _persist_audit("scheduler.live_session_open_error", {"error": f"{type(exc).__name__}: {exc}"})
            from app.services.live_session_open import OpenResult

            result = OpenResult(False, "unexpected", f"{type(exc).__name__}: {exc}")
        else:
            await _persist_audit(
                "scheduler.live_session_opened" if result.opened else "scheduler.live_session_refused",
                {"step": result.step, "detail": result.detail, "findings": result.findings},
            )
        logger.info("scheduler.session_open_finished", opened=result.opened, step=result.step)
        if result.step == "runtime":
            # A paper runtime: nothing to open, but the day must still be scanned.
            # On 8 Dec 2026 nothing started the scanner and no strategy ran until
            # 15:32. Only a failure is announced; a normal paper morning is quiet.
            from app.services.scanner_watchdog import send_watch_alert, start_paper_session

            paper = await start_paper_session(settings)
            await _persist_audit(
                "scheduler.paper_session_started" if paper.ok else "scheduler.paper_session_refused",
                {"step": paper.step, "detail": paper.detail},
            )
            if not paper.ok:
                await send_watch_alert(settings, paper)
        # A runtime that is not live refuses on every weekday by design; alerting
        # on that would train the operator to ignore this channel.
        if result.step != "runtime":
            try:
                warning = calendar_note(effective_cal)
            except Exception as exc:  # noqa: BLE001 - a note must never stop the morning alert
                logger.warning("scheduler.calendar_note_failed", error=str(exc))
                warning = None
            await send_session_open_alert(settings, result, calendar_warning=warning)

    return _job


def _make_depth_watch_job(settings: Settings, calendar: TradingCalendar):
    """Every five minutes of the session: is order-book depth arriving at all?"""

    async def _job() -> None:
        from datetime import time as clock

        from redis.asyncio import Redis

        from app.db.session import SessionLocal
        from app.services.depth_watch import check_and_alert

        now = datetime.now(UTC)
        status = (await _effective_calendar(settings, calendar)).status_at(now)
        # 09:20, not 09:15: the feed needs a few minutes after the open.
        if not status.trading_day or now.astimezone(MARKET_TIMEZONE).time() < clock(9, 20):
            return
        redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
        try:
            async with SessionLocal() as session:
                verdict = await check_and_alert(settings, session, redis)
        finally:
            await redis.aclose()
        if not verdict.ok:
            logger.warning("scheduler.depth_missing", detail=verdict.detail)

    return _job


def _make_scanner_watchdog_job(settings: Settings, calendar: TradingCalendar):
    """At 09:40, a trading day with no strategy evaluation since 09:15 is reported."""

    async def _job() -> None:
        from app.services.scanner_watchdog import check_scanner_activity, send_watch_alert

        try:
            outcome = await check_scanner_activity(settings, await _effective_calendar(settings, calendar))
        except Exception as exc:  # noqa: BLE001 - a watchdog that crashes reports nothing
            logger.exception("scheduler.scanner_watchdog_error")
            from app.services.scanner_watchdog import WatchOutcome

            outcome = WatchOutcome(False, "idle", f"The scanner check itself failed: {type(exc).__name__}: {exc}")
        logger.info("scheduler.scanner_watchdog", ok=outcome.ok, step=outcome.step)
        if not outcome.ok:
            await _persist_audit("scheduler.scanner_idle", {"detail": outcome.detail})
            await send_watch_alert(settings, outcome)

    return _job


def _make_evaluation_prune_job():
    """Old rejected evaluations and old indicator snapshots out, every weekday evening. Never raises."""

    async def _job() -> None:
        from app.services.evaluation_retention import KEEP_DAYS, prune_old_evaluations, prune_old_snapshots

        for event, prune in (
            ("scheduler.evaluation_prune", prune_old_evaluations),
            ("scheduler.snapshot_prune", prune_old_snapshots),
        ):
            try:
                deleted = await prune()
            except Exception as exc:  # noqa: BLE001 - housekeeping must not take the scheduler down
                logger.warning(f"{event}_failed", error=f"{type(exc).__name__}: {exc}")
                continue
            logger.info(event, deleted=deleted, keep_days=KEEP_DAYS)
            if deleted:
                await _persist_audit(event, {"deleted": deleted, "keep_days": KEEP_DAYS})

    return _job


def _make_watchlist_daily_job(settings: Settings, calendar: TradingCalendar):
    """Yesterday's daily candles for the watchlist, on trading mornings. Never raises."""

    async def _job() -> None:
        from app.services.watchlist_daily import refresh_watchlist_daily

        try:
            status = (await _effective_calendar(settings, calendar)).status_at(datetime.now(UTC))
            if not status.trading_day:
                return
            report = await refresh_watchlist_daily(settings)
        except Exception as exc:  # noqa: BLE001 - a data job must not take the scheduler down
            logger.warning("scheduler.watchlist_daily_failed", error=f"{type(exc).__name__}: {exc}")
            await _persist_audit("scheduler.watchlist_daily_failed", {"error": type(exc).__name__})
            return
        outcome = {"stored": sum(report.stored.values()), "failed": len(report.failures)}
        logger.info("scheduler.watchlist_daily", **outcome)
        await _persist_audit("scheduler.watchlist_daily", outcome)

    return _job


def _make_watchlist_refresh_job(settings: Settings, *, last_try: bool):
    """The paper watchlist moved to NSE's current top 500 (``watchlist_refresh``). Never raises.

    A failure is announced on the last try only: NSE's file is sometimes late, and the next run picks it up.
    """

    async def _job() -> None:
        from app.services.watchlist_refresh import run_scheduled

        try:
            message = await run_scheduled(settings)
        except Exception as exc:  # noqa: BLE001 - a data job must not take the scheduler down
            logger.warning("scheduler.watchlist_refresh_failed", error=f"{type(exc).__name__}: {exc}")
            await _persist_audit("scheduler.watchlist_refresh_failed", {"error": type(exc).__name__})
            message = f"⚠️ The watchlist was not refreshed: {escape(str(exc))}" if last_try else None
        if message:
            await _send_alert(settings, message)

    return _job


def _make_official_candles_job(settings: Settings, calendar: TradingCalendar):
    """Today's stored 1-minute candles rewritten from the official ones. Never raises."""

    async def _job() -> None:
        from app.services.official_candles import replace_with_official
        from app.services.watchlist_store import effective, env_instruments

        try:
            status = (await _effective_calendar(settings, calendar)).status_at(datetime.now(UTC))
            if not status.trading_day:
                return
            current = await effective(settings)
            keys = list(dict.fromkeys([current.upstox_nifty_benchmark_key, *env_instruments(current)]))
            today = datetime.now(MARKET_TIMEZONE).date()
            report = await replace_with_official(keys, today, today)
        except Exception as exc:  # noqa: BLE001 - a data job must not take the scheduler down
            logger.warning("scheduler.official_candles_failed", error=f"{type(exc).__name__}: {exc}")
            await _persist_audit("scheduler.official_candles_failed", {"error": type(exc).__name__})
            return
        outcome = {"shares": report.instruments, "candles": report.candles, "failed": len(report.failed)}
        logger.info("scheduler.official_candles", **outcome)
        await _persist_audit("scheduler.official_candles", outcome)

    return _job


def _make_reconciliation_refresh_job(settings: Settings, calendar: TradingCalendar):
    """Keep the reconciliation gate inside its fifteen-minute window all session.

    Without this the 08:45 verdict expires at 09:00 and every signal for the
    rest of the day is refused -- armed, healthy, and unable to trade. Ten
    minutes leaves five of margin against a slow broker call.
    """

    async def _job() -> None:
        from app.services.live_session_open import refresh_reconciliation

        result = await refresh_reconciliation(settings, await _effective_calendar(settings, calendar))
        if not result.ran:
            logger.debug("scheduler.reconciliation_refresh_skipped", step=result.step, detail=result.detail)
            return
        logger.info("scheduler.reconciliation_refreshed", safe=result.safe_to_trade, detail=result.detail)
        # Only a change is news. A message every ten minutes saying "still fine"
        # is one nobody reads, and this channel also carries "trading stopped".
        if not result.changed:
            return
        await _persist_audit(
            "scheduler.reconciliation_state_changed",
            {"safe_to_trade": result.safe_to_trade, "detail": result.detail},
        )
        await _send_reconciliation_alert(settings, result)

    return _job


async def _send_reconciliation_alert(settings: Settings, result) -> None:
    try:
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        if not effective.telegram_is_configured:
            return
        ist = datetime.now(UTC).astimezone(MARKET_TIMEZONE).strftime("%d-%b-%Y %I:%M %p")
        if result.safe_to_trade:
            text = (
                "\u2705 <b>Reconciliation cleared</b>\n\n"
                f"\U0001f550 {ist} IST\n"
                f"\U0001f4dd {result.detail}\n\n"
                "<i>Broker and local state agree again. Trading can resume.</i>"
            )
        else:
            findings = "".join(f"\n  \u2022 {item}" for item in result.findings[:5] if item)
            text = (
                "\u26d4 <b>Reconciliation BLOCKED — trading stopped</b>\n\n"
                f"\U0001f550 {ist} IST\n"
                f"\U0001f4dd {result.detail}{findings}\n\n"
                "<i>No further orders can be placed until this clears. "
                "The activation is still armed; the gate is what is refusing.</i>"
            )
        await TelegramNotificationService(effective).send_message(text, parse_mode="HTML")
    except Exception as exc:
        logger.warning("scheduler.reconciliation_alert_failed", error=str(exc))


async def _beat_exit_sweep(settings: Settings) -> None:
    """Never raises: a heartbeat that cannot be written must not stop an exit."""
    from redis.asyncio import Redis

    from app.services.exit_sweep_watch import beat

    redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
    try:
        await beat(redis)
    except Exception as exc:  # noqa: BLE001
        logger.warning("scheduler.exit_sweep_heartbeat_failed", error=str(exc))
    finally:
        await redis.aclose()


SWEEP_FAILURES_BEFORE_ALERT = 3


async def _announce_sweep_failing(settings: Settings, detail: str) -> None:
    """Never raises."""
    logger.warning("scheduler.exit_sweep_failing", detail=detail)
    try:
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        if effective.telegram_is_configured:
            await TelegramNotificationService(effective).send_message(
                "\U0001f6a8 <b>LIVE EXIT CHECKS ARE FAILING</b>\n\n"
                f"{escape(detail)}\n\n<i>Targets, stop repair and the square-off are not running. "
                "Check the broker app and close by hand if needed.</i>",
                parse_mode="HTML",
            )
    except Exception:  # noqa: BLE001
        logger.exception("scheduler.exit_sweep_failing_announce_failed")


def _make_exit_sweep_job(settings: Settings, calendar: TradingCalendar):
    """Close positions that have reached their target or their square-off time.

    Every minute, because a square-off at 15:15 that happens at 15:20 is not a
    square-off. The sweep is inert on a paper deployment and when the exchange
    is closed, and it deliberately does not check whether the system is armed:
    disarming stops new entries, and a position already open still has to be
    closeable.
    """

    failures = 0

    async def _job() -> None:
        nonlocal failures
        from app.services import outside_positions
        from app.services.live_exit_manager import sweep_live_exits

        # Proof of life for the watcher on VM 161 (exit_sweep_watch): written
        # before the sweep, so a sweep that hangs stops the heartbeat too.
        await _beat_exit_sweep(settings)
        result = await sweep_live_exits(settings, await _effective_calendar(settings, calendar))
        failures = failures + 1 if result.step in {"broker", "error"} else 0
        if failures == SWEEP_FAILURES_BEFORE_ALERT:
            await _announce_sweep_failing(settings, result.detail)
        if not result.ran:
            logger.debug("scheduler.exit_sweep_skipped", step=result.step, detail=result.detail)
            return
        logger.info("scheduler.exit_swept", detail=result.detail)
        for item in result.noteworthy:
            logger.info(
                "scheduler.exit_decision", symbol=item.symbol, step=item.step, acted=item.acted, detail=item.detail
            )
            await _persist_audit(
                "scheduler.live_exit", {"symbol": item.symbol, "step": item.step, "detail": item.detail}
            )
        # Asked even when nothing is noteworthy, so a position that has gone is
        # forgotten and the same share bought again is announced again.
        telling = await outside_positions.untold(settings, result.noteworthy)
        if telling and await _send_exit_alert(settings, replace(result, exits=telling)):
            await outside_positions.remember(settings, telling)
        # Every trade that ended, however it ended. Sent after the sweep's own
        # report because they answer different questions: that one says what the
        # system did, this one says what the account is now worth.
        if result.closed:
            await _announce_closed_trades(settings, result)

    return _job


async def _announce_closed_trades(settings: Settings, result) -> None:
    """One message per finished round trip, and never a second. Never raises.

    Sent before the ledger entry is written, deliberately. A send that succeeds
    and a write that fails costs one duplicate message; the other order costs
    the message itself, and silence about money is the failure this exists to
    end.
    """
    try:
        from app.db.session import SessionLocal
        from app.services.live_trade_alerts import message, record_announced
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        session_date = datetime.now(UTC).astimezone(MARKET_TIMEZONE).date()
        telegram = TelegramNotificationService(effective) if effective.telegram_is_configured else None

        for trade in result.closed:
            if telegram is not None:
                await telegram.send_message(message(trade, session_date, result.day_pnl), parse_mode="HTML")
            logger.info(
                "scheduler.trade_closed",
                symbol=trade.symbol,
                ending=trade.ending,
                gross=str(trade.gross),
                quantity=trade.quantity,
            )
            async with SessionLocal() as db:
                await record_announced(db, trade)
                await db.commit()
    except Exception:  # noqa: BLE001 - an alert must not become a second failure
        logger.exception("scheduler.closed_trade_announce_failed")


async def _send_exit_alert(settings: Settings, result) -> bool:
    """Only what the operator needs to read. A sweep that held everything is silent. True once sent."""
    try:
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        if not effective.telegram_is_configured:
            return False
        ist = datetime.now(UTC).astimezone(MARKET_TIMEZONE).strftime("%d-%b-%Y %I:%M %p")
        lines = []
        for item in result.noteworthy:
            # A stop re-placed behind a naked position "acted", but it is a
            # warning, not good news: on 16 November thirteen of these went out
            # under a green tick and "POSITION CLOSED" while every one of those
            # stops was being rejected and nothing had been closed at all.
            warning = item.step in {"unprotected", "stops_rejected_closing", "unprotected_closing"}
            icon = "\U0001f6a8" if not item.acted else ("\u26a0\ufe0f" if warning else "\u2705")
            lines.append(f"{icon} <b>{item.symbol}</b> — {item.detail}")
        body = "\n".join(lines)
        steps = {item.step for item in result.noteworthy}
        problems = [item for item in result.noteworthy if not item.acted]
        if steps == {"no_signal"}:
            heading = "\u26a0\ufe0f <b>POSITION THE APP IS NOT MANAGING</b>"
        elif problems:
            heading = "\U0001f6a8 <b>EXIT NEEDS ATTENTION</b>"
        elif "stops_rejected_closing" in steps:
            heading = "\U0001f6a8 <b>STOPS REJECTED \u2014 CLOSED AT MARKET</b>"
        elif "unprotected" in steps:
            heading = "\u26a0\ufe0f <b>NO WORKING STOP \u2014 STOP SENT AGAIN</b>"
        elif steps <= {"trailed"}:
            heading = "\u2705 <b>STOP MOVED</b>"
        else:
            heading = "\u2705 <b>POSITION CLOSED</b>"
        await TelegramNotificationService(effective).send_message(
            f"{heading}\n\n\U0001f550 {ist} IST\n{body}", parse_mode="HTML"
        )
        return True
    except Exception as exc:
        logger.warning("scheduler.exit_alert_failed", error=str(exc))
        return False


def _make_results_calendar_job(settings: Settings):
    """Read NSE's latest results filings into the results calendar (``results_calendar``).

    Paper strategy input only: the calendar decides which shares the
    results-day breakout may look at. A failed read changes nothing and is
    logged; the strategy then stands aside for a day with no entry.
    """

    async def _job() -> None:
        from app.services import results_calendar

        now = datetime.now(MARKET_TIMEZONE)
        await results_calendar.refresh_from_nse(SessionLocal, settings, now.date(), logger)

    return _job


def _make_demotion_job(settings: Settings, calendar: TradingCalendar):
    """After the close: move a live strategy to paper if its live record fails the demotion rule."""

    async def _job() -> None:
        from app.db.session import SessionLocal
        from app.services import demotion_rule

        today = datetime.now(UTC).astimezone(MARKET_TIMEZONE).date()
        effective_cal = await _effective_calendar(settings, calendar)
        if effective_cal.session_for(today) is None:
            return
        try:
            async with SessionLocal() as session:
                results = await demotion_rule.run(session, today)
        except Exception as exc:  # noqa: BLE001 - failing to demote leaves the other gates in force
            logger.exception("scheduler.demotion_failed", error=str(exc))
            return
        logger.info("scheduler.demotion_checked", results=results)
        await demotion_rule.announce(settings, results)

    return _job


def _make_portfolio_live_job(settings: Settings, calendar: TradingCalendar):
    """The live portfolio desk: plan at 9:00, send after Approve from 9:30, cancel at 3:00 PM.

    Every two minutes. Inert on a paper runtime and while the desk is off; each
    run does only what is due (``app.services.portfolio_live.tick``).
    """

    async def _job() -> None:
        from app.services.portfolio_live import tick

        effective_cal = await _effective_calendar(settings, calendar)
        try:
            step = await tick(settings, effective_cal)
        except Exception as exc:  # noqa: BLE001 - a failed run is retried in two minutes
            logger.exception("scheduler.portfolio_live_failed", error=str(exc))
            return
        if step not in {"runtime", "closed", "disabled", "idle", "open"}:
            logger.info("scheduler.portfolio_live", step=step)

    return _job


def _make_swing_live_job(settings: Settings, calendar: TradingCalendar):
    """The live swing desk: reconcile at 9:05, stops and exits from 9:15, approved entries, 2R, 3:00 PM cancel.

    Every two minutes, offset by one from the portfolio desk's. Inert on a paper
    runtime and until the desk is first switched on (``app.services.swing_live.tick``).
    """

    async def _job() -> None:
        from app.services.swing_live import tick

        try:
            step = await tick(settings, await _effective_calendar(settings, calendar))
        except Exception as exc:  # noqa: BLE001 - a failed run is retried in two minutes
            logger.exception("scheduler.swing_live_failed", error=str(exc))
            return
        if step not in {"runtime", "closed", "disabled", "idle", "outside", "watching"}:
            logger.info("scheduler.swing_live", step=step)

    return _job


def _make_sip_reminder_job(settings: Settings, calendar: TradingCalendar):
    """7:30 PM: tomorrow's SIP plan, and the Zerodha login it needs. Sends a message only."""

    async def _job() -> None:
        from app.services.portfolio_manual import remind

        effective_cal = await _effective_calendar(settings, calendar)
        try:
            step = await remind(settings, effective_cal)
        except Exception as exc:  # noqa: BLE001
            logger.exception("scheduler.sip_reminder_failed", error=str(exc))
            return
        if step == "reminded":
            logger.info("scheduler.sip_reminder", step=step)

    return _job


def _make_forward_desk_job():
    """Queue the gap-up fade forward desk's evening run on the research VM (Research Lab › Forward tests)."""

    async def _job() -> None:
        from app.services import research_forward

        async with SessionLocal() as session:
            job = await research_forward.queue_gap_fade(session, None)
            await session.commit()
        logger.info("research.forward_queued", desk=research_forward.DESK, job_id=str(job.id) if job else None)

    return _job


def _make_dataset_resume_job():
    """Queue again every dataset build the research window or its timeout stopped."""

    async def _job() -> None:
        from app.services import research_dataset_jobs

        async with SessionLocal() as session:
            resumed = await research_dataset_jobs.resume_stopped_builds(session)
            await session.commit()
        if resumed:
            logger.info("research.dataset_builds_resumed", datasets=resumed)

    return _job


def _make_manual_desk_collect_job(settings: Settings, *, tell: bool = False, closed_days_only: bool = False):
    """Read NSE's public reports for the Manual Desk. Inert while the desk is off; reaches no broker."""

    async def _job() -> None:
        from app.services.manual_desk import collect

        try:
            if closed_days_only:
                from app.services.trading_calendar import runtime_calendar

                calendar = await runtime_calendar(settings)
                if calendar.session_for(datetime.now(MARKET_TIMEZONE).date()) is not None:
                    return
            await collect.run(settings)
            if tell:
                await collect.tell_failures(settings)
        except Exception as exc:  # noqa: BLE001 - the next read catches up on what this one missed
            logger.exception("scheduler.manual_desk_collect_failed", error=str(exc))

    return _job


def _make_manual_desk_analysis_job(settings: Settings, kind: str):
    """Send one Manual Desk analysis to the AI worker. Inert while the desk is off; reaches no broker."""

    async def _job() -> None:
        from app.services.manual_desk import briefs

        try:
            await briefs.run_scheduled(settings, kind)
        except Exception as exc:  # noqa: BLE001 - a later run of the same evening tries again
            logger.exception("scheduler.manual_desk_analysis_failed", kind=kind, error=str(exc))

    return _job


def _make_manual_desk_settle_job(settings: Settings):
    """Store the AI's answers as they come back."""

    async def _job() -> None:
        from app.services.manual_desk import briefs

        try:
            await briefs.settle(settings)
        except Exception as exc:  # noqa: BLE001 - it runs again in a minute
            logger.warning("scheduler.manual_desk_settle_failed", error=type(exc).__name__)

    return _job


def _make_manual_desk_paper_job(settings: Settings):
    """Play the day's candles on the Manual Desk's paper orders. Reaches no broker."""

    async def _job() -> None:
        from app.services.manual_desk import paper

        try:
            await paper.settle(settings)
        except Exception as exc:  # noqa: BLE001 - the next run plays what this one missed
            logger.exception("scheduler.manual_desk_paper_failed", error=str(exc))

    return _job


def _make_manual_desk_missing_job(settings: Settings, kind: str = "DAILY"):
    async def _job() -> None:
        from app.services.manual_desk import briefs

        try:
            await briefs.tell_if_missing(settings, kind)
        except Exception as exc:  # noqa: BLE001 - the screen says the same
            logger.warning("scheduler.manual_desk_message_failed", error=type(exc).__name__)

    return _job


def init_upstox_scheduler(settings: Settings) -> AsyncIOScheduler | None:
    """Create and configure the APScheduler instance.

    Returns ``None`` if auto-auth is not configured, so callers can skip start/stop.
    """
    calendar = TradingCalendar.from_settings(settings)
    scheduler = AsyncIOScheduler(timezone="Asia/Kolkata")

    # Fyers morning token refresh, 08:25 IST: inert unless set up on the
    # Connections screen with the morning refresh on.
    scheduler.add_job(
        _make_fyers_refresh_job(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour=8, minute=25, timezone="Asia/Kolkata"),
        id="fyers_morning_refresh",
        name="Fyers token refresh (08:25 IST)",
        replace_existing=True,
        misfire_grace_time=900,
        max_instances=1,
    )

    # Primary job: 08:30 AM IST, Monday–Friday. Always scheduled: whether the
    # credentials are complete is decided when it runs, because they can now be
    # entered from the Connections screen after the server has started.
    scheduler.add_job(
        _make_job_func(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour=8, minute=30, timezone="Asia/Kolkata"),
        id="upstox_morning_renewal",
        name="Upstox Morning Token Renewal (08:30 IST)",
        replace_existing=True,
        misfire_grace_time=3600,  # allow up to 1 hour late if container was down
    )

    # The results calendar for the results-day breakout (paper): before the open,
    # to catch filings made overnight and early in the morning, and in the
    # evening for filings after the close. Weekend evenings too -- results are
    # filed on Saturdays. A few requests to NSE each time; never in market hours.
    scheduler.add_job(
        _make_results_calendar_job(settings),
        trigger=CronTrigger(day_of_week="mon-fri", hour="7-8", minute="0,20,40,52", timezone="Asia/Kolkata"),
        id="results_calendar_morning",
        name="Results calendar, morning NSE read (07:00-08:52 IST)",
        replace_existing=True,
        misfire_grace_time=600,
        max_instances=1,
    )
    scheduler.add_job(
        _make_results_calendar_job(settings),
        trigger=CronTrigger(hour="18,21", minute=5, timezone="Asia/Kolkata"),
        id="results_calendar_evening",
        name="Results calendar, evening NSE read (18:05, 21:05 IST)",
        replace_existing=True,
        misfire_grace_time=3600,
        max_instances=1,
    )

    # After the close and after settlement has had time to happen. The job skips
    # itself on a day with no live orders, so it costs a paper deployment one
    # indexed query an evening.
    scheduler.add_job(
        _make_broker_figures_job(settings),
        trigger=CronTrigger(day_of_week="mon-fri", hour=18, minute=0, timezone="Asia/Kolkata"),
        id="broker_day_figures",
        name="Broker day figures (18:00 IST)",
        replace_existing=True,
        misfire_grace_time=7200,
    )

    # 08:40, after the 08:30 token renewal and before the 08:45 session open, so
    # a catch-up never delays arming. It makes no request on a morning with
    # nothing outstanding.
    scheduler.add_job(
        _make_settlement_catchup_job(settings),
        trigger=CronTrigger(day_of_week="mon-fri", hour=8, minute=40, timezone="Asia/Kolkata"),
        id="broker_settlement_catchup",
        name="Broker settlement catch-up (08:40 IST)",
        replace_existing=True,
        misfire_grace_time=7200,
    )

    # 08:45, after the 08:30 renewal has had time to finish and well before the
    # 09:15 open. The job is inert unless the runtime is configured for live.
    scheduler.add_job(
        _make_session_open_job(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour=8, minute=45, timezone="Asia/Kolkata"),
        id="live_session_open",
        name="Live session open (08:45 IST)",
        replace_existing=True,
        # Deliberately short: a container that comes up at 11:00 must not decide
        # the morning's reconcile is still good enough to arm on.
        misfire_grace_time=900,
    )

    # 25 minutes into the session, paper or live: was anything evaluated at all?
    scheduler.add_job(
        _make_scanner_watchdog_job(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour=9, minute=40, timezone="Asia/Kolkata"),
        id="scanner_watchdog",
        name="Scanner activity check (09:40 IST)",
        replace_existing=True,
        misfire_grace_time=1800,
        max_instances=1,
    )

    # F-11: live entries need depth; say so when none is arriving.
    scheduler.add_job(
        _make_depth_watch_job(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour="9-14", minute="*/5", timezone="Asia/Kolkata"),
        id="depth_watch",
        name="Order-book depth check (every 5 min, session)",
        replace_existing=True,
        misfire_grace_time=120,
        max_instances=1,
    )

    # F-14: evaluations older than 30 days, never ACCEPTED ones. Evening, well
    # clear of the session and before the 4:30 AM backup window.
    scheduler.add_job(
        _make_evaluation_prune_job(),
        trigger=CronTrigger(day_of_week="mon-fri", hour=18, minute=15, timezone="Asia/Kolkata"),
        id="evaluation_prune",
        name="Prune old scanner evaluations and indicator snapshots (18:15 IST)",
        replace_existing=True,
        misfire_grace_time=3600,
        max_instances=1,
    )

    # The paper watchlist follows NSE's most traded shares. NSE publishes the day's
    # file by about 6:30 PM, so 6:45 PM; 8:45 PM and 8:33 AM only act if that failed.
    # The scanner takes a list saved before 9:00 AM the same day.
    for job_id, hour, minute, last_try in (
        ("watchlist_refresh_evening", "18,20", 45, False),
        ("watchlist_refresh_morning", "8", 33, True),
    ):
        scheduler.add_job(
            _make_watchlist_refresh_job(settings, last_try=last_try),
            trigger=CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute, timezone="Asia/Kolkata"),
            id=job_id,
            name=f"Watchlist refresh from NSE ({hour}:{minute} IST)",
            replace_existing=True,
            misfire_grace_time=1200,
            max_instances=1,
        )

    # After the 8:30 login and before the open: the previous close of every
    # watchlist share, which the scanner needs for its gap.
    scheduler.add_job(
        _make_watchlist_daily_job(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour=8, minute=40, timezone="Asia/Kolkata"),
        id="watchlist_daily",
        name="Watchlist daily candles (08:40 IST)",
        replace_existing=True,
        misfire_grace_time=1800,
        max_instances=1,
    )

    # After the close: the day's candles as the exchange states them.
    scheduler.add_job(
        _make_official_candles_job(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour=15, minute=50, timezone="Asia/Kolkata"),
        id="official_candles",
        name="Official 1-minute candles (15:50 IST)",
        replace_existing=True,
        misfire_grace_time=3600,
        max_instances=1,
    )

    # Every ten minutes while the exchange is open. The job is inert unless the
    # deployment is live AND armed, so a paper or disarmed one spends nothing.
    scheduler.add_job(
        _make_reconciliation_refresh_job(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour="9-15", minute="*/10", timezone="Asia/Kolkata"),
        id="live_reconciliation_refresh",
        name="Live reconciliation refresh (every 10 min, 09:00-15:59 IST)",
        replace_existing=True,
        # A refresh that is late has already been overtaken by the next one.
        misfire_grace_time=120,
        max_instances=1,
    )

    # Every two minutes through the session and a little past it. An ambiguous
    # order is exposure nobody can see, so it is chased while the market is
    # open; the window runs to 16:00 so a submission left over from the close
    # still gets its attempts. The job reads one indexed query and stops when
    # there is nothing open, so a quiet deployment spends nothing.
    scheduler.add_job(
        _make_submission_recovery_job(settings),
        trigger=CronTrigger(day_of_week="mon-fri", hour="9-15", minute="*/2", timezone="Asia/Kolkata"),
        id="live_submission_recovery",
        name="Unresolved submission recovery (every 2 min, 09:00-15:59 IST)",
        replace_existing=True,
        # A late attempt has already been overtaken by the next one.
        misfire_grace_time=120,
        max_instances=1,
    )

    # Every minute while the exchange is open. A square-off at 15:15 that happens
    # at 15:20 is not a square-off, and the broker's own auto-square-off runs at
    # its own time and its own price.
    scheduler.add_job(
        _make_exit_sweep_job(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour="9-15", minute="*", timezone="Asia/Kolkata"),
        id="live_exit_sweep",
        name="Live exit sweep (every minute, 09:00-15:59 IST)",
        replace_existing=True,
        misfire_grace_time=30,
        max_instances=1,
    )

    # After the 15:00 flat and the last fills, before the evening jobs.
    scheduler.add_job(
        _make_demotion_job(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour=15, minute=45, timezone="Asia/Kolkata"),
        id="strategy_demotion",
        name="Strategy demotion rule (15:45 IST)",
        replace_existing=True,
        misfire_grace_time=7200,
        max_instances=1,
    )

    # The live portfolio desk. Inert unless the runtime is live and the desk is
    # switched on; nothing is ever sent without the operator's Approve.
    scheduler.add_job(
        _make_portfolio_live_job(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour="9-15", minute="*/2", timezone="Asia/Kolkata"),
        id="portfolio_live",
        name="Live portfolio desk (every 2 min, 09:00-15:59 IST)",
        replace_existing=True,
        misfire_grace_time=60,
        max_instances=1,
    )
    # The live swing desk (plan amendment 7 Dec 2026). Inert until switched on in
    # Settings > Swing trading > Live; no entry without the operator's Approve.
    scheduler.add_job(
        _make_swing_live_job(settings, calendar),
        trigger=CronTrigger(day_of_week="mon-fri", hour="9-15", minute="1-59/2", timezone="Asia/Kolkata"),
        id="swing_live",
        name="Live swing desk (every 2 min, 09:01-15:59 IST)",
        replace_existing=True,
        misfire_grace_time=60,
        max_instances=1,
    )
    # Research only: queue jobs for the research VM. Neither touches a broker.
    scheduler.add_job(
        _make_forward_desk_job(),
        trigger=CronTrigger(day_of_week="mon-fri", hour=18, minute=30, timezone="Asia/Kolkata"),
        id="research_forward_gap_fade",
        name="Forward test: gap-up fade (18:30 IST weekdays)",
        replace_existing=True,
        misfire_grace_time=3600,
        max_instances=1,
    )
    scheduler.add_job(
        _make_dataset_resume_job(),
        trigger=CronTrigger(hour=15, minute=45, timezone="Asia/Kolkata"),
        id="research_dataset_resume",
        name="Resume dataset builds the research window stopped (15:45 IST)",
        replace_existing=True,
        misfire_grace_time=3600,
        max_instances=1,
    )
    # Manual mode's evening reminder before a plan day. Sends a message only.
    scheduler.add_job(
        _make_sip_reminder_job(settings, calendar),
        trigger=CronTrigger(hour=19, minute=30, timezone="Asia/Kolkata"),
        id="sip_plan_reminder",
        name="SIP plan reminder (19:30 IST)",
        replace_existing=True,
        misfire_grace_time=1800,
        max_instances=1,
    )

    # The Manual Desk's market facts: before the open, and twice in the evening
    # because NSE publishes the day's FII/DII and deals at no fixed time.
    # 18:25 catches FII/DII published after the first evening read, before the 18:30 analysis.
    for hour, minute in ((8, 10), (18, 10), (18, 25), (21, 0)):
        scheduler.add_job(
            _make_manual_desk_collect_job(settings, tell=hour != 21),
            trigger=CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute, timezone="Asia/Kolkata"),
            id=f"manual_desk_collect_{hour:02d}{minute:02d}",
            name=f"Manual Desk: read NSE reports ({hour:02d}:{minute:02d} IST weekdays)",
            replace_existing=True,
            misfire_grace_time=1800,
            max_instances=1,
        )

    # On weekends and holidays too, so that an order approved then rests on a current read.
    scheduler.add_job(
        _make_manual_desk_collect_job(settings, closed_days_only=True),
        trigger=CronTrigger(hour=9, minute=30, timezone="Asia/Kolkata"),
        id="manual_desk_collect_closed_days",
        name="Manual Desk: read NSE reports (09:30 IST, days without a session)",
        replace_existing=True,
        misfire_grace_time=3600,
        max_instances=1,
    )

    # The morning check and the weekend review have two more tries. The daily run has three, for late prices or a used-up Claude limit;
    # each does nothing once the day's analysis is done.
    for kind, days, hour, minute in (
        ("MORNING", "mon-fri", 8, 40),
        ("MORNING", "mon-fri", 8, 50),
        ("MORNING", "mon-fri", 9, 0),
        ("DAILY", "mon-fri", 18, 30),
        ("DAILY", "mon-fri", 19, 0),
        ("DAILY", "mon-fri", 19, 30),
        ("DAILY", "mon-fri", 20, 0),
        ("WEEKLY", "sat", 10, 0),
        ("WEEKLY", "sat", 11, 0),
        ("WEEKLY", "sat", 12, 0),
    ):
        scheduler.add_job(
            _make_manual_desk_analysis_job(settings, kind),
            trigger=CronTrigger(day_of_week=days, hour=hour, minute=minute, timezone="Asia/Kolkata"),
            id=f"manual_desk_{kind.lower()}_{hour:02d}{minute:02d}",
            name=f"Manual Desk: {kind.lower()} analysis ({hour:02d}:{minute:02d} IST)",
            replace_existing=True,
            # A morning try that comes too late would not count.
            misfire_grace_time=300 if kind == "MORNING" else 1200,
            max_instances=1,
        )
    for kind, days, hour, minute, what in (
        ("MORNING", "mon-fri", 9, 7, "the morning check did not finish"),
        ("WEEKLY", "sat", 12, 30, "the weekend review did not finish"),
    ):
        scheduler.add_job(
            _make_manual_desk_missing_job(settings, kind),
            trigger=CronTrigger(day_of_week=days, hour=hour, minute=minute, timezone="Asia/Kolkata"),
            id=f"manual_desk_{kind.lower()}_missing",
            name=f"Manual Desk: say so when {what} ({hour:02d}:{minute:02d} IST)",
            replace_existing=True,
            misfire_grace_time=600,
            max_instances=1,
        )
    scheduler.add_job(
        _make_manual_desk_missing_job(settings),
        trigger=CronTrigger(day_of_week="mon-fri", hour=20, minute=50, timezone="Asia/Kolkata"),
        id="manual_desk_missing",
        name="Manual Desk: say so when there are no picks (20:50 IST weekdays)",
        replace_existing=True,
        misfire_grace_time=3600,
        max_instances=1,
    )
    scheduler.add_job(
        _make_manual_desk_settle_job(settings),
        trigger=CronTrigger(second=20, timezone="Asia/Kolkata"),
        id="manual_desk_settle",
        name="Manual Desk: store AI answers (every minute)",
        replace_existing=True,
        max_instances=1,
    )

    # Also with the desk off: a holding keeps its stop. Later runs do nothing once a day is played.
    for hour, minute in ((8, 20), (18, 15), (19, 15), (20, 15), (21, 15)):
        scheduler.add_job(
            _make_manual_desk_paper_job(settings),
            trigger=CronTrigger(hour=hour, minute=minute, timezone="Asia/Kolkata"),
            id=f"manual_desk_paper_{hour:02d}{minute:02d}",
            name=f"Manual Desk: play paper orders ({hour:02d}:{minute:02d} IST)",
            replace_existing=True,
            misfire_grace_time=1800,
            max_instances=1,
        )

    global _active_scheduler
    _active_scheduler = scheduler
    logger.info(
        "scheduler.configured",
        auto_auth_enabled=settings.upstox_auto_auth_is_configured,
        jobs=[job.id for job in scheduler.get_jobs()],
    )
    return scheduler


async def check_and_renew_on_startup(settings: Settings) -> None:
    """If a stored token is expired or missing, attempt immediate renewal.

    Called during FastAPI lifespan startup so a server restart after 08:30
    still gets a fresh token -- for the active account, then for the swing
    desk's own account when it trades on the other one.
    """
    try:
        await _renew_active_on_startup(settings)
    finally:
        await _renew_swing_account_on_startup(settings)


async def _renew_swing_account_on_startup(settings: Settings) -> None:
    """The swing desk's account, only if its token is missing. Never raises.

    On 9 Dec 2026 an api restart at 03:36 renewed the active account alone:
    Upstox tokens lapse at 03:30, the swing desk trades on Account 2, and the
    reconcile reads both books, so the 08:45 open would have refused at
    "broker" had the 08:30 job not got there first. A restart after 08:30
    would have left the day closed.
    """
    from app.services import upstox_accounts
    from app.services.credential_store import account_settings
    from app.services.live_execution_gateway import upstox_accounts_in_use
    from app.services.upstox_oauth import load_access_token

    try:
        async with SessionLocal() as session:
            accounts = await upstox_accounts_in_use(session)
        for account in accounts[1:]:
            named = await account_settings(settings, account)
            try:
                if await load_access_token(named, account):
                    logger.info("scheduler.startup_token_valid", account=account)
                    continue
            except Exception:  # noqa: BLE001,S110 - missing or expired: renew below
                pass
            if not named.upstox_auto_auth_is_configured:
                logger.info("scheduler.auto_renewal_not_configured", account=account)
                continue
            label = upstox_accounts.LABELS[account]
            calendar = await _effective_calendar(settings, TradingCalendar.from_settings(settings))
            await run_upstox_auto_renewal(
                named, calendar, trigger=f"Server Startup, live orders {label}", account=account
            )
    except Exception:  # noqa: BLE001 - startup must not fail on the second account
        logger.exception("scheduler.startup_swing_renewal_failed")


async def _renew_active_on_startup(settings: Settings) -> None:
    from app.services.credential_store import effective_settings

    settings = await effective_settings(settings)
    if not settings.upstox_auto_auth_is_configured:
        return

    try:
        from app.services.upstox_oauth import load_access_token

        token = await load_access_token(settings)
        if token:
            logger.info("scheduler.startup_token_valid")
            return
    except Exception:
        pass  # token missing or expired → proceed with renewal

    logger.info("scheduler.startup_renewal_needed")
    calendar = await _effective_calendar(settings, TradingCalendar.from_settings(settings))
    result = await run_upstox_auto_renewal(settings, calendar, trigger="Server Startup")
    if result:
        await _publish_status_to_redis(
            settings,
            {
                "last_run_at": datetime.now(UTC).isoformat(),
                "success": True,
                "expires_at": result["expires_at"],
                "error": None,
                "trigger": "startup",
            },
        )
