"""Upstox Portfolio Streamer (/v2/feed/portfolio-stream-feed) — Part 6.1.

Strictly a read-only event observer + durable event log running on the NAS API
plane alongside existing REST reconciliation (which remains untouched).

Guarantees:
1. NEVER places, modifies, or cancels any broker order.
2. Persist-before-mutate: every normalized order/position event is durably
   committed to PostgreSQL ``audit_logs`` BEFORE Redis state or pub/sub updates.
3. Deduplication: deterministic SHA-256 event keys prevent double processing
   across WebSocket reconnects or duplicate broker broadcasts.
4. Monotonic ordering per ``order_id``: terminal states (COMPLETE, REJECTED,
   CANCELLED) never regress to OPEN/PARTIALLY_FILLED, and ``filled_quantity``
   never decreases.
5. Bounded queue, heartbeats, and exponential backoff auto-reconnect.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import structlog
from redis.asyncio import Redis

from app.core.config import Settings
from app.db.models import AuditLog
from app.db.session import SessionLocal
from app.services.trading_calendar import MARKET_TIMEZONE

PORTFOLIO_STATE_KEY = "portfolio_stream:state"
PORTFOLIO_HEARTBEAT_KEY = "portfolio_stream:heartbeat"
PORTFOLIO_RECENT_KEY = "portfolio_stream:recent"
PORTFOLIO_ORDER_STATE_KEY = "portfolio_stream:orders"
PORTFOLIO_POSITION_STATE_KEY = "portfolio_stream:positions"
PORTFOLIO_METRICS_KEY = "portfolio_stream:metrics"
PORTFOLIO_SEEN_PREFIX = "portfolio_stream:seen:"
PORTFOLIO_EVENTS_CHANNEL = "portfolio:events"

SEEN_TTL_SECONDS = 60 * 60 * 24
RECENT_MAX_ITEMS = 200
# How long the order and position hashes live before starting again. They exist
# to order a session's updates and to show the latest; the audit log keeps all.
STATE_DAYS = 7
HEARTBEAT_INTERVAL_SECONDS = 30
HEARTBEAT_TTL_SECONDS = 120
# How often an open stream checks that it is still on the intraday desk's account.
ACCOUNT_CHECK_SECONDS = 60

TERMINAL_ORDER_STATUSES = frozenset({"COMPLETE", "REJECTED", "CANCELLED"})

_STATUS_MAP: dict[str, str] = {
    "complete": "COMPLETE",
    "completed": "COMPLETE",
    "filled": "COMPLETE",
    "rejected": "REJECTED",
    "cancelled": "CANCELLED",
    "canceled": "CANCELLED",
    "open": "OPEN",
    "trigger pending": "OPEN",
    "validation pending": "OPEN",
    "put order req received": "OPEN",
    "open pending": "OPEN",
    "modify pending": "OPEN",
    "modify validation pending": "OPEN",
    "modified": "OPEN",
    "not modified": "OPEN",
    "cancel pending": "OPEN",
    "not cancelled": "OPEN",
    "not canceled": "OPEN",
    "after market order req received": "OPEN",
    "partially filled": "PARTIALLY_FILLED",
    "partial": "PARTIALLY_FILLED",
}


def _decimal_str(value: object) -> str | None:
    if value is None or value == "":
        return None
    try:
        return str(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _int_val(value: object, default: int = 0) -> int:
    try:
        return int(value) if value is not None and value != "" else default
    except (ValueError, TypeError):
        return default


def canonical_order_status(raw_status: str | None, filled_qty: int = 0, pending_qty: int = 0) -> str:
    """Map Upstox order status text into canonical OMS states."""
    cleaned = (raw_status or "").strip().lower()
    mapped = _STATUS_MAP.get(cleaned)
    if mapped == "OPEN" and filled_qty > 0 and pending_qty > 0:
        return "PARTIALLY_FILLED"
    if mapped:
        return mapped
    if "reject" in cleaned:
        return "REJECTED"
    if "cancel" in cleaned:
        return "CANCELLED"
    if "complete" in cleaned or "filled" in cleaned:
        return "PARTIALLY_FILLED" if pending_qty > 0 else "COMPLETE"
    if filled_qty > 0 and pending_qty > 0:
        return "PARTIALLY_FILLED"
    return "UNKNOWN"


@dataclass(frozen=True)
class PortfolioStreamEvent:
    """Normalized order or position update from Upstox Portfolio Streamer."""

    event_key: str
    update_type: str  # "order" | "position"
    order_id: str | None
    exchange_order_id: str | None
    instrument_token: str | None
    symbol: str | None
    side: str | None
    order_type: str | None
    raw_status: str | None
    canonical_status: str
    status_message: str | None
    quantity: int
    filled_quantity: int
    pending_quantity: int
    average_price: str | None
    limit_price: str | None
    trigger_price: str | None
    realised_pnl: str | None
    unrealised_pnl: str | None
    exchange_timestamp: str | None
    received_at: str
    tag: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_key": self.event_key,
            "update_type": self.update_type,
            "order_id": self.order_id,
            "exchange_order_id": self.exchange_order_id,
            "instrument_token": self.instrument_token,
            "symbol": self.symbol,
            "side": self.side,
            "order_type": self.order_type,
            "raw_status": self.raw_status,
            "canonical_status": self.canonical_status,
            "status_message": self.status_message,
            "quantity": self.quantity,
            "filled_quantity": self.filled_quantity,
            "pending_quantity": self.pending_quantity,
            "average_price": self.average_price,
            "limit_price": self.limit_price,
            "trigger_price": self.trigger_price,
            "realised_pnl": self.realised_pnl,
            "unrealised_pnl": self.unrealised_pnl,
            "exchange_timestamp": self.exchange_timestamp,
            "received_at": self.received_at,
            "tag": self.tag,
        }


def _compute_event_key(fields: tuple[object, ...]) -> str:
    h = hashlib.sha256()
    for part in fields:
        h.update(str(part or "").encode("utf-8"))
        h.update(b"|")
    return h.hexdigest()[:32]


def normalize_portfolio_message(
    raw: str | bytes | dict[str, Any] | list[Any],
    *,
    received_at: datetime | None = None,
) -> list[PortfolioStreamEvent]:
    """Parse raw Upstox Portfolio Streamer messages into normalized events."""
    now_iso = (received_at or datetime.now(UTC)).isoformat()
    data: Any = raw
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []

    items = data if isinstance(data, list) else [data]
    events: list[PortfolioStreamEvent] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        update_type = str(item.get("update_type") or "").strip().lower()
        if not update_type:
            if item.get("order_id") or item.get("order_ref_id"):
                update_type = "order"
            elif "realised" in item or "unrealised" in item or "day_buy_value" in item:
                update_type = "position"
            else:
                continue

        if update_type == "order":
            order_id = str(item.get("order_id") or item.get("order_ref_id") or "").strip() or None
            exch_id = str(item.get("exchange_order_id") or "").strip() or None
            token = str(item.get("instrument_token") or "").strip() or None
            symbol = str(item.get("trading_symbol") or item.get("tradingsymbol") or "").strip() or None
            side = str(item.get("transaction_type") or "").strip().upper() or None
            order_type = str(item.get("order_type") or "").strip().upper() or None
            qty = _int_val(item.get("quantity"))
            filled = _int_val(item.get("filled_quantity"))
            pending = _int_val(item.get("pending_quantity"), max(qty - filled, 0))
            raw_status = str(item.get("status") or "").strip() or None
            canon = canonical_order_status(raw_status, filled_qty=filled, pending_qty=pending)
            avg_px = _decimal_str(item.get("average_price"))
            limit_px = _decimal_str(item.get("price"))
            trig_px = _decimal_str(item.get("trigger_price"))
            exch_ts = str(item.get("exchange_timestamp") or item.get("order_timestamp") or "").strip() or None
            msg = str(item.get("status_message") or "").strip() or None
            tag = str(item.get("tag") or "").strip() or None
            event_key = _compute_event_key(
                ("order", order_id, canon, raw_status, qty, filled, pending, avg_px, exch_ts, msg)
            )
            events.append(
                PortfolioStreamEvent(
                    event_key=event_key,
                    update_type="order",
                    order_id=order_id,
                    exchange_order_id=exch_id,
                    instrument_token=token,
                    symbol=symbol,
                    side=side,
                    order_type=order_type,
                    raw_status=raw_status,
                    canonical_status=canon,
                    status_message=msg,
                    quantity=qty,
                    filled_quantity=filled,
                    pending_quantity=pending,
                    average_price=avg_px,
                    limit_price=limit_px,
                    trigger_price=trig_px,
                    realised_pnl=None,
                    unrealised_pnl=None,
                    exchange_timestamp=exch_ts,
                    received_at=now_iso,
                    tag=tag,
                )
            )
        elif update_type == "position":
            token = str(item.get("instrument_token") or "").strip() or None
            symbol = str(item.get("trading_symbol") or item.get("tradingsymbol") or "").strip() or None
            qty = _int_val(item.get("quantity"))
            avg_px = _decimal_str(item.get("average_price"))
            realised = _decimal_str(item.get("realised"))
            unrealised = _decimal_str(item.get("unrealised"))
            product = str(item.get("product") or "").strip().upper() or None
            exch_ts = str(item.get("exchange_timestamp") or "").strip() or None
            event_key = _compute_event_key(("position", token, product, qty, avg_px, realised, unrealised, exch_ts))
            events.append(
                PortfolioStreamEvent(
                    event_key=event_key,
                    update_type="position",
                    order_id=None,
                    exchange_order_id=None,
                    instrument_token=token,
                    symbol=symbol,
                    side="LONG" if qty > 0 else ("SHORT" if qty < 0 else "FLAT"),
                    order_type=product,
                    raw_status="POSITION",
                    canonical_status="OPEN" if qty != 0 else "FLAT",
                    status_message=None,
                    quantity=abs(qty),
                    filled_quantity=abs(qty),
                    pending_quantity=0,
                    average_price=avg_px,
                    limit_price=None,
                    trigger_price=None,
                    realised_pnl=realised,
                    unrealised_pnl=unrealised,
                    exchange_timestamp=exch_ts,
                    received_at=now_iso,
                )
            )
    return events


def is_out_of_order(previous: dict[str, Any] | None, incoming: PortfolioStreamEvent) -> bool:
    """Enforce monotonic order state progression for an ``order_id``."""
    if previous is None or incoming.update_type != "order":
        return False
    prev_status = str(previous.get("canonical_status") or "")
    prev_filled = _int_val(previous.get("filled_quantity"))
    # 1. Terminal state can never revert to a non-terminal state.
    if prev_status in TERMINAL_ORDER_STATUSES and incoming.canonical_status not in TERMINAL_ORDER_STATUSES:
        return True
    # 2. Filled quantity for an order is monotonically non-decreasing.
    if incoming.filled_quantity < prev_filled:
        return True
    # 3. Earlier exchange timestamp with no progress in fill or status is stale.
    prev_ts = previous.get("exchange_timestamp")
    return bool(
        prev_ts
        and incoming.exchange_timestamp
        and incoming.exchange_timestamp < str(prev_ts)
        and incoming.filled_quantity == prev_filled
        and incoming.canonical_status == prev_status
    )


@dataclass(frozen=True)
class IngestResult:
    accepted: bool
    reason: str  # "persisted" | "duplicate" | "out_of_order" | "persist_failed"


def state_expiry(now: datetime) -> datetime:
    """6:00 AM IST ``STATE_DAYS`` ahead: never during a session, when the order state is being compared against."""
    day = now.astimezone(MARKET_TIMEZONE).date() + timedelta(days=STATE_DAYS)
    return datetime.combine(day, time(6, 0), tzinfo=MARKET_TIMEZONE)


class PortfolioStreamIngestor:
    """Deduplicates, validates order, persists durably FIRST, then updates Redis state."""

    def __init__(
        self,
        redis: Redis,
        session_factory: Callable[[], Any] = SessionLocal,
    ) -> None:
        self._redis = redis
        self._session_factory = session_factory
        self._logger = structlog.get_logger("upstox.portfolio_stream")

    async def ingest(self, event: PortfolioStreamEvent) -> IngestResult:
        # 1. Deduplication check
        seen_key = f"{PORTFOLIO_SEEN_PREFIX}{event.event_key}"
        is_new = await self._redis.set(seen_key, "1", ex=SEEN_TTL_SECONDS, nx=True)
        if not is_new:
            await self._redis.hincrby(PORTFOLIO_METRICS_KEY, "duplicates_dropped", 1)
            return IngestResult(accepted=False, reason="duplicate")

        # 2. Monotonic ordering check for order updates
        if event.update_type == "order" and event.order_id:
            prev_raw = await self._redis.hget(PORTFOLIO_ORDER_STATE_KEY, event.order_id)
            prev_state = json.loads(prev_raw) if prev_raw else None
            if is_out_of_order(prev_state, event):
                await self._redis.hincrby(PORTFOLIO_METRICS_KEY, "out_of_order_dropped", 1)
                self._logger.warning(
                    "portfolio_stream.out_of_order_dropped",
                    order_id=event.order_id,
                    prev_status=prev_state.get("canonical_status") if prev_state else None,
                    incoming_status=event.canonical_status,
                )
                return IngestResult(accepted=False, reason="out_of_order")

        # 3. PERSIST FIRST to durable PostgreSQL AuditLog BEFORE mutating state
        payload = event.as_dict()
        try:
            async with self._session_factory() as session:
                session.add(
                    AuditLog(
                        user_id=None,
                        event_type=f"portfolio_stream.{event.update_type}",
                        metadata_json=payload,
                    )
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - fail closed: never mutate state if persistence fails
            # Release dedup key so a retry after DB recovery can persist cleanly.
            with contextlib.suppress(Exception):
                await self._redis.delete(seen_key)
                await self._redis.hincrby(PORTFOLIO_METRICS_KEY, "persist_failures", 1)
            self._logger.error(
                "portfolio_stream.persist_failed",
                event_key=event.event_key,
                error=f"{type(exc).__name__}: {exc}",
            )
            return IngestResult(accepted=False, reason="persist_failed")

        # 4. Update Redis live state, rolling ring buffer, metrics, and pub/sub
        pipe = self._redis.pipeline()
        serialized = json.dumps(payload)
        pipe.lpush(PORTFOLIO_RECENT_KEY, serialized)
        pipe.ltrim(PORTFOLIO_RECENT_KEY, 0, RECENT_MAX_ITEMS - 1)
        pipe.hincrby(PORTFOLIO_METRICS_KEY, "persisted", 1)
        if event.update_type == "order" and event.order_id:
            pipe.hset(PORTFOLIO_ORDER_STATE_KEY, event.order_id, serialized)
            pipe.expireat(PORTFOLIO_ORDER_STATE_KEY, state_expiry(datetime.now(UTC)), nx=True)
            if event.canonical_status == "PARTIALLY_FILLED":
                pipe.hincrby(PORTFOLIO_METRICS_KEY, "partial_fills", 1)
            elif event.canonical_status == "REJECTED":
                pipe.hincrby(PORTFOLIO_METRICS_KEY, "rejections", 1)
            elif event.canonical_status == "COMPLETE":
                pipe.hincrby(PORTFOLIO_METRICS_KEY, "fills_complete", 1)
        elif event.update_type == "position" and event.instrument_token:
            pipe.hset(PORTFOLIO_POSITION_STATE_KEY, event.instrument_token, serialized)
            pipe.expireat(PORTFOLIO_POSITION_STATE_KEY, state_expiry(datetime.now(UTC)), nx=True)
        pipe.publish(PORTFOLIO_EVENTS_CHANNEL, serialized)
        await pipe.execute()
        return IngestResult(accepted=True, reason="persisted")


class UpstoxPortfolioStreamerService:
    """Managed background supervisor for Upstox /v2/feed/portfolio-stream-feed."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._logger = structlog.get_logger("upstox.portfolio_stream")
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._supervise(), name="upstox-portfolio-streamer")

    async def stop(self) -> None:
        self._stop.set()
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        self._task = None

    async def _set_state(self, redis: Redis, status: str, detail: str) -> None:
        with contextlib.suppress(Exception):
            await redis.hset(
                PORTFOLIO_STATE_KEY,
                mapping={
                    "status": status,
                    "detail": detail,
                    "updated_at": datetime.now(UTC).isoformat(),
                    "provider": "UPSTOX",
                },
            )

    async def _heartbeat_loop(self, redis: Redis, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set() and not self._stop.is_set():
            with contextlib.suppress(Exception):
                await redis.set(PORTFOLIO_HEARTBEAT_KEY, datetime.now(UTC).isoformat(), ex=HEARTBEAT_TTL_SECONDS)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=HEARTBEAT_INTERVAL_SECONDS)

    async def _run_session(
        self,
        redis: Redis,
        ingestor: PortfolioStreamIngestor,
        token: str,
        upstox_client: Any,
    ) -> bool:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=1024)
        session_stop = asyncio.Event()
        hb_task = asyncio.create_task(self._heartbeat_loop(redis, session_stop))
        was_connected = False

        def _enqueue(msg: Any) -> None:
            try:
                queue.put_nowait(msg)
            except asyncio.QueueFull:
                self._logger.warning("portfolio_stream.queue_full")

        def _on_message(msg: Any) -> None:
            if not loop.is_closed():
                loop.call_soon_threadsafe(_enqueue, msg)

        def _on_open() -> None:
            nonlocal was_connected
            was_connected = True
            if not loop.is_closed():
                asyncio.run_coroutine_threadsafe(
                    self._set_state(redis, "CONNECTED", "Connected to Upstox /v2/feed/portfolio-stream-feed"),
                    loop,
                )

        def _on_close(*_args: Any) -> None:
            if not loop.is_closed():
                loop.call_soon_threadsafe(session_stop.set)

        def _on_error(err: Any) -> None:
            self._logger.warning("portfolio_stream.error", error=str(err))
            if not loop.is_closed():
                loop.call_soon_threadsafe(session_stop.set)

        async def _consume() -> None:
            while not session_stop.is_set() or not queue.empty():
                try:
                    raw = await asyncio.wait_for(queue.get(), timeout=0.5)
                except TimeoutError:
                    continue
                try:
                    for ev in normalize_portfolio_message(raw):
                        await ingestor.ingest(ev)
                except Exception:  # noqa: BLE001
                    self._logger.exception("portfolio_stream.ingest_failed")
                finally:
                    queue.task_done()

        consumer = asyncio.create_task(_consume())
        cfg = upstox_client.Configuration()
        cfg.access_token = token
        streamer = upstox_client.PortfolioDataStreamer(
            upstox_client.ApiClient(cfg),
            order_update=True,
            position_update=True,
            holding_update=False,
            gtt_update=False,
        )
        streamer.on("open", _on_open)
        streamer.on("message", _on_message)
        streamer.on("close", _on_close)
        streamer.on("error", _on_error)
        streamer.on("autoReconnectStopped", _on_close)

        await self._set_state(redis, "CONNECTING", "Opening Upstox Portfolio Streamer")
        try:
            streamer.connect()
            checked = loop.time()
            while not session_stop.is_set() and not self._stop.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(session_stop.wait(), timeout=2.0)
                if loop.time() - checked >= ACCOUNT_CHECK_SECONDS:
                    checked = loop.time()
                    with contextlib.suppress(Exception):
                        current = await self._token()
                        if current and current != token:
                            break  # a new login, or the desk moved to the other account
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._logger.warning("portfolio_stream.disconnected", error=f"{type(exc).__name__}: {exc}")
        finally:
            session_stop.set()
            with contextlib.suppress(Exception):
                streamer.disconnect()
            for t in (consumer, hb_task):
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
        return was_connected

    async def _token(self) -> str | None:
        """Today's token of the account the intraday desk's orders go to."""
        from app.services.live_execution_gateway import upstox_token_for

        async with SessionLocal() as session:
            return await upstox_token_for(self._settings, session)

    async def _supervise(self) -> None:
        redis = Redis.from_url(str(self._settings.redis_url), decode_responses=True)
        ingestor = PortfolioStreamIngestor(redis)
        backoff = 5
        try:
            while not self._stop.is_set():
                try:
                    token = await self._token()
                except Exception:  # noqa: BLE001 - never another account's token: wait for this one
                    token = None
                if not token:
                    await self._set_state(redis, "WAITING_TOKEN", "No active Upstox access token stored")
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._stop.wait(), timeout=60)
                    continue

                try:
                    import upstox_client
                except ImportError:
                    await self._set_state(redis, "UNAVAILABLE", "upstox_client SDK unavailable")
                    return

                connected = await self._run_session(redis, ingestor, token, upstox_client)
                backoff = 5 if (self._stop.is_set() or connected) else backoff

                if not self._stop.is_set():
                    await self._set_state(redis, "RECONNECTING", f"Reconnecting in {backoff}s")
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                    backoff = min(backoff * 2, 60)
        finally:
            await self._set_state(redis, "STOPPED", "Portfolio streamer stopped")
            await redis.aclose()


async def read_portfolio_stream_status(redis: Redis | None, limit: int = 25) -> dict[str, Any]:
    """Read live Portfolio Streamer state, heartbeat, metrics, and recent events from Redis."""
    if redis is None:
        return {
            "enabled": False,
            "status": "offline",
            "detail": "Redis unavailable",
            "last_heartbeat": None,
            "metrics": {},
            "recent_events": [],
        }
    state = await redis.hgetall(PORTFOLIO_STATE_KEY)
    hb = await redis.get(PORTFOLIO_HEARTBEAT_KEY)
    metrics_raw = await redis.hgetall(PORTFOLIO_METRICS_KEY)
    recent_raw = await redis.lrange(PORTFOLIO_RECENT_KEY, 0, max(limit - 1, 0))
    recent: list[dict[str, Any]] = []
    for item in recent_raw:
        with contextlib.suppress(json.JSONDecodeError, TypeError):
            recent.append(json.loads(item))
    return {
        "enabled": bool(state),
        "status": (state.get("status") or "not_started").lower() if state else "not_started",
        "detail": state.get("detail", "Portfolio streamer not enabled or awaiting token") if state else "Portfolio streamer disabled",
        "updated_at": state.get("updated_at") if state else None,
        "last_heartbeat": hb,
        "metrics": {k: _int_val(v) for k, v in metrics_raw.items()},
        "recent_events": recent,
    }
