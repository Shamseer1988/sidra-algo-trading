"""Approval delivery is Telegram's answer, not our configuration.

On 9 Dec 2026 the app held a webhook URL, a secret and allowed users, every
gate was green, and Telegram had no webhook for the bot: every approval would
have expired unanswered. These pin the check that asks Telegram.
"""

from types import SimpleNamespace

import pytest

from app.services import telegram_webhook as module
from app.services.telegram import TelegramError

URL = "https://example.invalid/api/v1/telegram/webhook"


def settings(**overrides):
    base = dict(
        telegram_is_configured=True,
        telegram_bot_token="token",
        telegram_webhook_url=URL,
        telegram_webhook_secret="secret",
        telegram_allowed_users={1},
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class FakeService:
    info: dict = {}
    fail: bool = False
    registered: int = 0

    def __init__(self, _settings) -> None:
        pass

    async def webhook_info(self) -> dict:
        if FakeService.fail:
            raise TelegramError("Telegram API request failed")
        return dict(FakeService.info)

    async def register_webhook(self) -> None:
        FakeService.registered += 1
        FakeService.info = {"url": URL}


@pytest.fixture(autouse=True)
def wiring(monkeypatch: pytest.MonkeyPatch):
    module._forget()
    FakeService.info, FakeService.fail, FakeService.registered = {}, False, 0
    monkeypatch.setattr(module, "TelegramNotificationService", FakeService)

    async def same(value):
        return value

    import app.services.telegram_config as config

    monkeypatch.setattr(config, "configured_settings", same)
    yield
    module._forget()


@pytest.mark.asyncio
async def test_no_webhook_at_telegram_fails_even_when_our_configuration_is_complete() -> None:
    check = await module.webhook_check(settings())
    assert check.passed is False
    assert check.registered is False
    assert "Register webhook" in check.detail


@pytest.mark.asyncio
async def test_a_webhook_pointing_elsewhere_fails() -> None:
    FakeService.info = {"url": "https://somewhere.else/hook"}
    check = await module.webhook_check(settings())
    assert check.passed is False and check.registered is False


@pytest.mark.asyncio
async def test_our_webhook_passes_and_reports_the_last_error() -> None:
    FakeService.info = {"url": URL + "/", "last_error_message": "Connection timed out"}
    check = await module.webhook_check(settings())
    assert check.passed is True
    assert "Connection timed out" in check.detail


@pytest.mark.asyncio
async def test_telegram_unreachable_is_a_failure_not_a_pass() -> None:
    FakeService.fail = True
    check = await module.webhook_check(settings())
    assert check.passed is False
    assert check.registered is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [{"telegram_is_configured": False}, {"telegram_webhook_url": None}, {"telegram_allowed_users": set()}],
)
async def test_missing_configuration_fails_without_asking(overrides) -> None:
    FakeService.fail = True  # would raise if asked
    check = await module.webhook_check(settings(**overrides))
    assert check.passed is False
    assert check.registered is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["AUTOMATIC", "DISABLED", None])
async def test_modes_without_replies_pass_without_asking(mode) -> None:
    FakeService.fail = True
    check = await module.approval_delivery_check(settings(), mode)
    assert check.passed is True


@pytest.mark.asyncio
async def test_telegram_approval_asks_telegram() -> None:
    check = await module.approval_delivery_check(settings(), "telegram_approval")
    assert check.passed is False


@pytest.mark.asyncio
async def test_a_pass_is_remembered_but_a_failure_never_is() -> None:
    check = await module.webhook_check(settings())
    assert check.passed is False
    FakeService.info = {"url": URL}
    assert (await module.webhook_check(settings())).passed is True  # the failure was not cached
    FakeService.fail = True
    assert (await module.webhook_check(settings())).passed is True  # the pass is, for a while


@pytest.mark.asyncio
async def test_ensure_registers_a_missing_webhook_once() -> None:
    check = await module.ensure_webhook(settings(), "TELEGRAM_APPROVAL")
    assert check.passed is True
    assert FakeService.registered == 1
    assert "registered automatically" in check.detail


@pytest.mark.asyncio
async def test_ensure_does_not_register_what_it_cannot_cure() -> None:
    FakeService.fail = True
    check = await module.ensure_webhook(settings(), "TELEGRAM_APPROVAL")
    assert check.passed is False
    assert FakeService.registered == 0


@pytest.mark.asyncio
async def test_ensure_leaves_other_modes_alone() -> None:
    check = await module.ensure_webhook(settings(), "AUTOMATIC")
    assert check.passed is True
    assert FakeService.registered == 0
