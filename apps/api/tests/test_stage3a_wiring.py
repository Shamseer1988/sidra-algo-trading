"""Regression tests for Stage 3 Phase A backend DB-config & self-service wiring."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.routes import broker as broker_routes
from app.api.routes import system as system_routes
from app.api.routes import universe as universe_routes
from app.core.config import Settings
from app.services import universe as universe_service


async def test_universe_configured_size_prefers_db_over_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(universe_service, "_stored_controls", AsyncMock(return_value=SimpleNamespace(universe_size=120)))
    assert await universe_service.configured_universe_size(Settings(universe_size=30)) == 120

    monkeypatch.setattr(universe_service, "_stored_controls", AsyncMock(return_value=None))
    assert await universe_service.configured_universe_size(Settings(universe_size=30)) == 30


async def test_universe_summary_reports_saved_universe_size(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(universe_routes, "_entries", AsyncMock(return_value=[]))
    monkeypatch.setattr(universe_routes, "ranking_is_on", AsyncMock(return_value=True))
    monkeypatch.setattr(universe_routes, "configured_universe_size", AsyncMock(return_value=75))

    res = await universe_routes.universe_summary(Settings(universe_size=30), SimpleNamespace(), AsyncMock())
    assert res.universe_size == 75
    assert res.enabled is True


async def test_firstock_status_uses_db_effective_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    effective = Settings(firstock_user_id="DBUSER99", firstock_password="pw", firstock_api_key="k", firstock_vendor_code="v")
    monkeypatch.setattr(broker_routes, "effective_settings", AsyncMock(return_value=effective))

    fake_redis = SimpleNamespace(hgetall=AsyncMock(return_value={}), aclose=AsyncMock())
    monkeypatch.setattr(broker_routes.Redis, "from_url", lambda *_a, **_kw: fake_redis)

    status = await broker_routes.broker_status(Settings(), SimpleNamespace())
    assert status.configured is True
    assert status.user_id_masked == "*****R99"


async def test_system_overview_uses_db_effective_settings_for_telegram_and_firstock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    effective = Settings(
        telegram_bot_token="123:abc",
        telegram_chat_id="999",
        firstock_user_id="FS1",
        firstock_password="pw",
        firstock_api_key="k",
        firstock_vendor_code="v",
    )
    monkeypatch.setattr(system_routes, "get_settings", lambda: Settings())
    monkeypatch.setattr(system_routes, "effective_settings", AsyncMock(return_value=effective))
    monkeypatch.setattr(system_routes, "load_trading_calendar", AsyncMock(side_effect=RuntimeError("skip")))

    fake_redis = SimpleNamespace(
        ping=AsyncMock(),
        hgetall=AsyncMock(return_value={}),
        aclose=AsyncMock(),
    )
    monkeypatch.setattr(system_routes.Redis, "from_url", lambda *_a, **_kw: fake_redis)
    monkeypatch.setattr(
        system_routes,
        "get_scanner_status",
        AsyncMock(return_value=SimpleNamespace(status="STOPPED", detail="Idle")),
    )
    monkeypatch.setattr(
        system_routes,
        "engine",
        SimpleNamespace(
            connect=lambda: SimpleNamespace(
                __aenter__=AsyncMock(return_value=SimpleNamespace(execute=AsyncMock())),
                __aexit__=AsyncMock(return_value=False),
            )
        ),
    )
    monkeypatch.setattr(
        system_routes,
        "calendar_status",
        lambda checked_at, _cal=None: system_routes.ServiceStatus(
            status="healthy", detail="ok", checked_at=checked_at or datetime.now(UTC)
        ),
    )

    out = await system_routes.overview(SimpleNamespace(), AsyncMock())
    assert out.telegram.status == "configured"
    assert out.firstock.status == "disconnected"
