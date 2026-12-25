"""Read NSE's public reports: filings, FII/DII, bulk and block deals, surveillance, results dates.

Seen working from the LAN on 24 Dec 2026, with no login: a page is opened first
for NSE's cookies, then the JSON its own website uses. ``parse_*`` are pure and
raise ``NseFormatError`` when an answer is not in the shape seen that day, so a
changed page is reported as a failed source, never as a quiet day.

Everything read here is untrusted text: it is stored and shown, never acted on,
and only links to NSE's own hosts are kept.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

import httpx
import structlog

from app.services.manual_desk.universe import Share
from app.services.market_calculations import MARKET_TIMEZONE

BASE = "https://www.nseindia.com"
COOKIE_PAGE = "/companies-listing/corporate-filings-announcements"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}
FILING, FII_DII, BULK, BLOCK, SURVEILLANCE = "FILING", "FII_DII", "BULK_DEAL", "BLOCK_DEAL", "SURVEILLANCE"
RESULTS_DATE, SOURCE_READ = "RESULTS_DATE", "SOURCE_READ"
# Written once and never changed or pruned: what was known on a day stays known.
DESK_DROP, DROP_CLEARED = "DESK_DROP", "DROP_CLEARED"  # the desk's own, not NSE's
PRESERVED = (RESULTS_DATE, SOURCE_READ, DESK_DROP, DROP_CLEARED)

# Results dates are asked for this far ahead, and again in parts to see that nothing was left out.
logger = structlog.get_logger(__name__)

RESULTS_DAYS = 90
RESULTS_WINDOW = 30
BOARD, EVENTS = "board_meetings", "event_calendar"
FEED_PATHS = {BOARD: "/api/corporate-board-meetings", EVENTS: "/api/event-calendar"}
_RESULTS = re.compile(r"\bfinancial\s+results\b|\bquarterly\s+results\b", re.IGNORECASE)
_MEETING_OFF = re.compile(
    r"\bmeeting\b[^.]{0,80}\b(cancell?ed|called off)\b|\bcancell?ation of (the )?(board )?meeting\b", re.IGNORECASE
)
_MEETING_MOVED = re.compile(
    r"\bmeeting\b[^.]{0,80}\b(postponed|rescheduled|adjourned)\b|\b(postponement|rescheduling) of\b", re.IGNORECASE
)
# Paperwork that says nothing about the business. Everything else is kept.
ROUTINE = frozenset(
    {
        "trading window",
        "copy of newspaper publication",
        "loss of share certificates",
        "loss/duplicate-share certificate",
        "esop/esos/esps",
        "certificate under sebi (depositories and participants) regulations, 2018",
    }
)


class NseFormatError(ValueError):
    """NSE answered, but not with what this reader knows."""


@dataclass(frozen=True)
class Item:
    """One ``manual_news`` row."""

    kind: str
    external_id: str
    day: date
    headline: str
    published_at: datetime | None = None
    instrument_token: str | None = None
    symbol: str | None = None
    category: str | None = None
    url: str | None = None
    detail: dict = field(default_factory=dict)


def _records(body: Any, *needed: str) -> list[dict]:
    if not isinstance(body, list) or any(not isinstance(row, dict) for row in body):
        raise NseFormatError("expected a list of records")
    if body and not set(needed) <= set(body[0]):
        raise NseFormatError(f"missing fields: {', '.join(sorted(set(needed) - set(body[0])))}")
    return body


def _day(value: str) -> date:
    try:
        return datetime.strptime(str(value).strip()[:11], "%d-%b-%Y").date()
    except ValueError as exc:
        raise NseFormatError(f"unreadable date {value!r}") from exc


def _number(value: Any) -> float:
    try:
        return float(str(value).replace(",", ""))
    except ValueError as exc:
        raise NseFormatError(f"unreadable number {value!r}") from exc


def _link(value: Any) -> str | None:
    parts = urlparse(str(value or ""))
    host = parts.hostname or ""
    if parts.scheme == "https" and host.endswith((".nseindia.com", ".nseindia.in")):
        return str(value)
    return None


def parse_filings(body: Any, universe: list[Share]) -> list[Item]:
    by_token = {share.instrument_token: share for share in universe}
    by_symbol = {share.symbol: share for share in universe}
    items: dict[str, Item] = {}
    for row in _records(body, "seq_id", "an_dt", "symbol", "desc", "attchmntText"):
        share = by_token.get(f"NSE_EQ|{row.get('sm_isin')}") or by_symbol.get(str(row["symbol"]))
        category = str(row["desc"] or "").strip()
        if share is None or category.lower() in ROUTINE:
            continue
        try:
            published = datetime.strptime(str(row["an_dt"]).strip(), "%d-%b-%Y %H:%M:%S")
        except ValueError as exc:
            raise NseFormatError(f"unreadable time {row['an_dt']!r}") from exc
        key = str(row["seq_id"])
        items[key] = Item(
            kind=FILING,
            external_id=key,
            day=published.date(),
            headline=str(row["attchmntText"] or category).strip()[:2000],
            published_at=published.replace(tzinfo=MARKET_TIMEZONE),
            instrument_token=share.instrument_token,
            symbol=share.symbol,
            category=category[:120],
            url=_link(row.get("attchmntFile")),
        )
    return list(items.values())


def parse_fii_dii(body: Any) -> list[Item]:
    items = []
    for row in _records(body, "category", "date", "buyValue", "sellValue", "netValue"):
        who = "FII" if "FII" in str(row["category"]).upper() else "DII"
        day, net = _day(row["date"]), _number(row["netValue"])
        items.append(
            Item(
                kind=FII_DII,
                external_id=f"{day.isoformat()}:{who}",
                day=day,
                category=who,
                headline=f"{who} net {'bought' if net >= 0 else 'sold'} Rs {abs(net):,.2f} crore",
                detail={"buy": _number(row["buyValue"]), "sell": _number(row["sellValue"]), "net": net},
            )
        )
    if {item.category for item in items} != {"FII", "DII"}:
        raise NseFormatError("expected one FII and one DII record")
    return items


def parse_deals(body: Any, universe: list[Share]) -> list[Item]:
    if not isinstance(body, dict) or "BULK_DEALS_DATA" not in body or "BLOCK_DEALS_DATA" not in body:
        raise NseFormatError("expected bulk and block deal lists")
    by_symbol = {share.symbol: share for share in universe}
    items: dict[tuple[str, str], Item] = {}
    for kind, key in ((BULK, "BULK_DEALS_DATA"), (BLOCK, "BLOCK_DEALS_DATA")):
        for row in _records(body[key], "date", "symbol", "clientName", "buySell", "qty", "watp"):
            share = by_symbol.get(str(row["symbol"]))
            if share is None:
                continue
            day, quantity, price = _day(row["date"]), _number(row["qty"]), _number(row["watp"])
            side, client = str(row["buySell"]).upper(), str(row["clientName"]).strip()[:200]
            # NSE gives a deal no id; the same deal read twice hashes the same.
            identity = "|".join([day.isoformat(), share.symbol, client, side, str(quantity), str(price)])
            external = hashlib.sha256(identity.encode()).hexdigest()[:40]
            items[(kind, external)] = Item(
                kind=kind,
                external_id=external,
                day=day,
                instrument_token=share.instrument_token,
                symbol=share.symbol,
                category=side,
                headline=f"{client} {'bought' if side == 'BUY' else 'sold'} {quantity:,.0f} shares at Rs {price:,.2f}",
                detail={"client": client, "quantity": quantity, "price": price, "value": round(quantity * price, 2)},
            )
    return list(items.values())


@dataclass(frozen=True)
class Meeting:
    """One row of a results feed."""

    feed: str
    symbol: str
    day: date
    purpose: str
    isin: str | None = None
    intimated_at: datetime | None = None
    cancelled: bool = False
    moved: bool = False

    @property
    def token(self) -> str | None:
        return f"NSE_EQ|{self.isin}" if self.isin else None


def parse_meetings(body: Any, feed: str, since: date, until: date) -> list[Meeting]:
    """The results meetings in one answer. Every row must be readable and inside the dates asked for."""
    board = feed == BOARD
    names = ("bm_symbol", "bm_date", "bm_purpose") if board else ("symbol", "date", "purpose")
    needed = (*names, "sm_isin", "bm_timestamp") if board else names
    found = []
    for row in _records(body, *needed):
        symbol, purpose = str(row.get(names[0]) or "").strip(), str(row.get(names[2]) or "").strip()
        if not symbol or not purpose:
            raise NseFormatError("a meeting has no symbol or no purpose")
        day = _day(row.get(names[1]))
        if not since <= day <= until:
            raise NseFormatError("a meeting outside the dates asked for")
        text = f"{purpose}. {row.get('bm_desc') or ''}"
        isin, intimated = None, None
        if board:
            isin = str(row.get("sm_isin") or "").strip()
            try:
                intimated = datetime.strptime(str(row.get("bm_timestamp")).strip(), "%d-%b-%Y %H:%M:%S")
            except ValueError as exc:
                raise NseFormatError(f"unreadable time {row.get('bm_timestamp')!r}") from exc
            intimated = intimated.replace(tzinfo=MARKET_TIMEZONE)
            if not isin:
                raise NseFormatError("a board meeting has no ISIN")
        if "result" not in purpose.lower() and not _RESULTS.search(text):
            continue
        found.append(
            Meeting(
                feed,
                symbol,
                day,
                purpose[:200],
                isin,
                intimated,
                cancelled=bool(_MEETING_OFF.search(text)),
                moved=bool(_MEETING_MOVED.search(text)),
            )
        )
    return found


@dataclass(frozen=True)
class Meetings:
    rows: list[Meeting]
    problem: str | None  # why the answer cannot be called complete


async def fetch_meetings(client: httpx.AsyncClient, today: date, shares: Collection[Share] = ()) -> Meetings:
    """Results meetings for the coming 90 days, from both of NSE's feeds.

    Without a date range these pages give only the first rows, and they say
    nothing about it. So the range is always sent, the same days are asked for
    again in parts, and the two feeds are compared.

    The dates of both feeds are kept, so either one keeps a share out. A
    difference makes the answer incomplete only when it is about one of
    ``shares``; about any other company it is logged. Without ``shares`` every
    difference counts.
    """
    until = today + timedelta(days=RESULTS_DAYS - 1)

    async def read(feed: str, since: date, to: date) -> tuple[list[Meeting], int]:
        body = await _json(
            client, FEED_PATHS[feed], index="equities", from_date=f"{since:%d-%m-%Y}", to_date=f"{to:%d-%m-%Y}"
        )
        return parse_meetings(body, feed, since, to), len(body)

    def keys(rows: list[Meeting]) -> set[tuple]:
        return {(row.symbol, row.day, row.purpose, row.intimated_at) for row in rows}

    async def once() -> Meetings:
        rows: list[Meeting] = []
        problems = []
        for feed in (BOARD, EVENTS):
            whole, count = await read(feed, today, until)
            if not count:
                raise NseFormatError("NSE gave no meetings at all for 90 days")
            parts: list[Meeting] = []
            for start in range(0, RESULTS_DAYS, RESULTS_WINDOW):
                since = today + timedelta(days=start)
                parts += (await read(feed, since, min(since + timedelta(days=RESULTS_WINDOW - 1), until)))[0]
            if keys(parts) != keys(whole):
                problems.append(f"NSE's {feed.replace('_', ' ')} did not give the same rows in parts")
            rows += whole + parts
        pairs = [{(row.symbol, row.day) for row in rows if row.feed == feed} for feed in (BOARD, EVENTS)]
        apart = pairs[0] ^ pairs[1]
        # A board meeting carries the ISIN, so a share is known even where NSE has renamed it.
        tokens = {share.instrument_token for share in shares}
        ours = {share.symbol for share in shares} | {row.symbol for row in rows if row.token in tokens}
        if any(not shares or symbol in ours for symbol, _ in apart):
            problems.append("NSE's two results lists do not agree")
        elif apart:
            symbols = sorted({symbol for symbol, _ in apart})
            logger.warning("manual_desk.results_lists_differ_elsewhere", count=len(apart), symbols=symbols[:10])
        return Meetings(list(dict.fromkeys(rows)), "; ".join(problems) or None)

    found = await once()
    if found.problem is None:
        return found
    again = await once()
    if again.problem is None:
        return again
    # Both tries are kept: a date seen by either keeps the share out.
    return Meetings(list(dict.fromkeys(found.rows + again.rows)), again.problem)


def parse_surveillance(asm: Any, gsm: Any, today: date, esm: Any = ()) -> Item:
    """Every share under ASM, GSM or ESM, whole market, as one record for the day."""
    if not isinstance(asm, dict) or not {"longterm", "shortterm"} <= set(asm):
        raise NseFormatError("expected long-term and short-term ASM lists")
    listed: dict[str, dict[str, str]] = {}
    for body in (asm["longterm"], asm["shortterm"]):
        for row in _records(body.get("data") if isinstance(body, dict) else None, "isin", "symbol", "survDesc"):
            listed[f"NSE_EQ|{row['isin']}"] = {"symbol": str(row["symbol"]), "measure": str(row["survDesc"])[:200]}
    for row in [*_records(gsm, "isin", "symbol", "survDesc"), *_records(list(esm), "isin", "symbol", "survDesc")]:
        listed[f"NSE_EQ|{row['isin']}"] = {"symbol": str(row["symbol"]), "measure": str(row["survDesc"])[:200]}
    if not listed:
        raise NseFormatError("both surveillance lists are empty")
    # A list that changes during the day is a second record; nothing already read is rewritten.
    content = "|".join(f"{token}:{row['measure']}" for token, row in sorted(listed.items()))
    return Item(
        kind=SURVEILLANCE,
        external_id=f"{today.isoformat()}:{hashlib.sha256(content.encode()).hexdigest()[:12]}",
        day=today,
        headline=f"{len(listed)} shares under ASM, GSM or ESM",
        detail={"shares": listed},
    )


async def open_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """A client holding NSE's cookies. Already in use, so the caller closes it and never enters it."""
    client = httpx.AsyncClient(base_url=BASE, headers=HEADERS, follow_redirects=True, timeout=40, transport=transport)
    try:
        await client.get(COOKIE_PAGE)
    except httpx.HTTPError:
        await client.aclose()
        raise
    return client


async def _json(client: httpx.AsyncClient, path: str, **params: str) -> Any:
    response = await client.get(path, params=params)
    response.raise_for_status()
    if response.status_code != 200 or "json" not in response.headers.get("content-type", ""):
        raise NseFormatError("NSE did not answer with data")
    return response.json()


async def fetch_filings_body(client: httpx.AsyncClient, since: date, today: date) -> list:
    """The whole market's filings, so that an empty answer can be told from a quiet watchlist."""
    body = await _json(
        client,
        "/api/corporate-announcements",
        index="equities",
        from_date=since.strftime("%d-%m-%Y"),
        to_date=today.strftime("%d-%m-%Y"),
    )
    return _records(body)


async def fetch_fii_dii(client: httpx.AsyncClient) -> list[Item]:
    return parse_fii_dii(await _json(client, "/api/fiidiiTradeReact"))


async def fetch_deals(client: httpx.AsyncClient, universe: list[Share]) -> list[Item]:
    return parse_deals(await _json(client, "/api/snapshot-capital-market-largedeal"), universe)


async def fetch_surveillance(client: httpx.AsyncClient, today: date) -> list[Item]:
    asm, gsm = await _json(client, "/api/reportASM"), await _json(client, "/api/reportGSM")
    esm = await _json(client, "/api/reportESM")
    if not isinstance(esm, list) or not esm:
        raise NseFormatError("expected the ESM list")
    return [parse_surveillance(asm, gsm, today, esm)]
