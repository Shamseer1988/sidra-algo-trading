"""Make sure a trading day is scanned, paper or live, and say so when it is not.

On 8 December 2026 the runtime was PAPER. An emergency stop engaged the evening
before had set the scanner to STOPPED; clearing it at midnight did not start it
again, and the 08:45 open -- the only thing that starts the scanner on a
schedule -- correctly refused to open a live session and so started nothing.
Candles were built all day (75,376 of them) and not one strategy was evaluated
until someone started the scanner by hand at 15:32. Nothing said so.

Two answers, both here:

* ``start_paper_session`` -- on a paper runtime the 08:45 job now starts the
  scanner itself. A live runtime keeps its own sequence (reconcile, arm, then
  scan); this never touches it, never arms anything, and refuses under an
  emergency stop exactly as the live open does.
* ``check_scanner_activity`` -- at 09:40, whatever the runtime, a trading day
  with no strategy evaluation since 09:15 is reported to Telegram, with the
  scanner's control state and heartbeat so the cause is on the message.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time

import structlog
from sqlalchemy import func, select

from app.core.config import Settings
from app.db.models import ScannerEvaluation
from app.db.session import SessionLocal
from app.services.safety import SCANNER_CONTROL_KEY
from app.services.trading_calendar import MARKET_TIMEZONE, TradingCalendar

logger = structlog.get_logger("scanner_watchdog")

SCANNING_FROM = time(9, 15)


@dataclass(frozen=True)
class WatchOutcome:
    ok: bool
    step: str
    detail: str


async def start_paper_session(settings: Settings) -> WatchOutcome:
    """Start the scanner on a paper runtime. Never arms, never raises."""
    if settings.application_mode == "LIVE" and settings.live_trading_enabled:
        # A live runtime starts the scanner only after a clean reconcile and arm.
        return WatchOutcome(False, "live_runtime", "Live runtime: the scanner starts after the live open.")
    from app.services.live_session_open import _start_scanner, automation_user

    try:
        async with SessionLocal() as session:
            user = await automation_user(session)
            await _start_scanner(settings, session, user)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - reported by the caller, never raised into the scheduler
        logger.warning("scanner_watchdog.paper_start_failed", error=f"{type(exc).__name__}: {exc}")
        return WatchOutcome(False, "paper_start", f"The paper scanner did not start: {type(exc).__name__}: {exc}")
    return WatchOutcome(True, "paper_started", "Paper runtime: the scanner was started for today's session.")


async def _evaluations_since(start_utc: datetime) -> int:
    async with SessionLocal() as session:
        return int(
            await session.scalar(
                select(func.count()).select_from(ScannerEvaluation).where(ScannerEvaluation.created_at >= start_utc)
            )
            or 0
        )


async def _scanner_state(settings: Settings) -> tuple[str, str]:
    from redis.asyncio import Redis

    redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
    try:
        control = await redis.get(SCANNER_CONTROL_KEY) or "STOPPED"
        heartbeat = await redis.get("scanner:heartbeat")
        stop = await redis.hgetall("safety:emergency_stop")
    finally:
        await redis.aclose()
    beat = "no heartbeat in the last 90 seconds (worker down?)" if not heartbeat else f"heartbeat at {heartbeat}"
    if str(stop.get("active", "")).lower() == "true":
        control += f", emergency stop engaged ({stop.get('reason', 'no reason')})"
    return control, beat


async def check_scanner_activity(settings: Settings, calendar: TradingCalendar) -> WatchOutcome:
    """A trading day with no strategy evaluation since 09:15 is a fault to report."""
    now = datetime.now(UTC)
    if not calendar.status_at(now).trading_day:
        return WatchOutcome(True, "calendar", "Not a trading day.")
    today = now.astimezone(MARKET_TIMEZONE).date()
    start_utc = datetime.combine(today, SCANNING_FROM, tzinfo=MARKET_TIMEZONE).astimezone(UTC)
    count = await _evaluations_since(start_utc)
    if count > 0:
        return WatchOutcome(True, "scanning", f"{count} strategy evaluations since 09:15.")
    try:
        control, beat = await _scanner_state(settings)
    except Exception as exc:  # noqa: BLE001 - the alert matters more than its detail
        control, beat = "unknown", f"Redis unreadable: {type(exc).__name__}"
    return WatchOutcome(
        False,
        "idle",
        f"No strategy has been evaluated since 09:15 IST. Scanner control: {control}; {beat}. "
        "Start it from Scanner > Control center if this is not intended.",
    )


async def send_watch_alert(settings: Settings, outcome: WatchOutcome) -> None:
    """Telegram, best effort. Never raises."""
    try:
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        if not effective.telegram_is_configured:
            return
        heading = "\U0001f6a8 <b>SCANNER IDLE</b>" if outcome.step == "idle" else "⚠️ <b>PAPER SCANNER NOT STARTED</b>"
        await TelegramNotificationService(effective).send_message(
            f"{heading}\n\n\U0001f4dd {outcome.detail}\n\n<i>No signals, paper or live, are produced while it is idle.</i>",
            parse_mode="HTML",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("scanner_watchdog.alert_failed", error=str(exc))
