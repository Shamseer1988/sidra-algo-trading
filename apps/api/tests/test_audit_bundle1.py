"""Fixes from the 25 December 2026 audit that touch no order path."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.api.routes import events
from app.db.models import User, UserRole, UserSession
from app.db.session import SessionLocal
from app.services import extra_strategies as extra
from app.services.auth import create_access_token
from app.services.manual_desk import rules
from app.services.manual_desk.config import ManualDeskSettings
from app.services.telegram import TelegramError, TelegramNotificationService
from tests.test_gap_fade_5m import CONTROLS, candle, indicators

# --- a stop at the entry ---------------------------------------------------------


def test_a_stop_at_the_entry_is_refused_and_does_not_divide_by_zero():
    found = rules.eligibility(
        Decimal("100"), Decimal("100"), Decimal("2"), Decimal("100"), Decimal("110"), quantity=1
    )
    assert any("1 to 3" in reason for reason in found)
    checks, blocks, room = rules.limit_checks(
        ManualDeskSettings(), [], 0.0, Decimal("500000"), "T", "TEST", "Bank", Decimal("100"), Decimal("100"), 1, 50.0
    )
    assert checks and room >= 0


# --- gap fade: a blank stop override is not an override --------------------------


def test_blank_exit_rules_still_use_the_first_candles_high_as_the_stop():
    saved_blank = {"target_rr": 2.0, "min_stop_distance_percent": None, "stop_atr_multiple": None}
    controls = {**CONTROLS, "min_stop_distance_percent": 5.0, "exit_rules": saved_blank}
    signal = extra.evaluate_gap_fade_5m(
        candle(6, 386.5, 386.6, 385.0, 385.5), indicators(), {}, controls, extra.GF5_ARMED
    )
    assert signal.stop_price == Decimal("395.0")


# --- Telegram refuses the markup ------------------------------------------------


def _refusing(status_code: int, sent: list[dict]):
    async def call(method, body):
        sent.append(dict(body))
        if "parse_mode" in body:
            request = httpx.Request("POST", "https://api.telegram.org")
            cause = httpx.HTTPStatusError("x", request=request, response=httpx.Response(status_code, request=request))
            raise TelegramError("Telegram API request failed") from cause
        return {"ok": True}

    return call


def _service(monkeypatch, status_code: int, sent: list[dict]) -> TelegramNotificationService:
    service = TelegramNotificationService(SimpleNamespace(telegram_chat_id="1", telegram_bot_token="t"))
    monkeypatch.setattr(service, "_call", _refusing(status_code, sent))
    return service


async def test_an_alert_telegram_cannot_parse_is_sent_as_plain_text(monkeypatch):
    sent: list[dict] = []
    text = "<b>SCANNER STOPPED</b>\n<code><Response [502]> &amp; more</code>"
    await _service(monkeypatch, 400, sent).send_message(text, parse_mode="HTML")
    assert sent[1] == {
        "chat_id": "1",
        "text": "SCANNER STOPPED\n<Response [502]> & more",
        "disable_web_page_preview": True,
    }


async def test_any_other_failure_is_not_sent_twice(monkeypatch):
    sent: list[dict] = []
    with pytest.raises(TelegramError):
        await _service(monkeypatch, 500, sent).send_message("<b>x</b>", parse_mode="HTML")
    assert len(sent) == 1


# --- the event stream follows the sign-in ---------------------------------------


async def test_the_event_stream_closes_for_a_signed_out_or_deactivated_user():
    settings = SimpleNamespace(jwt_secret="test-secret-long-enough-for-hs256-signing", access_token_minutes=15)
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        user = User(email=f"ws-{uuid4().hex}@example.com", password_hash="x", role=UserRole.VIEWER, is_active=True)
        session.add(user)
        await session.flush()
        row = UserSession(user_id=user.id, refresh_token_hash=uuid4().hex, expires_at=now + timedelta(hours=1))
        session.add(row)
        await session.commit()
        ids = user.id, row.id
    holder = SimpleNamespace(id=ids[0], role=UserRole.VIEWER)
    token = create_access_token(holder, ids[1], settings)
    assert await events._session_open(token, settings) is True

    async with SessionLocal() as session:
        (await session.get(UserSession, ids[1])).revoked_at = now
        await session.commit()
    assert await events._session_open(token, settings) is False

    async with SessionLocal() as session:
        (await session.get(UserSession, ids[1])).revoked_at = None
        (await session.get(User, ids[0])).is_active = False
        await session.commit()
    assert await events._session_open(token, settings) is False
