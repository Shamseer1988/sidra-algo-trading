"""Authenticated scanner event fan-out for the protected terminal."""

import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from uuid import UUID

import jwt
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, status
from redis.asyncio import Redis

from app.api.deps import current_user
from app.core.config import get_settings
from app.db.models import User, UserSession
from app.db.session import SessionLocal
from app.services.auth import decode_access_token

router = APIRouter(tags=["Events"])
SCANNER_EVENTS_CHANNEL = "scanner:events"
# How often an open stream is checked for a signed-out or deactivated user.
SESSION_RECHECK_SECONDS = 60.0
logger = logging.getLogger(__name__)


async def _session_open(token: str, settings) -> bool:  # noqa: ANN001
    """Is the sign-in behind this stream still good. Unreadable answers no; the client reconnects.

    The access token's own expiry is not looked at again: it is short, and the
    stream rightly outlives it for as long as the session does.
    """
    try:
        claims = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], options={"verify_exp": False})
        async with SessionLocal() as session:
            row = await session.get(UserSession, UUID(claims["sid"]))
            if row is None or row.revoked_at or row.expires_at <= datetime.now(UTC):
                return False
            user = await session.get(User, row.user_id)
            return bool(user and user.is_active)
    except Exception:  # noqa: BLE001
        logger.warning("events.session_check_failed", exc_info=True)
        return False


@router.websocket("/events/scanner")
async def scanner_events(websocket: WebSocket) -> None:
    """Stream paper-signal notices only after validating the HttpOnly session cookie."""
    settings = get_settings()
    token = websocket.cookies.get("access_token")
    try:
        if not token:
            raise jwt.InvalidTokenError("missing session")
        decode_access_token(token, settings)
        async with SessionLocal() as session:
            await current_user(session, settings, token)
    except (jwt.InvalidTokenError, HTTPException):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    await websocket.accept()
    redis = Redis.from_url(str(settings.redis_url), decode_responses=True)
    pubsub = redis.pubsub()
    await pubsub.subscribe(SCANNER_EVENTS_CHANNEL)
    checked = time.monotonic()
    try:
        while True:
            if time.monotonic() - checked >= SESSION_RECHECK_SECONDS:
                if not await _session_open(token, settings):
                    await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
                    break
                checked = time.monotonic()
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=15.0)
            if message and isinstance(message.get("data"), str):
                await websocket.send_text(message["data"])
            else:
                await websocket.send_text(json.dumps({"type": "heartbeat"}))
            await asyncio.sleep(0)
    except WebSocketDisconnect:
        pass
    finally:
        await pubsub.unsubscribe(SCANNER_EVENTS_CHANNEL)
        await pubsub.aclose()
        await redis.aclose()
