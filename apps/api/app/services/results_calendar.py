"""Which NIFTY 200 shares have quarterly results to react to today.

The results-day breakout (``results-orb-v1``) trades only these. The rule is
the backtest's (docs/research/results-day-prereg-2026-12-01.md):

* a filing disseminated before 9:15 AM on a trading day makes that day the
  event day; after 3:30 PM, or on a day the market is shut, the next trading
  day; during market hours, no event (no clean open to trade);
* one event per share and quarter, from its earliest filing; a filing more
  than 75 days after the quarter end is a late re-filing, not news;
* NSE's "Financial Results" CSV names companies, matched to symbols through
  the NIFTY 200 file; its "Integrated Filing - Financials" CSV carries the
  symbol, and only "Original" submissions count.

The calendar is stored as one application setting, ``results_calendar``:
``{"days": {"2027-01-15": {"symbols": [...], "sources": [...]}}}``. It is
filled from an uploaded NSE CSV (Settings, or the API), and by the scheduled
NSE read when that is enabled. A day with no entry means the strategy stands
aside: it never trades on a guess.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable
from datetime import date, datetime, time, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApplicationSetting
from app.services.swing_universe import nifty200

RESULTS_CALENDAR_KEY = "results_calendar"
MARKET_OPEN, MARKET_CLOSE = time(9, 15), time(15, 30)
MAX_FILING_LAG_DAYS = 75
KEEP_DAYS = 45


def norm(name: str) -> str:
    s = name.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(w for w in s.split() if w not in {"limited", "ltd", "the", "co", "company"})


def _name_map() -> dict[str, str]:
    return {norm(m.name): m.symbol for m in nifty200()}


def _dt(value: str) -> datetime | None:
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    return None


def _day(value: str) -> date | None:
    try:
        return datetime.strptime(value.strip().title(), "%d-%b-%Y").date()
    except ValueError:
        return None


def event_day(released: datetime, is_trading_day: Callable[[date], bool]) -> date | None:
    """The session that reacts to a filing, or None for one released during market hours."""
    d = released.date()
    if is_trading_day(d):
        if released.time() < MARKET_OPEN:
            return d
        if released.time() <= MARKET_CLOSE:
            return None
    nxt = d + timedelta(days=1)
    for _ in range(15):
        if is_trading_day(nxt):
            return nxt
        nxt += timedelta(days=1)
    return None


def parse_filings(text: str) -> tuple[list[tuple[str, datetime, date]], dict]:
    """(symbol, dissemination time, period end) from an NSE results CSV of either kind."""
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    if not rows:
        return [], {"rows": 0, "kind": None}
    header = [h.strip().upper() for h in rows[0]]
    col = {h: i for i, h in enumerate(header)}
    out: list[tuple[str, datetime, date]] = []
    unmatched = 0
    names = _name_map()
    members = {m.symbol for m in nifty200()}
    integrated = "QUARTER END DATE" in col
    if not integrated and "COMPANY NAME" not in col:
        return [], {"rows": len(rows) - 1, "kind": None, "error": "Not an NSE financial results CSV"}
    for row in rows[1:]:
        rec = {h: (row[i].strip() if i < len(row) else "") for h, i in col.items()}
        if integrated:
            if rec.get("TYPE OF SUBMISSION", "").lower() != "original":
                continue
            symbol = rec.get("SYMBOL", "")
            period = _day(rec.get("QUARTER END DATE", ""))
            released = _dt(rec.get("EXCHANGE DISSEMINATION TIME", ""))
        else:
            symbol = names.get(norm(rec.get("COMPANY NAME", "")), "")
            period = _day(rec.get("PERIOD ENDED", ""))
            released = _dt(rec.get("EXCHANGE DISSEMINATION TIME", ""))
        if symbol not in members:
            unmatched += 1
            continue
        if released is None or period is None:
            continue
        out.append((symbol, released, period))
    return out, {
        "rows": len(rows) - 1,
        "kind": "integrated" if integrated else "financial results",
        "nifty200": len(out),
        "other": unmatched,
    }


def event_days(
    filings: list[tuple[str, datetime, date]], is_trading_day: Callable[[date], bool]
) -> dict[date, set[str]]:
    """Event day -> symbols, from the earliest filing per (symbol, quarter), late re-filings dropped."""
    first: dict[tuple[str, date], datetime] = {}
    for symbol, released, period in filings:
        if (released.date() - period).days > MAX_FILING_LAG_DAYS:
            continue
        key = (symbol, period)
        if key not in first or released < first[key]:
            first[key] = released
    days: dict[date, set[str]] = {}
    for (symbol, _period), released in first.items():
        d = event_day(released, is_trading_day)
        if d is not None:
            days.setdefault(d, set()).add(symbol)
    return days


async def load(session: AsyncSession) -> dict:
    row = await session.get(ApplicationSetting, RESULTS_CALENDAR_KEY)
    return row.value if row is not None and isinstance(row.value, dict) else {"days": {}}


async def merge(session: AsyncSession, days: dict[date, set[str]], source: str, today: date) -> dict:
    """Add event days to the stored calendar (keeping KEEP_DAYS back). The caller commits."""
    current = await load(session)
    stored: dict[str, dict] = dict(current.get("days", {}))
    for d, symbols in days.items():
        if d < today - timedelta(days=KEEP_DAYS):
            continue
        key = d.isoformat()
        entry = stored.get(key, {"symbols": [], "sources": []})
        entry = {
            "symbols": sorted(set(entry.get("symbols", [])) | symbols),
            "sources": sorted(set(entry.get("sources", [])) | {source}),
        }
        stored[key] = entry
    stored = {k: v for k, v in stored.items() if date.fromisoformat(k) >= today - timedelta(days=KEEP_DAYS)}
    value = {"days": dict(sorted(stored.items())), "updated_at": datetime.now().isoformat(timespec="seconds")}
    row = await session.get(ApplicationSetting, RESULTS_CALENDAR_KEY)
    if row is None:
        session.add(ApplicationSetting(key=RESULTS_CALENDAR_KEY, value=value))
    else:
        row.value = value
    return value


async def symbols_on(session: AsyncSession, day: date) -> frozenset[str] | None:
    """The day's results shares, or None when the calendar has no entry for the day."""
    entry = (await load(session)).get("days", {}).get(day.isoformat())
    return frozenset(entry.get("symbols", [])) if entry is not None else None


def trading_day_check(settings) -> Callable[[date], bool]:  # noqa: ANN001
    """Whether NSE trades on a day, from the app's trading calendar.

    A year the calendar has not been given a confirmed holiday list for falls
    back to weekdays, so an unconfirmed year costs an occasional holiday
    counted as a session (the strategy then has no candles that day and does
    nothing), never a missed results day.
    """
    from app.services.trading_calendar import TradingCalendar

    calendar = TradingCalendar.from_settings(settings)

    def check(d: date) -> bool:
        if calendar.year_is_usable(d.year):
            return calendar.session_for(d) is not None
        return d.weekday() < 5

    return check


def tokens_for(symbols: frozenset[str] | None) -> frozenset[str]:
    """Instrument keys (NSE_EQ|ISIN) for NIFTY 200 symbols."""
    if not symbols:
        return frozenset()
    return frozenset(m.instrument_token for m in nifty200() if m.symbol in symbols)


# --- the scheduled NSE read ---------------------------------------------------------
#
# The NSE page "Corporate Filings > Integrated Filing" lists the latest filings
# from /api/integrated-filing-results (seen on the page's own requests,
# 3 Dec 2026). Its JSON field names were not visible from here, so records are
# read by meaning rather than by exact key: the symbol, the dissemination time,
# the quarter end and the submission type. A read that finds nothing logs the
# keys it did see, and the strategy stands aside rather than guess.

NSE_BASE = "https://www.nseindia.com"
NSE_INTEGRATED = (
    "/api/integrated-filing-results?index=equities&type=Integrated%20Filing-%20Financials&page={page}&size=100"
)
NSE_PAGES = 5
NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}


def _pick(record: dict, *needles: str) -> str:
    for key, value in record.items():
        k = str(key).lower().replace("_", "").replace(" ", "")
        if any(n in k for n in needles) and value not in (None, ""):
            return str(value)
    return ""


def records_to_filings(records: list[dict]) -> tuple[list[tuple[str, datetime, date]], dict]:
    members = {m.symbol for m in nifty200()}
    out: list[tuple[str, datetime, date]] = []
    seen_keys: set[str] = set()
    for rec in records:
        if not isinstance(rec, dict):
            continue
        seen_keys |= {str(k) for k in rec}
        kind = _pick(rec, "typeofsub", "submission", "revision").lower()
        if kind and "original" not in kind:
            continue
        symbol = _pick(rec, "symbol").strip().upper()
        released = _dt(_pick(rec, "dissemin", "exchdiss", "broadcast"))
        period = _day(_pick(rec, "qedate", "quarterend", "periodend", "qe_date"))
        if symbol in members and released is not None and period is not None:
            out.append((symbol, released, period))
    return out, {"records": len(records), "nifty200": len(out), "keys": sorted(seen_keys)[:30]}


async def fetch_nse(client=None) -> tuple[list[tuple[str, datetime, date]], dict]:  # noqa: ANN001
    """The latest Integrated Filing - Financials records from NSE. Raises on a failed request."""
    import httpx

    own = client is None
    client = client or httpx.AsyncClient(headers=NSE_HEADERS, follow_redirects=True, timeout=30)
    try:
        await client.get(NSE_BASE + "/companies-listing/corporate-integrated-filing")  # sets NSE's cookies
        records: list[dict] = []
        for page in range(1, NSE_PAGES + 1):
            response = await client.get(NSE_BASE + NSE_INTEGRATED.format(page=page))
            response.raise_for_status()
            body = response.json()
            rows = body.get("data", body) if isinstance(body, dict) else body
            if not isinstance(rows, list) or not rows:
                break
            records.extend(rows)
        return records_to_filings(records)
    finally:
        if own:
            await client.aclose()


async def refresh_from_nse(session_factory, settings, today: date, logger) -> dict:  # noqa: ANN001
    """Read NSE and merge the event days. Never raises: a failure is logged and nothing changes."""
    try:
        filings, meta = await fetch_nse()
    except Exception as exc:  # noqa: BLE001 - the calendar is best effort; the strategy stands aside without it
        logger.warning("results_calendar.nse_read_failed", error=f"{type(exc).__name__}: {exc}")
        return {"ok": False}
    if not filings:
        logger.warning("results_calendar.nse_nothing_parsed", **meta)
        return {"ok": False, **meta}
    days = event_days(filings, trading_day_check(settings))
    async with session_factory() as session:
        await merge(session, days, "nse", today)
        await session.commit()
    logger.info("results_calendar.nse_read", records=meta["records"], nifty200=meta["nifty200"], days=len(days))
    return {"ok": True, "days": sorted(d.isoformat() for d in days), **meta}
