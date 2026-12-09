"""NSE cash-market calendar and session-state classification.

The built-in 2026 closures are sourced from NSE/CMTR/71775 and the 15 January
amendment. Future years fail closed until an operator explicitly confirms that
year and supplies any additional holiday or special-session overrides.
"""

from dataclasses import dataclass
from datetime import date, datetime, time
from enum import StrEnum
from zoneinfo import ZoneInfo

from app.core.config import Settings

MARKET_TIMEZONE = ZoneInfo("Asia/Kolkata")
PRE_OPEN = time(9, 0)
REGULAR_OPEN = time(9, 15)
REGULAR_CLOSE = time(15, 30)
POST_MARKET_CLOSE = time(16, 0)

NSE_2026_HOLIDAYS: dict[date, str] = {
    date(2026, 1, 15): "Municipal Corporation Election in Maharashtra",
    date(2026, 1, 26): "Republic Day",
    date(2026, 3, 3): "Holi",
    date(2026, 3, 26): "Shri Ram Navami",
    date(2026, 3, 31): "Shri Mahavir Jayanti",
    date(2026, 4, 3): "Good Friday",
    date(2026, 4, 14): "Dr. Babasaheb Ambedkar Jayanti",
    date(2026, 5, 1): "Maharashtra Day",
    date(2026, 5, 28): "Bakri Id",
    date(2026, 6, 26): "Muharram",
    date(2026, 9, 14): "Ganesh Chaturthi",
    date(2026, 10, 2): "Mahatma Gandhi Jayanti",
    date(2026, 10, 20): "Dussehra",
    date(2026, 11, 10): "Diwali-Balipratipada",
    date(2026, 11, 24): "Prakash Gurpurb Sri Guru Nanak Dev",
    date(2026, 12, 25): "Christmas",
}

# Every year whose official NSE holiday circular has been transcribed here.
# A year is added only from the exchange's own circular, never from a
# third-party list: those disagree with each other by a day on moving
# festivals, and one wrong date is a day traded on a closed exchange or a
# day missed on an open one.
BUILT_IN_HOLIDAYS: dict[int, dict[date, str]] = {2026: NSE_2026_HOLIDAYS}

# How long before 1 January the operator is warned that next year is not
# confirmed. NSE usually publishes the next year's circular in mid-December
# (the 2026 one is dated 12 December 2025), so 45 days starts the warning
# before the circular is due and leaves about two weeks after it.
CALENDAR_WARNING_DAYS = 45


class CalendarCoverageState(StrEnum):
    OK = "OK"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True)
class CalendarCoverage:
    state: CalendarCoverageState
    detail: str
    current_year: int
    next_year: int
    days_until_next_year: int


class MarketPhase(StrEnum):
    CLOSED = "CLOSED"
    PRE_OPEN = "PRE_OPEN"
    OPEN = "OPEN"
    POST_MARKET = "POST_MARKET"


@dataclass(frozen=True)
class TradingSession:
    trading_date: date
    regular_open: time = REGULAR_OPEN
    regular_close: time = REGULAR_CLOSE
    pre_open: time = PRE_OPEN
    post_market_close: time = POST_MARKET_CLOSE
    is_special: bool = False
    label: str = "NSE regular session"


@dataclass(frozen=True)
class MarketStatus:
    phase: MarketPhase
    trading_day: bool
    reason: str
    local_timestamp: datetime
    session: TradingSession | None

    def as_dict(self) -> dict[str, object]:
        return {
            "phase": self.phase.value,
            "trading_day": self.trading_day,
            "reason": self.reason,
            "local_timestamp": self.local_timestamp.isoformat(),
            "session_date": self.session.trading_date.isoformat() if self.session else None,
            "regular_open": self.session.regular_open.isoformat(timespec="minutes") if self.session else None,
            "regular_close": self.session.regular_close.isoformat(timespec="minutes") if self.session else None,
            "is_special_session": self.session.is_special if self.session else False,
        }


def _parse_dates(value: str) -> set[date]:
    dates: set[date] = set()
    for item in value.split(","):
        if item.strip():
            dates.add(date.fromisoformat(item.strip()))
    return dates


def _parse_special_sessions(value: str) -> dict[date, TradingSession]:
    sessions: dict[date, TradingSession] = {}
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        date_part, hours = item.split("@", 1)
        open_part, close_part = hours.split("-", 1)
        session_date = date.fromisoformat(date_part)
        sessions[session_date] = TradingSession(
            trading_date=session_date,
            pre_open=time.fromisoformat(open_part),
            regular_open=time.fromisoformat(open_part),
            regular_close=time.fromisoformat(close_part),
            post_market_close=time.fromisoformat(close_part),
            is_special=True,
            label="NSE special trading session",
        )
    return sessions


# DB application_settings key for operator-confirmed calendar years / holidays /
# special sessions so confirming an upcoming year's official NSE circular takes
# effect immediately without editing .env or restarting containers.
CALENDAR_OVERRIDES_KEY = "nse_calendar_overrides"


class TradingCalendar:
    """Classifies NSE session state using confirmed calendars and overrides."""

    def __init__(
        self,
        *,
        confirmed_years: set[int] | None = None,
        holiday_overrides: set[date] | None = None,
        holiday_labels: dict[date, str] | None = None,
        special_sessions: dict[date, TradingSession] | None = None,
    ) -> None:
        self._confirmed_years = confirmed_years or {2026}
        self._holidays: dict[date, str] = {}
        for table in BUILT_IN_HOLIDAYS.values():
            self._holidays.update(table)
        all_overrides: dict[date, str] = {
            item: "Operator-configured exchange holiday" for item in (holiday_overrides or set())
        }
        if holiday_labels:
            all_overrides.update(holiday_labels)
        self._override_years = {item.year for item in all_overrides}
        self._holidays.update(all_overrides)
        self._special_sessions = special_sessions or {}

    def has_holiday_list(self, year: int) -> bool:
        """Whether any holiday list is known for ``year``, built in or supplied.

        NSE has never had a year without a holiday. A year confirmed with no
        list at all is a year where somebody added it to
        NSE_CALENDAR_CONFIRMED_YEARS and forgot the dates -- and would then
        trade every weekday, Republic Day included.
        """
        return year in BUILT_IN_HOLIDAYS or year in self._override_years

    def year_is_usable(self, year: int) -> bool:
        """Confirmed by the operator *and* backed by a holiday list."""
        return year in self._confirmed_years and self.has_holiday_list(year)

    def coverage(self, today: date, *, warning_days: int = CALENDAR_WARNING_DAYS) -> CalendarCoverage:
        """Whether this year and the next can be traded, for the operator to read.

        CRITICAL: this year is not usable, so every day is failing closed now.
        WARNING: next year is not usable and starts within ``warning_days``.
        OK otherwise. Never changes what the calendar decides; it only says it.
        """
        next_year = today.year + 1
        days_left = (date(next_year, 1, 1) - today).days
        if not self.year_is_usable(today.year):
            why = (
                "has no holiday list"
                if today.year in self._confirmed_years
                else "is not in NSE_CALENDAR_CONFIRMED_YEARS"
            )
            return CalendarCoverage(
                CalendarCoverageState.CRITICAL,
                f"NSE calendar for {today.year} {why}; every session is failing closed and nothing will trade.",
                today.year,
                next_year,
                days_left,
            )
        if days_left <= warning_days and not self.year_is_usable(next_year):
            return CalendarCoverage(
                CalendarCoverageState.WARNING,
                f"NSE calendar for {next_year} is not confirmed. Trading stops on 1 January {next_year} "
                f"({days_left} days) unless the official NSE holiday circular for {next_year} is added "
                "and the year confirmed.",
                today.year,
                next_year,
                days_left,
            )
        return CalendarCoverage(
            CalendarCoverageState.OK,
            f"NSE calendar confirmed for {today.year}"
            + (f" and {next_year}." if self.year_is_usable(next_year) else "."),
            today.year,
            next_year,
            days_left,
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> "TradingCalendar":
        try:
            holiday_overrides = _parse_dates(settings.nse_holiday_overrides)
            special_sessions = _parse_special_sessions(settings.nse_special_sessions)
        except ValueError as exc:
            raise ValueError("Invalid NSE calendar override configuration") from exc
        return cls(
            confirmed_years=settings.calendar_confirmed_years,
            holiday_overrides=holiday_overrides,
            special_sessions=special_sessions,
        )

    @classmethod
    def from_settings_and_overrides(cls, settings: Settings, overrides: dict | None) -> "TradingCalendar":
        """Build a calendar merging DB-stored operator overrides on top of .env settings.

        Still enforces fail-closed semantics: a year is usable only when both
        confirmed AND backed by at least one holiday date (built-in or supplied).
        """
        base = cls.from_settings(settings)
        if not overrides or not isinstance(overrides, dict):
            return base
        years = set(base._confirmed_years)
        for y in overrides.get("confirmed_years") or []:
            years.add(int(y))
        holiday_labels: dict[date, str] = {}
        for item in overrides.get("holidays") or []:
            if isinstance(item, str) and item.strip():
                holiday_labels[date.fromisoformat(item.strip())] = "Operator-configured exchange holiday"
            elif isinstance(item, dict) and item.get("date"):
                d = date.fromisoformat(str(item["date"]).strip())
                lbl = str(item.get("label") or "Operator-configured exchange holiday").strip()
                holiday_labels[d] = lbl or "Operator-configured exchange holiday"
        special = dict(base._special_sessions)
        for item in overrides.get("special_sessions") or []:
            if isinstance(item, str) and item.strip():
                special.update(_parse_special_sessions(item))
            elif isinstance(item, dict) and item.get("date") and item.get("open") and item.get("close"):
                d = date.fromisoformat(str(item["date"]).strip())
                o_t = time.fromisoformat(str(item["open"]).strip())
                c_t = time.fromisoformat(str(item["close"]).strip())
                special[d] = TradingSession(
                    trading_date=d,
                    pre_open=o_t,
                    regular_open=o_t,
                    regular_close=c_t,
                    post_market_close=c_t,
                    is_special=True,
                    label=str(item.get("label") or "NSE special trading session"),
                )
        env_overrides = _parse_dates(settings.nse_holiday_overrides)
        return cls(
            confirmed_years=years,
            holiday_overrides=env_overrides,
            holiday_labels=holiday_labels,
            special_sessions=special,
        )

    def session_for(self, trading_date: date) -> TradingSession | None:
        special = self._special_sessions.get(trading_date)
        if special is not None:
            return special
        if not self.year_is_usable(trading_date.year):
            return None
        if trading_date.weekday() >= 5 or trading_date in self._holidays:
            return None
        return TradingSession(trading_date=trading_date)

    def closed_reason(self, trading_date: date) -> str:
        if trading_date in self._special_sessions:
            return "Special trading session"
        if trading_date.year not in self._confirmed_years:
            return f"NSE calendar for {trading_date.year} is not confirmed; failing closed"
        if not self.has_holiday_list(trading_date.year):
            return f"NSE calendar for {trading_date.year} is confirmed but has no holiday list; failing closed"
        if trading_date in self._holidays:
            return self._holidays[trading_date]
        if trading_date.weekday() >= 5:
            return "Weekend"
        return "Outside exchange session"

    def status_at(self, timestamp: datetime) -> MarketStatus:
        local = timestamp.astimezone(MARKET_TIMEZONE)
        session = self.session_for(local.date())
        if session is None:
            return MarketStatus(MarketPhase.CLOSED, False, self.closed_reason(local.date()), local, None)
        local_time = local.time().replace(tzinfo=None)
        if session.pre_open <= local_time < session.regular_open:
            phase = MarketPhase.PRE_OPEN
            reason = "NSE pre-open session"
        elif session.regular_open <= local_time < session.regular_close:
            phase = MarketPhase.OPEN
            reason = session.label
        elif session.regular_close <= local_time < session.post_market_close:
            phase = MarketPhase.POST_MARKET
            reason = "NSE post-market session"
        else:
            phase = MarketPhase.CLOSED
            reason = "Outside exchange session"
        return MarketStatus(phase, True, reason, local, session)

    def is_open(self, timestamp: datetime) -> bool:
        return self.status_at(timestamp).phase == MarketPhase.OPEN


DEFAULT_TRADING_CALENDAR = TradingCalendar()


async def load_trading_calendar(session, settings: Settings) -> TradingCalendar:  # noqa: ANN001
    """Load the runtime trading calendar merging DB overrides on top of .env settings."""
    from app.db.models import ApplicationSetting

    row = await session.get(ApplicationSetting, CALENDAR_OVERRIDES_KEY)
    overrides = row.value if row and isinstance(row.value, dict) else None
    try:
        return TradingCalendar.from_settings_and_overrides(settings, overrides)
    except ValueError:
        return TradingCalendar.from_settings(settings)


async def runtime_calendar(settings: Settings, fallback: TradingCalendar | None = None) -> TradingCalendar:
    """``load_trading_calendar`` on a session of its own. An unreadable database gives ``fallback``, else .env's."""
    from app.db.session import SessionLocal

    try:
        async with SessionLocal() as session:
            return await load_trading_calendar(session, settings)
    except Exception:  # noqa: BLE001
        return fallback if fallback is not None else TradingCalendar.from_settings(settings)
