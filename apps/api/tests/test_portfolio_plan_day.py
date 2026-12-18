"""The monthly desk's plan day (18 Dec 2026): the first trading day on or after ``plan_from_day``."""

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.services import portfolio_live as pl

CAP = Decimal("500000")


class Calendar:
    """Weekdays trade, except the listed holidays."""

    def __init__(self, *holidays: date) -> None:
        self.holidays = set(holidays)

    def session_for(self, day: date):  # noqa: ANN201
        return object() if day.weekday() < 5 and day not in self.holidays else None


def test_from_day_one_is_the_first_trading_day_of_the_month_as_before():
    assert pl.first_trading_day(Calendar(), date(2027, 1, 20)) == date(2027, 1, 1)
    assert pl.first_trading_day(Calendar(), date(2027, 1, 20), 1) == date(2027, 1, 1)


def test_the_tenth_on_a_sunday_moves_to_monday():
    # 10 January 2027 is a Sunday.
    assert pl.first_trading_day(Calendar(), date(2027, 1, 11), 10) == date(2027, 1, 11)


def test_nothing_is_due_before_the_plan_day():
    assert pl.first_trading_day(Calendar(), date(2027, 1, 8), 10) is None
    book = pl.new_book(CAP, date(2026, 12, 28))
    for day in (date(2027, 1, 1), date(2027, 1, 4), date(2027, 1, 8)):
        assert not pl.month_due(book, Calendar(), day, 10)
    assert pl.month_due(book, Calendar(), date(2027, 1, 11), 10)


def test_a_holiday_on_the_plan_day_moves_it_to_the_next_session():
    # Wednesday 10 March 2027, made a holiday here.
    cal = Calendar(date(2027, 3, 10))
    assert pl.first_trading_day(cal, date(2027, 3, 12), 10) == date(2027, 3, 11)


def test_the_month_stays_due_on_later_days_until_done_or_out_of_attempts():
    book = pl.new_book(CAP, date(2026, 12, 28))
    assert pl.month_due(book, Calendar(), date(2027, 1, 13), 10)
    book["months"]["2027-01"] = {"attempts": 1, "done": "FILLED"}
    assert not pl.month_due(book, Calendar(), date(2027, 1, 14), 10)
    book["months"]["2027-02"] = {"attempts": pl.MAX_ATTEMPTS}
    assert not pl.month_due(book, Calendar(), date(2027, 2, 16), 10)


def test_a_desk_switched_on_before_the_plan_day_plans_that_month():
    # On 5 January, after the 1st but before the 11th: January still counts.
    book = pl.new_book(CAP, date(2027, 1, 5))
    assert pl.month_due(book, Calendar(), date(2027, 1, 11), 10)
    # Switched on after the plan day: it starts with February.
    late = pl.new_book(CAP, date(2027, 1, 12))
    assert not pl.month_due(late, Calendar(), date(2027, 1, 13), 10)
    assert pl.month_due(late, Calendar(), date(2027, 2, 10), 10)


def test_across_the_year_end():
    book = pl.new_book(CAP, date(2026, 12, 1))
    book["months"]["2026-12"] = {"attempts": 1, "done": "FILLED"}
    assert not pl.month_due(book, Calendar(), date(2026, 12, 31), 10)
    assert not pl.month_due(book, Calendar(), date(2027, 1, 1), 10)
    assert pl.month_due(book, Calendar(), date(2027, 1, 11), 10)


def test_the_setting_defaults_to_one_and_is_bounded():
    assert pl.PortfolioLiveSettings().plan_from_day == 1
    assert pl.PortfolioLiveSettings(plan_from_day=10).plan_from_day == 10
    for bad in (0, 21, 31):
        with pytest.raises(ValidationError):
            pl.PortfolioLiveSettings(plan_from_day=bad)


def test_settings_saved_before_the_field_existed_still_load():
    old = {"enabled": True, "variant": "V1_MOM20", "capital": 500000, "mode": "MANUAL", "broker": "ZERODHA"}
    assert pl.PortfolioLiveSettings.model_validate(old).plan_from_day == 1
