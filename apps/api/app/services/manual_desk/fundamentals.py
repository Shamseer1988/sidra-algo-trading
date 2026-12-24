"""Company figures the owner uploads about once a month, as a CSV file.

The app has no source of its own for growth, debt or pledged shares. The newest
file is one ``manual_news`` row. Its figures go to the AI beside each share and
are shown on an idea; no rule buys or refuses a share because of them.
"""

from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ManualNews
from app.services.manual_desk import collect, nse
from app.services.manual_desk.universe import Share
from app.services.market_calculations import MARKET_TIMEZONE

KIND = "FUNDAMENTALS"
OLD_AFTER = timedelta(days=45)
UNUSED_AFTER = timedelta(days=200)  # two sets of quarterly results have passed
MAX_ROWS = 10_000


class FundamentalsError(RuntimeError):
    """The file cannot be used; the message is for the screen."""


@dataclass(frozen=True)
class Field:
    label: str
    low: float
    high: float
    also: tuple[str, ...]


FIELDS = {
    "sales_growth_3y_percent": Field("Sales growth 3 years %", -100, 10_000, ("Sales growth 3Years",)),
    "profit_growth_3y_percent": Field("Profit growth 3 years %", -10_000, 10_000, ("Profit growth 3Years",)),
    "roe_percent": Field("ROE %", -1000, 1000, ("Return on equity", "ROE")),
    "roce_percent": Field("ROCE %", -1000, 1000, ("Return on capital employed", "ROCE")),
    "debt_to_equity": Field("Debt to equity", 0, 1000, ("Debt / Equity", "D/E")),
    "promoter_percent": Field("Promoter holding %", 0, 100, ("Promoter holding",)),
    "pledged_percent": Field("Pledged %", 0, 100, ("Pledged percentage", "Pledged")),
    "pe": Field("P/E", 0, 100_000, ("Price to Earning", "Price to earnings", "PE")),
    "market_cap_crore": Field("Market cap (crore)", 0, 100_000_000, ("Market Capitalization", "Mar Cap Rs.Cr.")),
}
SYMBOL, ISIN = ("Symbol", "NSE Code", "NSE Symbol"), ("ISIN", "ISIN Code")


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _number(raw: str, field: Field) -> float | None:
    """The figure, or None when the cell is not a number inside the field's range."""
    try:
        value = float(raw.replace(",", "").replace("%", "").strip())
    except ValueError:
        return None
    return round(value, 2) if math.isfinite(value) and field.low <= value <= field.high else None


def _columns(header: Sequence[str]) -> tuple[dict[str, int], int | None, int | None]:
    names = [_plain(name) for name in header]

    def find(options: Sequence[str]) -> int | None:
        wanted = {_plain(option) for option in options}
        places = [n for n, name in enumerate(names) if name in wanted]
        if len(places) > 1:
            both = " and ".join(header[n].strip() for n in places)
            raise FundamentalsError(f"Two columns mean the same thing: {both}. Keep one.")
        return places[0] if places else None

    fields = {name: place for name, f in FIELDS.items() if (place := find((f.label, *f.also))) is not None}
    return fields, find(SYMBOL), find(ISIN)


def parse(text: str, shares: Sequence[Share]) -> tuple[dict[str, dict[str, float]], dict]:
    """The figures by instrument token, and a report of what was and was not used."""
    try:
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True))
    except csv.Error as exc:
        raise FundamentalsError("This is not a readable CSV file.") from exc
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        raise FundamentalsError("The file is empty.")
    if len(rows) > MAX_ROWS:
        raise FundamentalsError(f"The file has more than {MAX_ROWS:,} rows.")
    header, body = rows[0], rows[1:]
    fields, symbol_at, isin_at = _columns(header)
    if symbol_at is None and isin_at is None:
        raise FundamentalsError("No column names the share. Add one called Symbol, NSE Code or ISIN.")
    if not fields:
        raise FundamentalsError("No column was recognised. Use the column names listed on this screen.")
    by_symbol = {share.symbol.upper(): share for share in shares}
    by_isin = {share.instrument_token.split("|")[-1]: share for share in shares}

    def cell(row: Sequence[str], place: int | None) -> str:
        return row[place].strip() if place is not None and place < len(row) else ""

    found: dict[str, dict[str, float]] = {}
    not_listed, unreadable = 0, 0
    for row in body:
        share = by_isin.get(cell(row, isin_at).upper()) or by_symbol.get(cell(row, symbol_at).upper())
        if share is None:
            not_listed += 1
            continue
        if share.instrument_token in found:
            raise FundamentalsError(f"{share.symbol} is in the file twice. Keep one row.")
        values = {}
        for name, place in fields.items():
            raw = cell(row, place)
            value = _number(raw, FIELDS[name])
            if value is not None:
                values[name] = value
            elif raw:
                unreadable += 1
        found[share.instrument_token] = values
    found = {token: values for token, values in found.items() if values}
    if not found:
        raise FundamentalsError("No row has figures for a share in your list.")
    used = {symbol_at, isin_at, *fields.values()}
    return found, {
        "columns": [FIELDS[name].label for name in fields],
        "ignored_columns": [name.strip()[:60] for n, name in enumerate(header) if n not in used and name.strip()][:40],
        "not_in_list": not_listed,
        "unreadable": unreadable,
    }


async def save(session: AsyncSession, text: str, filename: str, shares: Sequence[Share]) -> dict:
    """Read a file and keep it as today's; a second file on one day replaces the first. The caller commits."""
    found, report = parse(text, shares)
    today = datetime.now(MARKET_TIMEZONE).date()
    detail = {"shares": found, "report": report}
    item = nse.Item(
        kind=KIND, external_id=today.isoformat(), day=today, headline=f"Uploaded {filename}"[:300], detail=detail
    )
    await collect.store(session, [item])
    return {"shares": len(found), **report}


async def _newest(session: AsyncSession) -> ManualNews | None:
    return await session.scalar(
        select(ManualNews).where(ManualNews.kind == KIND).order_by(ManualNews.day.desc()).limit(1)
    )


async def latest(session: AsyncSession, today: date) -> tuple[date | None, dict[str, dict], str | None]:
    """The day and figures of the newest file, and a warning when it has grown old."""
    row = await _newest(session)
    if row is None:
        return None, {}, None
    age = today - row.day
    if age > UNUSED_AFTER:
        return None, {}, f"The fundamentals file is from {row.day:%d %b %Y}, too old to use."
    warning = f"The fundamentals file is from {row.day:%d %b %Y}. Upload a new one." if age > OLD_AFTER else None
    return row.day, row.detail.get("shares", {}), warning


async def view(session: AsyncSession, shares: Sequence[Share]) -> dict:
    row = await _newest(session)
    figures = row.detail.get("shares", {}) if row else {}
    age = datetime.now(MARKET_TIMEZONE).date() - row.day if row else timedelta(0)
    return {
        "day": row and row.day,
        "file": row and row.headline,
        "state": "NONE" if row is None else "UNUSED" if age > UNUSED_AFTER else "OLD" if age > OLD_AFTER else "GOOD",
        "report": row and row.detail.get("report"),
        "listed": len(shares),
        "covered": sum(share.instrument_token in figures for share in shares),
        "missing": sorted(share.symbol for share in shares if share.instrument_token not in figures) if row else [],
        "columns": [{"label": field.label, "also": list(field.also)} for field in FIELDS.values()],
    }
