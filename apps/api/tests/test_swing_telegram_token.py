"""The swing evening summary goes out on the bot saved in Settings > Connections.

Until 9 Dec 2026 it used the .env token, stale since the token was rotated on
the screen, so every summary was refused while every other alert arrived.
"""

from datetime import date
from types import SimpleNamespace

import pytest

from app import swing_worker
from app.services.swing_paper import EveningReport


class Log:
    def __init__(self) -> None:
        self.warnings: list[tuple[str, dict]] = []

    def warning(self, event: str, **kw) -> None:
        self.warnings.append((event, kw))


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch):
    import app.services.telegram as telegram
    import app.services.telegram_config as telegram_config

    out: list[str] = []

    class FakeService:
        def __init__(self, settings) -> None:
            self.token = settings.telegram_bot_token

        async def send_message(self, text, parse_mode=None):
            out.append(self.token)

    saved = SimpleNamespace(telegram_bot_token="saved-on-screen", telegram_chat_id="1", telegram_is_configured=True)

    async def configured(_settings):
        return saved

    monkeypatch.setattr(telegram, "TelegramNotificationService", FakeService)
    monkeypatch.setattr(telegram_config, "configured_settings", configured)
    return SimpleNamespace(out=out, saved=saved)


async def test_the_summary_uses_the_saved_token_not_env(sent) -> None:
    env = SimpleNamespace(telegram_bot_token="stale-env", telegram_chat_id="1")
    await swing_worker.announce(env, EveningReport(day=date(2026, 12, 9)), Log())
    assert sent.out == ["saved-on-screen"]


async def test_no_bot_configured_sends_nothing(sent) -> None:
    sent.saved.telegram_is_configured = False
    await swing_worker.announce(SimpleNamespace(), EveningReport(day=date(2026, 12, 9)), Log())
    assert sent.out == []


async def test_a_failure_is_logged_not_raised(sent, monkeypatch) -> None:
    import app.services.telegram_config as telegram_config

    async def broken(_settings):
        raise ConnectionError("db down")

    monkeypatch.setattr(telegram_config, "configured_settings", broken)
    log = Log()
    await swing_worker.announce(SimpleNamespace(), EveningReport(day=date(2026, 12, 9)), log)
    assert log.warnings and log.warnings[0][0] == "swing.telegram_failed"
