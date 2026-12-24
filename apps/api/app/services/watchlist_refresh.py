"""Keep the paper watchlist on NSE's current 500 most traded shares.

The ranking is the backtest's: mean daily traded value over the last 20 sessions, series EQ in all of them,
last close Rs 50 or more, funds left out (their ISINs do not start INE). It is built from NSE's own daily files.

What a refresh may change is narrow on purpose:

* a share comes in only when it newly entered the ranking, and it comes in for paper strategies only,
  unless "every share live" was chosen on the screen;
* a share goes out only when an earlier ranking brought it in and it has dropped out. A share added by hand,
  a share on a chosen live list and a share with an open position all stay;
* a share taken out by hand while still ranked is not brought back.

New shares have no stored 1-minute candles, so their usual volume is unknown and a volume rule cannot read them.
``fill_history`` loads the last sessions for every listed share that is short of them.
Data only: nothing here can signal or place an order.
"""

from __future__ import annotations

import asyncio
import csv
import io
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

import httpx
import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import ApplicationSetting, AuditLog, MarketCandle, PaperPosition, User
from app.db.session import SessionLocal
from app.services import watchlist_store
from app.services.results_calendar import NSE_HEADERS
from app.services.traded_value_universe import top_traded
from app.services.trading_calendar import MARKET_TIMEZONE, TradingCalendar, load_trading_calendar
from app.services.upstox_backfill import backfill_intraday_range
from app.services.upstox_oauth import load_access_token

logger = structlog.get_logger("watchlist_refresh")

REFRESH_KEY = "intraday_watchlist_refresh"
BHAVCOPY_URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
RANK_SESSIONS = 20
RANK_SIZE = 500
MIN_CLOSE = 50.0
# NSE publishes the day's file in the early evening; before this the day before is the newest.
PUBLISHED_AFTER = time(18, 0)
# About 8 shares change a day. Far more than this in one night means bad data, not a busy market.
MAX_AUTOMATIC_CHANGES = 150
# Sessions of 1-minute candles a share needs for its usual volume (``rvol_baseline_sessions`` is 10).
HISTORY_SESSIONS = 10
HISTORY_DAYS = 30
SESSION_HOURS = (time(8, 45), time(15, 40))


class RefreshError(RuntimeError):
    """The list could not be refreshed. The message is shown on the screen."""


@dataclass(frozen=True)
class Ranking:
    as_of: date
    keys: tuple[str, ...]  # instrument keys, most traded first


@dataclass(frozen=True)
class Plan:
    as_of: date
    added: list[str]
    removed: list[str]
    instruments: list[str]
    live: list[str] | None  # None: every share is live
    members: list[str]  # what this refresh vouches for: only these may be taken out by a later one

    @property
    def live_all(self) -> bool:
        return self.live is None


@dataclass
class History:
    filled: list[str] = field(default_factory=list)
    short: list[str] = field(default_factory=list)


# --- the ranking ----------------------------------------------------------------


def sessions_wanted(calendar: TradingCalendar, now: datetime) -> list[date]:
    """The last ``RANK_SESSIONS`` finished sessions, newest first."""
    local = now.astimezone(MARKET_TIMEZONE)
    day = local.date() if local.time() >= PUBLISHED_AFTER else local.date() - timedelta(days=1)
    days: list[date] = []
    for _ in range(RANK_SESSIONS * 3):
        if calendar.session_for(day) is not None:
            days.append(day)
            if len(days) == RANK_SESSIONS:
                return days
        day -= timedelta(days=1)
    raise RefreshError("The trading calendar does not cover the last 20 sessions.")


def read_bhavcopy(content: bytes) -> dict[str, tuple[str, float, float]]:
    """NSE's daily file as symbol -> (ISIN, close, traded value), series EQ companies only."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            text = archive.read(archive.namelist()[0]).decode("utf-8-sig")
        return {
            row["TckrSymb"].strip(): (row["ISIN"].strip(), float(row["ClsPric"] or 0), float(row["TtlTrfVal"] or 0))
            for row in csv.DictReader(io.StringIO(text))
            if row["SctySrs"].strip() == "EQ" and row["ISIN"].strip().startswith("INE")
        }
    except (zipfile.BadZipFile, IndexError, KeyError, ValueError) as exc:
        raise RefreshError("NSE's daily file could not be read.") from exc


def rank(files: list[dict[str, tuple[str, float, float]]]) -> tuple[str, ...]:
    """The most traded shares over ``files`` (newest first). By symbol, so a changed ISIN keeps its history."""
    newest = files[0]
    scored = [
        (sum(day[symbol][2] for day in files) / len(files), isin)
        for symbol, (isin, close, _) in newest.items()
        if close >= MIN_CLOSE and all(symbol in day for day in files)
    ]
    scored.sort(reverse=True)
    return tuple(f"NSE_EQ|{isin}" for _, isin in scored[:RANK_SIZE])


_latest: Ranking | None = None


async def latest_ranking(calendar: TradingCalendar, now: datetime | None = None) -> Ranking:
    """Rank from NSE's files. Kept in memory, so confirming applies exactly what the preview showed."""
    global _latest
    days = sessions_wanted(calendar, now or datetime.now(MARKET_TIMEZONE))
    if _latest is not None and _latest.as_of == days[0]:
        return _latest
    files = []
    async with httpx.AsyncClient(headers=NSE_HEADERS, follow_redirects=True, timeout=30) as client:
        for day in days:
            try:
                response = await client.get(BHAVCOPY_URL.format(day=day))
            except httpx.HTTPError as exc:
                raise RefreshError(f"NSE could not be reached for {day:%d %b %Y}.") from exc
            if response.status_code == 404:
                raise RefreshError(f"NSE has not published its file for {day:%d %b %Y}.")
            if response.status_code != 200:
                raise RefreshError(f"NSE refused its file for {day:%d %b %Y} (HTTP {response.status_code}).")
            files.append(read_bhavcopy(response.content))
            await asyncio.sleep(0.2)
    keys = rank(files)
    if len(keys) < RANK_SIZE:
        raise RefreshError(f"NSE's files gave only {len(keys)} shares, so the list is left as it is.")
    _latest = Ranking(days[0], keys)
    return _latest


# --- what would change ------------------------------------------------------------


def _live_list(saved: watchlist_store.SavedWatchlist) -> list[str] | None:
    """The live list a refresh keeps, or None when every share was chosen for live."""
    if saved.live_all:
        return None
    # With neither saved every listed share is live, so today's list is frozen as the live one.
    return list(saved.instruments if saved.live_instruments is None else saved.live_instruments)


def make_plan(
    saved: watchlist_store.SavedWatchlist, previous: Iterable[str], ranking: Ranking, known: set[str], held: set[str]
) -> Plan:
    """The new list. ``previous`` is what the last refresh vouched for, ``held`` the shares with an open position."""
    before, ranked = set(previous), set(ranking.keys)
    current = set(saved.instruments)
    live = _live_list(saved)
    # With every share live, being live says nothing about one share: only an open position keeps it.
    protected = set(live or []) | held
    removed = [k for k in saved.instruments if k in before and k not in ranked and k not in protected]
    gone = set(removed)
    kept = [k for k in saved.instruments if k not in gone]
    new = [k for k in ranking.keys if k not in current and k not in before and k in known]
    added = new[: max(0, watchlist_store.MAX_SHARES - len(kept))]
    left_out = set(new) - set(added)
    members = [k for k in ranking.keys if k in known and k not in left_out]
    members += [k for k in kept if k in before and k not in ranked]
    return Plan(ranking.as_of, added, removed, kept + added, live, members)


async def _state(session: AsyncSession) -> dict:
    row = await session.get(ApplicationSetting, REFRESH_KEY)
    return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


async def _store_state(session: AsyncSession, value: dict, user_id=None) -> None:  # noqa: ANN001
    row = await session.get(ApplicationSetting, REFRESH_KEY)
    if row is None:
        session.add(ApplicationSetting(key=REFRESH_KEY, value=value, updated_by_user_id=user_id))
    else:
        row.value, row.updated_by_user_id = value, user_id


async def status(session: AsyncSession) -> dict:
    """For the screen: is the nightly refresh on, the date ranked to, and shares short of history."""
    state = await _state(session)
    return {
        "automatic": bool(state.get("automatic", True)),
        "as_of": state.get("as_of") or top_traded()[1],
        "short_history": list(state.get("short_history", [])),
    }


async def set_automatic(session: AsyncSession, enabled: bool, user: User) -> None:
    await _store_state(session, {**await _state(session), "automatic": enabled}, user.id)
    session.add(AuditLog(user_id=user.id, event_type="watchlist.auto_refresh", metadata_json={"enabled": enabled}))
    await session.commit()


async def plan(session: AsyncSession, calendar: TradingCalendar, now: datetime | None = None) -> Plan:
    saved = await watchlist_store.load(session)
    if saved is None:
        raise RefreshError("Save the watchlist on this screen once first; the server's own list is not refreshed.")
    ranking = await latest_ranking(calendar, now)
    state = await _state(session)
    held = set(await session.scalars(select(PaperPosition.instrument_token).where(PaperPosition.open_quantity > 0)))
    known = set(await watchlist_store.catalogue())
    return make_plan(saved, state.get("members") or top_traded()[0], ranking, known, held)


async def apply_plan(session: AsyncSession, change: Plan, *, user: User | None, reason: str) -> None:
    """Save the list and what it was built from, together."""
    row = await session.get(ApplicationSetting, watchlist_store.WATCHLIST_KEY, with_for_update=True)
    saved = await watchlist_store.load(session)
    if row is None or saved is None:
        raise RefreshError("The watchlist is no longer saved on this screen.")
    unchanged = [k for k in saved.instruments if k not in set(change.removed)] + change.added == change.instruments
    if not unchanged or _live_list(saved) != change.live:
        raise RefreshError("The watchlist changed meanwhile. Refresh again.")
    try:
        value = await watchlist_store.validate(change.instruments, saved.benchmark, change.live, change.live_all)
    except watchlist_store.WatchlistError as exc:
        raise RefreshError(str(exc)) from exc
    user_id = user.id if user else None
    row.value, row.updated_by_user_id = value.model_dump(), user_id
    state = await _state(session)
    await _store_state(session, {**state, "as_of": change.as_of.isoformat(), "members": change.members}, user_id)
    session.add(
        AuditLog(
            user_id=user_id,
            event_type="watchlist.refreshed",
            metadata_json={
                "as_of": change.as_of.isoformat(),
                "added": change.added,
                "removed": change.removed,
                "count": len(change.instruments),
                "live_all": change.live_all,
                "reason": reason,
            },
        )
    )
    await session.commit()


# --- the candles a new share needs --------------------------------------------------


async def _short_of_history(keys: list[str], today: date) -> list[str]:
    since = today - timedelta(days=HISTORY_DAYS)
    sessions = func.count(func.distinct(MarketCandle.session_date))
    async with SessionLocal() as session:
        rows = await session.execute(
            select(MarketCandle.instrument_token, sessions)
            .where(
                MarketCandle.timeframe_seconds == 60,
                MarketCandle.session_date >= since,
                MarketCandle.session_date <= today,
                MarketCandle.instrument_token.in_(keys),
            )
            .group_by(MarketCandle.instrument_token)
        )
        counts = {token: count for token, count in rows}
    return [key for key in keys if counts.get(key, 0) < HISTORY_SESSIONS]


async def fill_history(settings: Settings, calendar: TradingCalendar, now: datetime | None = None) -> History:
    """Load recent 1-minute candles for listed shares short of them. Not during a session: it would compete with it."""
    local = (now or datetime.now(MARKET_TIMEZONE)).astimezone(MARKET_TIMEZONE)
    in_session = calendar.session_for(local.date()) and SESSION_HOURS[0] <= local.time() < SESSION_HOURS[1]
    if in_session:
        return History()
    current = await watchlist_store.effective(settings)
    keys = [k for k in watchlist_store.env_instruments(current) if not watchlist_store.is_index(k)]
    short = await _short_of_history(keys, local.date())
    result = History()
    if short:
        last = local.date() if local.time() >= SESSION_HOURS[1] else local.date() - timedelta(days=1)
        await backfill_intraday_range(
            current,
            from_date=last - timedelta(days=HISTORY_DAYS),
            to_date=last,
            access_token=await load_access_token(current),
            calendar=calendar,
            instruments=short,
        )
        result.short = await _short_of_history(short, local.date())
        result.filled = [k for k in short if k not in set(result.short)]
    async with SessionLocal() as session:
        await _store_state(session, {**await _state(session), "short_history": result.short})
        await session.commit()
    logger.info("watchlist.history_filled", filled=len(result.filled), short=len(result.short))
    return result


async def fill_history_quietly(settings: Settings, calendar: TradingCalendar) -> None:
    """After a save on the screen. A failure is retried by the evening run."""
    try:
        await fill_history(settings, calendar)
    except Exception as exc:  # noqa: BLE001 - a background task has nobody to raise to
        logger.warning("watchlist.history_failed", error=f"{type(exc).__name__}: {exc}")


# --- the scheduled run ----------------------------------------------------------------


async def run_scheduled(settings: Settings, now: datetime | None = None) -> str | None:
    """Refresh if it is on and NSE has a newer day, then fill history. The message for Telegram, or None."""
    async with SessionLocal() as session:
        calendar = await load_trading_calendar(session, settings)
        state = await status(session)
        change = None
        if state["automatic"] and await watchlist_store.load(session) is not None:
            wanted = sessions_wanted(calendar, now or datetime.now(MARKET_TIMEZONE))[0]
            if state["as_of"] < wanted.isoformat():
                change = await plan(session, calendar, now)
                if len(change.added) + len(change.removed) > MAX_AUTOMATIC_CHANGES:
                    raise RefreshError(
                        f"{len(change.added)} in and {len(change.removed)} out is too many for one night. "
                        "Check it on the Watchlist screen."
                    )
                await apply_plan(session, change, user=None, reason="scheduled refresh")
    history = await fill_history(settings, calendar, now)
    if change is None:
        return None
    shares = await watchlist_store.describe(change.added + change.removed)
    names = {s["instrument_key"]: s["symbol"] for s in shares}
    no_sector = [
        s["instrument_key"] for s in shares if s["sector"] is None and s["instrument_key"] in set(change.added)
    ]

    def listed(keys: list[str]) -> str:
        shown = ", ".join(names.get(k, k) for k in keys[:15])
        return shown + (f" and {len(keys) - 15} more" if len(keys) > 15 else "") if keys else "none"

    lines = [
        f"Watchlist refreshed: NSE top 500 to {change.as_of:%d %b %Y}, {len(change.instruments)} shares.",
        f"In ({'paper and live' if change.live_all else 'paper only'}): {listed(change.added)}",
        f"Out: {listed(change.removed)}",
    ]
    if no_sector:
        lines.append(f"No sector group yet, so the sector limit counts each alone: {listed(no_sector)}")
    if history.short:
        lines.append(f"Short of volume history: {len(history.short)}")
    return "\n".join(lines)
