"""No depth means every live entry is refused; the operator must be told (F-11)."""

from types import SimpleNamespace

import pytest

from app.services import depth_watch as module


@pytest.mark.parametrize(
    ("live", "required", "snapshots", "ok"),
    [
        (True, True, 0, False),  # the one that matters
        (True, True, 12, True),
        (True, False, 0, True),  # gates off: depth not needed
        (False, True, 0, True),  # paper: nothing to refuse
    ],
)
def test_judge(live, required, snapshots, ok) -> None:  # noqa: ANN001
    assert module.judge(live=live, required=required, snapshots=snapshots).ok is ok


def test_depth_is_required_when_either_gate_is_on() -> None:
    assert module.depth_required(SimpleNamespace(max_entry_spread_bps=20, min_orderbook_depth_multiple=0))
    assert module.depth_required(SimpleNamespace(max_entry_spread_bps=0, min_orderbook_depth_multiple=3))
    assert not module.depth_required(SimpleNamespace(max_entry_spread_bps=0, min_orderbook_depth_multiple=0))


class FakeRedis:
    def __init__(self, keys: list[str]) -> None:
        self.keys = keys
        self.values: dict[str, str] = {}

    async def scan_iter(self, match: str, count: int = 100):  # noqa: ARG002
        for key in self.keys:
            yield key

    async def set(self, key, value, ex=None, nx=False):  # noqa: ANN001
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True


class FakeSession:
    async def get(self, _model, _key):  # noqa: ANN001
        from app.api.routes.settings import DEFAULT_TRADING_CONTROLS

        return SimpleNamespace(
            value={**DEFAULT_TRADING_CONTROLS, "max_entry_spread_bps": 20, "min_orderbook_depth_multiple": 3}
        )


@pytest.mark.asyncio
async def test_no_depth_alerts_once_then_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    class Service:
        def __init__(self, _settings) -> None:  # noqa: ANN001
            pass

        async def send_message(self, text: str, **_kwargs) -> None:  # noqa: ANN003
            sent.append(text)

    async def configured(settings):  # noqa: ANN001
        return SimpleNamespace(telegram_is_configured=True)

    import app.services.telegram as telegram
    import app.services.telegram_config as telegram_config

    monkeypatch.setattr(telegram, "TelegramNotificationService", Service)
    monkeypatch.setattr(telegram_config, "configured_settings", configured)
    live = SimpleNamespace(application_mode="LIVE", live_trading_enabled=True)
    redis = FakeRedis([])
    first = await module.check_and_alert(live, FakeSession(), redis)
    second = await module.check_and_alert(live, FakeSession(), redis)
    assert first.ok is False and second.ok is False
    assert len(sent) == 1 and "NO ORDER-BOOK DEPTH" in sent[0]


@pytest.mark.asyncio
async def test_fresh_depth_is_quiet() -> None:
    live = SimpleNamespace(application_mode="LIVE", live_trading_enabled=True)
    verdict = await module.check_and_alert(live, FakeSession(), FakeRedis(["market:depth:NSE_EQ|X"]))
    assert verdict.ok is True and verdict.snapshots == 1
