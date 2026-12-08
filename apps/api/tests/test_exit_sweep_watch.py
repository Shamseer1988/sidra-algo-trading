"""Nothing on the NAS can report that the NAS's exit sweep stopped; VM 161 can.

The sweep (targets, 3:00 PM square-off, stop repair) runs inside the API
process. These pin the heartbeat it writes and the watcher on the scanner host
that alerts when it goes quiet during a live session.
"""

from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace

import pytest

from app.services import exit_sweep_watch as module

# 10:00 IST on a weekday.
NOW = datetime(2026, 12, 9, 4, 30, tzinfo=UTC)


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str):
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False):
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True


def live_settings(live: bool = True) -> SimpleNamespace:
    return SimpleNamespace(application_mode="LIVE" if live else "PAPER", live_trading_enabled=live)


def calendar(trading: bool = True) -> SimpleNamespace:
    return SimpleNamespace(status_at=lambda _ts: SimpleNamespace(trading_day=trading))


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    messages: list[str] = []

    async def send(_settings, text: str) -> None:
        messages.append(text)

    monkeypatch.setattr(module, "_send", send)
    return messages


@pytest.mark.asyncio
async def test_a_fresh_heartbeat_is_quiet(sent) -> None:
    redis = FakeRedis()
    await module.beat(redis, NOW - timedelta(seconds=40))
    assert await module.watch(redis, live_settings(), calendar(), now=NOW) is None
    assert sent == []


@pytest.mark.asyncio
async def test_a_stale_heartbeat_alerts_once_then_waits(sent) -> None:
    redis = FakeRedis()
    await module.beat(redis, NOW - timedelta(minutes=6))
    first = await module.watch(redis, live_settings(), calendar(), now=NOW)
    assert first is not None and "LIVE EXITS NOT RUNNING" in first and "6 min" in first
    assert await module.watch(redis, live_settings(), calendar(), now=NOW) is None
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_no_heartbeat_at_all_alerts(sent) -> None:
    text = await module.watch(FakeRedis(), live_settings(), calendar(), now=NOW)
    assert text is not None and "never reported" in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("live", "trading", "now"),
    [
        (False, True, NOW),  # paper has no live positions to manage
        (True, False, NOW),  # holiday
        (True, True, datetime(2026, 12, 9, 3, 31, tzinfo=UTC)),  # 09:01 IST, before the first sweeps
        (True, True, datetime(2026, 12, 9, 10, 15, tzinfo=UTC)),  # 15:45 IST, after the square-off
    ],
)
async def test_outside_a_live_session_nothing_is_watched(sent, live, trading, now) -> None:
    assert await module.watch(FakeRedis(), live_settings(live), calendar(trading), now=now) is None
    assert sent == []


@pytest.mark.asyncio
async def test_the_watcher_never_raises(sent) -> None:
    class Broken(FakeRedis):
        async def get(self, key):
            raise ConnectionError("down")

    assert await module.watch(Broken(), live_settings(), calendar(), now=NOW) is None


def test_window_and_threshold_are_sane() -> None:
    assert module.STALE_SECONDS >= 120  # two missed minutes before alarming
    assert module.WATCH_FROM <= time(9, 15) and module.WATCH_UNTIL >= time(15, 5)
    assert module.HEARTBEAT_TTL_SECONDS > module.STALE_SECONDS
