"""The fact sheet: everything the AI is told, worked out by code from stored data.

About 500 shares are measured, the unusable ones are left out with a count of
why, and about 40 are chosen from several angles so no single idea of a "good
chart" decides alone. Each carries price LEVELS with ids. The AI may only choose
ids; it never writes a price (``analysis.check``).
"""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from statistics import median

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import CorporateEvent, ManualNews
from app.services.manual_desk import fundamentals, history, nse, records, rules, universe
from app.services.manual_desk.config import ManualDeskSettings
from app.services.manual_desk.universe import Share
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from app.services.swing_data import adjust_for_events, adjustments, confirmed_adjustments_many, load_daily_many
from app.services.trading_calendar import runtime_calendar

LOOKBACK = timedelta(days=430)  # a year of sessions and the 200-day average before it settles
MIN_TURNOVER = 20_000_000  # Rs 2 crore a day
RESULTS_AVOID_DAYS = 3
RESULTS_DUE = "results due soon"
NEWS_DAYS = 5
SURVEILLANCE_MAX_AGE = timedelta(days=4)
NEAR_HIGH_PERCENT = 5
BATCH = 50

LEVEL_LEGEND = {
    "C0": "last close; as an entry it means buy at the next open",
    "PH": "the last session's high",
    "PL": "the last session's low",
    "H20": "20-session high",
    "H52": "52-week high",
    "E20": "20-day EMA",
    "S50": "50-day average",
    "S200": "200-day average",
    "L5": "5-session low",
    "L10": "10-session low",
    "L20": "20-session low",
    "D1": "last close minus 1 ATR",
    "D2": "last close minus 2 ATR",
    "D3": "last close minus 3 ATR",
    "U2": "last close plus 2 ATR",
    "U3": "last close plus 3 ATR",
    "U4": "last close plus 4 ATR",
    "U6": "last close plus 6 ATR",
    "U8": "last close plus 8 ATR",
}


class FactsError(RuntimeError):
    """The fact sheet cannot be made; the message is for the screen."""


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def _ema(values: Sequence[float], period: int) -> float:
    value, weight = _mean(values[:period]), 2 / (period + 1)
    for item in values[period:]:
        value += (item - value) * weight
    return value


def _change(closes: Sequence[float], sessions: int) -> float:
    return round((closes[-1] / closes[-1 - sessions] - 1) * 100, 2)


def measure(bars: Sequence[CompletedCandle]) -> dict:
    """One share's numbers and levels from at least 250 adjusted daily candles, oldest first."""
    highs, lows, closes = ([float(getattr(bar, name)) for bar in bars] for name in ("high", "low", "close"))
    volumes = [bar.volume for bar in bars]
    close = closes[-1]
    ranges = [
        max(high, before) - min(low, before) for high, low, before in zip(highs[1:], lows[1:], closes, strict=False)
    ]
    atr = _mean(ranges[-14:])
    e20, s50, s200 = _ema(closes[-100:], 20), _mean(closes[-50:]), _mean(closes[-200:])
    high52 = max(highs[-250:])
    usual_volume = _mean(volumes[-21:-1])
    levels = {
        "C0": close,
        "PH": highs[-1],
        "PL": lows[-1],
        "H20": max(highs[-20:]),
        "H52": high52,
        "E20": e20,
        "S50": s50,
        "S200": s200,
        "L5": min(lows[-5:]),
        "L10": min(lows[-10:]),
        "L20": min(lows[-20:]),
        **{f"D{n}": close - n * atr for n in (1, 2, 3)},
        **{f"U{n}": close + n * atr for n in (2, 3, 4, 6, 8)},
    }
    return {
        "close": round(close, 2),
        "atr": round(atr, 2),
        "atr_percent": round(atr / close * 100, 2),
        "change_1d": _change(closes, 1),
        "change_5d": _change(closes, 5),
        "change_20d": _change(closes, 20),
        "change_63d": _change(closes, 63),
        "from_52w_high": round((close / high52 - 1) * 100, 2),
        "volume_ratio": round(volumes[-1] / usual_volume, 2) if usual_volume else 0.0,
        "turnover_crore": round(_mean([c * v for c, v in zip(closes[-20:], volumes[-20:], strict=True)]) / 1e7, 2),
        "levels": {name: round(value, 2) for name, value in levels.items() if value > 0},
    }


def _above(row: dict, level: str) -> bool:
    return row["close"] > row["levels"][level]


def market(benchmark: Sequence[CompletedCandle], rows: Sequence[dict]) -> dict:
    """The index, how many shares take part, and a stance worked out by rule."""
    nifty = measure(benchmark)
    share = {
        level: round(100 * sum(_above(row, level) for row in rows) / len(rows)) if rows else 0
        for level in ("E20", "S50", "S200")
    }
    above50, above200 = _above(nifty, "S50"), _above(nifty, "S200")
    if above50 and above200 and share["S50"] >= 55:
        stance = "STRONG"
    elif not above200 or (not above50 and share["S50"] < 40):
        stance = "WEAK"
    else:
        stance = "RANGE"
    return {
        "stance": stance,
        "nifty": {k: v for k, v in nifty.items() if k not in ("volume_ratio", "turnover_crore")},
        "percent_above": {"20_day": share["E20"], "50_day": share["S50"], "200_day": share["S200"]},
        "rose_today": sum(row["change_1d"] > 0 for row in rows),
        "fell_today": sum(row["change_1d"] < 0 for row in rows),
    }


def sectors(rows: Sequence[dict]) -> list[dict]:
    """Every sector with three or more shares, strongest month first."""
    groups = defaultdict(list)
    for row in rows:
        groups[row["sector"]].append(row)
    found = [
        {
            "sector": name,
            "shares": len(members),
            "change_1d": round(median(row["change_1d"] for row in members), 2),
            "change_5d": round(median(row["change_5d"] for row in members), 2),
            "change_20d": round(median(row["change_20d"] for row in members), 2),
            "percent_above_50_day": round(100 * sum(_above(row, "S50") for row in members) / len(members)),
        }
        for name, members in groups.items()
        if len(members) >= 3 and name != universe.UNKNOWN_SECTOR
    ]
    return sorted(found, key=lambda row: -row["change_20d"])


def choose(rows: Sequence[dict], ranked_sectors: Sequence[dict], limit: int) -> list[dict]:
    """Take turns between the angles until ``limit`` shares are chosen; each says which angles named it."""
    strongest = sorted(rows, key=lambda row: -row["change_63d"])
    leaders = {row["sector"] for row in ranked_sectors[:3]}
    uptrend = [row for row in strongest if _above(row, "S50") and row["levels"]["S50"] > row["levels"]["S200"]]
    angles = {
        "news": sorted((r for r in rows if r["news"]), key=lambda r: (-len(r["news"]), -abs(r["change_1d"]))),
        "relative strength": uptrend,
        "volume surge": sorted(
            (r for r in rows if r["volume_ratio"] >= 1.5 and r["change_1d"] > 0), key=lambda r: -r["volume_ratio"]
        ),
        "strong sector": [row for row in uptrend if row["sector"] in leaders],
        "near 52-week high": sorted(
            (r for r in uptrend if r["from_52w_high"] >= -NEAR_HIGH_PERCENT), key=lambda r: -r["from_52w_high"]
        ),
        "pullback": [r for r in uptrend if r["change_5d"] < 0 and abs(r["close"] - r["levels"]["E20"]) <= r["atr"]],
        "weak": [r for r in reversed(strongest) if not _above(r, "S50") and r["levels"]["S50"] < r["levels"]["S200"]],
    }
    chosen: dict[str, dict] = {}
    queues = {name: iter(found) for name, found in angles.items()}
    while queues and len(chosen) < limit:
        for name in list(queues):
            row = next((r for r in queues[name] if r["symbol"] not in chosen), None)
            if row is None:
                del queues[name]
            elif len(chosen) < limit:
                chosen[row["symbol"]] = row
    members = {name: {row["symbol"] for row in found} for name, found in angles.items()}
    return [
        {**row, "chosen_for": [name for name, names in members.items() if symbol in names]}
        for symbol, row in chosen.items()
    ]


def minimum_turnover(desk: ManualDeskSettings) -> float:
    """A full position must fit inside the allowed part of a day's trading."""
    return max(MIN_TURNOVER, desk.capital * desk.max_position_percent / desk.max_turnover_percent)


async def news_since(session: AsyncSession, since: date, tokens: Sequence[str] | None = None) -> list[dict]:
    query = select(ManualNews).where(ManualNews.day >= since, ManualNews.kind.in_((nse.FILING, nse.BULK, nse.BLOCK)))
    if tokens is not None:
        query = query.where(ManualNews.instrument_token.in_(tokens))
    rows = (await session.scalars(query.order_by(ManualNews.day.desc(), ManualNews.published_at.desc()))).all()
    return [
        {
            "id": f"N{str(row.id)[:8]}",
            "token": row.instrument_token,
            "symbol": row.symbol,
            "day": row.day.isoformat(),
            "kind": row.category if row.kind == nse.FILING else row.kind.replace("_", " ").lower(),
            "headline": row.headline[:260],
            "url": row.url,
        }
        for row in rows
    ]


async def flows(session: AsyncSession) -> list[dict]:
    rows = await session.scalars(
        select(ManualNews).where(ManualNews.kind == nse.FII_DII).order_by(ManualNews.day.desc()).limit(10)
    )
    return [{"day": r.day.isoformat(), "who": r.category, "net_crore": r.detail.get("net")} for r in rows.all()]


async def adjusted(
    session: AsyncSession, tokens: Sequence[str], since: date, recent: Mapping[str, list[CompletedCandle]]
) -> dict[str, list[CompletedCandle]]:
    """Daily candles since a day with splits and bonuses applied, as the paper desks read them."""
    raw = await load_daily_many(session, tokens, from_date=since)
    confirmed = await confirmed_adjustments_many(session, tokens)
    return {
        token: adjust_all(history.with_recent(bars, recent.get(token, ())), confirmed[token])
        for token, bars in raw.items()
    }


def adjust_all(bars: list[CompletedCandle], confirmed: Sequence[CorporateEvent]) -> list[CompletedCandle]:
    return adjust_for_events(bars, adjustments(bars, confirmed))


async def _surveillance(session: AsyncSession, today: date) -> tuple[set[str], str | None]:
    row = await records.surveillance(session)
    if row is None:
        return set(), "The ASM/GSM list has never been read, so shares under surveillance may be included."
    old = f"The ASM/GSM list is from {row.day:%d %b}." if today - row.day > SURVEILLANCE_MAX_AGE else None
    return set(row.detail.get("shares", {})), old


async def build(
    session: AsyncSession,
    settings: Settings,
    desk: ManualDeskSettings,
    recent: Mapping[str, list[CompletedCandle]] | None = None,
) -> dict:
    """Everything one analysis is given. ``day`` is the last session the index has a candle for.

    ``recent`` holds the newest candles, those not stored yet (``history.recent_candles``).
    """
    recent = recent or {}
    today = datetime.now(MARKET_TIMEZONE).date()
    since = today - LOOKBACK
    benchmark_key = settings.upstox_nifty_benchmark_key
    benchmark = (await adjusted(session, [benchmark_key], since, recent))[benchmark_key]
    if len(benchmark) < history.MIN_SESSIONS:
        raise FactsError("NIFTY has less than a year of daily prices stored.")
    day = benchmark[-1].session_date
    reference = [bar.session_date for bar in benchmark]
    watched, warning = await _surveillance(session, today)
    figures_day, figures, figures_warning = await fundamentals.latest(session, today)
    news = defaultdict(list)
    for item in await news_since(session, day - timedelta(days=NEWS_DAYS)):
        news[item.pop("token")].append(item)
    due = await records.results_dates(session, day + timedelta(days=1))
    blocked_until = rules.results_block_until(await runtime_calendar(settings), day)
    read = (await records.latest_reads(session)).get("results") or {}
    shares = await universe.shares(session, settings, desk)
    rows: list[dict] = []
    offered: list[dict] = []
    left_out: Counter[str] = Counter()
    # A batch at a time: a year of candles for 500 shares is too much to hold at once on the NAS.
    for start in range(0, len(shares), BATCH):
        batch = shares[start : start + BATCH]
        candles = await adjusted(session, [share.instrument_token for share in batch], since, recent)
        for share in batch:
            row = _row(share, candles[share.instrument_token], reference, news, due)
            reason = _unusable(row, watched, minimum_turnover(desk), day, blocked_until)
            if reason:
                left_out[reason] += 1
            if reason and reason != RESULTS_DUE:
                continue
            # A share with results due still counts in how the market and its sector moved.
            rows.append(row)
            if not reason:
                if known := figures.get(share.instrument_token):
                    row["fundamentals"] = known
                offered.append(row)
        await asyncio.sleep(0)
    if not offered:
        raise FactsError("No share has enough price history. Fetch it in Manual > Data.")
    ranked = sectors(rows)
    return {
        "day": day.isoformat(),
        "looked_at": len(shares),
        "usable": len(offered),
        "left_out": dict(left_out),
        "market": {**market(benchmark, rows), "flows": await flows(session)},
        "sectors": ranked,
        "shares": choose(offered, ranked, desk.candidates),
        "results_as_of": read.get("at") if read.get("state") == "OK" else None,
        "fundamentals_day": figures_day and figures_day.isoformat(),
        "warnings": [text for text in (warning, figures_warning) if text],
    }


def _row(
    share: Share, bars: list[CompletedCandle], reference: list[date], news: dict, due: records.ResultsDates
) -> dict | None:
    first, last = (bars[0].session_date, bars[-1].session_date) if bars else (None, None)
    if history.judge(len(bars), first, last, reference) != "ready":
        return None
    results = due.next(share.instrument_token, share.symbol)
    return {
        "symbol": share.symbol,
        "token": share.instrument_token,
        "sector": share.sector,
        **measure(bars),
        "results_on": results and results.isoformat(),
        "news": news.get(share.instrument_token, [])[:5],
    }


def _unusable(
    row: dict | None, watched: set[str], turnover: float, day: date, blocked_until: date | None = None
) -> str | None:
    if row is None:
        return "price history not ready"
    if row["token"] in watched:
        return "under ASM or GSM"
    if row["turnover_crore"] * 1e7 < turnover:
        return "too little trading"
    until = blocked_until or day + timedelta(days=RESULTS_AVOID_DAYS)
    if row["results_on"] and row["results_on"] <= until.isoformat():
        return RESULTS_DUE
    return None


def as_decimal(value: float) -> Decimal:
    return Decimal(str(value))
