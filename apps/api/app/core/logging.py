import logging
import sys

import structlog

# Libraries that log every request's full URL at INFO. The Telegram Bot API puts
# the bot token in the URL path (https://api.telegram.org/bot<token>/sendMessage),
# so at INFO each message sent wrote the token into the container logs; on 5 Dec
# 2026 one was read from there into a chat window. WARNING keeps their errors and
# drops the per-request lines, whatever LOG_LEVEL the service runs at.
QUIET_LIBRARIES = ("httpx", "httpcore")


def configure_logging(log_level: str) -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=log_level.upper())
    for name in QUIET_LIBRARIES:
        logging.getLogger(name).setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(log_level.upper())),
        cache_logger_on_first_use=True,
    )
