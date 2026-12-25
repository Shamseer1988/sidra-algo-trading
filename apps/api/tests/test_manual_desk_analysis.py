"""The Manual Desk, Phase 2: the fact sheet, the AI's answer and what becomes of its ideas.

The claims that matter: the AI cannot name a price, a share it was not offered or
a trade outside the limits; a failure never leaves old picks looking new; an idea
is judged on candles after it was given, the worse case first; and the worker
hands Claude nothing but web search.
"""

from __future__ import annotations

import inspect
import json
import subprocess
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import unquote
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import BackgroundTasks, HTTPException
from pydantic import ValidationError
from sqlalchemy import delete, select

from app import manual_ai_worker as worker
from app.api.routes import manual_desk as routes
from app.core.config import get_settings
from app.core.request_redis import close_request_redis, request_redis
from app.db.models import ApplicationSetting, ManualBrief, ManualIdea, ManualNews, ManualOrder, MarketCandle
from app.db.session import SessionLocal
from app.services import scheduler, telegram, telegram_config
from app.services.manual_desk import (
    analysis,
    briefs,
    collect,
    config,
    facts,
    history,
    nse,
    records,
    tickets,
    tracking,
    universe,
)
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from app.services.trading_calendar import TradingCalendar
from tests import manual_desk_ready as ready

DESK = config.ManualDeskSettings()
TODAY = datetime.now(MARKET_TIMEZONE).date()
INDEX = "NSE_INDEX|Manual Analysis"

TOKENS = [f"NSE_EQ|INE000MANAN{n}" for n in range(3)]
SHARES = [universe.Share(token, f"SHARE{n}", f"Share {n}", "Realty") for n, token in enumerate(TOKENS)]
ADMIN = SimpleNamespace(id=None)
# The ``desk`` fixture replaces both, so the tests of the functions themselves keep them here.
REAL_LAST_SESSION, REAL_RECENT_CANDLES = history.last_session, history.recent_candles


def _bar(day: date, open_: float, high: float, low: float, close: float, token: str = TOKENS[0]) -> CompletedCandle:
    at = datetime.combine(day, time(9, 15), tzinfo=MARKET_TIMEZONE)
    prices = [Decimal(str(value)) for value in (open_, high, low, close)]
    return CompletedCandle(token, 86400, at, at + timedelta(hours=6), *prices, volume=2_000_000, tick_count=1)


def _series(count: int, last: date, step: float = 0.5, token: str = TOKENS[0]) -> list[CompletedCandle]:
    """A steady trend ending at 300 on ``last``; every day's range is 10."""
    rows = []
    for back in range(count - 1, -1, -1):
        close = 300 - back * step
        rows.append(_bar(last - timedelta(days=back), close, close + 5, close - 5, close, token))
    return rows


# --- facts ----------------------------------------------------------------------------------


def test_measure_gives_known_numbers_for_a_known_series():
    row = facts.measure(_series(260, TODAY))
    levels = row["levels"]
    assert (row["close"], row["atr"], levels["C0"], levels["H52"], levels["L20"]) == (300, 10, 300, 305, 285.5)
    assert (levels["D2"], levels["U4"], levels["S50"]) == (280, 340, 287.75)
    assert row["volume_ratio"] == 1 and row["from_52w_high"] == pytest.approx(-1.64)
    assert set(levels) == set(facts.LEVEL_LEGEND) - {"R1", "S1", "BR"}  # those need a swing or a breakout


def _row(symbol: str, **changes) -> dict:
    return {**facts.measure(_series(260, TODAY)), "symbol": symbol, "sector": "Realty", "news": [], **changes}


def test_every_angle_gets_a_turn_and_nothing_is_chosen_twice():
    falling = facts.measure(_series(260, TODAY, step=-0.5))
    rows = [_row(f"UP{n}", change_63d=50 - n) for n in range(10)]
    rows += [_row("NEWS", change_63d=-1, news=[{"id": "N1"}]), _row("SURGE", change_63d=-2, volume_ratio=4.0)]
    rows.append({**_row("WEAK"), **falling})
    chosen = facts.choose(rows, facts.sectors(rows), 8)
    names = [row["symbol"] for row in chosen]
    assert len(names) == len(set(names)) == 8
    assert {"NEWS", "SURGE", "UP0"} <= set(names) and "WEAK" not in names
    assert [row["symbol"] for row in facts.weak_pool(rows)] == ["WEAK"]
    assert "news" in next(row for row in chosen if row["symbol"] == "NEWS")["chosen_for"]
    assert len(facts.choose(rows, [], 60)) == len(rows) - 1


def test_the_market_state_is_a_rule():
    up, down = _series(260, TODAY), _series(260, TODAY, step=-0.5)
    assert facts.market(up, [_row("A")])["stance"] == "STRONG"
    assert facts.market(up, [{**_row("A"), **facts.measure(down)}])["stance"] == "RANGE"
    assert facts.market(down, [_row("A")])["stance"] == "WEAK"


def test_what_is_left_out_and_why():
    row = {**_row("A"), "token": TOKENS[0], "results_on": None}
    enough = facts.minimum_turnover(DESK)
    assert facts._unusable(row, set(), enough, TODAY) is None
    assert facts._unusable(None, set(), enough, TODAY) == "price history not ready"
    assert facts._unusable(row, {TOKENS[0]}, enough, TODAY) == "under ASM, GSM or ESM"
    assert facts._unusable({**row, "turnover_crore": 1.0}, set(), enough, TODAY) == "too little trading"
    soon = (TODAY + timedelta(days=3)).isoformat()
    assert facts._unusable({**row, "results_on": soon}, set(), enough, TODAY) == facts.RESULTS_DUE
    # A bigger desk needs a busier share: 20% of one crore inside 1% of a day.
    assert facts.minimum_turnover(config.ManualDeskSettings(capital=10_000_000)) == 200_000_000


# --- the checks on an answer ----------------------------------------------------------------


def _share(symbol: str = "SHARE0", token: str = TOKENS[0], **changes) -> dict:
    return {**_row(symbol), "token": token, "chosen_for": ["news"], "results_on": None, **changes}


def _pick(symbol: str = "SHARE0", entry: str = "C0", stop: str = "D2", target: str = "U6", **changes) -> dict:
    return {
        "symbol": symbol,
        "setup_type": "BREAKOUT_20D",
        "entry_level": entry,
        "stop_level": stop,
        "target_level": target,
        "why": "Because.",
        "wait_for": "The open.",
        **changes,
    }


def _idea(symbol: str = "SHARE0", *levels: str, **changes) -> dict:
    extra = {"risks": "Many.", "holding_days": 10, "confidence": "LOW", "news_ids": [], "sources": []}
    return {**_pick(symbol, *levels), **extra, **changes}


def _answer(**changes) -> dict:
    view = {"stance": "RANGE", "view": "Quiet.", "global_cues": "None found.", "sources": []}
    return {"market": view, "ideas": [], "why_so_few": "", "watch": [], "removed": [], "weak": [], **changes}


def _checked(*levels: str, desk: config.ManualDeskSettings = DESK, **share) -> analysis.Checked:
    return analysis.check_pick(analysis.Pick(**_pick("SHARE0", *levels)), _share(**share), desk)


def test_a_good_idea_gets_its_prices_and_size_from_the_app():
    found = _checked("C0", "D2", "U6")
    assert found.refused == []
    # Risk Rs 3,750 over Rs 20 is 187 shares; Rs 1,00,000 in one share is 333.
    plan = found.plan
    assert (plan.entry_type, plan.entry, plan.stop, plan.target, plan.quantity) == ("MARKET", 300, 280, 360, 187)
    assert 2.8 < plan.reward < 3
    assert _checked("PH", "D1", "U8").plan.entry_type == "TRIGGER"
    assert _checked("D1", "D3", "U4").plan.entry_type == "LIMIT"


@pytest.mark.parametrize(
    ("levels", "words"),
    [
        (("300.00", "D2", "U6"), "No such price level"),
        (("C0", "U2", "U6"), "day's move from the entry"),
        (("C0", "L5", "U2"), "day's move from the entry"),  # 0.7 ATR
        (("U3", "C0", "U8"), "more than 2 times"),
        (("C0", "D2", "U2"), "it must pay 1.5"),
    ],
)
def test_a_trade_that_breaks_a_rule_is_refused_with_the_reason(levels, words):
    share = {"levels": {**_share()["levels"], "L5": 293.0}}
    assert words in " ".join(_checked(*levels, **share).refused)


def test_each_limit_can_be_the_one_that_sets_the_size():
    size = analysis.quantity
    assert size(DESK, Decimal("300"), Decimal("280"), 100) == 187  # risk
    assert size(DESK, Decimal("300"), Decimal("299"), 100) == 333  # one share, 20%
    assert size(DESK, Decimal("300"), Decimal("280"), 0.3) == 100  # 1% of a Rs 30 lakh day
    assert "One share is already more" in _checked("C0", "D2", "U6", turnover_crore=0.001).refused[0]


def test_only_offered_shares_once_each_and_no_more_than_allowed():
    sheet = {"shares": [_share(f"SHARE{n}") for n in range(8)], "open_ideas": [{"symbol": "SHARE1"}]}
    answer = analysis.DailyAnswer(
        **_answer(
            ideas=[
                _idea("NOTOURS"),
                _idea("SHARE0"),
                _idea("SHARE0"),
                _idea("SHARE1"),
                _idea("SHARE2"),
                _idea("SHARE3"),
            ],
            watch=[_pick("SHARE2"), _pick("SHARE4")],
        )
    )
    ideas, watch = analysis.check(answer, "DAILY", sheet, config.ManualDeskSettings(max_ideas=2))
    assert [(row.answer.symbol, bool(row.refused)) for row in ideas] == [
        ("SHARE0", False),
        ("SHARE1", True),
        ("SHARE2", False),
        ("SHARE3", True),
    ]
    assert [row.answer.symbol for row in watch] == ["SHARE4"]
    weekly, _ = analysis.check(answer, "WEEKLY", sheet, DESK)
    assert all(row.refused for row in weekly)


def test_an_answer_with_anything_extra_is_not_read():
    with pytest.raises(ValidationError):
        analysis.DailyAnswer(**_answer(ideas=[_idea(entry_price=1)]))


def test_only_plain_https_links_survive():
    urls = ["https://nse.example.com/a", "http://x.com", "javascript:alert(1)", "https://user@evil.com", "https://[bad"]
    kept = analysis.safe_sources([analysis.Source(title="t", url=url) for url in urls])
    assert [row["host"] for row in kept] == ["nse.example.com"]


def test_the_prompt_carries_the_facts_but_no_internal_token():
    sheet = {"shares": [_share()], "open_ideas": [], "previous_watch": []}
    text = analysis.prompt("DAILY", sheet, DESK)
    assert "SHARE0" in text and TOKENS[0] not in text and "level_meaning" in text
    assert sheet["shares"][0]["token"] == TOKENS[0]
    assert "give no buy ideas" in analysis.prompt("WEEKLY", sheet, DESK)


# --- what became of an idea -----------------------------------------------------------------

DAY = date(2026, 12, 7)  # a Monday


def _replay(kind: str, *bars: tuple, until: date = DAY + timedelta(days=5), holding: int = 10) -> tracking.Outcome:
    days = [_bar(DAY + timedelta(days=n), *bar) for n, bar in enumerate(bars)]
    return tracking.replay(kind, Decimal(100), Decimal(90), Decimal(120), 100, until, holding, days)


@pytest.mark.parametrize(
    ("kind", "bars", "status", "price"),
    [
        ("MARKET", [], "PENDING", None),
        ("MARKET", [(101, 105, 99, 104)], "ACTIVE", None),
        ("MARKET", [(101, 121, 99, 119)], "TARGET", 120),
        ("MARKET", [(101, 121, 89, 119)], "STOP", 90),  # both in a day: the worse
        ("MARKET", [(101, 105, 99, 104), (80, 85, 79, 84)], "STOP", 80),  # a gap through the stop
        ("MARKET", [(101, 105, 99, 104), (125, 130, 124, 128)], "TARGET", 125),
        ("MARKET", [(121, 125, 119, 124)], "EXPIRED", None),
        ("TRIGGER", [(95, 99, 94, 98)], "PENDING", None),
        ("TRIGGER", [(95, 121, 94, 119)], "ACTIVE", None),  # the high may have come first
        ("LIMIT", [(105, 121, 99, 119)], "ACTIVE", None),
        ("LIMIT", [(105, 110, 101, 108)] * 6, "EXPIRED", None),
    ],
)
def test_replay(kind, bars, status, price):
    outcome = _replay(kind, *bars)
    assert (outcome.status, outcome.exit_price) == (status, price)
    assert (outcome.r is None) == (price is None)


def test_time_runs_out_at_the_close_and_charges_are_counted():
    outcome = _replay("MARKET", *[(100, 105, 99, 100)] * 3, holding=3)
    assert (outcome.status, outcome.exit_day, outcome.exit_price) == ("TIME", DAY + timedelta(days=2), 100)
    assert -0.2 < outcome.r < 0


def test_an_idea_is_open_for_five_weekdays():
    assert tracking.valid_until(date(2026, 12, 24)) == date(2026, 12, 31)


# --- the whole run, with a pretend AI -------------------------------------------------------


@pytest.fixture
async def desk(monkeypatch):
    settings = get_settings().model_copy(update={"upstox_nifty_benchmark_key": INDEX})

    async def no_links(urls, transport=None):  # noqa: ANN001, ARG001 - no test opens a web page
        return {}

    monkeypatch.setattr(briefs.links, "check", no_links)

    async def clear() -> None:
        async with SessionLocal() as session:
            await session.execute(delete(ManualIdea))
            await session.execute(delete(ManualBrief))
            await session.execute(delete(ManualNews))
            await session.execute(delete(ManualOrder).where(ManualOrder.instrument_token.in_(TOKENS)))
            await session.execute(
                delete(ApplicationSetting).where(ApplicationSetting.key.in_((config.SETTINGS_KEY, collect.TOLD_KEY)))
            )
            await session.execute(delete(MarketCandle).where(MarketCandle.instrument_token.in_([INDEX, *TOKENS])))
            await session.commit()
        await request_redis(settings.redis_url).delete(worker.JOBS_KEY, worker.RESULTS_KEY, worker.HEARTBEAT_KEY)

    async def shares(session, settings, desk):  # noqa: ANN001, ARG001
        return SHARES

    async def last_session(settings, now):  # noqa: ANN001, ARG001
        return TODAY

    async def recent_candles(settings, day, now):  # noqa: ANN001, ARG001
        return {}

    async def no_read(settings, *, only_if_enabled=True):  # noqa: ANN001, ARG001
        return None

    monkeypatch.setattr(collect, "run", no_read)
    monkeypatch.setattr(universe, "shares", shares)
    monkeypatch.setattr(history, "last_session", last_session)
    monkeypatch.setattr(history, "recent_candles", recent_candles)
    await clear()
    yield settings
    await clear()
    await close_request_redis()


async def _store(bars: list[CompletedCandle]) -> None:
    names = ("instrument_token", "timeframe_seconds", "session_date", "opened_at", "closed_at")
    names += ("open", "high", "low", "close", "volume", "tick_count")
    async with SessionLocal() as session:
        session.add_all(MarketCandle(**{name: getattr(bar, name) for name in names}) for bar in bars)
        await session.commit()


async def _ready(settings, last: date = TODAY) -> None:  # noqa: ANN001
    for token in (INDEX, *TOKENS):
        await _store(_series(260, last, token=token))
    await _read_sources()
    await _beat(settings)


async def _read_sources(state: str = "OK", only: tuple[str, ...] = tuple(collect.SOURCES)) -> None:
    """A read of each source just now, as the collector writes it down."""
    at = datetime.now(UTC).isoformat()
    async with SessionLocal() as session:
        for name in only:
            session.add(
                ManualNews(
                    kind=nse.SOURCE_READ,
                    external_id=f"source:{uuid4().hex}",
                    day=TODAY,
                    category=name,
                    headline=name,
                    detail={"state": state, "at": at, "snapshot": None},
                )
            )
        await session.commit()


async def _beat(settings, login: bool = True) -> None:  # noqa: ANN001
    beat = json.dumps({"at": datetime.now(UTC).isoformat(), "login": login})
    await request_redis(settings.redis_url).set(worker.HEARTBEAT_KEY, beat)


async def _job(settings) -> dict:  # noqa: ANN001
    return json.loads(await request_redis(settings.redis_url).lpop(worker.JOBS_KEY))


async def _reply(settings, job: dict, **message) -> dict:  # noqa: ANN001
    raw = json.dumps({"brief_id": job["brief_id"], **message})
    await request_redis(settings.redis_url).rpush(worker.RESULTS_KEY, raw)
    await briefs.settle(settings)
    async with SessionLocal() as session:
        return await briefs.view(session, settings)


async def test_a_stay_away_share_named_from_the_weakest_list_is_kept(desk):
    await _ready(desk)
    await briefs.start(desk, "DAILY")
    job = await _job(desk)
    async with SessionLocal() as session:
        brief = await session.get(ManualBrief, UUID(job["brief_id"]))
        brief.facts = {**brief.facts, "weak_shares": [{"symbol": "DOWNER"}]}  # not among the offered shares
        await session.commit()
    weak = [{"symbol": "DOWNER", "why": "Falling."}, {"symbol": "INVENTED", "why": "On no list."}]
    view = await _reply(desk, job, ok=True, output=_answer(weak=weak))
    assert [row["symbol"] for row in view["last_run"]["result"]["weak"]] == ["DOWNER"]


async def test_one_analysis_from_facts_to_followed_ideas(desk):
    await _ready(desk)
    async with SessionLocal() as session:
        session.add(
            ManualNews(
                kind=nse.FILING,
                external_id="analysis-1",
                day=TODAY,
                instrument_token=TOKENS[0],
                symbol="SHARE0",
                category="Orders",
                headline="A large order",
                detail={},
            )
        )
        await session.commit()
    await briefs.start(desk, "DAILY")
    job = await _job(desk)
    assert job["model"] == "claude-sonnet-5-6" and job["web_search"] is True
    assert set(job["schema"]["required"]) >= {"market", "ideas", "watch"}
    async with SessionLocal() as session:
        brief = await session.scalar(select(ManualBrief))
        news_id = next(s for s in brief.facts["shares"] if s["symbol"] == "SHARE0")["news"][0]["id"]
        assert news_id in job["prompt"]
        with pytest.raises(HTTPException, match="already running"):
            await routes.analyse_now(routes.AnalysisRequest(), BackgroundTasks(), session, desk, ADMIN)
    assert await briefs.start(desk, "DAILY") is None

    ideas = [_idea("SHARE0", news_ids=[news_id, "N-made-up"], holding_days=90), _idea("SHARE1", "C0", "D2", "U2")]
    view = await _reply(desk, job, ok=True, output=_answer(ideas=ideas, watch=[_pick("SHARE2")]), usage={"turns": 4})
    assert (view["last_run"]["status"], view["running"]) == ("DONE", False)
    idea = view["ideas"][0]
    assert (idea["symbol"], idea["status"], idea["entry"], idea["stop"], idea["target"]) == (
        "SHARE0",
        "PENDING",
        300,
        280,
        360,
    )
    assert [row["headline"] for row in idea["detail"]["news"]] == ["A large order"]
    assert idea["detail"]["holding_days"] == DESK.max_holding_days
    assert [row["symbol"] for row in view["watch"]] == ["SHARE2"]
    assert [(row["symbol"], row["status"]) for row in view["history"]] == [("SHARE1", "REFUSED")]

    # The same answer again changes nothing; the next session decides the idea.
    again = await _reply(desk, job, ok=True, output=_answer(ideas=ideas))
    assert len(again["ideas"]) == 1
    await _store([_bar(TODAY + timedelta(days=1), 300, 365, 299, 350)])
    async with SessionLocal() as session:
        assert await tracking.update(session) == 1
        await session.commit()
        view = await briefs.view(session, desk)
    done = next(row for row in view["history"] if row["symbol"] == "SHARE0")
    assert done["status"] == "TARGET" and 2.8 < done["r"] < 3


async def _add_idea(**values):  # noqa: ANN003, ANN202
    idea = ManualIdea(
        **{
            "instrument_token": TOKENS[0],
            "symbol": "SHARE0",
            "sector": "Realty",
            "list_name": "BUY",
            "status": "PENDING",
            "entry_type": "MARKET",
            "entry_price": Decimal(300),
            "stop_price": Decimal(280),
            "target_price": Decimal(360),
            "valid_until": values["session_date"] + timedelta(days=7),
            "detail": {"quantity": 100, "holding_days": 10},
            **values,
        }
    )
    async with SessionLocal() as session:
        session.add(idea)
        await session.commit()
        return idea.id


async def test_a_split_after_the_idea_does_not_look_like_a_stop(desk):
    day = TODAY - timedelta(days=3)
    await _add_idea(session_date=day, created_at=datetime.combine(day, time(19), tzinfo=MARKET_TIMEZONE))
    halves = [(300, 305, 295, 300), (301, 305, 299, 300), (150, 152, 149, 151)]
    await _store([_bar(day + timedelta(days=n), *bar) for n, bar in enumerate(halves)])
    async with SessionLocal() as session:
        await tracking.update(session)
        idea = await session.scalar(select(ManualIdea))
        assert idea.status == "ACTIVE" and idea.detail["outcome"]["split_factor"] == 2


@pytest.mark.parametrize(
    ("message", "words"),
    [
        ({"ok": False, "error": "LIMIT"}, "usage limit"),
        ({"ok": False, "error": "OTHER", "detail": "broken"}, "broken"),
        ({"ok": True, "output": {"market": "up"}}, "not in the agreed form"),
        ({"ok": True}, "not in the agreed form"),
    ],
)
async def test_a_failed_answer_leaves_no_picks_and_says_why(desk, message, words):
    await _ready(desk)
    await briefs.start(desk, "DAILY")
    view = await _reply(desk, await _job(desk), **message)
    assert view["last_run"]["status"] == "FAILED" and words in view["last_run"]["failure"]
    assert view["plan"] is None and view["ideas"] == [] and view["last_run"]["facts"]["usable"] == 3


async def test_without_a_worker_or_todays_prices_nothing_is_sent(desk, monkeypatch):
    await _ready(desk, last=TODAY - timedelta(days=1))
    redis = request_redis(desk.redis_url)

    async def too_early(settings, now):  # noqa: ANN001, ARG001
        raise history.HistoryError("Ready after 6:00 PM.")

    with monkeypatch.context() as early:
        early.setattr(history, "last_session", too_early)
        await briefs.start(desk, "DAILY")
    await redis.delete(worker.HEARTBEAT_KEY)
    await briefs.start(desk, "DAILY")
    await _beat(desk, login=False)
    await briefs.start(desk, "DAILY")
    async with SessionLocal() as session:
        rows = (await session.scalars(select(ManualBrief).order_by(ManualBrief.started_at))).all()
        assert [row.status for row in rows] == ["FAILED"] * 3
        assert rows[0].failure_detail == "Ready after 6:00 PM."
        assert [row.failure_detail for row in rows[1:]] == [briefs.OFFLINE, briefs.NO_TOKEN]
    assert await redis.llen(worker.JOBS_KEY) == 0


async def test_an_unanswered_brief_is_given_up(desk):
    await _ready(desk)
    await briefs.start(desk, "DAILY")
    async with SessionLocal() as session:
        brief = await session.scalar(select(ManualBrief))
        brief.started_at = datetime.now(UTC) - briefs.GIVE_UP_AFTER - timedelta(minutes=1)
        await session.commit()
    await briefs.settle(desk)
    async with SessionLocal() as session:
        assert (await session.scalar(select(ManualBrief))).status == "FAILED"


async def test_the_morning_check_marks_open_ideas_only(desk, monkeypatch, open_day):
    await _ready(desk)
    await briefs.start(desk, "DAILY")
    await _reply(desk, await _job(desk), ok=True, output=_answer(ideas=[_idea("SHARE0")]))
    job = await _morning_job(desk, monkeypatch)
    verdicts = [{"symbol": name, "verdict": "CANCELLED", "why": "News.", "sources": []} for name in ("SHARE0", "OTHER")]
    view = await _reply(desk, job, ok=True, output={"market": _answer()["market"], "ideas": verdicts})
    assert view["ideas"][0]["detail"]["morning"]["verdict"] == "CANCELLED"
    assert view["ideas"][0]["status"] == "PENDING" and view["plan"]["kind"] == "DAILY"


async def test_the_schedule_keeps_quiet_when_off_closed_or_done(desk, monkeypatch):
    calls = []

    async def start(settings, kind):  # noqa: ANN001, ARG001
        calls.append(kind)

    open_today = SimpleNamespace(session_for=lambda day: object())

    async def calendar(settings):  # noqa: ANN001, ARG001
        return open_today

    monkeypatch.setattr(briefs, "start", start)
    monkeypatch.setattr(briefs, "runtime_calendar", calendar)
    await briefs.run_scheduled(desk, "DAILY")
    assert calls == []
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=config.SETTINGS_KEY, value={"enabled": True}))
        await session.commit()
    await briefs.run_scheduled(desk, "DAILY")
    assert calls == ["DAILY"]
    async with SessionLocal() as session:
        failed = await briefs._add(session, "DAILY", TODAY, status="FAILED", failure_detail=briefs.OFFLINE, facts={})
    await briefs.run_scheduled(desk, "DAILY")
    assert len(calls) == 1  # still offline: another try would only repeat the failure
    await _beat(desk)
    await briefs.run_scheduled(desk, "DAILY")
    assert len(calls) == 2
    async with SessionLocal() as session:
        (await session.get(ManualBrief, failed.id)).status = "DONE"
        await session.commit()
    await briefs.run_scheduled(desk, "DAILY")
    monkeypatch.setattr(open_today, "session_for", lambda day: None)
    await briefs.run_scheduled(desk, "MORNING")
    assert len(calls) == 2


async def test_an_evening_without_picks_is_told_once_with_the_reason(desk, monkeypatch):
    sent = []

    class Service:
        def __init__(self, settings):  # noqa: ANN001
            pass

        async def send_message(self, text, **options):  # noqa: ANN001, ANN003
            sent.append((text, options))

    async def configured(settings):  # noqa: ANN001, ARG001
        return SimpleNamespace(telegram_is_configured=True)

    async def calendar(settings):  # noqa: ANN001, ARG001
        return SimpleNamespace(session_for=lambda day: object())

    monkeypatch.setattr(telegram, "TelegramNotificationService", Service)
    monkeypatch.setattr(telegram_config, "configured_settings", configured)
    monkeypatch.setattr(briefs, "runtime_calendar", calendar)
    assert await briefs.tell_if_missing(desk) is False  # the desk is off
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=config.SETTINGS_KEY, value={"enabled": True}))
        brief = await briefs._add(session, "DAILY", TODAY, status="FAILED", failure_detail="a <b> reason", facts={})
    assert await briefs.tell_if_missing(desk) is True
    assert "a <b> reason" in sent[0][0] and sent[0][1] == {"parse_mode": None}
    async with SessionLocal() as session:
        (await session.get(ManualBrief, brief.id)).status = "DONE"
        await session.commit()
    assert await briefs.tell_if_missing(desk) is False


async def test_a_finished_plan_is_told_and_a_fault_in_telling_keeps_the_plan(desk, monkeypatch):
    sent = []

    async def send(settings, text):  # noqa: ANN001, ARG001
        sent.append(text)
        return True

    monkeypatch.setattr(briefs.notify, "send", send)
    await _ready(desk)
    await briefs.start(desk, "DAILY")
    await _reply(desk, await _job(desk), ok=True, output=_answer(ideas=[_idea("SHARE0")]))
    assert len(sent) == 1 and "SHARE0: buy" in sent[0]

    def broken(brief, ideas):  # noqa: ANN001, ARG001
        raise ValueError

    monkeypatch.setattr(briefs.notify, "plan_text", broken)
    await briefs.start(desk, "DAILY")
    view = await _reply(desk, await _job(desk), ok=True, output=_answer(ideas=[_idea("SHARE1")]))
    assert view["last_run"]["status"] == "DONE" and len(sent) == 1


# --- the day's prices -----------------------------------------------------------------------

# Wednesday 23 and Thursday 24 December 2026 are sessions; Friday 25 is a holiday.
CALENDAR = TradingCalendar(holiday_labels={date(2026, 12, 25): "Christmas"}, confirmed_years={2026})
THURSDAY = date(2026, 12, 24)


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MARKET_TIMEZONE)


@pytest.fixture
def calendar(monkeypatch):
    async def known(settings):  # noqa: ANN001, ARG001
        return CALENDAR

    monkeypatch.setattr(history, "runtime_calendar", known)


@pytest.mark.parametrize(
    ("now", "day"),
    [
        (_at(THURSDAY, 8), date(2026, 12, 23)),  # before the open: yesterday is the last session
        (_at(THURSDAY, 9, 15), None),
        (_at(THURSDAY, 17, 59), None),
        (_at(THURSDAY, 18), THURSDAY),
        (_at(date(2026, 12, 25), 19), THURSDAY),  # a holiday
        (_at(date(2026, 12, 26), 10), THURSDAY),  # the Saturday review
        (_at(date(2027, 1, 20), 19), None),  # a year without a holiday list
    ],
)
async def test_a_plan_uses_the_last_finished_session_or_none(calendar, now, day):
    if day is None:
        with pytest.raises(history.HistoryError):
            await REAL_LAST_SESSION(None, now)
    else:
        assert await REAL_LAST_SESSION(None, now) == day


class Upstox:
    """Upstox as it answers in the evening: its history stops at yesterday, today is on the intraday endpoint."""

    def __init__(self, today: date, silent: tuple[str, ...] = (), broken_once: tuple[str, ...] = ()) -> None:
        self.today, self.silent, self.broken, self.asked = today, silent, set(broken_once), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        parts = unquote(request.url.raw_path.decode()).split("/")
        live = "intraday" in parts
        token = parts[4] if live else parts[3]
        self.asked.append((token, "today" if live else f"{parts[-1]}..{parts[-2]}"))
        if token in self.broken:
            self.broken.remove(token)
            return httpx.Response(500)
        last = self.today if live else min(date.fromisoformat(parts[-2]), self.today - timedelta(days=1))
        first = self.today if live else date.fromisoformat(parts[-1])
        days = [last - timedelta(days=n) for n in range((last - first).days + 1)]
        rows = [
            [f"{day}T00:00:00+05:30", 300, 306, 294, 303, 2_000_000, 0] for day in days if CALENDAR.session_for(day)
        ]
        return httpx.Response(200, json={"data": {"candles": [] if token in self.silent else rows}})


@pytest.fixture
def upstox(monkeypatch, calendar):
    client = httpx.AsyncClient

    def use(server: Upstox) -> Upstox:
        monkeypatch.setattr(
            history.httpx, "AsyncClient", lambda **options: client(transport=httpx.MockTransport(server), **options)
        )
        monkeypatch.setattr(history, "REQUEST_PAUSE_SECONDS", 0)
        return server

    return use


async def _stored_days() -> list[date]:
    async with SessionLocal() as session:
        query = select(MarketCandle.session_date).where(MarketCandle.instrument_token.in_([INDEX, *TOKENS]))
        return list((await session.scalars(query)).all())


async def test_the_evening_reads_todays_prices_without_storing_them(desk, upstox):
    await _store([_bar(date(2026, 12, 23), 1, 1, 1, 1, token) for token in (INDEX, *TOKENS[:2])])
    await _store([_bar(date(2026, 12, 21), 1, 1, 1, 1, TOKENS[2])])
    server = upstox(Upstox(THURSDAY, broken_once=(TOKENS[1],)))
    before = await _stored_days()
    found = await REAL_RECENT_CANDLES(desk, THURSDAY, _at(THURSDAY, 18, 30))
    assert found.pop(desk.upstox_india_vix_key)
    assert {token: [bar.session_date.day for bar in bars] for token, bars in found.items()} == {
        INDEX: [24],
        TOKENS[0]: [24],
        TOKENS[1]: [24],  # refused once, then read
        TOKENS[2]: [22, 23, 24],  # two older days were missing too
    }
    assert (TOKENS[2], "2026-12-22..2026-12-23") in server.asked and (TOKENS[0], "today") in server.asked
    # The swing desk plans from what is stored, so nothing may be added there.
    assert await _stored_days() == before


async def test_on_a_saturday_the_last_session_comes_from_history(desk, upstox):
    await _store([_bar(date(2026, 12, 23), 1, 1, 1, 1, token) for token in (INDEX, *TOKENS)])
    saturday = date(2026, 12, 26)
    server = upstox(Upstox(saturday))
    found = await REAL_RECENT_CANDLES(desk, THURSDAY, _at(saturday, 10))
    assert all([bar.session_date for bar in found[token]] == [THURSDAY] for token in (INDEX, *TOKENS))
    assert not any(what == "today" for _, what in server.asked)


async def test_missing_prices_stop_the_plan_and_say_so(desk, upstox):
    await _store([_bar(date(2026, 12, 23), 1, 1, 1, 1, token) for token in (INDEX, *TOKENS)])
    upstox(Upstox(THURSDAY, silent=(INDEX,)))
    with pytest.raises(history.HistoryError, match="has not given the closing prices of 24 Dec"):
        await REAL_RECENT_CANDLES(desk, THURSDAY, _at(THURSDAY, 19))
    upstox(Upstox(THURSDAY, silent=(TOKENS[1],)))
    with pytest.raises(history.HistoryError, match="missing for 1 of 3 shares"):
        await REAL_RECENT_CANDLES(desk, THURSDAY, _at(THURSDAY, 19))


async def test_todays_prices_reach_the_facts_and_the_earlier_ideas(desk, monkeypatch):
    yesterday = TODAY - timedelta(days=1)
    await _ready(desk, last=yesterday)
    await _add_idea(session_date=yesterday, created_at=_at(yesterday, 19))

    async def recent(settings, day, now):  # noqa: ANN001, ARG001
        return {token: [_bar(TODAY, 300, 365, 299, 350, token)] for token in (INDEX, *TOKENS)}

    monkeypatch.setattr(history, "recent_candles", recent)
    await briefs.start(desk, "DAILY")
    async with SessionLocal() as session:
        brief = await session.scalar(select(ManualBrief))
        assert (brief.status, brief.session_date) == ("QUEUED", TODAY)
        assert {share["close"] for share in brief.facts["shares"]} == {350}
        assert (await session.scalar(select(ManualIdea))).status == "TARGET"
    assert TODAY not in await _stored_days()


async def test_an_idea_is_judged_only_on_sessions_that_opened_after_it(desk):
    wednesday = date(2026, 12, 23)
    await _store([_bar(wednesday, 300, 305, 295, 300), _bar(THURSDAY, 300, 305, 299, 300)])
    # From Wednesday's prices, given on Thursday after the close: the plan was already out of date.
    late = await _add_idea(session_date=wednesday, created_at=_at(THURSDAY, 19, 35))
    during = await _add_idea(session_date=wednesday, created_at=_at(THURSDAY, 11))
    early = await _add_idea(session_date=wednesday, created_at=_at(THURSDAY, 8))
    async with SessionLocal() as session:
        await tracking.update(session)
        ideas = {idea.id: idea for idea in (await session.scalars(select(ManualIdea))).all()}
    assert (ideas[late].status, ideas[late].outcome_r) == ("EXPIRED", None)
    assert ideas[late].detail["outcome"]["reason"] == tracking.OLD_PRICES
    # Thursday had already opened for the second, so it still waits; the third could be bought that day.
    assert (ideas[during].status, ideas[early].status) == ("PENDING", "ACTIVE")


# --- the worker -----------------------------------------------------------------------------

JOB = {"model": "claude-sonnet-5-6", "web_search": True, "system": "s", "prompt": "p", "schema": {}}


def test_claude_gets_web_search_and_nothing_else():
    line = worker.command(JOB)
    assert line[line.index("--tools") + 1] == line[line.index("--allowedTools") + 1] == "WebSearch"
    assert line[line.index("--setting-sources") + 1] == "" and "--strict-mcp-config" in line
    assert not any("dangerously" in part or part == "--bare" for part in line)
    without = worker.command({**JOB, "web_search": False})
    assert without[without.index("--tools") + 1] == "" and "--allowedTools" not in without
    with pytest.raises(ValueError):
        worker.command({**JOB, "model": "--dangerously-skip-permissions"})


def test_the_token_reaches_claude_but_the_redis_address_and_api_keys_do_not(monkeypatch):
    seen = {}

    def fake(line, **options):  # noqa: ANN001, ANN003
        seen.update(options)
        return subprocess.CompletedProcess(line, 0, stdout=json.dumps({"structured_output": {"a": 1}}), stderr="")

    monkeypatch.setattr(worker.subprocess, "run", fake)
    environ = {"PATH": "/bin", worker.TOKEN: "t", "REDIS_URL": "r", "ANTHROPIC_API_KEY": "k"}
    job = {**JOB, "queued_at": datetime.now(UTC).isoformat()}
    assert worker.run(job, environ)["output"] == {"a": 1}
    assert seen["env"] == {"PATH": "/bin", worker.TOKEN: "t"} and seen["input"] == "p"
    old = {**job, "queued_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat()}
    assert "too long" in worker.run(old, environ)["detail"]
    assert worker.run(job, {})["error"] == "AUTH"
    assert worker.run({}, environ)["ok"] is False


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"is_error": True, "result": "You've hit your limit · resets 7pm"}, "LIMIT"),
        ({"is_error": True, "api_error_status": 429, "result": "x"}, "LIMIT"),
        ({"is_error": True, "result": "Invalid API key · Please run /login"}, "AUTH"),
        ({"is_error": True, "api_error_status": 401, "result": "x"}, "AUTH"),
        ({"is_error": False, "result": "words, no structure"}, "OTHER"),
        ({"subtype": "error_max_turns", "is_error": True}, "OTHER"),
    ],
)
def test_failures_are_told_apart(body, error):
    assert worker.read_answer(json.dumps(body))["error"] == error
    assert worker.read_answer("not json")["error"] == "OTHER"


def test_web_searches_are_counted_across_the_models_that_ran():
    body = {
        "structured_output": {"a": 1},
        "usage": {"server_tool_use": {"web_search_requests": 0}},
        "modelUsage": {"claude-sonnet-5-6": {"webSearchRequests": 0}, "claude-haiku-5-5": {"webSearchRequests": 14}},
    }
    assert worker.read_answer(json.dumps(body))["usage"]["web_searches"] == 14


# --- publication ----------------------------------------------------------------------------


async def test_nothing_is_published_while_a_critical_source_is_not_complete(desk):
    await _ready(desk)
    await _read_sources("PARTIAL", only=("results",))
    await briefs.start(desk, "DAILY")
    async with SessionLocal() as session:
        brief = await session.scalar(select(ManualBrief))
        assert brief.status == "FAILED" and brief.failure_detail.startswith(briefs.NOT_PUBLISHED)
        assert "results dates" in brief.failure_detail and brief.facts["shares"]
    assert await request_redis(desk.redis_url).llen(worker.JOBS_KEY) == 0


async def test_a_source_that_fails_while_the_ai_works_stops_the_answer(desk):
    await _ready(desk)
    await briefs.start(desk, "DAILY")
    job = await _job(desk)
    await _read_sources("FAILED", only=("surveillance",))
    view = await _reply(desk, job, ok=True, output=_answer(ideas=[_idea("SHARE0")]))
    assert view["last_run"]["status"] == "FAILED" and view["ideas"] == []


async def test_results_dates_keep_a_share_from_being_offered_or_published(desk):
    await _ready(desk)

    def due(share: int) -> ManualNews:
        return ManualNews(
            kind=nse.RESULTS_DATE,
            external_id=f"due-{share}",
            day=TODAY + timedelta(days=1),
            instrument_token=TOKENS[share],
            symbol=f"SHARE{share}",
            headline="Financial Results",
            detail={"type": "announcement", "status": "ACTIVE"},
        )

    async with SessionLocal() as session:
        session.add(due(0))
        await session.commit()
    await briefs.start(desk, "DAILY")
    job = await _job(desk)
    async with SessionLocal() as session:
        brief = await session.scalar(select(ManualBrief))
        assert {share["symbol"] for share in brief.facts["shares"]} == {"SHARE1", "SHARE2"}
        assert brief.facts["left_out"] == {facts.RESULTS_DUE: 1}
        session.add(due(1))  # announced while the AI was working
        await session.commit()
    view = await _reply(desk, job, ok=True, output=_answer(ideas=[_idea("SHARE1"), _idea("SHARE2")]))
    assert [row["symbol"] for row in view["ideas"]] == ["SHARE2"]
    assert "No results date listed by NSE as of" in " ".join(view["ideas"][0]["detail"]["notes"])
    assert [(row["symbol"], row["status"]) for row in view["history"]] == [("SHARE1", "REFUSED")]


# --- the morning check ----------------------------------------------------------------------


async def _morning_job(desk, monkeypatch, hour: int = 8) -> dict:  # noqa: ANN001
    await briefs.start(desk, "MORNING")
    job = await _job(desk)
    clock = datetime.combine(TODAY, time(hour, 45), tzinfo=MARKET_TIMEZONE)
    monkeypatch.setattr(briefs, "_now", lambda: clock)
    async with SessionLocal() as session:
        (await session.scalar(select(ManualBrief).where(ManualBrief.status == "QUEUED"))).session_date = TODAY
        await session.commit()
    return job


async def _order(symbol: str, token: str) -> None:
    async with SessionLocal() as session:
        session.add(
            ManualOrder(
                instrument_token=token,
                symbol=symbol,
                side="BUY",
                purpose="ENTRY",
                order_type="MARKET",
                quantity=10,
                limit_price=Decimal(300),
                stop_price=Decimal(280),
                target_price=Decimal(360),
                submitted_at=datetime.now(MARKET_TIMEZONE),
                expires_on=TODAY + timedelta(days=7),
            )
        )
        await session.commit()


@pytest.fixture
def open_day(monkeypatch):
    """Today is a session whatever the real calendar says."""

    async def calendar(settings, fallback=None):  # noqa: ANN001, ARG001
        return SimpleNamespace(session_for=lambda day: SimpleNamespace(regular_open=time(9, 15)))

    async def last_open(calendar, now):  # noqa: ANN001, ARG001
        return None

    monkeypatch.setattr(briefs, "runtime_calendar", calendar)
    monkeypatch.setattr(briefs.tickets, "last_open", last_open)


async def test_a_drop_holds_the_order_and_is_cleared_only_by_a_person(desk, monkeypatch, open_day):
    await _ready(desk)
    await _order("SHARE0", TOKENS[0])
    await _order("SHARE1", TOKENS[1])
    job = await _morning_job(desk, monkeypatch)
    assert '"ordered":[{"symbol":"SHARE' in job["prompt"]
    verdicts = [{"symbol": "SHARE0", "verdict": "CANCELLED", "why": "An order was cancelled.", "sources": []}]
    view = await _reply(desk, job, ok=True, output={"market": _answer()["market"], "ideas": verdicts})
    said = {row["symbol"]: row["verdict"] for row in view["morning"]["result"]["verdicts"]}
    assert said == {"SHARE0": "CANCELLED", "SHARE1": "NOT_CHECKED"}
    async with SessionLocal() as session:
        rows = {row.symbol: row.status for row in (await session.scalars(select(ManualOrder))).all()}
    assert rows == {"SHARE0": "HELD", "SHARE1": "PENDING"}
    [drop] = view["drops"]

    async def resolve(**changes):  # noqa: ANN003, ANN202
        body = {"brief_id": drop["brief_id"], "reason": "The cancelled order is under one percent of sales."}
        async with SessionLocal() as session:
            try:
                return await routes.resolve_drop(
                    UUID(drop["id"]), tickets.Resolution(**{**body, **changes}), session, ADMIN
                )
            except HTTPException as exc:
                return exc.detail

    assert "newer morning check" in await resolve(brief_id=uuid4())
    assert "not the one" in await resolve(idea_id=uuid4())
    with pytest.raises(ValidationError):
        tickets.Resolution(brief_id=uuid4(), reason="x" * 40, symbol="SHARE0")
    assert "No order was placed" in (await resolve())["detail"]
    assert "already resolved" in await resolve()
    async with SessionLocal() as session:
        assert await records.unresolved_drops(session) == {}
        assert (await session.scalars(select(ManualOrder).where(ManualOrder.status == "PENDING"))).one()
        [row] = await records.drops(session)
        assert row["resolution"]["reason"].startswith("The cancelled order")
        await session.execute(delete(ManualOrder))
        await session.commit()


async def test_a_morning_answer_after_the_open_does_not_count(desk, monkeypatch, open_day):
    await _ready(desk)
    job = await _morning_job(desk, monkeypatch, hour=9)
    monkeypatch.setattr(briefs, "_now", lambda: datetime.combine(TODAY, time(9, 15), tzinfo=MARKET_TIMEZONE))
    view = await _reply(desk, job, ok=True, output={"market": _answer()["market"], "ideas": []})
    assert view["morning"]["status"] == "FAILED" and view["morning"]["failure"] == briefs.TOO_LATE


async def test_a_morning_check_that_never_finished_is_said(desk, monkeypatch, open_day):
    sent = []

    async def send(settings, text):  # noqa: ANN001, ARG001
        sent.append(text)
        return True

    monkeypatch.setattr(briefs.notify, "send", send)
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=config.SETTINGS_KEY, value={"enabled": True}))
        await briefs._add(session, "MORNING", TODAY, status="FAILED", failure_detail=briefs.OFFLINE, facts={})
    assert await briefs.tell_if_missing(desk, "MORNING") is True
    assert "waiting orders are held" in sent[0] and briefs.OFFLINE in sent[0]
    async with SessionLocal() as session:
        await briefs._add(session, "MORNING", TODAY, status="DONE", facts={})
    assert await briefs.tell_if_missing(desk, "MORNING") is False


async def test_the_morning_check_is_given_up_after_eight_minutes(desk):
    async with SessionLocal() as session:
        for kind in ("MORNING", "DAILY"):
            row = await briefs._add(session, kind, TODAY, status="QUEUED", facts={})
            row.started_at = datetime.now(MARKET_TIMEZONE) - timedelta(minutes=9)
        await session.commit()
    await briefs.settle(desk)
    async with SessionLocal() as session:
        rows = {row.kind: row.status for row in (await session.scalars(select(ManualBrief))).all()}
    assert rows == {"MORNING": "FAILED", "DAILY": "QUEUED"}


async def test_a_failed_critical_read_is_said_once_a_day(desk, monkeypatch):
    sent = []

    async def send(settings, text):  # noqa: ANN001, ARG001
        sent.append(text)
        return True

    monkeypatch.setattr(collect.notify, "send", send)
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=config.SETTINGS_KEY, value={"enabled": True}))
        await session.commit()
    await ready.reads(datetime.now(MARKET_TIMEZONE))
    assert await collect.tell_failures(desk) is False
    await ready.reads(datetime.now(MARKET_TIMEZONE), state="FAILED", only=("filings", "fii_dii"))
    assert await collect.tell_failures(desk) is True
    assert await collect.tell_failures(desk) is False
    assert "Company filings" in sent[0] and "FII" not in sent[0]


def test_the_morning_and_weekend_runs_have_retries_and_a_notice():
    source = inspect.getsource(scheduler.init_upstox_scheduler)
    for line in ('("MORNING", "mon-fri", 8, 50)', '("MORNING", "mon-fri", 9, 0)', '("WEEKLY", "sat", 12, 0)'):
        assert line in source
    assert '("MORNING", "mon-fri", 9, 7,' in source and '("WEEKLY", "sat", 12, 30,' in source
    assert "closed_days_only=True" in source
