"""The Manual Desk's Telegram messages.

They carry numbers and share names the app worked out, never the AI's own words:
those can quote a web page, and Telegram turns any address in a text into a link.
A message is a courtesy. Failing to send one never fails the work it is about.
"""

from __future__ import annotations

from collections.abc import Sequence

import structlog

from app.core.config import Settings
from app.db.models import ManualBrief, ManualIdea
from app.db.session import SessionLocal
from app.services.manual_desk import config, rules

logger = structlog.get_logger("manual_desk.notify")

MOST_LINES = 20
STANCE = {"STRONG": "strong", "RANGE": "sideways", "WEAK": "weak"}
ENTRY = {"MARKET": "buy at the next open, near", "TRIGGER": "buy if it rises to", "LIMIT": "buy if it falls to"}


async def send(settings: Settings, text: str) -> bool:
    """Send one plain-text message, if the desk's messages are on and Telegram is set up."""
    from app.services.telegram import TelegramNotificationService
    from app.services.telegram_config import configured_settings

    try:
        async with SessionLocal() as session:
            if not (await config.load(session)).telegram:
                return False
        effective = await configured_settings(settings)
        if not effective.telegram_is_configured:
            return False
        await TelegramNotificationService(effective).send_message(text, parse_mode=None)
    except Exception as exc:  # noqa: BLE001 - the screen says the same
        logger.warning("manual_desk.message_failed", error=type(exc).__name__)
        return False
    return True


def _lines(rows: Sequence[str]) -> list[str]:
    left = len(rows) - MOST_LINES
    return [*rows[:MOST_LINES], *([f"and {left} more"] if left > 0 else [])]


def plan_text(brief: ManualBrief, ideas: Sequence[ManualIdea]) -> str:
    """The evening's or the weekend's plan. ``ideas`` are the rows that brief made."""
    buys = [row for row in ideas if row.list_name == "BUY" and row.status != "REFUSED"]
    refused = sum(row.list_name == "BUY" and row.status == "REFUSED" for row in ideas)
    watching = sum(row.list_name == "WATCH" for row in ideas)
    measured = STANCE.get(((brief.facts or {}).get("market") or {}).get("stance"), "not known")
    name = "weekend review" if brief.kind == "WEEKLY" else "analysis"
    rows = [f"Manual Desk: the {name} for {brief.session_date:%d %b} is ready.", f"Market: {measured}."]
    if buys:
        rows.append(f"Buy ideas: {len(buys)}")
        rows += _lines(
            [
                f"{row.symbol}: {ENTRY[row.entry_type]} {row.entry_price:,.2f}, "
                f"stop {row.stop_price:,.2f}, target {row.target_price:,.2f}"
                for row in buys
            ]
        )
    elif brief.kind != "WEEKLY":
        rows.append("Nothing to buy.")
    if refused:
        rows.append(f"Refused by the desk's rules: {refused}")
    rows.append(f"Being watched: {watching}")
    rows.append("Paper only. Read the reasons in Manual, Ideas.")
    return "\n".join(rows)


def morning_text(brief: ManualBrief, ideas: Sequence[ManualIdea]) -> str | None:
    """The shares the morning check warns about; None when it warns about none."""
    day = brief.session_date.isoformat()
    found: dict[str, list[str]] = {"DROP": [], "CAUTION": []}
    group = {**dict.fromkeys(rules.CANCELLING, "DROP"), **dict.fromkeys(rules.WARNING, "CAUTION")}
    for row in ideas:
        morning = (row.detail or {}).get("morning") or {}
        if morning.get("day") == day and (name := group.get(morning.get("verdict"))) and row.symbol not in found[name]:
            found[name].append(row.symbol)
    # A share with an order and no idea is only in the check's own list.
    for row in (brief.result or {}).get("verdicts", []):
        if (name := group.get(row["verdict"])) and row["symbol"] not in found[name]:
            found[name].append(row["symbol"])
    if not any(found.values()):
        return None
    rows = [f"Manual Desk: morning check, {brief.session_date:%d %b}."]
    if found["DROP"]:
        rows.append(f"Drop: {', '.join(found['DROP'])}")
    if found["CAUTION"]:
        rows.append(f"Caution: {', '.join(found['CAUTION'])}")
    rows.append("Read why in Manual, Ideas. A waiting order for a dropped share is held and will not be filled.")
    return "\n".join(rows)


def paper_text(events: Sequence[str]) -> str:
    return "\n".join(["Manual Desk, paper trades:", *_lines(events)])
