"""The Manual Desk, Phase 2: the fact sheet, the AI's answer and what becomes of its ideas.

The claims that matter: the AI cannot name a price, a share it was not offered or
a trade outside the limits; a failure never leaves old picks looking new; an idea
is judged on candles after it was given, the worse case first; and the worker
hands Claude nothing but web search.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, HTTPException
from pydantic import ValidationError
from sqlalchemy import delete, select

from app import manual_ai_worker as worker
from app.api.routes import manual_desk as routes
from app.core.config import get_settings
from app.core.request_redis import close_request_redis, request_redis
from app.db.models import ApplicationSetting, ManualBrief, ManualIdea, ManualNews, MarketCandle
from app.db.session import SessionLocal
from app.services import telegram, telegram_config
from app.services.manual_desk import analysis, briefs, config, facts, history, nse, tracking, universe
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle

DESK = config.ManualDeskSettings()
TODAY = datetime.now(MARKET_TIMEZONE).date()
INDEX = "NSE_INDEX|Manual Analysis"
TOKENS = [f"NSE_EQ|INE000MANAN{n}" for n in range(3)]
SHARES = [universe.Share(token, f"SHARE{n}", f"Share {n}", "Realty") for n, token in enumerate(TOKENS)]
ADMIN = SimpleNamespace(id=None)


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
    assert set(levels) == set(facts.LEVEL_LEGEND)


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
    assert {"NEWS", "SURGE", "WEAK", "UP0"} <= set(names)
    assert "news" in next(row for row in chosen if row["symbol"] == "NEWS")["chosen_for"]
    assert len(facts.choose(rows, [], 60)) == len(rows)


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
    assert facts._unusable(row, {TOKENS[0]}, enough, TODAY) == "under ASM or GSM"
    assert facts._unusable({**row, "turnover_crore": 1.0}, set(), enough, TODAY) == "too little trading"
    soon = (TODAY + timedelta(days=3)).isoformat()
    assert facts._unusable({**row, "results_on": soon}, set(), enough, TODAY) == "results within 3 days"
    # A bigger desk needs a busier share: 20% of one crore inside 1% of a day.
    assert facts.minimum_turnover(config.ManualDeskSettings(capital=10_000_000)) == 200_000_000


# --- the checks on an answer ----------------------------------------------------------------


def _share(symbol: str = "SHARE0", token: str = TOKENS[0], **changes) -> dict:
    return {**_row(symbol), "token": token, "chosen_for": ["news"], "results_on": None, **changes}


def _pick(symbol: str = "SHARE0", entry: str = "C0", stop: str = "D2", target: str = "U6", **changes) -> dict:
    return {
        "symbol": symbol,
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
        (("C0", "U2", "U6"), "must be below the entry"),
        (("C0", "L5", "U2"), "ATR from the entry"),  # 0.7 ATR
        (("U3", "C0", "U8"), "more than 2 ATR"),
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

    async def clear() -> None:
        async with SessionLocal() as session:
            await session.execute(delete(ManualIdea))
            await session.execute(delete(ManualBrief))
            await session.execute(delete(ManualNews))
            await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == config.SETTINGS_KEY))
            await session.execute(delete(MarketCandle).where(MarketCandle.instrument_token.in_([INDEX, *TOKENS])))
            await session.commit()
        await request_redis(settings.redis_url).delete(worker.JOBS_KEY, worker.RESULTS_KEY, worker.HEARTBEAT_KEY)

    async def shares(session, settings, desk):  # noqa: ANN001, ARG001
        return SHARES

    async def no_top_up(settings):  # noqa: ANN001, ARG001
        return 0

    monkeypatch.setattr(universe, "shares", shares)
    monkeypatch.setattr(history, "top_up", no_top_up)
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
    await _beat(settings)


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


async def test_a_split_after_the_idea_does_not_look_like_a_stop(desk):
    day = TODAY - timedelta(days=3)
    async with SessionLocal() as session:
        session.add(
            ManualIdea(
                session_date=day,
                instrument_token=TOKENS[0],
                symbol="SHARE0",
                sector="Realty",
                list_name="BUY",
                status="PENDING",
                entry_type="MARKET",
                entry_price=Decimal(300),
                stop_price=Decimal(280),
                target_price=Decimal(360),
                valid_until=TODAY,
                detail={"quantity": 100, "holding_days": 10},
            )
        )
        await session.commit()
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


async def test_without_a_worker_or_todays_prices_nothing_is_sent(desk):
    await _ready(desk, last=TODAY - timedelta(days=1))
    redis = request_redis(desk.redis_url)
    await briefs.start(desk, "DAILY", needs_day=TODAY)
    await redis.delete(worker.HEARTBEAT_KEY)
    await briefs.start(desk, "DAILY")
    await _beat(desk, login=False)
    await briefs.start(desk, "DAILY")
    async with SessionLocal() as session:
        rows = (await session.scalars(select(ManualBrief).order_by(ManualBrief.started_at))).all()
        assert [row.status for row in rows] == ["FAILED"] * 3
        assert "are not stored yet" in rows[0].failure_detail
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


async def test_the_morning_check_marks_open_ideas_only(desk):
    await _ready(desk)
    await briefs.start(desk, "DAILY")
    await _reply(desk, await _job(desk), ok=True, output=_answer(ideas=[_idea("SHARE0")]))
    await briefs.start(desk, "MORNING")
    job = await _job(desk)
    verdicts = [{"symbol": name, "verdict": "DROP", "why": "News.", "sources": []} for name in ("SHARE0", "OTHER")]
    view = await _reply(desk, job, ok=True, output={"market": _answer()["market"], "ideas": verdicts})
    assert view["ideas"][0]["detail"]["morning"]["verdict"] == "DROP"
    assert view["ideas"][0]["status"] == "PENDING" and view["plan"]["kind"] == "DAILY"


async def test_the_schedule_keeps_quiet_when_off_closed_or_done(desk, monkeypatch):
    calls = []

    async def start(settings, kind, *, needs_day=None):  # noqa: ANN001, ARG001
        calls.append((kind, needs_day))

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
    assert calls == [("DAILY", TODAY)]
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


async def test_todays_candles_are_fetched_in_the_evening_only_where_missing(desk, monkeypatch):
    monkeypatch.undo()

    async def shares(session, settings, desk):  # noqa: ANN001, ARG001
        return SHARES

    asked = []

    async def backfill(tokens, start, end, *, access_token):  # noqa: ANN001
        asked.append((list(tokens), end, access_token))
        return SimpleNamespace(total_stored=len(tokens), failures={})

    monkeypatch.setattr(universe, "shares", shares)
    monkeypatch.setattr(history, "backfill_daily_range", backfill)
    evening = datetime.combine(date(2026, 12, 23), time(18, 30), tzinfo=MARKET_TIMEZONE)
    assert await history.top_up(desk, evening.replace(hour=17)) == 0 and asked == []
    await history.top_up(desk, evening)
    assert asked == [([INDEX], evening.date(), None)]  # no index candle: the exchange was closed
    await _store([_bar(evening.date(), 1, 1, 1, 1, token) for token in (INDEX, TOKENS[0])])
    await history.top_up(desk, evening)
    assert asked[-1] == (TOKENS[1:], evening.date(), None)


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
