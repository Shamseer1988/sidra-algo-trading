"""A trading day must be scanned, paper or live, and an idle one must be reported.

8 Dec 2026: an emergency stop the evening before left the scanner STOPPED, the
runtime was PAPER, the 08:45 open refused (correctly) and so started nothing,
and no strategy was evaluated until 15:32. Nobody was told.
"""

from types import SimpleNamespace

import pytest

from app.services import scanner_watchdog as module


def settings(*, mode: str = "PAPER", enabled: bool = False) -> SimpleNamespace:
    return SimpleNamespace(application_mode=mode, live_trading_enabled=enabled, redis_url="redis://unused")


def calendar(*, trading: bool = True) -> SimpleNamespace:
    return SimpleNamespace(status_at=lambda _ts: SimpleNamespace(trading_day=trading))


class FakeSession:
    committed = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def commit(self):
        FakeSession.committed += 1


@pytest.fixture
def paper(monkeypatch: pytest.MonkeyPatch):
    import app.services.live_session_open as open_module

    state = SimpleNamespace(started=0, stop_active=False)
    FakeSession.committed = 0
    monkeypatch.setattr(module, "SessionLocal", FakeSession)

    async def user(_session):
        return SimpleNamespace(id="automation")

    async def start(_settings, _session, _user):
        if state.stop_active:
            raise RuntimeError("Emergency stop is active")
        state.started += 1

    monkeypatch.setattr(open_module, "automation_user", user)
    monkeypatch.setattr(open_module, "_start_scanner", start)
    return state


@pytest.mark.asyncio
async def test_a_paper_runtime_starts_the_scanner(paper) -> None:
    outcome = await module.start_paper_session(settings())
    assert outcome.ok is True
    assert paper.started == 1
    assert FakeSession.committed == 1


@pytest.mark.asyncio
async def test_a_live_runtime_is_left_to_the_live_open(paper) -> None:
    """Live starts the scanner only after reconcile and arm; this must not jump that queue."""
    outcome = await module.start_paper_session(settings(mode="LIVE", enabled=True))
    assert outcome.ok is False
    assert outcome.step == "live_runtime"
    assert paper.started == 0


@pytest.mark.asyncio
async def test_an_emergency_stop_still_wins(paper) -> None:
    paper.stop_active = True
    outcome = await module.start_paper_session(settings())
    assert outcome.ok is False
    assert "Emergency stop" in outcome.detail


@pytest.mark.asyncio
async def test_a_day_with_evaluations_is_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    async def count(_start):
        return 1234

    monkeypatch.setattr(module, "_evaluations_since", count)
    outcome = await module.check_scanner_activity(settings(), calendar())
    assert outcome.ok is True


@pytest.mark.asyncio
async def test_an_idle_trading_day_is_reported_with_its_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    async def count(_start):
        return 0

    async def state(_settings):
        return "STOPPED", "heartbeat at 2026-12-08T04:10:00+00:00"

    monkeypatch.setattr(module, "_evaluations_since", count)
    monkeypatch.setattr(module, "_scanner_state", state)
    outcome = await module.check_scanner_activity(settings(), calendar())
    assert outcome.ok is False
    assert outcome.step == "idle"
    assert "STOPPED" in outcome.detail


@pytest.mark.asyncio
async def test_unreadable_redis_still_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    async def count(_start):
        return 0

    async def broken(_settings):
        raise ConnectionError("down")

    monkeypatch.setattr(module, "_evaluations_since", count)
    monkeypatch.setattr(module, "_scanner_state", broken)
    outcome = await module.check_scanner_activity(settings(), calendar())
    assert outcome.ok is False
    assert "Redis unreadable" in outcome.detail


@pytest.mark.asyncio
async def test_a_holiday_is_not_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    async def count(_start):
        raise AssertionError("must not be asked")

    monkeypatch.setattr(module, "_evaluations_since", count)
    outcome = await module.check_scanner_activity(settings(), calendar(trading=False))
    assert outcome.ok is True
