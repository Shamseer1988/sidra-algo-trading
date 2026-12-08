"""Shared test fixtures.

The async engine in ``app.db.session`` is a module-level singleton, and its
connection pool holds connections bound to the event loop that opened them.
pytest-asyncio gives each test its own loop, so the second test in a module to
touch the database inherits pooled connections belonging to a loop that has
since closed, and asyncpg raises ``RuntimeError: Event loop is closed`` from
inside the teardown of an otherwise passing test.

Disposing the pool after every test costs a reconnect and removes a whole class
of failure that depends on test ordering, which is the worst kind to debug.
"""

import pytest

from app.db.session import engine


@pytest.fixture(autouse=True)
async def dispose_database_pool():
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
def drawdown_breaker_inside_limits(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """The drawdown breaker reads the live trade record from the database.

    Most live-path tests run on a fake session that has no such record, where
    the breaker would (correctly) refuse because it cannot read one. Those
    tests are about other gates, so by default the breaker reports a desk
    inside every limit. Tests of the breaker itself opt out with
    ``@pytest.mark.real_drawdown_breaker``.
    """
    if request.node.get_closest_marker("real_drawdown_breaker"):
        return
    from datetime import date
    from decimal import Decimal

    from app.services import drawdown_breaker

    async def inside_limits(_session, controls, today=None):
        return drawdown_breaker.evaluate(
            {}, Decimal("50000"), today or date(2026, 12, 7), drawdown_breaker.BREAKER_START
        )

    monkeypatch.setattr(drawdown_breaker, "current_state", inside_limits)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "real_drawdown_breaker: run with the real drawdown breaker, not the default")
