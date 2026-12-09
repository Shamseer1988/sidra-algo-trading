import logging
import re
import sys

import structlog

# Libraries that log every request's full URL at INFO. The Telegram Bot API puts
# the bot token in the URL path (https://api.telegram.org/bot<token>/sendMessage),
# so at INFO each message sent wrote the token into the container logs; on 5 Dec
# 2026 one was read from there into a chat window. WARNING keeps their errors and
# drops the per-request lines, whatever LOG_LEVEL the service runs at.
QUIET_LIBRARIES = ("httpx", "httpcore")

# Until 9 Dec 2026 ``logger.exception`` wrote only ``"exc_info": true``: no
# processor rendered the traceback, so every caught error in every service was
# logged without its cause (the 12:16 feed error that day could not be read).
# Tracebacks are now rendered, and secrets are scrubbed from them first: an
# exception's message can carry a request URL, and a Telegram URL carries the token.
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"bot\d{5,}:[A-Za-z0-9_-]{20,}"), "bot<redacted>"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{12,}"), r"\1<redacted>"),
    (
        re.compile(
            r"(?i)((?:access_token|refresh_token|api_key|api_secret|client_secret|password|totp|pin|secret|token)"
            r"[\"']?\s*[=:]\s*[\"']?)[^\s\"'&,}\]]+"
        ),
        r"\1<redacted>",
    ),
    (re.compile(r"(?i)(postgres(?:ql)?(?:\+\w+)?://[^:/\s]+:)[^@\s]+@"), r"\1<redacted>@"),
)


def redact(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def _redact_exception(_logger, _method, event_dict):  # noqa: ANN001, ANN202
    exception = event_dict.get("exception")
    if isinstance(exception, str):
        event_dict["exception"] = redact(exception)
    return event_dict


def configure_logging(log_level: str) -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=log_level.upper())
    for name in QUIET_LIBRARIES:
        logging.getLogger(name).setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            _redact_exception,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(log_level.upper())),
        cache_logger_on_first_use=True,
    )
