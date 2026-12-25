"""The Manual Desk, Bundle 2: what becomes of an idea, and what stops a fill.

The claims that matter: every change of an idea is kept; one idea buys once; a
weak market stops new purchases; and an official price never rewrites a trade.
"""

from __future__ import annotations

# ruff: noqa: F811 - `desk` is a fixture imported from the paper tests and named as a parameter
import asyncio
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.db.models import ManualBrief, ManualFill, ManualIdea, ManualOrder, ManualPosition, MarketCandle
from app.db.session import SessionLocal
from app.services.manual_desk import analysis, briefs, config, paper, rules, tickets, tracking
from app.services.trading_calendar import TradingCalendar
from tests.test_manual_desk_paper import (
    CALENDAR,
    FRI,
    MON,
    SUN,
    THU,
    TOKENS,
    TUE,
    WED,
    act,
    analysed,
    at,
    bar,
    configure,
    desk,  # noqa: F401 - the fixture
    look,
    only,
    past,
    place,
    play,
    store,
)

DESK = config.ManualDeskSettings()


async def idea(**changes) -> ManualIdea:  # noqa: ANN003
    value = {
        "session_date": SUN,
        "instrument_token": TOKENS[0],
        "symbol": "PAPER0",
        "sector": "Realty",
        "list_name": "BUY",
        "status": "PENDING",
        "entry_type": "MARKET",
        "entry_price": Decimal("100"),
        "stop_price": Decimal("92"),
        "target_price": Decimal("120"),
        "valid_until": FRI,
        "detail": {"quantity": 400, "capital": 500_000},
        "created_at": at(SUN, 18, 30),
    }
    async with SessionLocal() as session:
        row = ManualIdea(**{**value, **changes})
        session.add(row)
        await session.commit()
        return row


async def fresh(row: ManualIdea) -> ManualIdea:
    async with SessionLocal() as session:
        return await session.get(ManualIdea, row.id)


async def update() -> None:
    async with SessionLocal() as session:
        await tracking.update(session)
        await session.commit()


def no(reason: str = "SETUP", note: str = "") -> tickets.Rejection:
    return tickets.Rejection(reason=reason, note=note)


# --- rejecting ---------------------------------------------------------------------------


async def test_a_rejected_idea_keeps_its_reason_and_is_still_followed(desk):
    await past()
    row = await idea()
    with pytest.raises(tickets.DeskError, match="10 characters"):
        await act(tickets.reject, row.id, no("OTHER", "no"), None, at(SUN))
    await act(tickets.reject, row.id, no("SECTOR", "Enough realty."), None, at(SUN))
    row = await fresh(row)
    assert row.status == "REJECTED" and row.detail["rejected"]["label"] == "Enough in this sector"
    assert [(e["from"], e["to"]) for e in row.detail["history"]] == [("PENDING", "REJECTED")]
    assert "You rejected" in " ".join((await look(idea_id=row.id))["blocks"])
    await store(bar(MON, 100, 121, 99, 118))
    await update()
    row = await fresh(row)
    assert (row.status, row.detail["outcome"]["status"], row.outcome_r > 0) == ("REJECTED", "TARGET", True)
    assert tracking.replayed(row) == "TARGET"
    with pytest.raises(tickets.DeskError, match="still waiting"):
        await act(tickets.reject, row.id, no(), None, at(MON))


async def test_an_idea_with_an_order_cannot_be_rejected(desk):
    await past()
    row = await idea()
    await place(idea_id=row.id)
    with pytest.raises(tickets.DeskError, match="Cancel it first"):
        await act(tickets.reject, row.id, no(), None, at(SUN))


# --- one purchase, and what was changed --------------------------------------------------


async def test_one_idea_buys_once_even_when_approved_twice_at_the_same_moment(desk):
    await past()
    row = await idea()
    results = await asyncio.gather(place(idea_id=row.id), place(idea_id=row.id), return_exceptions=True)
    assert sum(isinstance(result, tickets.DeskError) for result in results) == 1
    assert "already has an order" in " ".join((await look(idea_id=row.id))["blocks"])
    async with SessionLocal() as session:
        assert len((await session.scalars(select(ManualOrder))).all()) == 1


async def test_a_ticket_on_the_plans_own_numbers_is_not_marked_edited(desk):
    await past()
    row = await idea()
    await place(idea_id=row.id)
    assert (await fresh(row)).detail["ticket"]["edited"] is False


async def test_a_changed_ticket_is_marked_on_the_idea_the_order_and_the_holding(desk):
    await past()
    row = await idea()
    found = await look(idea_id=row.id, quantity=300, stop="94")
    assert found["edited"] == ["stop", "quantity"] and "Edited from AI plan" in " ".join(found["warnings"])
    await place(idea_id=row.id, quantity=300, stop="94")
    assert (await fresh(row)).detail["ticket"]["changes"] == ["stop", "quantity"]
    assert (await act(tickets.view))["orders"][0]["edited"] is True
    await play(MON, bar(MON, 100, 104, 98, 103))
    assert (await only(ManualPosition)).detail["edited"] is True
    assert (await act(tickets.view))["holdings"][0]["edited"] is True


# --- the market --------------------------------------------------------------------------


def _market(stance: str, breadth: int = 60, broken: bool = False, close: float = 110) -> dict:
    nifty = {"close": close, "below_20d_low": broken, "levels": {"S50": 100}}
    return {"stance": stance, "percent_above": {"50_day": breadth}, "nifty": nifty}


@pytest.mark.parametrize(
    ("market", "kind", "multiplier"),
    [
        (_market("STRONG"), "STRONG", 1.0),
        (_market("RANGE"), "RANGE", 0.67),
        (_market("RANGE", breadth=39), "NARROW", 0.33),
        (_market("WEAK"), "WEAK", 0.0),
        (_market("RANGE", broken=True, close=99), "BREAKDOWN", 0.0),
        (_market("RANGE", broken=True, close=101), "RANGE", 0.67),  # above its average
        (None, "WEAK", 0.0),
    ],
)
def test_the_market_sets_the_risk_a_new_trade_may_carry(market, kind, multiplier):
    assert rules.regime(market) == kind
    assert rules.risk_multiplier(DESK, kind) == multiplier


def test_the_risk_taken_may_not_rise_as_the_market_weakens():
    with pytest.raises(ValueError, match="must not rise"):
        config.ManualDeskSettings(risk_multiplier_range=0.5, risk_multiplier_narrow=0.8)


def test_the_size_follows_the_market():
    entry, stop = Decimal("100"), Decimal("92")
    assert analysis.quantity(DESK, entry, stop, 100) == 468
    assert analysis.quantity(DESK, entry, stop, 100, 0.33) == 154


async def test_a_weak_market_stops_the_ticket_and_the_waiting_order(desk):
    await past()
    await place()
    await analysed(SUN, hour=20, stance="WEAK")
    found = await look(at(SUN, 20))
    assert "No new purchase: a weak market." in found["blocks"] and found["suggested"] == 0
    await play(MON, bar(MON, 100, 104, 98, 103))
    order = await only(ManualOrder)
    assert order.status == "HELD" and "weak market" in order.reason


async def test_a_reading_older_than_three_sessions_counts_as_weak(desk):
    async with SessionLocal() as session:
        kind, regime, note = await paper.stance(session, WED, CALENDAR)
        assert (kind, note) == ("STRONG", None)
        kind, regime, note = await paper.stance(session, THU, CALENDAR)
        assert (kind, regime) == ("WEAK", "WEAK") and "3 trading days" in note


async def test_the_months_loss_stop_cancels_a_waiting_order_before_its_price_comes(desk):
    await past()
    await past(TOKENS[3])
    await place(quantity=400)
    await play(MON, bar(MON, 100, 104, 98, 103), bar(MON, 100, 101, 99, 100, TOKENS[3]))
    await place(at(MON), symbol="PAPER3", order_type="TRIGGER", price="106", stop="98", target="130", quantity=50)
    await configure(monthly_loss_stop_percent=0.5)
    await play(TUE, bar(TUE, 90, 91, 85, 88), bar(TUE, 100, 101, 99, 100, TOKENS[3]))  # the loss
    await play(WED, bar(WED, 88, 90, 86, 89), bar(WED, 100, 101, 99, 100, TOKENS[3]))
    async with SessionLocal() as session:
        order = await session.scalar(select(ManualOrder).where(ManualOrder.symbol == "PAPER3"))
    assert order.status == "CANCELLED" and "loss stop" in order.reason


def test_a_gap_that_leaves_too_little_to_gain_is_not_bought():
    days = [bar(MON, 112, 121, 111, 115)]
    plan = ("MARKET", Decimal("100"), Decimal("92"), Decimal("120"), 100, FRI, 15)
    assert "under 1.2 times" in tracking.replay(*plan, days).reason
    assert tracking.replay(*plan, [bar(MON, 101, 121, 99, 115)]).status == "TARGET"


# --- the record ----------------------------------------------------------------------------


def test_an_idea_lasts_five_trading_days_not_five_weekdays():
    calendar = TradingCalendar(confirmed_years={2026}, holiday_labels={TUE: "Holiday"})
    assert tracking.valid_until(SUN, calendar) == SUN + timedelta(days=8)
    assert tracking.valid_until(SUN) == FRI
    unknown = TradingCalendar(confirmed_years=set(), holiday_labels={})
    assert tracking.valid_until(date(2028, 1, 2), unknown) == date(2028, 1, 7)


async def test_a_change_made_by_the_prices_is_kept(desk):
    await past()
    row = await idea()
    await store(bar(MON, 100, 104, 98, 103))
    await update()
    await store(bar(TUE, 100, 104, 90, 91))
    await update()
    history_ = (await fresh(row)).detail["history"]
    assert [(e["from"], e["to"], e["by"]) for e in history_] == [
        ("PENDING", "ACTIVE", "prices"),
        ("ACTIVE", "STOP", "prices"),
    ]


async def test_a_new_plan_ends_the_old_watch_list_and_says_what_it_revises(desk):
    old = await idea(list_name="WATCH", status="WATCHING", brief_id=None)
    async with SessionLocal() as session:
        brief = ManualBrief(kind="DAILY", session_date=MON, attempt=int(uuid4().int % 30_000), facts={})
        session.add(brief)
        await session.flush()
        share = {"token": TOKENS[0], "symbol": "PAPER0", "sector": "Realty", "close": 100, "atr": 4}
        pick = analysis.Pick(
            symbol="PAPER0",
            entry_level="C0",
            stop_level="D2",
            target_level="U6",
            why="A base.",
            wait_for="A close above it.",
            setup_type="BREAKOUT_20D",
        )
        found = analysis.Checked({**share, "chosen_for": []}, pick, None)
        await briefs._store_ideas(session, CALENDAR, brief, [], [found], DESK)
        await session.commit()
    ended = await fresh(old)
    assert ended.status == "EXPIRED" and ended.entry_price == 100  # the old prices stay as they were
    async with SessionLocal() as session:
        new = await session.scalar(select(ManualIdea).where(ManualIdea.status == "WATCHING"))
    assert new.detail["revises"] == str(old.id) and new.detail["history"][0]["to"] == "WATCHING"


# --- the official candles --------------------------------------------------------------------


async def test_a_fill_the_official_candle_disowns_is_noted_and_not_rewritten(desk):
    await past()
    await place()
    await play(MON, bar(MON, 100, 104, 98, 103))
    async with SessionLocal() as session:
        assert await paper.reconcile(session, MON) == []
        stored = await session.scalar(
            select(MarketCandle).where(MarketCandle.instrument_token == TOKENS[0], MarketCandle.session_date == MON)
        )
        stored.open, stored.low = Decimal("101"), Decimal("100.8")
        await session.commit()
    async with SessionLocal() as session:
        said = await paper.reconcile(session, MON)
        await session.commit()
    assert len(said) == 1 and "official" in said[0]
    async with SessionLocal() as session:
        assert await paper.reconcile(session, MON) == []  # said once
        assert (await session.scalars(select(ManualFill))).one().price == 100
    held = (await act(tickets.view))["holdings"][0]
    assert held["advice"]["action"] == "REVIEW"


async def test_stored_facts_replay_to_the_same_plan(desk):
    """What a brief kept is enough to work its ideas out again, market and all."""
    levels = {"C0": 100, "D2": 92, "U6": 120}
    share = {"token": TOKENS[0], "symbol": "PAPER0", "sector": "Realty", "close": 100, "atr": 4}
    facts = {
        "market": _market("RANGE"),
        "shares": [{**share, "levels": levels, "turnover_crore": 100, "chosen_for": []}],
    }
    async with SessionLocal() as session:
        brief = ManualBrief(kind="DAILY", session_date=MON, attempt=int(uuid4().int % 30_000), facts=facts)
        session.add(brief)
        await session.commit()
        stored = (await session.get(ManualBrief, brief.id, populate_existing=True)).facts
    answer = analysis.DailyAnswer.model_validate(
        {
            "market": {"stance": "RANGE", "view": "Sideways.", "global_cues": "Quiet.", "sources": []},
            "ideas": [
                {
                    "symbol": "PAPER0",
                    "entry_level": "C0",
                    "stop_level": "D2",
                    "target_level": "U6",
                    "why": "A base.",
                    "wait_for": "A close above it.",
                    "setup_type": "BREAKOUT_20D",
                    "risks": "A market fall.",
                    "confidence": "MEDIUM",
                    "holding_days": 10,
                    "news_ids": [],
                    "sources": [],
                }
            ],
            "watch": [],
            "weak": [],
            "removed": [],
            "why_so_few": "One only.",
        }
    )
    first, again = (analysis.check(answer, "DAILY", stored, DESK)[0][0] for _ in range(2))
    assert first.plan == again.plan and first.plan.quantity == 314  # 0.67 of the usual risk
    assert any("0.67 of the usual risk" in note for note in first.notes)
