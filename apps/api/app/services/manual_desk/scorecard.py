"""Is the AI any good, and is the person who chooses from its ideas?

Every buy idea counts, taken or not, in R: the result over the money risked, after
charges. Two yardsticks are kept beside each idea:

* **the other shares it could have named.** The same plan (entry, stop and target
  the same number of ATRs away, on the same days) on every other share the AI was
  shown that evening, leaving out those shown only as weak. If the AI's average is
  no better, its choosing adds nothing.
* **NIFTY** over the very days the idea was held.

A different model or prompt is a different trader, so each is counted apart.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from math import sqrt
from statistics import mean, stdev
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import ManualBrief, ManualIdea, ManualPosition, SwingPaperPosition
from app.services.manual_desk import facts, history, paper, records, tracking
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from app.services.swing_data import confirmed_adjustments_many, load_daily_many

ENOUGH_TRADES = 100
ENOUGH_DAYS = 91  # three months
RANGE_FROM = 10  # fewer results than this give no honest range
GIVE_UP = timedelta(days=90)  # a share that stopped trading must not keep an idea open for ever
CENT = Decimal("0.01")


# --- the yardsticks, worked out as the days pass --------------------------------------------


def same_plan(idea: ManualIdea, share: Mapping[str, Any]) -> dict | None:
    """The idea's plan moved to another share: the same distances in that share's own ATR."""
    atr, close = facts.as_decimal(idea.detail["atr"]), facts.as_decimal(idea.detail["close"])
    other_atr, other_close = facts.as_decimal(share["atr"]), facts.as_decimal(share["close"])
    if atr <= 0 or other_atr <= 0:
        return None

    def move(price: Decimal) -> Decimal:
        return (other_close + (price - close) / atr * other_atr).quantize(CENT)

    entry, stop, target = move(idea.entry_price), move(idea.stop_price), move(idea.target_price)
    if not 0 < stop < entry < target:
        return None
    risked = (idea.entry_price - idea.stop_price) * int(idea.detail.get("quantity") or 1)
    return {"entry": entry, "stop": stop, "target": target, "quantity": max(1, int(risked / (entry - stop)))}


def _others(idea: ManualIdea, brief: ManualBrief) -> list[tuple[str, dict]]:
    found = []
    for share in (brief.facts or {}).get("shares", []):
        if share["token"] == idea.instrument_token or share.get("chosen_for") == ["weak"]:
            continue
        if plan := same_plan(idea, share):
            found.append((share["token"], plan))
    return found


async def update(
    session: AsyncSession, settings: Settings, recent: Mapping[str, list[CompletedCandle]] | None = None
) -> int:
    """Bring both yardsticks of every unfinished idea up to date. The caller commits."""
    await records.lock(session)  # the morning check writes to the same rows
    query = select(ManualIdea).where(
        ManualIdea.list_name == "BUY", ManualIdea.status != tracking.REFUSED, ManualIdea.brief_id.is_not(None)
    )
    ideas = await session.scalars(query.execution_options(populate_existing=True))
    unfinished = [i for i in ideas.all() if not (i.detail.get("yardstick") or {}).get("done") and _counted(i)]
    if not unfinished:
        return 0
    found = await session.scalars(select(ManualBrief).where(ManualBrief.id.in_({i.brief_id for i in unfinished})))
    briefs = {brief.id: brief for brief in found.all()}
    waiting = [(idea, _others(idea, briefs[idea.brief_id])) for idea in unfinished]
    benchmark = settings.upstox_nifty_benchmark_key
    tokens = list({benchmark, *(token for _, others in waiting for token, _ in others)})
    raw = await load_daily_many(session, tokens, from_date=min(idea.session_date for idea, _ in waiting))
    confirmed = await confirmed_adjustments_many(session, tokens)
    bars = {token: history.with_recent(raw[token], (recent or {}).get(token, ())) for token in tokens}
    today = datetime.now(MARKET_TIMEZONE).date()
    for idea, others in waiting:
        results = [tracking.follow(idea, bars[token], confirmed[token], **plan)[0] for token, plan in others]
        closed = [float(row.r) for row in results if row.r is not None]
        nifty = _nifty(idea, bars[benchmark])
        ended = tracking.replayed(idea) not in tracking.OPEN and all(row.status not in tracking.OPEN for row in results)
        if idea.outcome_r is not None and nifty is None:
            ended = False  # the index's candle is still to come
        idea.detail = {
            **idea.detail,
            "yardstick": {
                "done": ended or today - idea.session_date > GIVE_UP,
                "shares": len(results),
                "closed": len(closed),
                "r": round(mean(closed), 4) if closed else None,
                "nifty": nifty,
            },
        }
    return len(waiting)


def _nifty(idea: ManualIdea, bars: Sequence[CompletedCandle]) -> float | None:
    """NIFTY's change from the open of the day the idea was bought to the close of the day it ended."""
    outcome = idea.detail.get("outcome") or {}
    if idea.outcome_r is None or not outcome.get("exit_day"):
        return None
    by_day = {bar.session_date.isoformat(): bar for bar in bars}
    first, last = by_day.get(outcome["entry_day"]), by_day.get(outcome["exit_day"])
    return round(float(last.close / first.open - 1) * 100, 3) if first and last else None


def _counted(idea: ManualIdea) -> bool:
    return (idea.detail.get("outcome") or {}).get("reason") != tracking.OLD_PRICES


# --- the screen --------------------------------------------------------------------------


def stats(results: Iterable[float]) -> dict:
    values = list(results)
    if not values:
        return {"count": 0, "won": 0, "average": None, "total": 0.0, "best": None, "worst": None, "range": None}
    middle = mean(values)
    wide = 1.96 * stdev(values) / sqrt(len(values)) if len(values) >= RANGE_FROM else None
    return {
        "count": len(values),
        "won": sum(value > 0 for value in values),
        "average": round(middle, 3),
        "total": round(sum(values), 2),
        "best": round(max(values), 2),
        "worst": round(min(values), 2),
        "range": None if wide is None else [round(middle - wide, 3), round(middle + wide, 3)],
    }


def _position_r(position: ManualPosition) -> float | None:
    risk = (position.entry_price - (position.initial_stop or position.entry_price)) * position.initial_quantity
    return float((position.realized_pnl - position.charges) / risk) if risk > 0 else None


def _percent(idea: ManualIdea) -> float:
    """The idea's result as a percentage of the money put in, after charges."""
    outcome = idea.detail["outcome"]
    stop = float(idea.stop_price) / float(outcome.get("split_factor") or 1)
    return float(idea.outcome_r) * (outcome["entry_price"] - stop) / outcome["entry_price"] * 100


def _against(ideas: Sequence[ManualIdea]) -> dict:
    """The ideas beside each yardstick, on exactly the ideas that have it."""
    closed = [idea for idea in ideas if idea.outcome_r is not None]
    others = [idea for idea in closed if (y := idea.detail.get("yardstick")) and y["done"] and y["r"] is not None]
    index = [idea for idea in closed if (idea.detail.get("yardstick") or {}).get("nifty") is not None]
    return {
        "others": {
            "count": len(others),
            "ideas": round(mean(float(i.outcome_r) for i in others), 3) if others else None,
            "yardstick": round(mean(i.detail["yardstick"]["r"] for i in others), 3) if others else None,
        },
        "nifty": {
            "count": len(index),
            "ideas": round(mean(_percent(i) for i in index), 2) if index else None,
            "yardstick": round(mean(i.detail["yardstick"]["nifty"] for i in index), 2) if index else None,
        },
    }


def _version(name: tuple[str, str], ideas: Sequence[ManualIdea], today: date) -> dict:
    first = min(idea.session_date for idea in ideas)
    closed = [idea for idea in ideas if idea.outcome_r is not None]
    return {
        "model": name[0],
        "prompt": name[1],
        "first": first,
        "last": max(idea.session_date for idea in ideas),
        "ideas": len(ideas),
        "ends": dict(Counter(tracking.replayed(idea) for idea in ideas)),
        "results": stats(float(idea.outcome_r) for idea in closed),
        "confidence": [
            {"level": level, **stats(float(i.outcome_r) for i in closed if i.detail.get("confidence") == level)}
            for level in ("HIGH", "MEDIUM", "LOW")
        ],
        "against": _against(ideas),
        "progress": {
            "trades": len(closed),
            "enough_trades": ENOUGH_TRADES,
            "days": (today - first).days,
            "enough_days": ENOUGH_DAYS,
            "ready": len(closed) >= ENOUGH_TRADES and (today - first).days >= ENOUGH_DAYS,
        },
    }


async def view(session: AsyncSession) -> dict:
    today = datetime.now(MARKET_TIMEZONE).date()
    rows = (
        await session.execute(
            select(ManualIdea, ManualBrief.model, ManualBrief.prompt_version)
            .join(ManualBrief, ManualBrief.id == ManualIdea.brief_id)
            .where(ManualIdea.list_name == "BUY")
        )
    ).all()
    refused = sum(idea.status == tracking.REFUSED for idea, *_ in rows)
    kept = [row for row in rows if row[0].status != tracking.REFUSED]
    counted = [row for row in kept if _counted(row[0])]
    versions: dict[tuple[str, str], list[ManualIdea]] = defaultdict(list)
    for idea, model, prompt in counted:
        versions[(model or "", prompt or "")].append(idea)
    positions = (
        await session.scalars(
            select(ManualPosition).where(ManualPosition.source == paper.PAPER, ManualPosition.status == paper.CLOSED)
        )
    ).all()
    held = set(
        await session.scalars(select(ManualPosition.idea_id).where(ManualPosition.idea_id.is_not(None)).distinct())
    )
    closed = [idea for idea, *_ in counted if idea.outcome_r is not None]
    first = min((idea.session_date for idea, *_ in counted), default=None)
    swing = []
    if first:
        found = await session.scalars(
            select(SwingPaperPosition).where(
                SwingPaperPosition.status == "CLOSED",
                SwingPaperPosition.entry_date >= first,
                SwingPaperPosition.net_pnl.is_not(None),
                SwingPaperPosition.risk_amount > 0,
            )
        )
        swing = [float(row.net_pnl / row.risk_amount) for row in found.all()]

    def yours(own: bool, edited: bool = False) -> dict:
        mine = [row for row in positions if (row.idea_id is None) == own and bool(row.detail.get("edited")) == edited]
        return {
            **stats(r for row in mine if (r := _position_r(row)) is not None),
            "rupees": round(float(sum((row.realized_pnl - row.charges for row in mine), Decimal("0"))), 2),
        }

    return {
        "since": first,
        "refused": refused,
        "not_counted": len(kept) - len(counted),
        "versions": sorted(
            (_version(name, ideas, today) for name, ideas in versions.items()), key=lambda v: v["last"], reverse=True
        ),
        "groups": {
            "ai": stats(float(idea.outcome_r) for idea in closed),
            "taken": stats(float(idea.outcome_r) for idea in closed if idea.id in held),
            "left": stats(
                float(idea.outcome_r) for idea in closed if idea.id not in held and idea.status != tracking.REJECTED
            ),
            "your_ai_trades": yours(False),
            "your_edited_ai_trades": yours(False, edited=True),
            "rejected": stats(float(idea.outcome_r) for idea in closed if idea.status == tracking.REJECTED),
            "your_own_trades": yours(True),
            "swing_desk": stats(swing),
        },
        "paper_only": True,
    }
