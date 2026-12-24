"""Two Upstox accounts, one of them active.

Until December 2026 the system knew one Upstox account: the credentials in
``.env`` (or saved over them on the Connections screen) and one daily token.
The owner of that account is an NRI, who may not trade intraday in the cash
segment, so the live account moves to a second person's Upstox account. Both
are kept, so moving back is a switch and not a re-entry of every secret.

* **Account 1** is the original: credential row ``UPSTOX_APP`` layered over
  ``.env``, token row ``UPSTOX``. With nothing switched, every reader sees
  exactly what it saw before this module existed.
* **Account 2** is self-contained: credential row ``UPSTOX_APP_2`` and token row
  ``UPSTOX_2``. It never falls back to ``.env``, except for the redirect URL,
  which names this server and not a person. A blank field in account 2 is
  blank, never account 1's value: a fallback there would log the wrong person
  in, and every order after it would go to the wrong account.

Exactly one account is **active**: the one the market data comes from. Each
desk names the account its live orders go to (Settings > Desks & Trading):
``intraday_upstox_account`` and ``swing_upstox_account``. SAME, the default,
is what every deployment did before desks had a choice: intraday follows the
active account, swing follows intraday. The active account logs in every
trading morning; the other one only when a desk needs it for real orders
(``desk_accounts.desk_needs_broker``).

Which account is active is stored as plain JSON in the ``broker_credentials``
row ``UPSTOX_ACTIVE_ACCOUNT``. It is not a secret and is not encrypted, so it
can be read without the server key. No row means account 1. A row that cannot
be read raises: guessing account 1 there would send orders to the account that
must no longer trade.

A switch is refused while anything could be in flight (see ``switch_refusal``).
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import BrokerCredential, LiveOrderSubmission
from app.db.session import SessionLocal
from app.services.trading_calendar import MARKET_TIMEZONE, TradingCalendar

PRIMARY = "1"
SECOND = "2"
ACCOUNTS = (PRIMARY, SECOND)
ACTIVE_ROW = "UPSTOX_ACTIVE_ACCOUNT"
CREDENTIAL_ROWS = {PRIMARY: "UPSTOX_APP", SECOND: "UPSTOX_APP_2"}
TOKEN_ROWS = {PRIMARY: "UPSTOX", SECOND: "UPSTOX_2"}
LABELS = {PRIMARY: "Account 1", SECOND: "Account 2"}

# No switch from 8:15 AM to 3:40 PM IST on a trading day: the morning login,
# the scanner's first fetch and every live order and exit sit in that window.
SWITCH_BLOCKED_FROM = time(8, 15)
SWITCH_BLOCKED_UNTIL = time(15, 40)
# How far back a still-open live trade or an unresolved order is looked for.
LOOKBACK_DAYS = 10
HISTORY_KEPT = 50


class UpstoxAccountError(RuntimeError):
    pass


# --- which account each desk trades on (Settings > Desks & Trading) ---------------

SAME = "SAME"


def resolve_account(choice: str | None, follows: str) -> str:
    """The account a desk's Upstox orders go to; SAME is the one it ``follows``. Pure."""
    value = (choice or SAME).strip().upper()
    if value == SAME:
        return follows
    if value not in ACCOUNTS:
        raise UpstoxAccountError(f"Unknown Upstox account: {choice!r}")
    return value


def pinned_routes(controls: dict, active: str) -> dict:
    """The desk routes in ``controls`` with every SAME replaced by what it means today. Pure."""
    live = str(controls.get("live_broker") or "NONE").upper()
    swing = str(controls.get("portfolio_live_broker") or SAME).upper()
    intraday_account = resolve_account(controls.get("intraday_upstox_account"), active)
    return {
        "live_broker": live,
        "portfolio_live_broker": live if swing == SAME else swing,
        "intraday_upstox_account": intraday_account,
        "swing_upstox_account": resolve_account(controls.get("swing_upstox_account"), intraday_account),
    }


@dataclass(frozen=True)
class AccountState:
    active: str = PRIMARY
    # Every switch, oldest first: {"account", "at" (ISO UTC), "by" (user id or None), "reason"}.
    history: list[dict[str, Any]] = field(default_factory=list)

    @property
    def switched_at(self) -> datetime | None:
        if not self.history:
            return None
        return datetime.fromisoformat(self.history[-1]["at"])


def parse_state(raw: str | None) -> AccountState:
    """The stored JSON, validated. Raises on anything it cannot vouch for."""
    if raw is None:
        return AccountState()
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise UpstoxAccountError("The active Upstox account record cannot be read.") from exc
    if not isinstance(value, dict) or value.get("active") not in ACCOUNTS:
        raise UpstoxAccountError("The active Upstox account record names no known account.")
    history = value.get("history") or []
    if not isinstance(history, list):
        raise UpstoxAccountError("The active Upstox account record has a malformed history.")
    return AccountState(active=value["active"], history=history)


async def load_state() -> AccountState:
    async with SessionLocal() as session:
        row = await session.get(BrokerCredential, ACTIVE_ROW)
    return parse_state(None if row is None else row.encrypted_access_token)


async def active_account() -> str:
    return (await load_state()).active


async def token_row() -> str:
    """The ``broker_credentials`` row holding the active account's daily token."""
    return TOKEN_ROWS[await active_account()]


def account_on(state: AccountState, when: datetime) -> str:
    """Which account was active at ``when``, from the switch history."""
    account = PRIMARY
    for entry in state.history:
        if datetime.fromisoformat(entry["at"]) <= when:
            account = entry["account"]
    return account


def window_refusal(calendar: TradingCalendar, now: datetime) -> str | None:
    local = now.astimezone(MARKET_TIMEZONE)
    # A weekend is closed. A weekday counts as a trading day unless the calendar
    # positively knows it is a holiday: a year with no holiday list must not
    # open the window on every weekday.
    if local.weekday() >= 5:
        return None
    if calendar.year_is_usable(local.year) and calendar.session_for(local.date()) is None:
        return None
    if SWITCH_BLOCKED_FROM <= local.time() < SWITCH_BLOCKED_UNTIL:
        return "Switching is closed from 8:15 AM to 3:40 PM IST on a trading day. Switch after the close."
    return None


async def _open_live_trades(session: AsyncSession, today: date) -> list[str]:
    from app.services.trade_history import load_trades

    records = await load_trades(session, today - timedelta(days=LOOKBACK_DAYS), today, execution_mode="LIVE")
    return sorted({record.script_name for record in records if record.is_open})


async def _unresolved_orders(session: AsyncSession, since: datetime) -> int:
    from app.services.trade_counter import LIVE_IN_FLIGHT_STATUSES

    rows = await session.scalars(
        select(LiveOrderSubmission.id).where(
            LiveOrderSubmission.status.in_(LIVE_IN_FLIGHT_STATUSES),
            LiveOrderSubmission.created_at >= since,
        )
    )
    return len(list(rows))


async def switch_refusal(session: AsyncSession, settings: Settings, now: datetime | None = None) -> str | None:
    """Why the active account may not change now, or None when it may.

    Refused inside the trading window, while live submission is armed, while
    any live trade is still open, and while any live order is unresolved. Each
    of those is something the old account's token is still needed for: a
    switch then would leave a position nobody can exit.
    """
    from app.services.live_activation import current_activation
    from app.services.trading_calendar import load_trading_calendar

    now = now or datetime.now(UTC)
    refusal = window_refusal(await load_trading_calendar(session, settings), now)
    if refusal:
        return refusal
    if await current_activation(session) is not None:
        return "Live submission is armed. Disarm it before switching accounts."
    open_trades = await _open_live_trades(session, now.astimezone(MARKET_TIMEZONE).date())
    if open_trades:
        return f"Live trades are still open: {', '.join(open_trades)}. Close them before switching."
    unresolved = await _unresolved_orders(session, now - timedelta(days=LOOKBACK_DAYS))
    if unresolved:
        return f"{unresolved} live order(s) are not resolved yet. Wait for reconciliation before switching."
    return None


async def _pin_desks(session: AsyncSession, active: str, user_id: Any) -> None:
    """Write each desk's present account into the trading controls. The caller commits."""
    from app.api.routes.settings import TRADING_KEY, _as_saved
    from app.db.models import ApplicationSetting
    from app.services.settings_history import record_revision, summarise

    row = await session.get(ApplicationSetting, TRADING_KEY)
    if row is None:
        return  # nothing saved: no desk has a live broker, so nothing can move
    before = _as_saved(dict(row.value))
    after = {**before, **pinned_routes(before, active)}
    if after == before:
        return
    row.value = after
    await record_revision(session, TRADING_KEY, after, summarise(before, after), changed_by_user_id=user_id)


async def switch_to(
    settings: Settings,
    account: str,
    *,
    user_id: Any,
    reason: str | None,
    now: datetime | None = None,
) -> AccountState:
    """Make ``account`` the active one. Raises with the reason when refused."""
    if account not in ACCOUNTS:
        raise UpstoxAccountError(f"Unknown Upstox account: {account}")
    now = now or datetime.now(UTC)
    async with SessionLocal() as session:
        row = await session.get(BrokerCredential, ACTIVE_ROW)
        state = parse_state(None if row is None else row.encrypted_access_token)
        if state.active == account:
            raise UpstoxAccountError(f"{LABELS[account]} is already active.")
        refusal = await switch_refusal(session, settings, now)
        if refusal:
            raise UpstoxAccountError(refusal)
        # Moving the market data moves no desk's orders: a desk that followed the
        # active account is first given the account it was already trading on.
        await _pin_desks(session, state.active, user_id)
        entry = {
            "account": account,
            "at": now.astimezone(UTC).isoformat(),
            "by": None if user_id is None else str(user_id),
            "reason": (reason or "")[:300],
        }
        history = (state.history + [entry])[-HISTORY_KEPT:]
        payload = json.dumps({"active": account, "history": history})
        if row is None:
            session.add(
                BrokerCredential(
                    provider=ACTIVE_ROW,
                    encrypted_access_token=payload,
                    expires_at=datetime.max.replace(tzinfo=UTC),
                    updated_by_user_id=user_id,
                )
            )
        else:
            row.encrypted_access_token, row.updated_by_user_id = payload, user_id
        await session.commit()
    return AccountState(active=account, history=history)
