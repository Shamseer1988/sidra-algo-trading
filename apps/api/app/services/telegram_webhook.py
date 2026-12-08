"""Can an operator's Telegram answer reach this system? Ask Telegram, not ourselves.

On 9 December 2026 the app held a webhook URL, a secret and an allowed-user
list, every readiness gate was green, and Telegram had no webhook registered
for the bot at all. Under TELEGRAM_APPROVAL that means every approval request
is delivered, every tap goes nowhere, and every order expires unanswered --
safe, but a live day that silently cannot trade. Nothing on any screen said so,
because every check looked at our own configuration rather than at Telegram's.
The likely cause is the bot token saved in Settings: a webhook belongs to a bot,
and a newly saved bot starts with none.

So this asks Telegram (``getWebhookInfo``) and compares the answer with the URL
we would register. Two callers:

* ``approval_delivery_check`` -- a readiness gate. Only TELEGRAM_APPROVAL needs
  replies; under any other mode the gate passes and says why.
* ``ensure_webhook`` -- the 8:45 AM open. If the webhook is missing or points
  elsewhere it is registered once (the same call as the Settings button), then
  checked again. Registering is idempotent and only ever sends our own URL.

A positive answer is remembered for a few minutes, because the readiness report
is re-read before every live entry and a round trip to Telegram per signal buys
nothing. A negative answer is never remembered: it must clear the moment the
webhook is fixed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from app.core.config import Settings
from app.services.telegram import TelegramError, TelegramNotificationService

TELEGRAM_APPROVAL = "TELEGRAM_APPROVAL"
CONFIRMED_FOR_SECONDS = 300.0

# (bot token, url) -> monotonic time it was last confirmed. Per process, which is
# what is wanted: each process asks for itself at most once per window.
_confirmed: dict[tuple[str, str], float] = {}


@dataclass(frozen=True)
class WebhookCheck:
    passed: bool
    detail: str
    registered: bool | None = None  # None when Telegram could not be asked


def _forget() -> None:
    """Testing aid, and what a registration does: the next check asks again."""
    _confirmed.clear()


async def webhook_check(settings: Settings) -> WebhookCheck:
    """Is Telegram delivering this bot's updates to our configured URL?"""
    from app.services.telegram_config import configured_settings

    effective = await configured_settings(settings)
    if not effective.telegram_is_configured:
        return WebhookCheck(False, "No Telegram bot is configured, so no approval can be asked or answered.")
    url = (effective.telegram_webhook_url or "").strip()
    if not url or not effective.telegram_webhook_secret:
        return WebhookCheck(
            False,
            "TELEGRAM_WEBHOOK_URL or TELEGRAM_WEBHOOK_SECRET is missing in .env, so Telegram cannot deliver replies.",
        )
    if not effective.telegram_allowed_users:
        return WebhookCheck(False, "No Telegram user is allowed to answer approvals (TELEGRAM_ALLOWED_USERS).")

    key = (str(effective.telegram_bot_token), url)
    seen = _confirmed.get(key)
    if seen is not None and time.monotonic() - seen < CONFIRMED_FOR_SECONDS:
        return WebhookCheck(True, "Telegram delivers approval replies to this system.", True)

    try:
        info = await TelegramNotificationService(effective).webhook_info()
    except TelegramError as exc:
        return WebhookCheck(False, f"Telegram could not be asked whether replies are delivered: {exc}.")

    registered_url = str(info.get("url") or "")
    if not registered_url:
        return WebhookCheck(
            False,
            "Telegram has no webhook for this bot, so approval taps never reach this system. "
            "Press Register webhook in Settings > Notifications & Approvals.",
            False,
        )
    if registered_url.rstrip("/") != url.rstrip("/"):
        return WebhookCheck(
            False,
            "Telegram delivers this bot's replies to a different address than the one configured here. "
            "Press Register webhook in Settings > Notifications & Approvals.",
            False,
        )
    error = info.get("last_error_message")
    _confirmed[key] = time.monotonic()
    detail = "Telegram delivers approval replies to this system."
    if error:
        detail += f" Its last delivery error was: {error}."
    return WebhookCheck(True, detail, True)


async def approval_delivery_check(settings: Settings, approval_mode: str | None) -> WebhookCheck:
    """The readiness gate: only TELEGRAM_APPROVAL depends on replies arriving."""
    mode = (approval_mode or "DISABLED").strip().upper()
    if mode != TELEGRAM_APPROVAL:
        return WebhookCheck(True, f"Approval mode {mode} does not wait for Telegram replies.")
    return await webhook_check(settings)


async def ensure_webhook(settings: Settings, approval_mode: str | None) -> WebhookCheck:
    """Check, and if Telegram has no (or another) webhook, register ours once and check again."""
    first = await approval_delivery_check(settings, approval_mode)
    if first.passed or first.registered is not False:
        # Passed, or a fault registering cannot cure (no bot, no URL, Telegram unreachable).
        return first
    from app.services.telegram_config import configured_settings

    effective = await configured_settings(settings)
    try:
        await TelegramNotificationService(effective).register_webhook()
    except TelegramError as exc:
        return WebhookCheck(False, f"{first.detail} Registering it automatically failed: {exc}.", False)
    _forget()
    second = await approval_delivery_check(settings, approval_mode)
    if second.passed:
        return WebhookCheck(True, "Telegram had no webhook for this bot; it was registered automatically.", True)
    return second
