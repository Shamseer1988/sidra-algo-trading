"""/health/workers: the page an outside monitor polls to send the phone alert.

The claims:

1. It is healthy only while both trading-side workers (scanner, swing) are
   writing their heartbeats; either one silent makes it 503.
2. The research worker is shown but never fails the page.
3. Redis unreadable is a 503 too: a page that cannot see the heartbeats must
   not say they are fine.
4. The swing worker writes its heartbeat on its own timer and survives Redis errors.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import Response

from app import swing_worker
from app.api.routes import health

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
FRESH = NOW.isoformat()
RESEARCH_OK = f"{NOW.isoformat()}|open|z2"


def test_both_workers_beating_is_healthy():
    report = health.workers_report(FRESH, FRESH, RESEARCH_OK, NOW)
    assert report.status == "healthy"
    assert [w.name for w in report.workers] == ["scanner-worker", "swing-worker", "research-worker"]
    assert all(w.status == "healthy" for w in report.workers)
    assert report.workers[0].last_seen == NOW


@pytest.mark.parametrize("scanner,swing", [(None, FRESH), (FRESH, None), (None, None)])
def test_a_silent_trading_worker_degrades_the_page(scanner, swing):
    report = health.workers_report(scanner, swing, RESEARCH_OK, NOW)
    assert report.status == "degraded"
    silent = [w.name for w in report.workers if w.status == "silent"]
    assert silent == [name for name, raw in (("scanner-worker", scanner), ("swing-worker", swing)) if raw is None]


def test_the_research_worker_never_fails_the_page():
    stale = f"{(NOW - timedelta(hours=2)).isoformat()}|open|z2"
    for research in (None, stale, "garbage"):
        report = health.workers_report(FRESH, FRESH, research, NOW)
        assert report.status == "healthy"
        assert report.workers[2].required is False and report.workers[2].status != "healthy"


class FakeRedis:
    def __init__(self, values=None, fail=False):
        self.values, self.fail, self.closed = values or {}, fail, False

    async def mget(self, *keys):
        if self.fail:
            raise ConnectionError("redis down")
        return [self.values.get(key) for key in keys]

    async def aclose(self):
        self.closed = True


def patch_redis(monkeypatch, fake):
    monkeypatch.setattr(health.Redis, "from_url", staticmethod(lambda *_a, **_k: fake))
    monkeypatch.setattr(health, "get_settings", lambda: SimpleNamespace(redis_url="redis://x"))


async def test_route_returns_503_when_a_worker_is_silent(monkeypatch):
    fake = FakeRedis({health.SCANNER_HEARTBEAT_KEY: FRESH})
    patch_redis(monkeypatch, fake)
    response = Response()
    report = await health.workers(response)
    assert response.status_code == 503 and report.status == "degraded" and fake.closed


async def test_route_is_200_when_both_beat(monkeypatch):
    patch_redis(monkeypatch, FakeRedis({health.SCANNER_HEARTBEAT_KEY: FRESH, health.SWING_HEARTBEAT_KEY: FRESH}))
    response = Response()
    report = await health.workers(response)
    assert response.status_code == 200 and report.status == "healthy"


async def test_route_returns_503_when_redis_cannot_be_read(monkeypatch):
    fake = FakeRedis(fail=True)
    patch_redis(monkeypatch, fake)
    response = Response()
    report = await health.workers(response)
    assert response.status_code == 503 and report.status == "degraded" and fake.closed


def test_the_keys_match_what_the_workers_write():
    assert health.SWING_HEARTBEAT_KEY == swing_worker.HEARTBEAT_KEY
    # the scanner writes this literal key (app/worker.py) with a 90 s expiry
    assert health.SCANNER_HEARTBEAT_KEY == "scanner:heartbeat"


async def test_swing_heartbeat_writes_with_expiry_and_survives_errors(monkeypatch):
    writes: list = []

    class Beat:
        calls = 0

        async def set(self, key, value, ex):
            Beat.calls += 1
            if Beat.calls == 1:
                raise ConnectionError("blip")
            writes.append((key, ex))

        async def aclose(self):
            pass

    sleeps = 0

    async def fake_sleep(_seconds):
        nonlocal sleeps
        sleeps += 1
        if sleeps >= 3:
            raise asyncio.CancelledError

    warned: list = []
    monkeypatch.setattr(swing_worker.Redis, "from_url", staticmethod(lambda *_a, **_k: Beat()))
    monkeypatch.setattr(swing_worker.asyncio, "sleep", fake_sleep)
    logger = SimpleNamespace(warning=lambda event, **_k: warned.append(event))
    with pytest.raises(asyncio.CancelledError):
        await swing_worker.heartbeat(SimpleNamespace(redis_url="redis://x"), logger)
    assert warned == ["swing.heartbeat_failed"]
    assert writes == [(swing_worker.HEARTBEAT_KEY, swing_worker.HEARTBEAT_EXPIRY_SECONDS)] * 2
    assert swing_worker.HEARTBEAT_EXPIRY_SECONDS >= 3 * swing_worker.HEARTBEAT_SECONDS
