"""Caught errors are logged with their traceback, and with secrets scrubbed from it."""

import structlog

from app.core import logging as app_logging


def _render(message: str) -> dict:
    try:
        raise RuntimeError(message)
    except RuntimeError as exc:
        event = {"event": "x.failed", "exc_info": exc}
        event = structlog.processors.format_exc_info(None, "error", event)
        return app_logging._redact_exception(None, "error", event)


def test_the_traceback_is_rendered() -> None:
    out = _render("payload had no feeds")
    assert "Traceback" in out["exception"] and "payload had no feeds" in out["exception"]
    assert "exc_info" not in out


def test_a_telegram_token_in_a_url_is_scrubbed() -> None:
    token = "1234567890:AAH" + "x" * 32
    out = _render(f"POST https://api.telegram.org/bot{token}/sendMessage 401")
    assert token not in out["exception"] and "bot<redacted>" in out["exception"]


def test_keyed_secrets_and_bearer_and_db_password_are_scrubbed() -> None:
    out = _render(
        "access_token=abc123secretvalue pin: 987654 Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload "
        "postgresql+asyncpg://sidra:S3cretPw@postgres/db"
    )
    text = out["exception"]
    for secret in ("abc123secretvalue", "987654", "eyJhbGciOiJIUzI1NiJ9.payload", "S3cretPw"):
        assert secret not in text


def test_the_pipeline_renders_tracebacks_before_json() -> None:
    app_logging.configure_logging("INFO")
    processors = structlog.get_config()["processors"]
    render = processors.index(structlog.processors.format_exc_info)
    scrub = processors.index(app_logging._redact_exception)
    json_at = next(i for i, p in enumerate(processors) if isinstance(p, structlog.processors.JSONRenderer))
    assert render < scrub < json_at
