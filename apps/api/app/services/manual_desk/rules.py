"""The Manual Desk's deterministic rules. Pure: no database, no network, no clock of its own.

One place, so that what may be published, approved or filled is decided the same
way everywhere.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from app.services.manual_desk.config import ManualDeskSettings
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.swing_backtest import CostModel
from app.services.trading_calendar import TradingCalendar

# A read of one of these must be complete and recent, or nothing new is published.
CRITICAL = {"surveillance": "the ASM/GSM list", "results": "results dates", "filings": "company filings"}
MAX_READ_AGE = timedelta(hours=26)
RESULTS_SESSIONS_AFTER = 2  # the first possible buying session and this many after it
_LOOK = 15  # days: longer than any NSE closure

# A trade's shape: the same for an AI idea, a ticket and a fill.
MIN_STOP_ATR, MAX_STOP_ATR = Decimal("1"), Decimal("3")
MAX_ENTRY_ATR = Decimal("2")
MIN_REWARD = Decimal("1.5")
# At the open: how far a share may have jumped, and how much worse than approved it may be bought.
MAX_GAP_ATR = Decimal("1.5")
MAX_SLIP_ATR = Decimal("0.5")
MORNING_DUE = time(8, 40)
MORNING_DEADLINE = time(9, 15)
CANCEL, HOLD = "CANCELLED", "HELD"
# A reading of the market older than this many trading days is no reading.
STANCE_SESSIONS = 3
NARROW_BREADTH = 40  # percent of shares above their 50-day average
# A theoretical entry this much worse than planned is not bought at all.
MIN_GAP_REWARD = Decimal("1.2")
REGIMES = {
    "STRONG": "a strong market",
    "RANGE": "a sideways market",
    "NARROW": "a sideways market with few shares above their 50-day average",
    "WEAK": "a weak market",
    "BREAKDOWN": "NIFTY is below its 20-day low and its 50-day average",
}

Line = tuple[str, str, Decimal, Decimal]  # token, sector, money, money at risk


def latest_close(calendar: TradingCalendar, now: datetime) -> datetime | None:
    """When the newest finished session closed; None when the calendar cannot say."""
    local = now.astimezone(MARKET_TIMEZONE)
    for back in range(_LOOK):
        session = calendar.session_for(local.date() - timedelta(days=back))
        if session is not None:
            closed = datetime.combine(session.trading_date, session.regular_close, tzinfo=MARKET_TIMEZONE)
            if closed <= local:
                return closed
    return None


def stale_sources(reads: Mapping[str, Mapping], calendar: TradingCalendar, now: datetime) -> list[str]:
    """Why new ideas and orders must wait, one line a source; empty when all is in order.

    ``reads`` holds the newest attempt at each source, as ``{"state", "at"}``.
    """
    closed = latest_close(calendar, now)
    if closed is None:
        return ["The NSE holiday list does not cover these days, so the age of NSE's facts cannot be judged."]
    found = []
    for source, name in CRITICAL.items():
        read = reads.get(source) or {}
        at = datetime.fromisoformat(read["at"]) if read.get("at") else None
        if at is None:
            found.append(f"Unknown: {name} have never been read completely.")
        elif read.get("state") != "OK":
            found.append(f"Unknown: the last read of {name} was not complete.")
        elif at < closed or now - at > MAX_READ_AGE:
            found.append(f"Out of date: {name} were last read on {at.astimezone(MARKET_TIMEZONE):%d %b, %I:%M %p}.")
    return found


def results_block_until(calendar: TradingCalendar, after: date) -> date:
    """The last day on which due results still keep a share from being bought after ``after``."""
    day, left = after, 1 + RESULTS_SESSIONS_AFTER
    for _ in range(_LOOK * 2):
        day += timedelta(days=1)
        if calendar.session_for(day) is not None and not (left := left - 1):
            return day
    # A calendar that knows no sessions cannot narrow the window, so it is left wide.
    return after + timedelta(days=_LOOK)


def morning_due(calendar: TradingCalendar, now: datetime) -> date | None:
    """The newest session whose morning check should have been made by now."""
    local = now.astimezone(MARKET_TIMEZONE)
    for back in range(_LOOK):
        day = local.date() - timedelta(days=back)
        if calendar.session_for(day) is None:
            continue
        if datetime.combine(day, MORNING_DUE, tzinfo=MARKET_TIMEZONE) <= local:
            return day
    return None


def previous_session(calendar: TradingCalendar, day: date) -> date | None:
    for back in range(1, _LOOK):
        if calendar.session_for(day - timedelta(days=back)) is not None:
            return day - timedelta(days=back)
    return None


def sessions_back(calendar: TradingCalendar, day: date, count: int) -> date:
    """The ``count``-th trading day before ``day``; a week back where the calendar cannot say."""
    found = day
    for _ in range(count):
        earlier = previous_session(calendar, found)
        if earlier is None:
            return day - timedelta(days=7)
        found = earlier
    return found


def regime(market: Mapping | None) -> str:
    """The market as the risk rule sees it. Without a reading the weakest is assumed."""
    market = market or {}
    stance = market.get("stance")
    if stance not in ("STRONG", "RANGE", "WEAK"):
        return "WEAK"
    nifty = market.get("nifty") or {}
    average = (nifty.get("levels") or {}).get("S50")
    if nifty.get("below_20d_low") and average and nifty.get("close", average) < average:
        return "BREAKDOWN"
    if stance == "RANGE" and (market.get("percent_above") or {}).get("50_day", 100) < NARROW_BREADTH:
        return "NARROW"
    return stance


def risk_multiplier(desk: ManualDeskSettings, kind: str) -> float:
    """The part of the usual risk a new trade may carry in this market; 0 stops new purchases."""
    return {
        "STRONG": desk.risk_multiplier_strong,
        "RANGE": desk.risk_multiplier_range,
        "NARROW": desk.risk_multiplier_narrow,
    }.get(kind, desk.risk_multiplier_weak)


def reward(entry: Decimal, stop: Decimal, target: Decimal, quantity: int, costs: CostModel | None = None) -> Decimal:
    """What the target pays in multiples of the risk, after charges."""
    costs = costs or CostModel()
    charges = costs.buy(entry * quantity) + costs.sell(target * quantity)
    return ((target - entry) * quantity - charges) / ((entry - stop) * quantity)


CANCELLING = ("CANCELLED", "DROP")  # DROP and CAUTION are how checks before 2026-12-27.1 said it
WARNING = ("ENTRY_ADJUSTMENT", "WAIT", "CAUTION")


def exclusions(listed: bool, results: date | None, blocked_until: date | None) -> list[str]:
    """Why a share may not be bought at all just now."""
    found = []
    if listed:
        found.append("It is on NSE's ASM, GSM or ESM list.")
    if results and blocked_until and results <= blocked_until:
        found.append(f"Results on {results:%d %b}: the price can jump past the stop.")
    return found


def eligibility(
    entry: Decimal, close: Decimal, atr: Decimal, stop: Decimal, target: Decimal | None, quantity: int
) -> list[str]:
    """The one test of a trade's shape, for an AI idea and for a ticket alike."""
    found = quality(entry, atr, stop, target, quantity)
    if atr > 0 and abs(entry - close) > MAX_ENTRY_ATR * atr:
        found.append("The entry is more than 2 times a normal day's move from the last price.")
    return found


def quality(entry: Decimal, atr: Decimal, stop: Decimal, target: Decimal | None, quantity: int) -> list[str]:
    """Why a trade of this shape is refused; empty when it may be made."""
    if atr <= 0:
        return ["The share's normal daily move is not known."]
    found = []
    width = (entry - stop) / atr
    if not MIN_STOP_ATR <= width.quantize(Decimal("0.01")) <= MAX_STOP_ATR:
        found.append(f"The stop is {width:.1f} times a normal day's move from the entry; it must be 1 to 3.")
    if target is None:
        found.append("Give a target.")
    elif target <= entry:
        found.append("The target must be above the entry price.")
    elif stop < entry and (pays := reward(entry, stop, target, quantity)) < MIN_REWARD:
        found.append(f"The target pays only {pays:.1f} times the risk after charges; it must pay 1.5.")
    return found


def limit_checks(
    desk: ManualDeskSettings,
    lines: Sequence[Line],
    month: float,
    invested_limit: Decimal,
    token: str,
    symbol: str,
    sector: str,
    entry: Decimal,
    stop: Decimal,
    quantity: int,
    turnover_crore: float,
    market: str = "STRONG",
) -> tuple[list[dict], list[str], int]:
    """One new purchase against the money already in use: each limit, the refusals and the size that would fit."""
    capital = Decimal(str(desk.capital))

    def part(percent: float) -> Decimal:
        return capital * Decimal(str(percent)) / 100

    amount, distance = entry * quantity, entry - stop
    risk = distance * quantity
    multiplier = risk_multiplier(desk, market)
    blocks = []
    if multiplier == 0:
        blocks.append(f"No new purchase: {REGIMES[market]}.")
    if any(line[0] == token for line in lines):
        blocks.append(f"{symbol} is already held or ordered.")
    in_sector = sum((line[2] for line in lines if line[1] == sector), Decimal("0"))
    invested = sum((line[2] for line in lines), Decimal("0"))
    open_risk = sum((line[3] for line in lines), Decimal("0"))
    trading = Decimal(str(turnover_crore)) * 10_000_000 * Decimal(str(desk.max_turnover_percent)) / 100
    limits = [  # id, label, used after this order, limit, what one more share adds
        ("risk", "Risk on this trade", risk, part(desk.risk_per_trade_percent) * Decimal(str(multiplier)), distance),
        ("share", "Money in this share", amount, part(desk.max_position_percent), entry),
        ("sector", f"Money in {sector}", in_sector + amount, part(desk.max_sector_percent), entry),
        ("invested", "Money invested in all", invested + amount, invested_limit, entry),
        ("open_risk", "Risk open in all", open_risk + risk, part(desk.max_open_risk_percent), distance),
        ("turnover", "Part of a day's trading", amount, trading, entry),
    ]
    # A stop at or above the entry has no distance to size by; the other limits still count.
    room = min((limit - (used - each * quantity)) / each for _, _, used, limit, each in limits if each > 0)
    checks = [
        {
            "id": name,
            "label": label,
            "used": round(float(used), 2),
            "limit": round(float(limit), 2),
            "ok": used <= limit,
        }
        for name, label, used, limit, _ in limits
    ]
    if len(lines) + 1 > desk.max_positions:
        blocks.append(f"{len(lines)} shares are held or ordered; the most is {desk.max_positions}.")
    stop_month = part(desk.monthly_loss_stop_percent)
    if Decimal(str(month)) <= -stop_month:
        blocks.append(f"This month's loss has reached {stop_month:,.0f} rupees, so no new trade until next month.")
    blocks += [f"{row['label']} is over the limit." for row in checks if not row["ok"]]
    return checks, blocks, max(0, int(room))


def opening_gate(opened: Decimal, previous_close: Decimal, atr: Decimal, stop: Decimal) -> tuple[str, str] | None:
    """What the opening price alone decides for a waiting order, whether or not its price is reached."""
    if opened <= stop:
        return CANCEL, "It opened past the stop or the target, so it was not bought."
    if atr > 0 and abs(opened - previous_close) > MAX_GAP_ATR * atr:
        return (
            HOLD,
            f"It opened {abs(opened - previous_close) / atr:.1f} times a normal day's move from the last close.",
        )
    return None


def slipped(approved: Decimal, price: Decimal, atr: Decimal) -> str | None:
    if atr > 0 and price - approved > MAX_SLIP_ATR * atr:
        return f"It could only be bought at {price:,.2f}, too far above the approved {approved:,.2f}."
    return None
