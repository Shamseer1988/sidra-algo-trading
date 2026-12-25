"""The Manual Desk, Bundle 3: what the scorecard says, and what it may not flatter.

The claims that matter: ideas of one day are not counted as separate proof;
slippage costs something; and an idea that cannot finish does not stay open.
"""

from __future__ import annotations

# ruff: noqa: F811 - `desk` is a fixture imported from the paper tests and named as a parameter
from datetime import date, timedelta
from decimal import Decimal

from app.services.manual_desk import briefs, config, scorecard, tracking
from tests.test_manual_desk_lifecycle import fresh, idea, update
from tests.test_manual_desk_paper import (
    FRI,
    MON,
    SUN,
    TUE,
    at,
    bar,
    desk,  # noqa: F401 - the fixture
)

PLAN = ("MARKET", Decimal("100"), Decimal("92"), Decimal("120"), 100, FRI, 15)


def test_the_furthest_for_and_against_are_measured_in_r():
    outcome = tracking.replay(*PLAN, [bar(MON, 100, 112, 96, 104), bar(TUE, 104, 121, 102, 118)])
    assert (outcome.status, outcome.mfe, outcome.mae) == ("TARGET", Decimal("2.5"), Decimal("-0.5"))
    stopped = tracking.replay(*PLAN, [bar(MON, 100, 108, 99, 101), bar(TUE, 101, 130, 90, 95)])
    # The stop is taken to have come first, so the high of that day is not credited.
    assert (stopped.status, stopped.mfe, stopped.mae) == ("STOP", Decimal("1"), Decimal("-1"))


def test_slippage_makes_every_result_a_little_worse():
    days = [bar(MON, 100, 121, 99, 118)]
    plain = tracking.replay(*PLAN, days)
    slipped = tracking.replay(*PLAN, days, costs=tracking.DeskCosts(slippage_bps=Decimal("10")))
    # 0.1% of 10,000 bought and 12,000 sold is 22 rupees on 800 risked.
    assert plain.r - slipped.r == Decimal("0.0275")


def test_ideas_of_one_day_count_as_one_day_of_proof():
    results = [1.0, -1.0] * 10
    one_day = scorecard.stats(results, [SUN] * 20)
    assert one_day["range"] is None and one_day["count"] == 20
    days = [SUN + timedelta(days=n // 2) for n in range(20)]
    together = scorecard.stats([1.0, 1.0, -1.0, -1.0] * 5, days)["range"]
    apart = scorecard.stats([1.0, 1.0, -1.0, -1.0] * 5)["range"]
    assert together[1] > apart[1]  # a day that wins together says less than two that do


def test_wins_losses_and_profit_factor():
    found = scorecard.stats([2.0, -1.0, -1.0, 1.0])
    assert (found["win_rate"], found["average_win"], found["average_loss"], found["profit_factor"]) == (
        50.0,
        1.5,
        -1.0,
        1.5,
    )
    assert scorecard.stats([1.0])["profit_factor"] is None  # nothing lost yet


def test_a_change_in_how_ideas_are_chosen_starts_a_new_count():
    base = config.ManualDeskSettings()
    assert briefs.fingerprint(base) == briefs.fingerprint(config.ManualDeskSettings(capital=900_000))
    assert briefs.fingerprint(base) != briefs.fingerprint(config.ManualDeskSettings(candidates=50))


async def test_an_idea_that_never_finishes_is_unresolved(desk):
    """A share with no price since: it does not wait for ever."""
    given = date.today() - timedelta(days=100)
    stuck = await idea(session_date=given, created_at=at(date.today()), valid_until=date.today() + timedelta(days=5))
    await update()
    row = await fresh(stuck)
    assert row.status == "UNRESOLVED" and row.outcome_r is None
    assert [event["to"] for event in row.detail["history"]] == ["UNRESOLVED"]
