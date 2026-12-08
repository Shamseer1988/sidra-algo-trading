"""The intraday desk's drawdown breaker: the limit above the daily one.

The daily loss limit bounds one bad day. Nothing bounded a bad month: ten days
each just inside the limit would have walked the account down 10% with every
gate open. This adds the missing rail, with the thresholds Shamseer approved on
3 December 2026, measured against the intraday desk's capital
(``account_capital``):

* **5% below the peak:** every new live entry is sized at half its risk.
* **10% below the peak:** no new live entries. Paper trading carries on.
* **3% lost this week** (Monday to today): no new live entries until Monday.

**It never sells anything.** Open positions keep their stops and square-off;
the breaker only decides whether a new entry may be sent and at what size.

**Measured from the live record, not the broker's day P&L.** Equity is the sum
of closed live trades' net results (``trade_history``, broker fills where read,
charges included) since the baseline date. The peak and the drawdown are in
rupees, and the thresholds are fractions of the capital, so raising
``account_capital`` changes the limits without rewriting the history.

**It does not un-trip by itself.** Once halted no live trade closes, so the
drawdown cannot recover on its own. Trading resumes when the operator resets
the baseline from the Safety screen, with a reason, which is audited. That is
deliberate: after a 10% fall a person decides, not a timer.

**Unknown is a refusal.** A record that cannot be read gives no state, and the
risk gate refuses rather than guessing the account is fine.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApplicationSetting, AuditLog

SETTING_KEY = "drawdown_breaker_intraday"

REDUCE_AT = Decimal("0.05")
HALT_AT = Decimal("0.10")
WEEK_HALT_AT = Decimal("0.03")
REDUCED_RISK_MULTIPLIER = Decimal("0.5")

# Without a stored baseline the record is counted from the day the breaker was
# introduced. Counting from the first live trade would trip it on deployment
# for losses taken before the rule existed, under a different capital.
BREAKER_START = date(2026, 12, 4)

OK = "OK"
REDUCED = "REDUCED"
HALTED = "HALTED"
WEEK_HALTED = "WEEK_HALTED"


@dataclass(frozen=True)
class BreakerState:
    level: str
    risk_multiplier: Decimal
    capital: Decimal
    baseline_date: date
    cumulative_net: Decimal
    peak_net: Decimal
    drawdown_rs: Decimal
    week_net: Decimal
    reduce_at_rs: Decimal
    halt_at_rs: Decimal
    week_halt_at_rs: Decimal
    detail: str

    @property
    def blocks_entries(self) -> bool:
        return self.level in (HALTED, WEEK_HALTED)

    def snapshot(self) -> dict[str, Any]:
        data = asdict(self)
        return {key: (str(value) if isinstance(value, Decimal | date) else value) for key, value in data.items()}


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"))


def evaluate(daily_net: Mapping[date, Decimal], capital: Decimal, today: date, baseline_date: date) -> BreakerState:
    """The breaker's verdict from closed live results per session. Pure."""
    capital = Decimal(str(capital))
    cumulative = peak = Decimal("0")
    week_start = today - timedelta(days=today.weekday())
    week = Decimal("0")
    for day in sorted(daily_net):
        if day < baseline_date or day > today:
            continue
        net = Decimal(str(daily_net[day]))
        cumulative += net
        peak = max(peak, cumulative)
        if day >= week_start:
            week += net
    drawdown = peak - cumulative
    reduce_rs, halt_rs, week_rs = (capital * REDUCE_AT, capital * HALT_AT, capital * WEEK_HALT_AT)

    def state(level: str, multiplier: Decimal, detail: str) -> BreakerState:
        return BreakerState(
            level=level,
            risk_multiplier=multiplier,
            capital=_money(capital),
            baseline_date=baseline_date,
            cumulative_net=_money(cumulative),
            peak_net=_money(peak),
            drawdown_rs=_money(drawdown),
            week_net=_money(week),
            reduce_at_rs=_money(reduce_rs),
            halt_at_rs=_money(halt_rs),
            week_halt_at_rs=_money(week_rs),
            detail=detail,
        )

    if capital <= 0:
        return state(HALTED, Decimal("0"), "Account capital is not set, so no drawdown limit can be measured.")
    if drawdown >= halt_rs:
        return state(
            HALTED,
            Decimal("0"),
            f"Live intraday is {_money(drawdown)} below its peak, past the 10% limit of {_money(halt_rs)}. "
            "No new live entries until the baseline is reset on the Safety screen.",
        )
    if week <= -week_rs:
        return state(
            WEEK_HALTED,
            Decimal("0"),
            f"This week's live result is {_money(week)}, past the 3% weekly limit of -{_money(week_rs)}. "
            "No new live entries until Monday.",
        )
    if drawdown >= reduce_rs:
        return state(
            REDUCED,
            REDUCED_RISK_MULTIPLIER,
            f"Live intraday is {_money(drawdown)} below its peak, past 5% ({_money(reduce_rs)}): "
            "new live entries are sized at half their risk.",
        )
    return state(OK, Decimal("1"), f"Live intraday is {_money(drawdown)} below its peak; inside every limit.")


def scale_quantity(quantity: int, multiplier: Decimal) -> int:
    return int((Decimal(int(quantity)) * multiplier).to_integral_value(rounding=ROUND_FLOOR))


async def baseline(session: AsyncSession) -> dict[str, Any]:
    row = await session.get(ApplicationSetting, SETTING_KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else {}


def _baseline_date(stored: Mapping[str, Any]) -> date:
    raw = stored.get("baseline_date")
    return date.fromisoformat(raw) if raw else BREAKER_START


async def daily_live_net(session: AsyncSession, since: date, until: date) -> dict[date, Decimal]:
    """Closed live trades' net results, summed per session."""
    from app.services import trade_history

    records = await trade_history.load_trades(session, since, until, execution_mode="LIVE")
    out: dict[date, Decimal] = defaultdict(lambda: Decimal("0"))
    for record in records:
        if not record.is_open:
            out[record.session_date] += Decimal(str(record.net_pnl))
    return dict(out)


async def current_state(session: AsyncSession, controls: Any, today: date | None = None) -> BreakerState:
    """The breaker's state now. Raises if the record cannot be read; callers refuse on that."""
    from app.services.trade_counter import current_session_date

    today = today or current_session_date()
    start = _baseline_date(await baseline(session))
    nets = await daily_live_net(session, start, today)
    return evaluate(nets, Decimal(str(controls.account_capital)), today, start)


async def reset(session: AsyncSession, *, user_id: UUID | None, reason: str, today: date) -> dict[str, Any]:
    """Start counting again from today: the operator's decision after a halt, audited."""
    previous = await baseline(session)
    value = {
        "baseline_date": today.isoformat(),
        "reason": reason,
        "reset_at": datetime.now(UTC).isoformat(),
        "previous_baseline_date": previous.get("baseline_date") or BREAKER_START.isoformat(),
    }
    row = await session.get(ApplicationSetting, SETTING_KEY)
    if row is None:
        session.add(ApplicationSetting(key=SETTING_KEY, value=value))
    else:
        row.value = value
    session.add(AuditLog(user_id=user_id, event_type="drawdown_breaker.reset", metadata_json=value, message=reason))
    await session.commit()
    return value
