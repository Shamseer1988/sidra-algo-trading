"""The Telegram bot token must not reach the logs.

httpx logs each request's URL at INFO, and the Telegram Bot API carries the
token in the URL path. ``configure_logging`` raises httpx and httpcore to
WARNING at every LOG_LEVEL, so the per-request line is never written.
"""

import logging

import httpx
import pytest

from app.core.logging import QUIET_LIBRARIES, configure_logging

TOKEN = "123456:TEST-not-a-real-token"


@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
def test_a_telegram_request_does_not_log_its_url(level, caplog):
    configure_logging(level)
    for name in QUIET_LIBRARIES:
        assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING

    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
    with caplog.at_level(logging.DEBUG), httpx.Client(transport=transport) as client:
        client.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage", json={"text": "x"})
    assert TOKEN not in caplog.text


def test_httpx_warnings_still_get_through(caplog):
    configure_logging("INFO")
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("httpx").warning("connection pool full")
    assert "connection pool full" in caplog.text
