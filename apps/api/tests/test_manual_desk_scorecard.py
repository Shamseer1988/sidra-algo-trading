"""The Manual Desk, Phase 4: the scorecard, the Telegram messages and the fundamentals file.

The claims that matter: every idea is counted whether taken or not and beside a fair
yardstick; a new model or prompt starts a new count; a message carries none of the
AI's words and its failure stops nothing; and a bad file changes nothing.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.api.routes import manual_desk as routes
from app.core.config import get_settings
from app.db.models import (
    ApplicationSetting,
    ManualBrief,
    ManualFill,
    ManualIdea,
    ManualNews,
    ManualOrder,
    ManualPosition,
    MarketCandle,
)
from app.db.session import SessionLocal
from app.services import telegram, telegram_config
from app.services.manual_desk import analysis, config, facts, fundamentals, notify, paper, scorecard, tracking, universe
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from tests import manual_desk_ready as ready
from tests.test_manual_desk_paper import analysed

INDEX = "NSE_INDEX|Manual Score"

TOKENS = [f"NSE_EQ|INE000MANSC{n}" for n in range(4)]
SHARES = [universe.Share(token, f"SCORE{n}", f"Score {n}", "Realty") for n, token in enumerate(TOKENS)]
SUN = date(2026, 12, 6)
MON, TUE, WED = (SUN + timedelta(days=n) for n in (1, 2, 3))
ADMIN = SimpleNamespace(id=None)


def at(day: date, hour: int = 19) -> datetime:
    return datetime.combine(day, time(hour, 15), tzinfo=MARKET_TIMEZONE)


def bar(day: date, open_: float, high: float, low: float, close: float, token: str) -> CompletedCandle:
    prices = [Decimal(str(value)) for value in (open_, high, low, close)]
    return CompletedCandle(token, 86400, at(day, 9), at(day, 15), *prices, volume=2_000_000, tick_count=1)


@pytest.fixture
async def desk(monkeypatch):
    settings = get_settings().model_copy(update={"upstox_nifty_benchmark_key": INDEX})

    async def clear() -> None:
        async with SessionLocal() as session:
            for model in (ManualFill, ManualOrder, ManualPosition, ManualIdea, ManualBrief, ManualNews):
                await session.execute(delete(model))
            await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == config.SETTINGS_KEY))
            await session.execute(delete(MarketCandle).where(MarketCandle.instrument_token.in_([INDEX, *TOKENS])))
            await session.commit()

    async def shares(session, settings, desk):  # noqa: ANN001, ARG001
        return SHARES

    monkeypatch.setattr(universe, "shares", shares)
    await clear()
    yield settings
    await clear()


async def store(*bars: CompletedCandle) -> None:
    names = ("instrument_token", "timeframe_seconds", "session_date", "opened_at", "closed_at")
    names += ("open", "high", "low", "close", "volume", "tick_count")
    async with SessionLocal() as session:
        session.add_all(MarketCandle(**{name: getattr(row, name) for name in names}) for row in bars)
        await session.commit()


def offered(n: int, close: float = 100, atr: float = 4, why: str = "news") -> dict:
    return {"symbol": f"SCORE{n}", "token": TOKENS[n], "close": close, "atr": atr, "chosen_for": [why]}


async def give(*shares: dict, prompt: str = "p1", kind: str = "MARKET", **changes):  # noqa: ANN003, ANN201
    """One brief of Sunday evening with one idea in SCORE0: 100, stop 92, target 116."""
    async with SessionLocal() as session:
        attempt = len((await session.scalars(select(ManualBrief))).all()) + 1
        brief = ManualBrief(
            kind="DAILY",
            session_date=SUN,
            attempt=attempt,
            status="DONE",
            model="claude-sonnet-5-6",
            prompt_version=prompt,
            facts={"shares": list(shares)},
        )
        session.add(brief)
        await session.flush()
        values = {
            "brief_id": brief.id,
            "session_date": SUN,
            "instrument_token": TOKENS[0],
            "symbol": "SCORE0",
            "sector": "Realty",
            "list_name": "BUY",
            "status": "PENDING",
            "entry_type": kind,
            "entry_price": Decimal("100"),
            "stop_price": Decimal("92"),
            "target_price": Decimal("116"),
            "valid_until": SUN + timedelta(days=5),
            "created_at": at(SUN),
            "detail": {"close": 100, "atr": 4, "quantity": 100, "holding_days": 10, "confidence": "HIGH"},
        }
        idea = ManualIdea(**{**values, **changes})
        session.add(idea)
        await session.commit()
        return idea.id


async def measure(settings) -> dict:  # noqa: ANN001
    async with SessionLocal() as session:
        await tracking.update(session)
        await scorecard.update(session, settings)
        await session.commit()
        return await scorecard.view(session)


# --- the scorecard -----------------------------------------------------------------------


def _model_idea(**changes) -> ManualIdea:  # noqa: ANN003
    prices = {"entry_price": Decimal("104"), "stop_price": Decimal("96"), "target_price": Decimal("120")}
    detail = {"close": 100, "atr": 4, "quantity": 100}
    return ManualIdea(**{**prices, "detail": detail, **changes})


def test_the_same_plan_is_moved_by_the_other_shares_own_atr():
    # Entry 1 ATR above the close, stop 1 below it, target 5 above it.
    plan = scorecard.same_plan(_model_idea(), {"close": 500, "atr": 10})
    assert plan == {"entry": 510, "stop": 490, "target": 550, "quantity": 40}  # Rs 800 of risk over Rs 20
    assert scorecard.same_plan(_model_idea(), {"close": 5, "atr": 6}) is None  # the stop would be below zero
    assert scorecard.same_plan(_model_idea(), {"close": 5, "atr": 0}) is None


def test_no_range_is_claimed_from_a_few_results():
    assert scorecard.stats([])["average"] is None
    few = scorecard.stats([1, -1, 3])
    assert (few["count"], few["won"], few["average"], few["best"], few["worst"]) == (3, 2, 1, 3, -1)
    assert few["range"] is None
    low, high = scorecard.stats([1.0, -1.0] * 10)["range"]
    assert low == pytest.approx(-high) and 0.4 < high < 0.5


async def test_an_idea_is_measured_beside_the_other_shares_and_nifty(desk):
    await give(offered(0), offered(1), offered(2), offered(3, why="weak"))
    await store(
        *[bar(MON, 100, 101, 99, 100, token) for token in TOKENS],
        bar(TUE, 100, 117, 100, 116, TOKENS[0]),  # the idea: target
        bar(TUE, 100, 101, 91, 95, TOKENS[1]),  # stop
        bar(TUE, 100, 101, 99, 100, TOKENS[2]),  # still open
        bar(TUE, 100, 117, 99, 116, TOKENS[3]),  # shown only as weak: not a yardstick
        bar(MON, 200, 201, 199, 200, INDEX),
        bar(TUE, 200, 203, 199, 202, INDEX),
    )
    version = (await measure(desk))["versions"][0]
    assert version["results"]["count"] == 1 and 1.8 < version["results"]["average"] < 2
    assert version["against"]["others"]["count"] == 0  # one of the other shares has not ended
    nifty = version["against"]["nifty"]
    assert nifty["yardstick"] == 1 and 15 < nifty["ideas"] < 16  # 16% less charges
    await store(bar(WED, 100, 101, 91, 95, TOKENS[2]))
    version = (await measure(desk))["versions"][0]
    others = version["against"]["others"]
    assert others["count"] == 1 and -1.2 < others["yardstick"] < -1 < others["ideas"]
    async with SessionLocal() as session:
        yardstick = (await session.scalars(select(ManualIdea))).one().detail["yardstick"]
        assert (yardstick["shares"], yardstick["closed"], yardstick["done"]) == (2, 2, True)
        assert await scorecard.update(session, desk) == 0  # finished: never worked out again


async def test_a_missing_index_candle_is_waited_for(desk):
    await give(offered(0), offered(1))
    await store(*[bar(MON, 100, 117, 99, 116, token) for token in TOKENS[:2]])
    assert (await measure(desk))["versions"][0]["against"]["nifty"]["count"] == 0
    await store(bar(MON, 200, 201, 199, 200, INDEX))
    version = (await measure(desk))["versions"][0]
    assert version["against"]["nifty"]["count"] == version["against"]["others"]["count"] == 1


async def test_taken_or_not_every_idea_counts_and_a_new_prompt_starts_again(desk):
    taken = await give()
    await give(prompt="p2", instrument_token=TOKENS[1], symbol="SCORE1")
    await give(prompt="p2", status="REFUSED")
    await store(
        bar(MON, 100, 101, 91, 95, TOKENS[0]),
        bar(MON, 100, 117, 99, 116, TOKENS[1]),
    )
    common = {
        "source": "PAPER",
        "status": "CLOSED",
        "instrument_token": TOKENS[0],
        "symbol": "SCORE0",
        "sector": "Realty",
        "initial_quantity": 10,
        "open_quantity": 0,
        "entry_date": MON,
        "entry_price": Decimal("100"),
        "initial_stop": Decimal("92"),
        "charges": Decimal("8"),
    }
    async with SessionLocal() as session:
        session.add(ManualPosition(**common, idea_id=taken, realized_pnl=Decimal("-80")))
        session.add(ManualPosition(**common, realized_pnl=Decimal("168")))
        session.add(ManualPosition(**{**common, "source": "OWN"}, realized_pnl=Decimal("999")))
        await session.commit()
    found = await measure(desk)
    assert {v["prompt"]: v["results"]["count"] for v in found["versions"]} == {"p1": 1, "p2": 1}
    assert found["refused"] == 1 and not any(v["progress"]["ready"] for v in found["versions"])
    groups = found["groups"]
    assert (groups["ai"]["count"], groups["taken"]["count"], groups["left"]["count"]) == (2, 1, 1)
    assert groups["taken"]["average"] < 0 < groups["left"]["average"]
    assert (groups["your_ai_trades"]["average"], groups["your_ai_trades"]["rupees"]) == (-1.1, -88)
    # A share held at a broker is no trade of this desk.
    assert (groups["your_own_trades"]["count"], groups["your_own_trades"]["average"]) == (1, 2)


async def test_the_scorecard_says_where_the_results_come_from(desk):
    detail = {"close": 100, "atr": 4, "quantity": 100, "holding_days": 10, "setup_type": "BREAKOUT_20D"}
    said = [{"day": MON.isoformat(), "verdict": "WAIT"}]
    taken = await give(detail={**detail, "morning_history": said})
    await give(instrument_token=TOKENS[1], symbol="SCORE1", sector="IT", detail=detail)
    await give(instrument_token=TOKENS[2], symbol="SCORE2", detail=detail)
    await store(
        bar(MON, 100, 101, 91, 95, TOKENS[0]),  # stop
        bar(MON, 100, 117, 99, 116, TOKENS[1]),  # target
        bar(MON, 100, 104, 98, 103, TOKENS[2]),  # still open
    )
    async with SessionLocal() as session:
        session.add(
            ManualPosition(
                source="PAPER",
                status="CLOSED",
                idea_id=taken,
                instrument_token=TOKENS[0],
                symbol="SCORE0",
                sector="Realty",
                initial_quantity=10,
                open_quantity=0,
                entry_date=MON,
                entry_price=Decimal("101"),
                initial_stop=Decimal("92"),
                charges=Decimal("8"),
                realized_pnl=Decimal("-90"),
            )
        )
        await session.commit()
    found = await measure(desk)
    version = found["versions"][0]
    assert (version["results"]["count"], version["results"]["win_rate"]) == (2, 50.0)
    assert version["max_drawdown"] >= 0 and version["curve"][-1]["day"] == MON.isoformat()
    assert version["excursion"]["count"] == 2
    assert version["open"]["count"] == 1 and version["open"]["average"] > 0
    assert [(w["ideas"], w["finished"], w["open"]) for w in version["cohorts"]] == [(3, 2, 1)]
    by = {name: {row["name"]: row["count"] for row in rows} for name, rows in version["breakdowns"].items()}
    assert by == {
        "setup": {"BREAKOUT_20D": 2},
        "sector": {"IT": 1, "Realty": 1},
        "regime": {"NONE": 2},
        "morning": {"NONE": 1, "WAIT": 1},
    }
    assert (found["drift"]["count"], found["drift"]["entry_bps"]) == (1, 100.0)


async def test_an_idea_made_from_old_prices_is_left_out(desk):
    outcome = {"reason": tracking.OLD_PRICES}
    await give(status="EXPIRED", detail={"close": 100, "atr": 4, "quantity": 1, "outcome": outcome})
    found = await measure(desk)
    assert (found["versions"], found["not_counted"], found["since"]) == ([], 1, None)


# --- the messages ------------------------------------------------------------------------


@pytest.fixture
def sent(monkeypatch):
    texts = []

    class Service:
        def __init__(self, settings):  # noqa: ANN001
            pass

        async def send_message(self, text, **options):  # noqa: ANN001, ANN003
            assert options == {"parse_mode": None}
            if texts == ["broken"]:
                raise telegram.TelegramError("no network")
            texts.append(text)

    async def configured(settings):  # noqa: ANN001, ARG001
        return SimpleNamespace(telegram_is_configured=True)

    monkeypatch.setattr(telegram, "TelegramNotificationService", Service)
    monkeypatch.setattr(telegram_config, "configured_settings", configured)
    return texts


async def test_messages_can_be_switched_off_and_a_failure_is_only_logged(desk, sent):
    assert await notify.send(desk, "one") is True
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=config.SETTINGS_KEY, value={"telegram": False}))
        await session.commit()
    assert await notify.send(desk, "two") is False and sent == ["one"]
    async with SessionLocal() as session:
        (await session.get(ApplicationSetting, config.SETTINGS_KEY)).value = {"telegram": True}
        await session.commit()
    sent[:] = ["broken"]
    assert await notify.send(desk, "three") is False


def test_the_plan_message_has_the_prices_and_none_of_the_ais_words():
    brief = ManualBrief(kind="DAILY", session_date=SUN, facts={"market": {"stance": "RANGE"}})
    detail = {"why": "see evil.example.com", "wait_for": "evil.example.com"}
    buy = _model_idea(symbol="AAA", list_name="BUY", status="PENDING", entry_type="TRIGGER", detail=detail)
    refused = _model_idea(symbol="BBB", list_name="BUY", status="REFUSED", entry_type="LIMIT", detail=detail)
    watch = _model_idea(symbol="CCC", list_name="WATCH", status="WATCHING", entry_type="LIMIT", detail=detail)
    text = notify.plan_text(brief, [buy, refused, watch])
    assert "AAA: buy if it rises to 104.00, stop 96.00, target 120.00" in text
    assert "sideways" in text and "BBB" not in text and "evil" not in text
    assert "Refused by the desk's rules: 1" in text and "Being watched: 1" in text
    assert "Nothing to buy." in notify.plan_text(brief, [refused])


def test_the_morning_message_is_sent_only_for_a_warning():
    brief = ManualBrief(kind="MORNING", session_date=MON)

    def idea(symbol: str, verdict: str, day: date = MON) -> ManualIdea:
        morning = {"day": day.isoformat(), "verdict": verdict, "why": "evil.example.com"}
        return ManualIdea(symbol=symbol, detail={"morning": morning})

    assert notify.morning_text(brief, [idea("AAA", "KEEP"), idea("BBB", "DROP", SUN)]) is None
    text = notify.morning_text(brief, [idea("AAA", "DROP"), idea("BBB", "CAUTION")])
    assert "Drop: AAA" in text and "Caution: BBB" in text and "evil" not in text


async def test_paper_trades_are_told_once_each(desk):
    async with SessionLocal() as session:
        session.add(
            ManualOrder(
                instrument_token=TOKENS[0],
                symbol="SCORE0",
                side="BUY",
                purpose="ENTRY",
                order_type="MARKET",
                quantity=10,
                stop_price=Decimal("92"),
                target_price=Decimal("150"),
                submitted_at=at(SUN),
                expires_on=SUN + timedelta(days=5),
            )
        )
        await session.commit()
    friday = SUN - timedelta(days=2)
    await store(*[bar(friday - timedelta(days=n), 100, 102, 98, 100, TOKENS[0]) for n in range(90)])

    ready_for: set[date] = set()

    async def play(day: date, *bars: CompletedCandle) -> list[str]:
        await store(*bars)
        if day not in ready_for:
            ready_for.add(day)
            await analysed(day - timedelta(days=1))
            await ready.session_ready(day, ["SCORE0"])
        async with SessionLocal() as session:
            events = await paper.play(session, day)
            await session.commit()
            return events

    assert await play(MON, bar(MON, 100, 102, 99, 101, TOKENS[0])) == ["Bought 10 SCORE0 at 100.00, 07 Dec"]
    assert await play(MON) == []
    advice = await play(TUE, bar(TUE, 101, 118, 100, 117, TOKENS[0]))
    assert len(advice) == 1 and advice[0].startswith("SCORE0: consider booking half.")
    assert await play(TUE) == []
    sold = await play(WED, bar(WED, 100, 101, 90, 91, TOKENS[0]))
    assert len(sold) == 1 and sold[0].startswith("Sold 10 SCORE0 at 92.00, 09 Dec (stop loss): -Rs ")
    assert await play(WED) == []


# --- the fundamentals file ---------------------------------------------------------------

FILE = (
    "\ufeffName,NSE Code,Return on equity,Debt to equity,Pledged percentage,Remarks\n"
    'One,SCORE0,"1,2.5",0.4,35%,fine\nTwo,score1,n/a,-4,0,\nOther,NOTMINE,10,1,0,\n'
)


def test_a_file_is_read_by_its_column_names():
    found, report = fundamentals.parse(FILE, SHARES)
    assert found == {
        TOKENS[0]: {"roe_percent": 12.5, "debt_to_equity": 0.4, "pledged_percent": 35},
        TOKENS[1]: {"pledged_percent": 0},
    }
    assert (report["not_in_list"], report["unreadable"]) == (1, 2)
    assert report["ignored_columns"] == ["Name", "Remarks"]
    by_isin, _ = fundamentals.parse("ISIN,ROE %\nINE000MANSC2,9\n", SHARES)
    assert by_isin == {TOKENS[2]: {"roe_percent": 9}}


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("\n", "empty"),
        ("Company,ROE %\nA,1\n", "names the share"),
        ("Symbol,Colour\nSCORE0,red\n", "No column was recognised"),
        ("Symbol,ROE %,Return on equity\nSCORE0,1,2\n", "same thing"),
        ("Symbol,ROE %\nSCORE0,1\nSCORE0,2\n", "twice"),
        ("Symbol,ROE %\nNOTMINE,1\n", "No row"),
        ("Symbol,ROE %\nSCORE0,inf\n", "No row"),
        ('Symbol,ROE %\n"SCORE0,1\n', "not a readable CSV"),
    ],
)
def test_a_file_that_cannot_be_used_says_why(text, words):
    with pytest.raises(fundamentals.FundamentalsError, match=words):
        fundamentals.parse(text, SHARES)


async def test_a_bad_upload_keeps_the_last_good_file(desk):
    async with SessionLocal() as session:
        said = await routes.upload_fundamentals(
            routes.FundamentalsFile(filename="a.csv", text=FILE), session, desk, ADMIN
        )
        assert said["detail"] == "Figures saved for 2 of 4 shares."
        with pytest.raises(HTTPException) as refused:
            await routes.upload_fundamentals(routes.FundamentalsFile(filename="b.csv", text="x"), session, desk, ADMIN)
        assert refused.value.status_code == 409
        view = await routes.fundamentals_state(session, desk, ADMIN)
        assert (view["state"], view["covered"], view["listed"]) == ("GOOD", 2, 4)
        assert view["missing"] == ["SCORE2", "SCORE3"] and view["file"] == "Uploaded a.csv"


@pytest.mark.parametrize(("age", "used", "warned"), [(10, True, False), (60, True, True), (250, False, True)])
async def test_an_old_file_warns_and_a_very_old_one_is_not_used(desk, age, used, warned):
    today = date(2026, 12, 24)
    async with SessionLocal() as session:
        session.add(
            ManualNews(
                kind=fundamentals.KIND,
                external_id="old",
                day=today - timedelta(days=age),
                headline="x",
                detail={"shares": {TOKENS[0]: {"pe": 20}}},
            )
        )
        await session.commit()
        day, figures, warning = await fundamentals.latest(session, today)
    assert (day is not None, bool(figures), warning is not None) == (used, used, warned)


def test_many_pledged_shares_are_noted_not_refused():
    share = {
        **offered(0),
        "sector": "Realty",
        "turnover_crore": 50.0,
        "results_on": None,
        "levels": {"C0": 100, "D2": 92, "U6": 124},
        "fundamentals": {"pledged_percent": 35.0},
    }
    levels = {"setup_type": "BREAKOUT_20D", "entry_level": "C0", "stop_level": "D2", "target_level": "U6"}
    pick = analysis.Pick(symbol="SCORE0", why="x", wait_for="y", **levels)
    found = analysis.check_pick(pick, share, config.ManualDeskSettings())
    assert found.refused == [] and "35% of the promoters' shares are pledged." in found.notes
    calm = analysis.check_pick(pick, {**share, "fundamentals": None}, config.ManualDeskSettings())
    assert not any("pledged" in note for note in calm.notes)
    assert facts.LEVEL_LEGEND.keys() >= set(share["levels"])
