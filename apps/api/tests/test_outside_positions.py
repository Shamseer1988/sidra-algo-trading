"""A position the app did not open is announced once, not every minute.

22 December: 15 HAL bought by hand sent the same Telegram message once a minute.
"""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services import live_exit_manager, outside_positions, scheduler
from app.services.live_exit_manager import ExitSweepOutcome, PositionExit


class FakeRedis:
    def __init__(self) -> None:
        self.members: set[str] = set()
        self.down = False

    async def smembers(self, _key):  # noqa: ANN001, ANN201
        if self.down:
            raise ConnectionError("redis down")
        return set(self.members)

    async def srem(self, _key, *entries):  # noqa: ANN001, ANN002, ANN201
        self.members -= set(entries)

    async def sadd(self, _key, *entries):  # noqa: ANN001, ANN002, ANN201
        if self.down:
            raise ConnectionError("redis down")
        self.members |= set(entries)

    async def expire(self, _key, _seconds):  # noqa: ANN001, ANN201
        return True

    async def aclose(self) -> None:
        return None


def outside(net: str = "15", product_intraday: bool = True) -> PositionExit:
    position = SimpleNamespace(is_intraday=product_intraday)
    detail = live_exit_manager._outside_detail(position, Decimal(net), "15:00")
    return PositionExit("HAL", False, "no_signal", detail, quantity=abs(int(net)))


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """The real minute job, with the sweep, Redis and Telegram replaced."""
    state = SimpleNamespace(redis=FakeRedis(), exits=[], sent=[], audits=0, telegram_ok=True)

    async def sweep(_settings, _calendar):  # noqa: ANN001, ANN202
        return ExitSweepOutcome(True, "swept", "", list(state.exits))

    async def nothing(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        return None

    async def audit(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        state.audits += 1

    async def send(_settings, result) -> bool:  # noqa: ANN001
        if state.telegram_ok:
            state.sent.append([item.detail for item in result.noteworthy])
        return state.telegram_ok

    monkeypatch.setattr(outside_positions.Redis, "from_url", lambda *_a, **_k: state.redis)
    monkeypatch.setattr(live_exit_manager, "sweep_live_exits", sweep)
    monkeypatch.setattr(scheduler, "_beat_exit_sweep", nothing)
    monkeypatch.setattr(scheduler, "_effective_calendar", nothing)
    monkeypatch.setattr(scheduler, "_persist_audit", audit)
    monkeypatch.setattr(scheduler, "_send_exit_alert", send)
    state.minute = scheduler._make_exit_sweep_job(SimpleNamespace(redis_url="redis://x"), None)
    return state


@pytest.mark.asyncio
async def test_the_same_position_is_announced_once(desk) -> None:
    desk.exits = [outside()]
    for _ in range(5):
        await desk.minute()
    assert len(desk.sent) == 1
    assert desk.audits == 5  # the record still has every minute


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["10", "30", "-15"])
async def test_a_changed_quantity_or_side_is_announced_again(desk, changed) -> None:
    desk.exits = [outside()]
    await desk.minute()
    desk.exits = [outside(changed)]
    await desk.minute()
    await desk.minute()
    assert len(desk.sent) == 2


@pytest.mark.asyncio
async def test_bought_again_after_it_was_closed_is_announced_again(desk) -> None:
    desk.exits = [outside()]
    await desk.minute()
    desk.exits = []
    await desk.minute()
    desk.exits = [outside()]
    await desk.minute()
    assert len(desk.sent) == 2


@pytest.mark.asyncio
async def test_intraday_and_delivery_of_one_share_do_not_take_turns(desk) -> None:
    desk.exits = [outside(), outside("5", product_intraday=False)]
    for _ in range(4):
        await desk.minute()
    assert len(desk.sent) == 1 and len(desk.sent[0]) == 2


@pytest.mark.asyncio
async def test_every_other_problem_still_repeats(desk) -> None:
    failed = PositionExit("RVNL", False, "cancel_failed", "Close this by hand.")
    desk.exits = [outside(), failed]
    await desk.minute()
    await desk.minute()
    assert len(desk.sent[0]) == 2
    assert desk.sent[1] == ["Close this by hand."]


@pytest.mark.asyncio
async def test_a_message_that_did_not_go_out_is_tried_again(desk) -> None:
    desk.exits = [outside()]
    desk.telegram_ok = False
    await desk.minute()
    desk.telegram_ok = True
    await desk.minute()
    await desk.minute()
    assert len(desk.sent) == 1


@pytest.mark.asyncio
async def test_with_redis_down_it_is_still_told(desk) -> None:
    desk.exits = [outside()]
    desk.redis.down = True
    await desk.minute()
    await desk.minute()
    assert len(desk.sent) == 2


def test_the_message_says_what_the_app_will_do() -> None:
    assert "LONG 15" in outside().detail and "close it at market at 15:00" in outside().detail
    assert "SHORT 15" in outside("-15").detail
    assert "it will not close it" in outside(product_intraday=False).detail
