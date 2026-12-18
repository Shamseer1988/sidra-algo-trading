"""Diagnostics > Check today: is today's trading day being served properly?

One click for what was otherwise checked by hand: are the workers up and on one
version, is the scanner switched on and logged in, does every share have the
previous session's daily candle and today's minutes, are the live candles the
provider's own, and is anything being evaluated.

``gather`` reads; ``evaluate`` decides and is pure. Nothing here writes a row,
changes a setting or talks to a broker.
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select

from app.api.routes.health import workers_report
from app.core.config import Settings
from app.db.models import MarketCandle, ScannerEvaluation
from app.services.broker_controls import load_broker_controls
from app.services.build_info import build_commit
from app.services.candle_aggregation import CANDLE_SOURCE_KEY
from app.services.infra_telemetry import INFRA_HOST_PREFIX
from app.services.research_worker_status import WORKER_HEARTBEAT_KEY, parse_heartbeat
from app.services.trading_calendar import MARKET_TIMEZONE, TradingCalendar, load_trading_calendar
from app.services.upstox_oauth import load_access_token
from app.services.watchlist_store import effective, env_instruments

# The 8:30 login and the 8:40 daily candle job have both run by then.
MORNING_READY = time(8, 45)
MINUTES_FROM = time(9, 25)
EVALUATIONS_FROM = time(9, 45)
SESSION_MINUTES = 375
DAILY_SECONDS = 86400


@dataclass
class Check:
    key: str
    title: str
    status: str  # ok | warn | fail | info
    detail: str


@dataclass
class Facts:
    now: datetime  # IST
    trading_day: bool
    day_reason: str
    previous_session: date
    silent_workers: list[str] = field(default_factory=list)
    commits: dict[str, str | None] = field(default_factory=dict)
    api_commit: str = "unknown"
    scanner_switch: str = "STOPPED"
    logged_in: bool | None = None  # None: the active broker is not Upstox
    emergency_stop: bool = False
    shares: int = 0
    daily_shares: int = 0
    minute_shares: int = 0
    short_shares: int = 0  # under 90% of the minutes expected so far
    expected_minutes: int = 0
    official_candles: int = 0
    built_candles: int = 0
    evaluations: int = 0


def _share_status(missing: int, total: int, *, ok: float, warn: float) -> str:
    fraction = missing / total if total else 1.0
    return "ok" if fraction <= ok else "warn" if fraction <= warn else "fail"


def evaluate(facts: Facts) -> list[Check]:
    clock = facts.now.time()
    trading = facts.trading_day
    checks = [
        Check(
            "market",
            "Trading day",
            "info",
            f"{facts.now:%a %d %b}: {'trading day' if trading else facts.day_reason}.",
        ),
        Check(
            "workers",
            "Workers running",
            "fail" if facts.silent_workers else "ok",
            f"Not running: {', '.join(facts.silent_workers)}." if facts.silent_workers else "Scanner and swing worker are running.",
        ),
    ]

    behind = sorted(name for name, commit in facts.commits.items() if commit != facts.api_commit)
    checks.append(
        Check("versions", "One version everywhere", "warn", f"Different from the app, or not reporting: {', '.join(behind)}.")
        if behind
        else Check("versions", "One version everywhere", "ok", f"All workers run {facts.api_commit[:7]}.")
    )

    running = facts.scanner_switch == "RUNNING"
    checks.append(
        Check(
            "scanner",
            "Scanner switched on",
            "ok" if running else "fail" if trading else "warn",
            "The scanner is set to run." if running else f"Scanner control is {facts.scanner_switch}.",
        )
    )
    if facts.emergency_stop:
        checks.append(Check("stop", "Emergency stop", "fail", "The emergency stop is engaged."))

    if facts.logged_in is not None:
        due = trading and clock >= MORNING_READY
        checks.append(
            Check(
                "login",
                "Upstox login",
                "ok" if facts.logged_in else "fail" if due else "warn",
                "Logged in." if facts.logged_in else "No valid Upstox token for today.",
            )
        )

    missing = max(facts.shares - facts.daily_shares, 0)
    status = _share_status(missing, facts.shares, ok=0.01, warn=0.05)
    if status != "ok" and not (trading and clock >= MORNING_READY):
        status = "info"
    checks.append(
        Check(
            "daily",
            "Previous day's candle",
            status,
            f"{facts.daily_shares} of {facts.shares} shares have the {facts.previous_session:%d %b} daily candle. "
            "Gaps are measured from it.",
        )
    )

    if trading and clock >= MINUTES_FROM and facts.expected_minutes:
        status = _share_status(facts.short_shares, facts.shares, ok=0.02, warn=0.10)
        detail = (
            f"{facts.minute_shares} of {facts.shares} shares have minute candles today; "
            f"{facts.short_shares} are missing more than a tenth of the {facts.expected_minutes} minutes so far."
        )
    else:
        status, detail = "info", "Checked on a trading day from 9:25 AM."
    checks.append(Check("minutes", "Today's minute candles", status, detail))

    total = facts.official_candles + facts.built_candles
    if total:
        checks.append(
            Check(
                "source",
                "Official live candles",
                _share_status(facts.built_candles, total, ok=0.05, warn=1.0),
                f"{facts.official_candles} candles from Upstox, {facts.built_candles} built from price ticks "
                "since the feed started.",
            )
        )
    else:
        checks.append(Check("source", "Official live candles", "info", "No live candles since the feed started."))

    if trading and clock >= EVALUATIONS_FROM:
        status = "ok" if facts.evaluations else "fail"
    else:
        status = "info"
    checks.append(Check("evaluations", "Strategies evaluating", status, f"{facts.evaluations} evaluations today."))
    return checks


def _previous_session(calendar: TradingCalendar, today: date) -> date:
    day = today - timedelta(days=1)
    for _ in range(15):
        if calendar.session_for(day) is not None:
            break
        day -= timedelta(days=1)
    return day


async def gather(db, redis, settings: Settings, now: datetime) -> Facts:  # noqa: ANN001 - session, redis client
    local = now.astimezone(MARKET_TIMEZONE)
    today = local.date()
    try:
        calendar = await load_trading_calendar(db, settings)
    except Exception:  # noqa: BLE001
        calendar = TradingCalendar.from_settings(settings)
    market = calendar.status_at(now)
    facts = Facts(
        now=local,
        trading_day=market.trading_day,
        day_reason=market.reason,
        previous_session=_previous_session(calendar, today),
        api_commit=build_commit(),
    )

    scanner, swing, research = await redis.mget("scanner:heartbeat", "swing:heartbeat", WORKER_HEARTBEAT_KEY)
    facts.silent_workers = [
        w.name for w in workers_report(scanner, swing, research, now).workers if w.required and w.status != "healthy"
    ]
    for name, role in (("scanner-worker", "compute-scanner"), ("swing-worker", "compute-swing")):
        raw = await redis.get(f"{INFRA_HOST_PREFIX}{role}")
        facts.commits[name] = json.loads(raw).get("commit") if raw else None
    facts.commits["research-worker"] = parse_heartbeat(research, now).commit if research else None

    facts.scanner_switch = await redis.get("scanner:control_state") or "STOPPED"
    stop = await redis.hgetall("safety:emergency_stop")
    facts.emergency_stop = str(stop.get("active", "")).lower() == "true"
    if (await load_broker_controls(redis)).active_broker == "UPSTOX":
        try:
            facts.logged_in = bool(await load_access_token(settings))
        except Exception:  # noqa: BLE001 - an unreadable token is a missing one
            facts.logged_in = False
    source = await redis.hgetall(CANDLE_SOURCE_KEY)
    facts.official_candles = int(source.get("official", 0))
    facts.built_candles = int(source.get("built", 0))

    shares = env_instruments(await effective(settings))
    facts.shares = len(shares)
    facts.daily_shares = await db.scalar(
        select(func.count(func.distinct(MarketCandle.instrument_token))).where(
            MarketCandle.timeframe_seconds == DAILY_SECONDS,
            MarketCandle.session_date == facts.previous_session,
            MarketCandle.instrument_token.in_(shares),
        )
    )
    if market.session is not None:
        opened = datetime.combine(today, market.session.regular_open, tzinfo=MARKET_TIMEZONE)
        # The last two minutes may still be on their way.
        facts.expected_minutes = max(min(int((local - opened).total_seconds() // 60) - 2, SESSION_MINUTES), 0)
        counts = (
            await db.execute(
                select(func.count())
                .select_from(MarketCandle)
                .where(
                    MarketCandle.timeframe_seconds == settings.candle_timeframe_seconds,
                    MarketCandle.session_date == today,
                    MarketCandle.instrument_token.in_(shares),
                )
                .group_by(MarketCandle.instrument_token)
            )
        ).scalars()
        per_share = list(counts)
        expected = facts.expected_minutes * 60 // settings.candle_timeframe_seconds
        facts.minute_shares = len(per_share)
        facts.short_shares = facts.shares - sum(1 for n in per_share if n >= expected * 0.9)
    facts.evaluations = await db.scalar(
        select(func.count()).select_from(ScannerEvaluation).where(ScannerEvaluation.session_date == today)
    )
    return facts
