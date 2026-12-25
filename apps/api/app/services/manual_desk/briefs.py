"""One analysis from start to finish: facts, the AI's answer, the checks, the stored ideas.

The AI runs in its own container on the research VM (``app/manual_ai_worker.py``),
which has no database login and no broker key. The two talk through two Redis
lists: a job (prompt, schema, model) goes out, an answer comes back. The answer
is untrusted until ``analysis.check`` has passed it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import structlog
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.request_redis import request_redis
from app.db.models import ManualBrief, ManualIdea, ManualOrder
from app.db.session import SessionLocal
from app.manual_ai_worker import HEARTBEAT_KEY, JOBS_KEY, RESULTS_KEY
from app.services.manual_desk import (
    analysis,
    collect,
    config,
    facts,
    history,
    links,
    notify,
    nse,
    paper,
    records,
    rules,
    scorecard,
    tickets,
    tracking,
    universe,
)
from app.services.manual_desk.analysis import DAILY, MORNING, WEEKLY, Checked
from app.services.market_calculations import MARKET_TIMEZONE
from app.services.trading_calendar import TradingCalendar, runtime_calendar

logger = structlog.get_logger("manual_desk.briefs")

QUEUED, DONE, FAILED = "QUEUED", "DONE", "FAILED"
GIVE_UP_AFTER = timedelta(minutes=40)
MORNING_GIVE_UP_AFTER = timedelta(minutes=8)  # so that there is time for another try before the open
PROVIDER = "CLAUDE_CODE"
PROCESSING_KEY = f"{RESULTS_KEY}:processing"  # an answer stays here until it is stored
CANDLES_SHOWN = 5
OFFLINE = "The AI worker is not connected, so there are no picks. The market facts are still shown."
NO_TOKEN = "The AI worker has no Claude login, so there are no picks. The market facts are still shown."
FAILURES = {
    "LIMIT": "The Claude plan's usage limit is reached, so there are no picks. Run it again after the limit resets.",
    "AUTH": "Claude refused the login. Make a new token and put it on the AI worker.",
}


NOT_CHECKED = "NOT_CHECKED"
TOO_LATE = "The morning check came after the market opened, so it does not count."
NOT_PUBLISHED = "No picks: NSE's facts are not complete and current."
# Making the facts can take minutes in the evening, when today's prices are fetched first.
_making = asyncio.Lock()


async def connection(settings: Settings) -> dict[str, Any]:
    """What the AI worker last said about itself. It expires by itself when the worker stops."""
    try:
        raw = await request_redis(settings.redis_url).get(HEARTBEAT_KEY)
        beat = json.loads(raw) if raw else None
    except (RedisError, ValueError):
        beat = None
    if not isinstance(beat, dict):
        return {"status": "OFFLINE", "seen_at": None}
    return {"status": "READY" if beat.get("login") is True else "NO_LOGIN", "seen_at": str(beat.get("at", ""))[:40]}


async def _open_ideas(session: AsyncSession) -> list[ManualIdea]:
    query = select(ManualIdea).where(ManualIdea.list_name == "BUY", ManualIdea.status.in_(tracking.OPEN))
    return list((await session.scalars(query.order_by(ManualIdea.session_date, ManualIdea.symbol))).all())


async def _waiting(session: AsyncSession) -> list[ManualOrder]:
    return [order for order in await paper.pending_orders(session) if order.purpose == paper.ENTRY]


async def _latest_plan(session: AsyncSession) -> ManualBrief | None:
    return await session.scalar(
        select(ManualBrief)
        .where(ManualBrief.kind.in_((DAILY, WEEKLY)), ManualBrief.status == DONE)
        .order_by(ManualBrief.session_date.desc(), ManualBrief.finished_at.desc())
        .limit(1)
    )


async def _watch(session: AsyncSession, brief: ManualBrief | None) -> list[ManualIdea]:
    if brief is None:
        return []
    query = select(ManualIdea).where(
        ManualIdea.brief_id == brief.id, ManualIdea.list_name == "WATCH", ManualIdea.status != tracking.REJECTED
    )
    return list((await session.scalars(query.order_by(ManualIdea.created_at, ManualIdea.symbol))).all())


async def _facts(
    session: AsyncSession, settings: Settings, desk: config.ManualDeskSettings, kind: str, recent: dict
) -> dict:
    ideas = [
        {
            "symbol": idea.symbol,
            "since": idea.session_date.isoformat(),
            "status": idea.status,
            "entry": float(idea.entry_price),
            "stop": float(idea.stop_price),
            "target": float(idea.target_price),
            "why": idea.detail.get("why"),
        }
        for idea in await _open_ideas(session)
    ]
    plan = await _latest_plan(session)
    watching = await _watch(session, plan)
    if kind != MORNING:
        sheet = await facts.build(session, settings, desk, recent, keep=[row.symbol for row in watching])
        previous = [{"symbol": row.symbol, "wait_for": row.detail.get("wait_for")} for row in watching]
        return {
            **sheet,
            "open_ideas": ideas,
            "previous_watch": previous,
            "portfolio": await _portfolio(session, desk),
        }
    ordered = [
        {
            "symbol": order.symbol,
            "order_type": order.order_type,
            "entry": float(price) if (price := paper.order_price(order)) else None,
            "stop": float(order.stop_price),
            "target": order.target_price and float(order.target_price),
        }
        for order in await _waiting(session)
    ]
    today = datetime.now(MARKET_TIMEZONE).date()
    since = plan.session_date if plan else today - timedelta(days=1)
    news = [{k: v for k, v in row.items() if k != "token"} for row in await facts.news_since(session, since)]
    holdings = [
        {
            "symbol": position.symbol,
            "bought": float(position.entry_price),
            "stop": position.stop_price and float(position.stop_price),
            "target": position.target_price and float(position.target_price),
        }
        for position in await paper.open_positions(session)
    ]
    watch = [
        {
            "symbol": row.symbol,
            "entry": row.entry_price and float(row.entry_price),
            "stop": row.stop_price and float(row.stop_price),
            "target": row.target_price and float(row.target_price),
            "wait_for": row.detail.get("wait_for"),
        }
        for row in watching
    ]
    return {
        "day": today.isoformat(),
        "last_plan": plan and {"day": plan.session_date.isoformat(), "market": (plan.result or {}).get("market")},
        "open_ideas": ideas,
        "ordered": ordered,
        "holdings": holdings,
        "watch": watch,
        "prices": await _prices(session, settings, today, [*ideas, *ordered, *holdings, *watch]),
        "news": news[:80],
        "market": {"flows": await facts.flows(session)},
        "warnings": [],
    }


async def _portfolio(session: AsyncSession, desk: config.ManualDeskSettings) -> dict:
    """What is already held, so that a full sector is not suggested again. Read only."""
    positions = await paper.open_positions(session)
    invested: dict[str, float] = {}
    for position in positions:
        invested[position.sector] = invested.get(position.sector, 0) + float(position.entry_price) * (
            position.open_quantity
        )
    return {
        "held": sorted({position.symbol for position in positions}),
        "positions": len(positions),
        "max_positions": desk.max_positions,
        "sector_percent": {name: round(value / desk.capital * 100, 1) for name, value in sorted(invested.items())},
        "max_sector_percent": desk.max_sector_percent,
    }


async def _prices(session: AsyncSession, settings: Settings, today: date, rows: list[dict]) -> dict:
    """For the morning check: each share's last sessions, its levels and its distance from the plan."""
    symbols = {row["symbol"] for row in rows}
    if not symbols:
        return {}
    named = {share.symbol: share for share in await universe.shares(session, settings, await config.load(session))}
    tokens = {symbol: named[symbol].instrument_token for symbol in symbols if symbol in named}
    held = await paper.open_positions(session)
    tokens |= {row.symbol: row.instrument_token for row in held if row.symbol in symbols}
    since = today - facts.LOOKBACK
    calendar = await runtime_calendar(settings)
    previous = rules.previous_session(calendar, today)
    recent: dict = {}
    if previous:  # yesterday's candle is stored only in the morning, and maybe not yet
        recent, _ = await history.unstored(settings, list(tokens.values()), previous, _now())
    candles = await facts.adjusted(session, list(tokens.values()), since, recent)
    found = {}
    for symbol, token in sorted(tokens.items()):
        bars = candles.get(token) or []
        if len(bars) < paper.MIN_BARS:
            continue
        sheet = facts.measure(bars)
        plan = next((row for row in rows if row["symbol"] == symbol and row.get("entry")), None) or next(
            row for row in rows if row["symbol"] == symbol
        )
        away = {
            f"atr_to_{name}": round((sheet["close"] - plan[name]) / sheet["atr"], 2)
            for name in ("entry", "stop", "target")
            if plan.get(name) and sheet["atr"]
        }
        found[symbol] = {
            "close": sheet["close"],
            "close_day": bars[-1].session_date.isoformat(),
            "atr": sheet["atr"],
            "last_candles": [
                {
                    "day": bar.session_date.isoformat(),
                    **{k: float(getattr(bar, k)) for k in ("open", "high", "low", "close")},
                }
                for bar in bars[-CANDLES_SHOWN:]
            ],
            "levels": sheet["levels"],
            **away,
        }
    return found


async def _add(session: AsyncSession, kind: str, day: date, **values: Any) -> ManualBrief:
    last = await session.scalar(
        select(func.max(ManualBrief.attempt)).where(ManualBrief.kind == kind, ManualBrief.session_date == day)
    )
    brief = ManualBrief(
        kind=kind,
        session_date=day,
        attempt=(last or 0) + 1,
        provider=PROVIDER,
        prompt_version=analysis.PROMPT_VERSION,
        started_at=datetime.now(UTC),
        **values,
    )
    session.add(brief)
    await session.commit()
    return brief


def fingerprint(desk: config.ManualDeskSettings) -> str:
    """What, beside the model and the instructions, decides which ideas come and how they are scored.

    A change starts a new count on the scorecard.
    """
    chosen = ("universe", "candidates", "max_ideas", "max_holding_days", "ai_web_search", "slippage_bps")
    said = json.dumps([facts.SHEET_VERSION, *(getattr(desk, name) for name in chosen)])
    return hashlib.sha256(said.encode()).hexdigest()[:8]


def _now() -> datetime:
    return datetime.now(MARKET_TIMEZONE)


async def busy(session: AsyncSession) -> bool:
    """An analysis is being prepared here or is with the AI."""
    return _making.locked() or bool(
        await session.scalar(select(ManualBrief.id).where(ManualBrief.status == QUEUED).limit(1))
    )


async def start(settings: Settings, kind: str) -> UUID | None:
    """Make the facts and send them to the AI. Every problem ends as a FAILED brief with its reason.

    A plan always uses the last finished session's prices, or is not made at all,
    whether the schedule or a person asked for it.
    """
    if _making.locked():
        return None
    async with _making:
        return await _start(settings, kind)


async def _start(settings: Settings, kind: str) -> UUID | None:
    async with SessionLocal() as session:
        if await session.scalar(select(ManualBrief.id).where(ManualBrief.status == QUEUED).limit(1)):
            return None
        desk = await config.load(session)
        now = datetime.now(MARKET_TIMEZONE)
        try:
            recent: dict = {}
            if kind != MORNING:
                day = await history.last_session(settings, now)
                recent = await history.recent_candles(settings, day, now)
            await tracking.update(session, recent)
            await session.commit()
            await _yardsticks(session, settings, recent)
            if kind != MORNING and await collect.stale(session, settings, now):
                await collect.run(settings, only_if_enabled=False)  # one more try before giving up
            sheet = await _facts(session, settings, desk, kind, recent)
            stale = [] if kind == MORNING else await collect.stale(session, settings, datetime.now(UTC))
        except Exception as exc:  # noqa: BLE001 - shown on the screen; the next run starts clean
            logger.exception("manual_desk.facts_failed", kind=kind)
            await session.rollback()
            detail = (
                str(exc)
                if isinstance(exc, (facts.FactsError, history.HistoryError))
                else f"The facts failed: {type(exc).__name__}."
            )
            brief = await _add(session, kind, now.date(), status=FAILED, failure_detail=detail, facts={})
            return brief.id
        day = date.fromisoformat(sheet["day"])
        if stale:
            sheet = {**sheet, "warnings": [*sheet["warnings"], *stale]}
            detail = f"{NOT_PUBLISHED} {' '.join(stale)}"[:500]
            brief = await _add(session, kind, day, status=FAILED, failure_detail=detail, facts=sheet)
            return brief.id
        state = (await connection(settings))["status"]
        if state != "READY":
            detail = OFFLINE if state == "OFFLINE" else NO_TOKEN
            brief = await _add(session, kind, day, status=FAILED, failure_detail=detail, facts=sheet)
            return brief.id
        asked = analysis.prompt(kind, sheet, desk)
        audit = {
            "system": analysis.SYSTEM,
            "prompt": asked,
            "prompt_sha256": hashlib.sha256(f"{analysis.SYSTEM}\n{asked}".encode()).hexdigest(),
        }
        # Kept after the prompt is made: the AI is not shown it.
        kept = {**sheet, "fingerprint": fingerprint(desk)}
        brief = await _add(session, kind, day, status=QUEUED, model=desk.ai_model, facts=kept, result={"audit": audit})
        job = {
            "brief_id": str(brief.id),
            "queued_at": datetime.now(UTC).isoformat(),
            "model": desk.ai_model,
            "web_search": desk.ai_web_search,
            "system": analysis.SYSTEM,
            "prompt": asked,
            "schema": analysis.schema(kind),
        }
        try:
            await request_redis(settings.redis_url).rpush(JOBS_KEY, json.dumps(job))
        except RedisError:
            await _fail(session, brief, OFFLINE)
        logger.info("manual_desk.brief_queued", kind=kind, day=sheet["day"], shares=len(sheet.get("shares", [])))
        return brief.id


async def _yardsticks(session: AsyncSession, settings: Settings, recent: dict) -> None:
    """The Scorecard's comparisons. A fault in them must not cost the day its analysis."""
    try:
        await scorecard.update(session, settings, recent)
        await session.commit()
    except Exception:  # noqa: BLE001 - the next run works them out again
        logger.exception("manual_desk.scorecard_failed")
        await session.rollback()


async def _fail(session: AsyncSession, brief: ManualBrief, detail: str) -> None:
    brief.status, brief.failure_detail, brief.finished_at = FAILED, detail[:500], datetime.now(UTC)
    await session.commit()


# --- answers -----------------------------------------------------------------------------


async def settle(settings: Settings) -> int:
    """Take every answer the worker has returned, and give up on a brief it never answered."""
    redis = request_redis(settings.redis_url)
    taken = 0
    # What a crash left half done goes back first. A brief already stored is skipped by its status.
    while await redis.lmove(PROCESSING_KEY, RESULTS_KEY, "RIGHT", "LEFT"):
        pass
    while raw := await redis.lmove(RESULTS_KEY, PROCESSING_KEY, "LEFT", "RIGHT"):
        taken += 1
        try:
            message = json.loads(raw)
            brief_id = UUID(str(message["brief_id"]))
        except (ValueError, KeyError, TypeError):
            logger.warning("manual_desk.unreadable_result")
            await redis.lrem(PROCESSING_KEY, 1, raw)
            continue
        async with SessionLocal() as session:
            brief = await session.get(ManualBrief, brief_id, with_for_update=True)
            if brief is None or brief.status != QUEUED:
                await redis.lrem(PROCESSING_KEY, 1, raw)
                continue
            try:
                await _accept(session, settings, brief, message)
            except Exception as exc:  # noqa: BLE001 - one bad answer must not stop the next
                logger.exception("manual_desk.answer_failed")
                await session.rollback()
                failed = await session.get(ManualBrief, brief_id)
                failed.result = _with_answer(failed, message)
                await _fail(session, failed, _bad_answer(exc))
                await redis.lrem(PROCESSING_KEY, 1, raw)
                continue
            await redis.lrem(PROCESSING_KEY, 1, raw)
            try:
                text = await _message(session, brief)
            except Exception:  # noqa: BLE001 - the plan is saved; only the message is lost
                logger.exception("manual_desk.message_failed")
                text = None
        if text:
            await notify.send(settings, text)
    async with SessionLocal() as session:
        queued = await session.scalars(select(ManualBrief).where(ManualBrief.status == QUEUED))
        for brief in queued.all():
            patience = MORNING_GIVE_UP_AFTER if brief.kind == MORNING else GIVE_UP_AFTER
            if brief.started_at < datetime.now(UTC) - patience:
                minutes = int(patience.total_seconds() // 60)
                await _fail(session, brief, f"The AI did not answer in {minutes} minutes.")
    return taken


async def _message(session: AsyncSession, brief: ManualBrief) -> str | None:
    if brief.status != DONE:
        return None  # the evening's last try says there are no picks
    if brief.kind == MORNING:
        return notify.morning_text(brief, await _open_ideas(session))
    ideas = await session.scalars(
        select(ManualIdea).where(ManualIdea.brief_id == brief.id).order_by(ManualIdea.created_at, ManualIdea.symbol)
    )
    return notify.plan_text(brief, ideas.all())


def _with_answer(brief: ManualBrief, message: dict) -> dict:
    """The brief's audit record with what the AI actually said added to it."""
    audit = (brief.result or {}).get("audit") or {}
    return {"audit": {**audit, "raw_output": message.get("output")}}


def _bad_answer(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        where = ", ".join(".".join(str(part) for part in error["loc"]) for error in exc.errors()[:3])
        return f"The AI's answer was not in the agreed form ({where})."
    return f"The AI's answer could not be stored ({type(exc).__name__})."


async def _morning(
    session: AsyncSession, calendar: TradingCalendar, brief: ManualBrief, answer: analysis.MorningAnswer
) -> list[dict]:
    """Mark the ideas, record each DROP and hold the orders it covers. Returns what was said of each share.

    A share that was asked about and not answered is "not checked", never "keep".
    """
    await paper.lock(session)
    verdicts = {row.symbol: row for row in answer.ideas}
    ideas = await _open_ideas(session)
    orders = await _waiting(session)
    positions = await paper.open_positions(session)
    watching = await _watch(session, await _latest_plan(session))
    tokens = {row.symbol: row.instrument_token for row in (*watching, *positions, *ideas, *orders)}
    prices = brief.facts.get("prices", {})
    said = []
    for symbol, token in sorted(tokens.items()):
        row = verdicts.get(symbol)
        if row is None:
            said.append({"symbol": symbol, "verdict": NOT_CHECKED, "why": ""})
            continue
        noted = {
            "day": brief.session_date.isoformat(),
            "verdict": row.verdict,
            "why": row.why,
            "sources": analysis.safe_sources(row.sources),
        }
        if row.verdict == "ENTRY_ADJUSTMENT":
            # Only a level code measured; the order is never changed by it.
            level = prices.get(symbol, {}).get("levels", {}).get(row.entry_level)
            noted["suggested_entry"] = None if level is None else {"level": row.entry_level, "price": level}
        said.append({"symbol": symbol, "verdict": row.verdict, "why": row.why, **_suggestion(noted)})
        mine = [idea for idea in ideas if idea.instrument_token == token]
        for record in (*mine, *(r for r in (*watching, *positions) if r.instrument_token == token)):
            earlier = record.detail.get("morning_history", [])
            record.detail = {**record.detail, "morning": noted, "morning_history": [*earlier, noted][-30:]}
        if row.verdict not in rules.CANCELLING:
            continue
        ordered = [order for order in orders if order.instrument_token == token]
        idea_ids = sorted({str(idea.id) for idea in mine} | {str(o.idea_id) for o in ordered if o.idea_id})
        await collect.record(
            session,
            [
                nse.Item(
                    kind=nse.DESK_DROP,
                    external_id=f"{brief.id.hex}:{hashlib.sha256(token.encode()).hexdigest()[:20]}",
                    day=brief.session_date,
                    headline=row.why[:2000],
                    instrument_token=token,
                    symbol=symbol,
                    detail={"brief_id": str(brief.id), "idea_ids": idea_ids, "at": _now().isoformat()},
                )
            ],
        )
        # An order whose earlier session is not played yet is left to the paper run, which holds it from today.
        opened = await tickets.last_open(calendar, _now())
        through = await paper.played_through(session)
        for order in ordered:
            unplayed = opened and opened > order.submitted_at and (through is None or through < opened.date())
            if not unplayed:
                order.status, order.reason = paper.HELD, "Morning check: DROP. Approve again to order it."
    return said


def _suggestion(noted: dict) -> dict:
    return {"suggested_entry": noted["suggested_entry"]} if noted.get("suggested_entry") else {}


async def _still_allowed(session: AsyncSession, settings: Settings, day: date, ideas: list[Checked]) -> None:
    """Results dates and the ASM/GSM list as they are now, not only as they were when the AI was asked."""
    due = await records.results_dates(session, day + timedelta(days=1))
    until = rules.results_block_until(await runtime_calendar(settings), day)
    listed = await records.surveillance(session)
    watched = set(listed.detail.get("shares", {})) if listed else set()
    for found in ideas:
        if found.share["token"] in watched:
            found.refused.append("The share is under ASM, GSM or ESM.")
        results = due.next(found.share["token"], found.share["symbol"])
        if results and results <= until:
            found.refused.append(f"Results are due on {results:%d %b}.")


async def _accept(session: AsyncSession, settings: Settings, brief: ManualBrief, message: dict) -> None:
    if message.get("ok") is not True:
        detail = FAILURES.get(message.get("error")) or f"The AI run failed: {str(message.get('detail'))[:300]}"
        await _fail(session, brief, detail)
        return
    audit = _with_answer(brief, message)["audit"]
    answer = analysis.ANSWERS[brief.kind].model_validate(message.get("output"))
    result: dict[str, Any] = {
        "market": {
            **answer.market.model_dump(exclude={"sources"}),
            "sources": analysis.safe_sources(answer.market.sources),
        },
        "usage": message.get("usage"),
        "audit": audit,
    }
    if brief.kind == MORNING:
        calendar = await runtime_calendar(settings)
        deadline = datetime.combine(brief.session_date, rules.MORNING_DEADLINE, tzinfo=MARKET_TIMEZONE)
        if calendar.session_for(brief.session_date) is not None and _now() >= deadline:
            brief.result = {"audit": audit}
            await _fail(session, brief, TOO_LATE)
            return
        result["verdicts"] = await _morning(session, calendar, brief, answer)
    else:
        # A source may have failed while the AI was working.
        if stale := await collect.stale(session, settings, datetime.now(UTC)):
            brief.result = {"audit": audit}
            await _fail(session, brief, f"{NOT_PUBLISHED} {' '.join(stale)}")
            return
        desk = await config.load(session)
        ignored: list[dict] = []
        ideas, watch = analysis.check(answer, brief.kind, brief.facts, desk, ignored)
        result["ignored"] = ignored
        await _still_allowed(session, settings, brief.session_date, ideas)
        await _store_ideas(session, await runtime_calendar(settings), brief, ideas, watch, desk)
        offered = {share["symbol"] for share in brief.facts["shares"]}
        known = offered | {row["symbol"] for row in brief.facts["previous_watch"]}
        # The weakest shares are sent apart from the offered ones, and are the ones most likely to be named here.
        weakest = {row["symbol"] for row in brief.facts.get("weak_shares", [])}
        result["why_so_few"] = answer.why_so_few
        result["weak"] = [row.model_dump() for row in answer.weak if row.symbol in offered | weakest]
        result["removed"] = [row.model_dump() for row in answer.removed if row.symbol in known]
    result["links"] = await _check_links(answer)
    brief.result = result
    brief.status, brief.finished_at = DONE, datetime.now(UTC)
    await session.commit()
    logger.info("manual_desk.brief_done", kind=brief.kind, day=brief.session_date.isoformat())


async def _store_ideas(
    session: AsyncSession,
    calendar: TradingCalendar,
    brief: ManualBrief,
    ideas: list[Checked],
    watch: list[Checked],
    desk: config.ManualDeskSettings,
) -> None:
    """Add the new ideas, say which earlier one each revises, and end the watch list they replace."""
    await paper.lock(session)
    query = select(ManualIdea).where(ManualIdea.status.in_((*tracking.OPEN, "WATCHING")))
    earlier = (await session.scalars(query.order_by(ManualIdea.created_at))).all()
    newest = {idea.instrument_token: str(idea.id) for idea in earlier}
    for list_name, picks in (("BUY", ideas), ("WATCH", watch)):
        for found in picks:
            idea = _idea(brief, found, list_name, desk, calendar)
            if revised := newest.get(idea.instrument_token):
                idea.detail["revises"] = revised
            session.add(idea)
    for old in earlier:
        if old.status == "WATCHING" and old.brief_id != brief.id:
            records.move(old, "EXPIRED", "analysis", "Replaced by a newer watch list.", _now())


async def _check_links(answer: analysis.DailyAnswer | analysis.MorningAnswer) -> dict[str, str]:
    """A state for every page the answer cites. A fault here must not cost the plan."""
    cited = [answer.market, *answer.ideas]
    urls = [source["url"] for row in cited for source in analysis.safe_sources(row.sources)]
    try:
        return await links.check(urls)
    except Exception:  # noqa: BLE001 - the states are a help to the reader, nothing rests on them
        logger.exception("manual_desk.link_check_failed")
        return {}


def _idea(
    brief: ManualBrief,
    found: Checked,
    list_name: str,
    desk: config.ManualDeskSettings,
    calendar: TradingCalendar,
) -> ManualIdea:
    pick, plan = found.answer, found.plan
    detail: dict[str, Any] = {
        "why": pick.why,
        "wait_for": pick.wait_for,
        "setup_type": pick.setup_type,
        **{k: found.share.get(k) for k in ("name", "rs_1m", "rs_3m", "rs_52w_high", "weekly_trend", "results_on")},
        "levels": [pick.entry_level[:8], pick.stop_level[:8], pick.target_level[:8]],
        "close": found.share["close"],
        "atr": found.share["atr"],
        "chosen_for": found.share["chosen_for"],
        "refused": found.refused,
        "notes": found.notes,
        "quantity": plan.quantity if plan else 0,
        "capital": desk.capital,
        "reward": round(float(plan.reward), 2) if plan else None,
        "fundamentals": found.share.get("fundamentals"),
    }
    if isinstance(pick, analysis.Idea):
        news = {row["id"]: row for row in found.share["news"]}
        detail |= {
            "risks": pick.risks,
            "confidence": pick.confidence,
            "holding_days": min(max(pick.holding_days, 5), desk.max_holding_days),
            "news": [news[name] for name in pick.news_ids if name in news],
            "sources": analysis.safe_sources(pick.sources),
        }
    status = tracking.REFUSED if found.refused else tracking.PENDING if list_name == "BUY" else "WATCHING"
    note = found.refused[0] if found.refused else "Named by the analysis."
    detail["history"] = [records.event(None, status, "analysis", note, _now())]
    return ManualIdea(
        brief_id=brief.id,
        session_date=brief.session_date,
        instrument_token=found.share["token"],
        symbol=found.share["symbol"],
        sector=found.share["sector"],
        list_name=list_name,
        status=status,
        entry_type=plan and plan.entry_type,
        entry_price=plan and plan.entry,
        stop_price=plan and plan.stop,
        target_price=plan and plan.target,
        valid_until=tracking.valid_until(brief.session_date, calendar) if list_name == "BUY" else None,
        detail=detail,
    )


# --- the schedule ------------------------------------------------------------------------


async def run_scheduled(settings: Settings, kind: str) -> None:
    """A timed run: only with the desk on, only on a trading day, and once a day unless it failed."""
    today = datetime.now(MARKET_TIMEZONE).date()
    if kind != WEEKLY and (await runtime_calendar(settings)).session_for(today) is None:
        return
    async with SessionLocal() as session:
        if not (await config.load(session)).enabled:
            return
        since = today - timedelta(days=3) if kind == WEEKLY else today
        earlier = (
            await session.scalars(
                select(ManualBrief)
                .where(ManualBrief.kind == kind, ManualBrief.session_date >= since)
                .order_by(ManualBrief.started_at.desc())
            )
        ).all()
    if any(brief.status in (DONE, QUEUED) for brief in earlier):
        return
    no_worker = earlier and earlier[0].failure_detail in (OFFLINE, NO_TOKEN)
    if no_worker and (await connection(settings))["status"] != "READY":
        return  # nothing has changed since the last try
    await start(settings, kind)


async def tell_if_missing(settings: Settings, kind: str = DAILY) -> bool:
    """After a run's last try: say on Telegram that it did not finish, and why."""
    now = datetime.now(MARKET_TIMEZONE)
    today = now.date()
    if kind != WEEKLY and (await runtime_calendar(settings)).session_for(today) is None:
        return False
    midnight = datetime.combine(today, datetime.min.time(), tzinfo=MARKET_TIMEZONE)
    async with SessionLocal() as session:
        if not (await config.load(session)).enabled:
            return False
        tried = (
            await session.scalars(
                select(ManualBrief)
                .where(ManualBrief.kind == kind, ManualBrief.started_at >= midnight)
                .order_by(ManualBrief.started_at.desc())
            )
        ).all()
    if any(brief.status == DONE for brief in tried):
        return False
    # The reason can quote the AI worker, so it goes out as plain text, never as HTML.
    reason = tried[0].failure_detail if tried and tried[0].failure_detail else "The analysis did not run."
    said = {
        DAILY: "no AI picks today.",
        MORNING: "the morning check did not finish. Nothing new can be approved today, and waiting orders are held.",
        WEEKLY: "the weekend review did not finish.",
    }[kind]
    return await notify.send(settings, f"Manual Desk: {said}\n{reason}")


# --- the screen --------------------------------------------------------------------------


def _idea_view(idea: ManualIdea) -> dict:
    prices = {name: getattr(idea, f"{name}_price") for name in ("entry", "stop", "target")}
    return {
        "id": str(idea.id),
        "day": idea.session_date,
        "symbol": idea.symbol,
        "sector": idea.sector,
        "status": idea.status,
        "entry_type": idea.entry_type,
        **{name: None if value is None else float(value) for name, value in prices.items()},
        "valid_until": idea.valid_until,
        "r": None if idea.outcome_r is None else float(idea.outcome_r),
        "detail": idea.detail,
    }


def _brief_view(brief: ManualBrief | None) -> dict | None:
    if brief is None:
        return None
    sheet = brief.facts or {}
    return {
        "id": str(brief.id),
        "kind": brief.kind,
        "day": brief.session_date,
        "status": brief.status,
        "model": brief.model,
        "failure": brief.failure_detail,
        "started_at": brief.started_at,
        "finished_at": brief.finished_at,
        "facts": {
            k: sheet.get(k) for k in ("looked_at", "usable", "left_out", "market", "sectors", "warnings", "freshness")
        },
        "result": {k: v for k, v in (brief.result or {}).items() if k != "audit"} or None,
    }


async def view(session: AsyncSession, settings: Settings) -> dict:
    async def newest(*kinds: str) -> ManualBrief | None:
        query = select(ManualBrief).where(ManualBrief.kind.in_(kinds))
        return await session.scalar(query.order_by(ManualBrief.started_at.desc()).limit(1))

    plan = await _latest_plan(session)
    buys = select(ManualIdea).where(ManualIdea.list_name == "BUY")
    ended = await session.scalars(
        buys.where(ManualIdea.status.not_in(tracking.OPEN))
        .order_by(ManualIdea.session_date.desc(), ManualIdea.symbol)
        .limit(100)
    )
    return {
        "connection": await connection(settings),
        "running": await busy(session),
        "last_run": _brief_view(await newest(DAILY, WEEKLY)),
        "plan": _brief_view(plan),
        "morning": _brief_view(await newest(MORNING)),
        "ideas": [_idea_view(idea) for idea in reversed(await _open_ideas(session))],
        "watch": [_idea_view(idea) for idea in await _watch(session, plan)],
        "history": [_idea_view(idea) for idea in ended.all()],
        "drops": [
            {name: row[name] for name in ("id", "symbol", "day", "why", "brief_id", "idea_ids")}
            for row in (await records.unresolved_drops(session)).values()
        ],
        "paper_only": True,
    }
