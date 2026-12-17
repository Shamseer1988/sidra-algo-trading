from datetime import date, datetime

from redis.asyncio import Redis

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services import today_checks
from app.services.today_checks import Facts, evaluate
from app.services.trading_calendar import MARKET_TIMEZONE


def facts(hour: int = 10, minute: int = 0, **changes) -> Facts:
    values = {
        "now": datetime(2026, 12, 18, hour, minute, tzinfo=MARKET_TIMEZONE),
        "trading_day": True,
        "day_reason": "",
        "previous_session": date(2026, 12, 17),
        "api_commit": "abc1234",
        "commits": {"scanner-worker": "abc1234"},
        "scanner_switch": "RUNNING",
        "logged_in": True,
        "shares": 500,
        "daily_shares": 500,
        "minute_shares": 500,
        "expected_minutes": 43,
        "official_candles": 1000,
        "evaluations": 20,
    }
    values.update(changes)
    return Facts(**values)


def statuses(value: Facts) -> dict[str, str]:
    return {check.key: check.status for check in evaluate(value)}


def test_a_healthy_morning_is_all_green():
    assert set(statuses(facts()).values()) == {"ok", "info"}


def test_the_faults_of_december_show_red():
    result = statuses(
        facts(
            daily_shares=56,
            silent_workers=["scanner-worker"],
            commits={"swing-worker": "0000000"},
            logged_in=False,
            short_shares=239,
            built_candles=900,
            official_candles=100,
            evaluations=0,
        )
    )
    assert result == {
        "market": "info",
        "workers": "fail",
        "versions": "warn",
        "scanner": "ok",
        "login": "fail",
        "daily": "fail",
        "minutes": "fail",
        "source": "warn",
        "evaluations": "fail",
    }


def test_before_the_morning_jobs_nothing_is_called_a_failure_yet():
    result = statuses(facts(hour=3, daily_shares=56, evaluations=0, official_candles=0))
    assert result["daily"] == result["minutes"] == result["evaluations"] == result["source"] == "info"


def test_a_holiday_expects_no_candles_or_evaluations():
    result = statuses(facts(trading_day=False, day_reason="Weekend", scanner_switch="STOPPED", evaluations=0))
    assert "fail" not in result.values()


async def test_the_facts_are_read_from_the_database_and_redis():
    """The queries run against a real database; an empty one still answers."""
    settings = get_settings()
    redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
    try:
        async with SessionLocal() as db:
            found = await today_checks.gather(
                db, redis, settings, datetime(2026, 12, 18, 10, 0, tzinfo=MARKET_TIMEZONE)
            )
    finally:
        await redis.aclose()
    assert found.trading_day
    assert found.previous_session == date(2026, 12, 17)
    assert found.expected_minutes == 43
    assert [check.key for check in evaluate(found)][:3] == ["market", "workers", "versions"]
