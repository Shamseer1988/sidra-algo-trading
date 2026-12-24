import enum
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class UserRole(enum.StrEnum):
    ADMIN = "ADMIN"
    TRADER = "TRADER"
    VIEWER = "VIEWER"


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(Enum(UserRole, name="user_role"), default=UserRole.ADMIN)
    is_active: Mapped[bool] = mapped_column(default=True)
    failed_login_count: Mapped[int] = mapped_column(default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserSession(TimestampMixin, Base):
    __tablename__ = "user_sessions"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    refresh_token_hash: Mapped[str] = mapped_column(String(255), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)


class LoginHistory(Base):
    __tablename__ = "login_history"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    email_attempted: Mapped[str] = mapped_column(String(320), index=True)
    success: Mapped[bool]
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_created_event", "created_at", "event_type"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    event_type: Mapped[str] = mapped_column(String(100), index=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)


class ApplicationSetting(TimestampMixin, Base):
    """Versioned application settings. Secrets are never persisted in this table."""

    __tablename__ = "application_settings"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_by_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


class SettingRevision(Base):
    """Every saved version of a settings row, and which keys the save changed.

    Two things need this and neither is served by ``application_settings``
    alone, which holds only the current value and a row-level ``updated_at``.

    An operator asking "when did I last change the daily loss stop" is asking
    about one key, not about the row. ``changed_keys`` is what answers it.

    And a trade has to be explicable by the settings that produced it. The full
    ``value`` snapshot is kept rather than a diff, because reconstructing a
    historical configuration by replaying diffs is the kind of thing that works
    until the one time it matters.

    Append-only by intent: nothing updates or deletes a revision. A settings
    history that can be edited is not a history.
    """

    __tablename__ = "setting_revisions"
    __table_args__ = (Index("ix_setting_revisions_key_created", "key", "created_at"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    key: Mapped[str] = mapped_column(String(120), index=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    # The keys whose values differ from the previous revision. Empty on the
    # first one, where everything is new and nothing has changed.
    changed_keys: Mapped[list] = mapped_column(JSON, default=list)
    # Loosened limits, named. Tightening needs no explanation later; raising a
    # ceiling is the change somebody may have to account for.
    risk_increased: Mapped[list] = mapped_column(JSON, default=list)
    changed_by_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class BrokerCredential(TimestampMixin, Base):
    """Encrypted server-side connector credential; never serialized by an API route."""

    __tablename__ = "broker_credentials"

    provider: Mapped[str] = mapped_column(String(40), primary_key=True)
    encrypted_access_token: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_by_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


class InstrumentMasterRefresh(Base):
    __tablename__ = "instrument_master_refreshes"
    __table_args__ = (Index("ix_instrument_master_refreshes_provider_fetched", "provider", "fetched_at"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    provider: Mapped[str] = mapped_column(String(40), index=True)
    source_url: Mapped[str] = mapped_column(String(500))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    payload_sha256: Mapped[str] = mapped_column(String(64))
    instrument_count: Mapped[int] = mapped_column(Integer)
    configured_keys: Mapped[dict] = mapped_column(JSON, default=dict)
    missing_keys: Mapped[list] = mapped_column(JSON, default=list)


class TelegramAlert(TimestampMixin, Base):
    __tablename__ = "telegram_alerts"
    __table_args__ = (Index("ix_telegram_alerts_created_status", "created_at", "status"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    correlation_id: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    alert_type: Mapped[str] = mapped_column(String(60), index=True)
    chat_id: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(30), index=True)
    telegram_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    failure_detail: Mapped[str | None] = mapped_column(String(255), nullable=True)


class TelegramInboundEvent(Base):
    __tablename__ = "telegram_inbound_events"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    telegram_update_id: Mapped[int] = mapped_column(unique=True, index=True)
    event_type: Mapped[str] = mapped_column(String(60), index=True)
    sender_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chat_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    accepted: Mapped[bool] = mapped_column(default=False)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class TradeApprovalIntent(TimestampMixin, Base):
    __tablename__ = "trade_approval_intents"
    __table_args__ = (Index("ix_trade_approval_intents_status_created", "status", "created_at"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    reference_id: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    decision: Mapped[str] = mapped_column(String(20), index=True)
    source: Mapped[str] = mapped_column(String(30))
    requester_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="RECORDED", index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    risk_revalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submission_block_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)


class LiveReadinessCheck(Base):
    """Immutable record of a live-readiness review; it cannot activate trading."""

    __tablename__ = "live_readiness_checks"
    __table_args__ = (Index("ix_live_readiness_checks_created_status", "created_at", "status"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    status: Mapped[str] = mapped_column(String(30), default="HELD", index=True)
    overall_ready: Mapped[bool] = mapped_column(default=False)
    gate_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    checked_by_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class MarketCandle(Base):
    """An immutable, completed OHLCV candle; no partial candles are stored here."""

    __tablename__ = "market_candles"
    __table_args__ = (
        UniqueConstraint("instrument_token", "timeframe_seconds", "opened_at", name="uq_market_candle_bucket"),
        Index("ix_market_candles_instrument_opened", "instrument_token", "opened_at"),
        Index("ix_market_candles_warmup", "timeframe_seconds", "session_date", "instrument_token", "opened_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    timeframe_seconds: Mapped[int] = mapped_column(Integer)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    open: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    high: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    low: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    close: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    volume: Mapped[int] = mapped_column(BigInteger, default=0)
    tick_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class MarketIndicatorSnapshot(Base):
    """Versionable derived values for the latest completed candle of an instrument."""

    __tablename__ = "market_indicator_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "instrument_token", "timeframe_seconds", "candle_opened_at", name="uq_market_indicator_snapshot"
        ),
        Index("ix_market_indicator_snapshots_instrument_created", "instrument_token", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    timeframe_seconds: Mapped[int] = mapped_column(Integer)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    candle_opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    values: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class PaperSignal(TimestampMixin, Base):
    """A scanner decision for paper tracking only; it is not an order or position."""

    __tablename__ = "paper_signals"
    __table_args__ = (
        UniqueConstraint("signal_key", name="uq_paper_signal_key"),
        Index("ix_paper_signals_session_status", "session_date", "status"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    signal_key: Mapped[str] = mapped_column(String(180), unique=True, index=True)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    candle_opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    strategy_version: Mapped[str] = mapped_column(String(80))
    side: Mapped[str] = mapped_column(String(10), index=True)
    status: Mapped[str] = mapped_column(String(30), default="PAPER_RECORDED", index=True)
    entry_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    stop_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    target_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    quantity: Mapped[int] = mapped_column(Integer)
    risk_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    score: Mapped[int] = mapped_column(Integer)
    score_breakdown: Mapped[dict] = mapped_column(JSON, default=dict)
    strategy_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    indicator_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    alert_detail: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Which book this signal belongs to: INTRADAY or SWING (app.services.desks).
    # Written when the signal is, never inferred later -- the product cannot
    # tell the desks apart, because intraday without leverage is DELIVERY too.
    # Every row older than the column is intraday, hence the server default.
    desk: Mapped[str] = mapped_column(String(16), default="INTRADAY", server_default="INTRADAY")


class ScannerEvaluation(TimestampMixin, Base):
    """One auditable strategy evaluation, including non-signalling decisions."""

    __tablename__ = "scanner_evaluations"
    __table_args__ = (
        UniqueConstraint("evaluation_key", name="uq_scanner_evaluation_key"),
        Index("ix_scanner_evaluations_session_status", "session_date", "status"),
        Index("ix_scanner_evaluations_instrument_created", "instrument_token", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    evaluation_key: Mapped[str] = mapped_column(String(220), unique=True, index=True)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    candle_opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    strategy_id: Mapped[str] = mapped_column(String(100), index=True)
    strategy_name: Mapped[str] = mapped_column(String(120))
    strategy_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), index=True)
    decision_state: Mapped[str] = mapped_column(String(40))
    side: Mapped[str | None] = mapped_column(String(10), nullable=True)
    reason: Mapped[str] = mapped_column(Text)
    failed_conditions: Mapped[list] = mapped_column(JSON, default=list)
    data_quality_state: Mapped[str] = mapped_column(String(20), default="MISSING")
    candle_close: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    candle_volume: Mapped[int] = mapped_column(BigInteger, default=0)
    score: Mapped[int] = mapped_column(Integer, default=0)
    score_breakdown: Mapped[dict] = mapped_column(JSON, default=dict)
    strategy_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    indicator_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    entry_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    risk_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)


class PaperSignalOutcome(TimestampMixin, Base):
    """Paper-only post-signal outcome derived from later completed candles."""

    __tablename__ = "paper_signal_outcomes"
    __table_args__ = (UniqueConstraint("paper_signal_id", name="uq_paper_signal_outcome_signal"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    paper_signal_id: Mapped[UUID] = mapped_column(ForeignKey("paper_signals.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(30), default="OPEN", index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    realized_r: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    mfe_r: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=0)
    mae_r: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=0)


class PaperOrder(TimestampMixin, Base):
    """A simulated order only. It has no broker identifier or submission path."""

    __tablename__ = "paper_orders"
    __table_args__ = (
        UniqueConstraint("client_order_id", name="uq_paper_orders_client_order_id"),
        UniqueConstraint("paper_signal_id", "order_role", name="uq_paper_orders_signal_role"),
        Index("ix_paper_orders_session_status", "session_date", "status"),
        Index("ix_paper_orders_instrument_status", "instrument_token", "status"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    paper_signal_id: Mapped[UUID] = mapped_column(ForeignKey("paper_signals.id", ondelete="CASCADE"), index=True)
    oms_order_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("oms_orders.id", ondelete="SET NULL"), unique=True, nullable=True
    )
    client_order_id: Mapped[str] = mapped_column(String(180), unique=True, index=True)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    strategy_version: Mapped[str] = mapped_column(String(80))
    side: Mapped[str] = mapped_column(String(10), index=True)
    order_type: Mapped[str] = mapped_column(String(20))
    order_role: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(30), default="PENDING", index=True)
    quantity: Mapped[int] = mapped_column(Integer)
    filled_quantity: Mapped[int] = mapped_column(Integer, default=0)
    average_fill_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    limit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    eligible_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fee_total: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    rejection_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    simulation_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)


class PaperFill(TimestampMixin, Base):
    """An immutable simulated fill and its complete cost breakdown."""

    __tablename__ = "paper_fills"
    __table_args__ = (
        UniqueConstraint("fill_key", name="uq_paper_fills_fill_key"),
        Index("ix_paper_fills_order_occurred", "paper_order_id", "occurred_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    paper_order_id: Mapped[UUID] = mapped_column(ForeignKey("paper_orders.id", ondelete="CASCADE"), index=True)
    fill_key: Mapped[str] = mapped_column(String(220), unique=True, index=True)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    side: Mapped[str] = mapped_column(String(10))
    quantity: Mapped[int] = mapped_column(Integer)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    gross_value: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    slippage_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    brokerage: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    stt: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    exchange_charge: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    gst: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    sebi_charge: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    stamp_duty: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    total_fees: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class SessionHalt(Base):
    """The day the money said stop, recorded once per mode.

    Written the first time a session's P&L reaches the profit target or the loss
    limit. Its existence is the answer: every later check reads it rather than
    recomputing, which is what makes the stop a stop.

    Recomputing would be wrong in a specific and expensive way. Session P&L
    counts open positions, so a winner showing +2,200 can close at +800 — and a
    day that had been told it was finished would quietly start trading again.

    ``mode`` is PAPER or LIVE, and they halt independently under the same two
    numbers. A paper day that hits its target says nothing about the money in
    the broker account, and stopping real trading on the strength of a
    simulation would be a refusal nobody could explain.

    ``session_pnl`` is the figure at the moment it tripped, not the figure now.
    It is what the operator was told, and an audit that reported today's number
    against yesterday's decision would explain nothing.
    """

    __tablename__ = "session_halts"
    __table_args__ = (UniqueConstraint("session_date", "mode", name="uq_session_halts_session_date_mode"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    mode: Mapped[str] = mapped_column(String(10), default="PAPER", index=True)
    reason: Mapped[str] = mapped_column(String(60))
    session_pnl: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class PaperPosition(TimestampMixin, Base):
    """One paper position per source signal, never a broker-held position."""

    __tablename__ = "paper_positions"
    __table_args__ = (
        UniqueConstraint("paper_signal_id", name="uq_paper_positions_paper_signal_id"),
        Index("ix_paper_positions_session_status", "session_date", "status"),
        Index("ix_paper_positions_instrument_status", "instrument_token", "status"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    paper_signal_id: Mapped[UUID] = mapped_column(ForeignKey("paper_signals.id", ondelete="CASCADE"), index=True)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    strategy_version: Mapped[str] = mapped_column(String(80))
    side: Mapped[str] = mapped_column(String(10), index=True)
    status: Mapped[str] = mapped_column(String(30), default="OPENING", index=True)
    initial_quantity: Mapped[int] = mapped_column(Integer)
    open_quantity: Mapped[int] = mapped_column(Integer, default=0)
    average_entry_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    average_exit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    current_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    stop_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    target_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    realized_pnl: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    unrealized_pnl: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    fees_total: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    total_pnl: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RiskReservation(TimestampMixin, Base):
    """A durable paper-risk allocation; it is never a broker margin reservation."""

    __tablename__ = "risk_reservations"
    __table_args__ = (
        UniqueConstraint("paper_signal_id", name="uq_risk_reservations_paper_signal_id"),
        Index("ix_risk_reservations_session_status", "session_date", "status"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    paper_signal_id: Mapped[UUID] = mapped_column(ForeignKey("paper_signals.id", ondelete="CASCADE"), index=True)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    risk_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    status: Mapped[str] = mapped_column(String(30), default="ACTIVE", index=True)
    decision_reason: Mapped[str] = mapped_column(String(255), default="Paper risk reserved")
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BacktestRun(TimestampMixin, Base):
    """Immutable-input, paper-only historical research run; never an execution request."""

    __tablename__ = "backtest_runs"
    __table_args__ = (
        Index("ix_backtest_runs_created_status", "created_at", "status"),
        Index("ix_backtest_runs_dates", "start_date", "end_date"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    created_by_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    status: Mapped[str] = mapped_column(String(30), default="COMPLETED", index=True)
    start_date: Mapped[date] = mapped_column(Date, index=True)
    end_date: Mapped[date] = mapped_column(Date, index=True)
    timeframe_seconds: Mapped[int] = mapped_column(Integer)
    instrument_tokens: Mapped[list] = mapped_column(JSON, default=list)
    strategy_snapshot: Mapped[list] = mapped_column(JSON, default=list)
    controls_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    execution_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    data_fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    source_candle_count: Mapped[int] = mapped_column(Integer, default=0)
    initial_capital: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    final_equity: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    net_pnl: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    max_drawdown: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    result_summary: Mapped[dict] = mapped_column(JSON, default=dict)
    failure_detail: Mapped[str | None] = mapped_column(String(255), nullable=True)


class BacktestTrade(Base):
    """One completed simulated trade emitted by a durable backtest run."""

    __tablename__ = "backtest_trades"
    __table_args__ = (
        UniqueConstraint("run_id", "trade_key", name="uq_backtest_trades_run_key"),
        Index("ix_backtest_trades_run_exited", "run_id", "exited_at"),
        Index("ix_backtest_trades_strategy", "strategy_id", "strategy_version"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("backtest_runs.id", ondelete="CASCADE"), index=True)
    trade_key: Mapped[str] = mapped_column(String(220))
    strategy_id: Mapped[str] = mapped_column(String(100), index=True)
    strategy_name: Mapped[str] = mapped_column(String(120))
    strategy_version: Mapped[int] = mapped_column(Integer)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    side: Mapped[str] = mapped_column(String(10))
    quantity: Mapped[int] = mapped_column(Integer)
    signal_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    exited_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entry_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    exit_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    gross_pnl: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    fees_total: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    net_pnl: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    realized_r: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    exit_reason: Mapped[str] = mapped_column(String(40))


class OrderIntent(Base):
    """Immutable request to execute within one mode; never a broker submission itself."""

    __tablename__ = "order_intents"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_order_intents_idempotency_key"),
        UniqueConstraint("source_paper_signal_id", name="uq_order_intents_source_paper_signal_id"),
        Index("ix_order_intents_created_mode", "created_at", "mode"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    idempotency_key: Mapped[str] = mapped_column(String(220), unique=True, index=True)
    source_paper_signal_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("paper_signals.id", ondelete="SET NULL"), nullable=True
    )
    mode: Mapped[str] = mapped_column(String(20), default="PAPER", index=True)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    side: Mapped[str] = mapped_column(String(10))
    quantity: Mapped[int] = mapped_column(Integer)
    order_type: Mapped[str] = mapped_column(String(20))
    intent_role: Mapped[str] = mapped_column(String(20), default="ENTRY")
    limit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    payload_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class OmsOrder(TimestampMixin, Base):
    """Execution lifecycle record. Broker identifiers remain null in the paper-only release."""

    __tablename__ = "oms_orders"
    __table_args__ = (
        UniqueConstraint("order_intent_id", name="uq_oms_orders_intent"),
        Index("ix_oms_orders_status_updated", "status", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    order_intent_id: Mapped[UUID] = mapped_column(
        ForeignKey("order_intents.id", ondelete="RESTRICT"), unique=True, index=True
    )
    venue: Mapped[str] = mapped_column(String(40), default="PAPER_SIMULATOR")
    broker_order_id: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="QUEUED", index=True)
    filled_quantity: Mapped[int] = mapped_column(Integer, default=0)
    average_fill_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    unknown_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_transition_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OmsOrderEvent(Base):
    """Append-only lifecycle event; sequence is unique within an OMS order."""

    __tablename__ = "oms_order_events"
    __table_args__ = (
        UniqueConstraint("oms_order_id", "sequence", name="uq_oms_order_events_sequence"),
        Index("ix_oms_order_events_order_occurred", "oms_order_id", "occurred_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    oms_order_id: Mapped[UUID] = mapped_column(ForeignKey("oms_orders.id", ondelete="CASCADE"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    from_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    to_status: Mapped[str] = mapped_column(String(30))
    event_type: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class ExecutionReconciliation(Base):
    """A bounded comparison checkpoint; paper mode has no external broker side."""

    __tablename__ = "execution_reconciliations"
    __table_args__ = (Index("ix_execution_reconciliations_created_status", "created_at", "status"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    mode: Mapped[str] = mapped_column(String(20), default="PAPER", index=True)
    status: Mapped[str] = mapped_column(String(30), default="CLEAN", index=True)
    internal_orders: Mapped[int] = mapped_column(Integer, default=0)
    external_orders: Mapped[int] = mapped_column(Integer, default=0)
    unknown_orders: Mapped[int] = mapped_column(Integer, default=0)
    detail: Mapped[str] = mapped_column(String(255))
    # Evidence behind the verdict: which broker order was untracked, which position
    # unexplained. An operator deciding whether to override a block needs this.
    findings: Mapped[list] = mapped_column(JSON, default=list)
    safe_to_trade: Mapped[bool] = mapped_column(default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class ShadowOrder(TimestampMixin, Base):
    """A zero-submission intended order compared only with local paper execution."""

    __tablename__ = "shadow_orders"
    __table_args__ = (
        UniqueConstraint("oms_order_id", name="uq_shadow_orders_oms_order_id"),
        Index("ix_shadow_orders_status_updated", "comparison_status", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    oms_order_id: Mapped[UUID] = mapped_column(ForeignKey("oms_orders.id", ondelete="CASCADE"), unique=True, index=True)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    side: Mapped[str] = mapped_column(String(10))
    intended_quantity: Mapped[int] = mapped_column(Integer)
    intended_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    comparison_status: Mapped[str] = mapped_column(String(30), default="AWAITING_PAPER_FILL", index=True)
    paper_fill_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    price_delta: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    compared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ScanUniverseEntry(Base):
    """One ranked instrument in a session's dynamic scan universe.

    The scanner only generates signals for ``selected`` instruments when
    ``UNIVERSE_ENABLED`` is set; otherwise this table is advisory only.
    """

    __tablename__ = "scan_universe"
    __table_args__ = (
        UniqueConstraint("session_date", "instrument_token", name="uq_scan_universe_session_instrument"),
        Index("ix_scan_universe_session_selected", "session_date", "selected"),
        Index("ix_scan_universe_session_rank", "session_date", "rank"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    rank: Mapped[int] = mapped_column(Integer, default=0)
    score: Mapped[Decimal] = mapped_column(Numeric(8, 2), default=0)
    selected: Mapped[bool] = mapped_column(default=False)
    eligible: Mapped[bool] = mapped_column(default=True)
    rejection_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    liquidity_score: Mapped[Decimal] = mapped_column(Numeric(8, 2), default=0)
    volatility_score: Mapped[Decimal] = mapped_column(Numeric(8, 2), default=0)
    gap_score: Mapped[Decimal] = mapped_column(Numeric(8, 2), default=0)
    trend_score: Mapped[Decimal] = mapped_column(Numeric(8, 2), default=0)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class BacktestSweep(TimestampMixin, Base):
    """A parameter grid evaluated over one strategy with an out-of-sample holdout split."""

    __tablename__ = "backtest_sweeps"
    __table_args__ = (Index("ix_backtest_sweeps_created_status", "created_at", "status"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(30), default="COMPLETED", index=True)
    strategy_id: Mapped[str] = mapped_column(String(100), index=True)
    strategy_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    start_date: Mapped[date] = mapped_column(Date, index=True)
    end_date: Mapped[date] = mapped_column(Date, index=True)
    timeframe_seconds: Mapped[int] = mapped_column(Integer, default=60)
    validation_fraction: Mapped[Decimal] = mapped_column(Numeric(4, 3), default=Decimal("0.35"))
    instrument_tokens: Mapped[list] = mapped_column(JSON, default=list)
    parameter_grid: Mapped[dict] = mapped_column(JSON, default=dict)
    combination_count: Mapped[int] = mapped_column(Integer, default=0)
    combinations: Mapped[list] = mapped_column(JSON, default=list)
    best_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    promoted_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    failure_detail: Mapped[str | None] = mapped_column(String(255), nullable=True)


class LiveShadowDecision(Base):
    """What the live path would have done with a paper signal, without doing it.

    One row per paper signal. The point of the table is the refusals: a run of
    these against real broker responses, gathered while still trading on paper,
    is the only evidence available before real money that the live path would
    have worked. An authorisation rate well below the paper fill rate means the
    live system is not the paper system, and it is far cheaper to learn that
    here.

    Nothing writes to this table as a result of a submission, because Phase 3
    submits nothing.
    """

    __tablename__ = "live_shadow_decisions"
    __table_args__ = (
        UniqueConstraint("paper_signal_id", name="uq_live_shadow_decisions_paper_signal"),
        Index("ix_live_shadow_decisions_created_authorized", "created_at", "authorized"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    paper_signal_id: Mapped[UUID] = mapped_column(
        ForeignKey("paper_signals.id", ondelete="CASCADE"), unique=True, index=True
    )
    oms_order_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("oms_orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)

    # The order as it would have been addressed at the broker. Null whenever the
    # symbol could not be resolved, which is itself a recorded outcome.
    translation_status: Mapped[str] = mapped_column(String(20), default="UNRESOLVED", index=True)
    trading_symbol: Mapped[str | None] = mapped_column(String(64), nullable=True)
    exchange: Mapped[str | None] = mapped_column(String(20), nullable=True)
    product: Mapped[str | None] = mapped_column(String(10), nullable=True)
    price_type: Mapped[str | None] = mapped_column(String(10), nullable=True)
    transaction_type: Mapped[str | None] = mapped_column(String(5), nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)

    authorized: Mapped[bool] = mapped_column(default=False, index=True)
    # The first refusal an operator should read, and the full check list behind it.
    reason: Mapped[str] = mapped_column(String(500), default="")
    failed_checks: Mapped[list] = mapped_column(JSON, default=list)
    decision_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)

    approval_mode: Mapped[str] = mapped_column(String(30), default="DISABLED")
    broker_margin_required: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    broker_margin_available: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class LiveActivation(Base):
    """An administrator's explicit, time-boxed permission for live submission.

    Configuration says whether live trading is *possible*; this says whether it
    is *armed right now*. The distinction matters because a configuration flag
    set once stays set: a system armed on Monday is still armed on Friday, when
    nobody is watching it. An activation expires on its own, so the default
    state of the system at any future moment is off.

    Nothing here places an order. It records a decision that submission code is
    required to consult.
    """

    __tablename__ = "live_activations"
    __table_args__ = (Index("ix_live_activations_expires_revoked", "expires_at", "revoked_at"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    activated_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    reason: Mapped[str] = mapped_column(String(255), default="")
    # The readiness report as it stood at activation, so a later review can see
    # what the administrator was actually told when they armed the system.
    gate_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class LiveOrderSubmission(Base):
    """One attempt to place a live order, written down before it is attempted.

    The record is created and committed *before* the request leaves the process.
    If it were written afterwards, a crash or a lost connection between the send
    and the write would leave an order at the exchange that this system has no
    record of, and the next reconciliation would find an untracked broker order
    it cannot explain — or worse, the strategy would place the same order again.

    ``client_order_id`` is carried to the broker in a client-chosen field —
    ``remarks`` at Firstock, ``tag`` at Upstox — which makes it the key that
    resolves an UNKNOWN: an attempt whose outcome was never learned can be
    searched for in the order book by the identifier we chose, rather than
    guessed at by symbol and quantity.

    ``broker_order_numbers`` is a list because the broker slices an order that
    exceeds the exchange freeze quantity, and one submission then corresponds to
    several broker orders. Storing a single id would silently lose the rest.
    """

    __tablename__ = "live_order_submissions"
    __table_args__ = (
        UniqueConstraint("client_order_id", name="uq_live_order_submissions_client_order_id"),
        Index("ix_live_order_submissions_status_created", "status", "created_at"),
        # Migration 0035 (F-08): one LIMIT entry per signal. Exits share the
        # signal id but are never LIMIT.
        Index(
            "uq_live_order_submissions_signal_limit_entry",
            "paper_signal_id",
            unique=True,
            postgresql_where=text("paper_signal_id IS NOT NULL AND price_type = 'LIMIT'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    client_order_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    paper_signal_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("paper_signals.id", ondelete="SET NULL"), nullable=True, index=True
    )
    oms_order_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("oms_orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # The book this order belongs to (app.services.desks). On the order itself,
    # not only on its signal, because exits and stops must know it even when the
    # signal link is null -- an exit sent with the wrong product either fails or
    # opens a position in the other direction.
    desk: Mapped[str] = mapped_column(String(16), default="INTRADAY", server_default="INTRADAY")
    approval_reference: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)

    # Which broker this went to. Recorded rather than inferred: once an operator
    # can choose, a row that does not say where it was sent cannot be reconciled
    # against anything, and the order book it belongs to is the one question an
    # operator resolving it has to answer first.
    broker: Mapped[str] = mapped_column(String(20), default="", index=True)
    # The next five are what the broker was asked for, in the broker's own words,
    # as resolved before the row was written. The canonical form this system
    # decided on is kept in request_snapshot["canonical"].
    exchange: Mapped[str] = mapped_column(String(20))
    trading_symbol: Mapped[str] = mapped_column(String(64), index=True)
    product: Mapped[str] = mapped_column(String(10))
    price_type: Mapped[str] = mapped_column(String(10))
    transaction_type: Mapped[str] = mapped_column(String(5))
    retention: Mapped[str] = mapped_column(String(10), default="DAY")
    quantity: Mapped[int] = mapped_column(Integer)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    trigger_price: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)

    # What this order was sized to risk: entry minus stop, times quantity, as
    # the strategy planned it. Recorded on the live row rather than looked up
    # through the paper signal, because the live risk engine must bound the live
    # account from live data only -- a join into paper_signals would make the
    # day's real budget depend on a simulation's table. Null on an exit, a
    # protective stop, and on every row written before this column existed:
    # those risk nothing new, and a null is counted as nothing rather than
    # guessed at.
    planned_risk: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)

    status: Mapped[str] = mapped_column(String(30), default="PREPARED", index=True)
    broker_order_numbers: Mapped[list] = mapped_column(JSON, default=list)
    # Never contains jKey. The redaction happens before the snapshot is stored.
    request_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)

    # What the broker says actually happened, recorded by ``live_fills`` from
    # the order book. Kept apart from the five request fields above, which say
    # what was asked for -- and apart from ``status``, deliberately.
    #
    # ``status`` is this system's own lifecycle word, and the exit manager finds
    # a resting stop by ``status == ACCEPTED``. A stop advanced to the broker's
    # word would not be found, would not be cancelled, and the exit sent past it
    # would reverse the position instead of closing it. So the broker's word
    # lives in ``broker_status`` and nothing reads it to make a decision.
    #
    # Nullable, not zero. A broker that has not reported a fill is not a broker
    # reporting a fill of nothing, and every row written before these columns
    # existed would read as the latter.
    filled_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    average_fill_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    broker_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    fill_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def instrument_token(self) -> str | None:
        """The canonical instrument this order was placed against.

        Not a column, and read back from the snapshot rather than added as one,
        because the value is already written there by ``prepare_submission`` for
        every row that exists -- a column would be correct only for rows written
        after its migration.

        It exists because ``trading_symbol`` cannot be joined against a position
        book. That field holds what the broker was asked for, and the brokers
        disagree about what that is: Upstox's is this very token, Firstock's is
        a tradable name. Matching an order to the position it opened needs the
        one identifier both sides agree on, and this is it.

        Three callers reached for ``submission.instrument_token`` before it
        existed. Their tests passed because each built a stand-in object and
        gave it the attribute, so the name was real everywhere except on the
        model. Live, the first fill raised AttributeError inside the protection
        path and a real short was left with no stop behind it.
        """
        return self._canonical("instrumentToken")

    @property
    def canonical_product(self) -> str | None:
        """The product in this system's words, not the broker's.

        ``product`` holds what the broker was asked for -- "I" at Upstox, from
        ``_PRODUCT[INTRADAY]``. Feeding that back into a new order translates it
        a second time, and ``_PRODUCT["I"]`` does not exist: a live entry filled
        and the protective stop was refused with "Unsupported order field: 'I'",
        so was the fallback that would have closed the position, and 10 shares
        were left open with nothing behind them.

        Two vocabularies, and the one that round-trips is this one.
        """
        return self._canonical("product")

    @property
    def canonical_side(self) -> str | None:
        """BUY or SELL, never the broker's abbreviation.

        ``transaction_type`` holds what the broker was asked for: "BUY" at
        Upstox, "B" at Firstock. Code comparing it against BUY works on one
        broker and silently matches nothing on the other -- and a comparison
        that matches nothing here makes every position look unexplained.
        """
        return self._canonical("side")

    @property
    def canonical_order_type(self) -> str | None:
        """MARKET, LIMIT, SL or SL-M, never the broker's spelling.

        ``price_type`` holds "SL-M" at Upstox and "SL-MKT" at Firstock for the
        same order. Selecting resting stops by comparing it against SL-M finds
        them on one broker and none on the other, and finding none means an
        exit is sent while a stop is still live -- both can fill, and the
        position ends up reversed instead of flat.
        """
        return self._canonical("orderType")

    def _canonical(self, field: str) -> str | None:
        value = ((self.request_snapshot or {}).get("canonical") or {}).get(field)
        return str(value) if value else None

    response_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    failure_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    failure_name: Mapped[str | None] = mapped_column(String(60), nullable=True)
    failure_message: Mapped[str | None] = mapped_column(String(500), nullable=True)

    resolution_attempts: Mapped[int] = mapped_column(Integer, default=0)
    resolution_detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class LiveOrderApproval(Base):
    """A per-order authorisation request sent to the operator, and its answer.

    Deliberately separate from ``TradeApprovalIntent``, which is paper-only and
    revalidates through the paper risk engine. Sharing it would mean a change
    made for paper approvals could alter what reaches a broker.

    An approval is not permission to submit later: conditions move between the
    alert and the reply, so the answer is re-validated against the live risk
    engine at the moment it arrives, not at the moment it was asked for.
    """

    __tablename__ = "live_order_approvals"
    __table_args__ = (
        UniqueConstraint("reference_id", name="uq_live_order_approvals_reference"),
        Index("ix_live_order_approvals_status_created", "status", "created_at"),
        # Migration 0035 (F-08): one approval per signal.
        Index(
            "uq_live_order_approvals_signal",
            "paper_signal_id",
            unique=True,
            postgresql_where=text("paper_signal_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    reference_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    paper_signal_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("paper_signals.id", ondelete="SET NULL"), nullable=True, index=True
    )
    instrument_token: Mapped[str] = mapped_column(String(64))
    # Which broker this order would go to. An operator approving a live order is
    # approving it at a particular broker, and the selection can change between
    # the question and the answer — so it is recorded with the question and
    # checked again before anything is sent.
    broker: Mapped[str] = mapped_column(String(20), default="")
    # The broker-facing name, for the operator to read.
    trading_symbol: Mapped[str] = mapped_column(String(64))
    exchange: Mapped[str] = mapped_column(String(20))
    # Canonical, because this is what the order is rebuilt from when the
    # operator answers. Storing the broker's own codes here would mean
    # translating back, and a reverse mapping is a second place to be wrong.
    product: Mapped[str] = mapped_column(String(10))
    price_type: Mapped[str] = mapped_column(String(10))
    transaction_type: Mapped[str] = mapped_column(String(5))
    quantity: Mapped[int] = mapped_column(Integer)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)

    status: Mapped[str] = mapped_column(String(30), default="PENDING", index=True)
    decision: Mapped[str | None] = mapped_column(String(20), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    block_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    revalidation_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class BrokerDaySnapshot(Base):
    """What the broker said about one session, kept beside our figures, never over them.

    The broker's numbers are the authoritative money and they arrive late. The
    obvious thing to do when they arrive is to correct the local rows with them,
    and that is the one thing this table exists to prevent: overwriting would
    destroy the record of what this system believed at the time, which is both
    what an audit needs and what a reconciliation has to compare against.

    Nothing here is ever read back into ``paper_fills``, ``paper_positions`` or
    ``paper_orders``. The History screen shows both sides and says whether they
    agree.

    Append-only, with no unique key on (session_date, broker). A day is commonly
    fetched more than once because the broker's own figures settle over hours,
    and a table that replaced a row would lose the fact that they moved.

    Every money column is nullable. A broker endpoint that reports charges but
    not turnover is ordinary, and storing zero there would read as "the broker
    said zero" — which is a different and much worse claim than "not reported".
    """

    __tablename__ = "broker_day_snapshots"
    __table_args__ = (Index("ix_broker_day_snapshots_date_broker_fetched", "session_date", "broker", "fetched_at"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    session_date: Mapped[date] = mapped_column(Date, index=True)
    broker: Mapped[str] = mapped_column(String(20), index=True)
    # Which endpoint produced it, because the brokers disagree about what each
    # figure means and the answer to "realized of what?" depends on the source.
    source: Mapped[str] = mapped_column(String(60))
    realized_pnl: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    charges: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    turnover: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    trade_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class CorporateEvent(TimestampMixin, Base):
    """A split, bonus, dividend or results date for one share (swing desk).

    Daily candles are stored as the broker sent them. Whether a split shows in
    them as a real overnight crash or has already been adjusted away depends on
    the source, and a swing strategy reading an unadjusted split sees a 50%
    gap that never happened. So adjustments are applied when the candles are
    read, and only from events in this table -- never inferred on the fly.

    ``confirmed`` separates what an operator checked from what a detector
    suspected. Only confirmed SPLIT and BONUS rows adjust prices; a suspected
    one is a question for a person, not an answer.

    ``price_factor`` is what prices before ``ex_date`` are divided by: 2 for a
    1:2 split or a 1:1 bonus, 1.5 for a 1:2 bonus. Volume is multiplied by it.
    Dividends carry ``amount`` and adjust nothing; results carry only a date,
    which the swing desk uses to stay out of a share around its announcement.
    """

    __tablename__ = "corporate_events"
    __table_args__ = (
        UniqueConstraint("instrument_token", "event_type", "ex_date", name="uq_corporate_events_token_type_date"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    symbol: Mapped[str | None] = mapped_column(String(40), nullable=True)
    event_type: Mapped[str] = mapped_column(String(16))
    ex_date: Mapped[date] = mapped_column(Date, index=True)
    price_factor: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    confirmed: Mapped[bool] = mapped_column(default=False, server_default="false")
    source: Mapped[str] = mapped_column(String(60), default="manual")
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)


class SwingPaperPosition(TimestampMixin, Base):
    """One swing trade on paper, from the evening plan to the day it is closed.

    Its own ledger, apart from ``paper_orders`` and ``paper_positions``. Those
    belong to the intraday paper engine, which fills on one-minute candles and
    squares everything off by the afternoon; a swing position put there would
    be closed by that engine the same day, and its fills would be counted by
    the intraday desk's daily ceilings.

    Paper only. Nothing reads this table to place, cancel or protect a real
    order, and the live risk engine refuses every swing order regardless.

    Status runs PLANNED -> OPEN -> CLOSED, or PLANNED -> CANCELLED when the
    entry trigger is not reached before the plan expires or a pre-open check
    fails. ``stop_price`` is the stop now; ``initial_stop`` is the one the trade
    was sized from, kept so R is always measured against what was risked.
    """

    __tablename__ = "swing_paper_positions"
    __table_args__ = (
        UniqueConstraint("paper_signal_id", name="uq_swing_paper_positions_signal"),
        Index("ix_swing_paper_positions_status_plan", "status", "plan_date"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    paper_signal_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("paper_signals.id", ondelete="SET NULL"), nullable=True
    )
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    symbol: Mapped[str] = mapped_column(String(40))
    sector: Mapped[str | None] = mapped_column(String(60), nullable=True)
    strategy_version: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16), default="PLANNED", index=True)
    plan_date: Mapped[date] = mapped_column(Date)
    entry_trigger: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    quantity: Mapped[int] = mapped_column(Integer)
    initial_stop: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    stop_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    risk_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    max_holding_days: Mapped[int] = mapped_column(Integer)
    entry_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    entry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    partial_exit_quantity: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    partial_exit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    exit_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String(60), nullable=True)
    gross_pnl: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    charges: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    net_pnl: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    # Why the plan was made and every decision since: the scores, the reasons a
    # rule was or was not met, each stop move. The columns above say what; this
    # says why, which is the part a review needs.
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)


class ResearchJob(Base):
    """One backtest or sweep to be run by the research worker, never by the API.

    Status runs QUEUED -> RUNNING -> SUCCEEDED | FAILED | CANCELLED. A RUNNING
    job whose heartbeat stops is returned to QUEUED once per remaining attempt,
    then FAILED. ``payload`` is the full input as it stood when the job was
    asked for -- strategies, controls, charges -- so the run is reproducible
    and a settings change made while it waits does not change what it measures.
    ``result`` names the rows the job wrote (a backtest run or a sweep).
    """

    __tablename__ = "research_jobs"
    __table_args__ = (
        Index("ix_research_jobs_status_priority", "status", "priority", "created_at"),
        Index("ix_research_jobs_created_at", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    job_type: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", server_default="QUEUED")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    failure_detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=7200, server_default="7200")
    cancel_requested: Mapped[bool] = mapped_column(default=False, server_default="false")
    worker_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ResearchJobEvent(Base):
    """Every state change of a research job, and who made it. Append-only."""

    __tablename__ = "research_job_events"
    __table_args__ = (Index("ix_research_job_events_job_occurred", "job_id", "occurred_at"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("research_jobs.id", ondelete="CASCADE"))
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str] = mapped_column(String(20))
    actor: Mapped[str] = mapped_column(String(80))
    detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --- Research schema (Research Lab Phase 4) ------------------------------------------
#
# Bars themselves are files on the research worker's volume, one per instrument
# and month; these rows say where each came from and whether it can be trusted.
# Nothing here is read by the trading engine.

RESEARCH_SCHEMA = "research"


class ResearchInstrument(Base):
    __tablename__ = "instrument"
    __table_args__ = {"schema": RESEARCH_SCHEMA}

    instrument_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(40))
    isin: Mapped[str | None] = mapped_column(String(20), nullable=True)
    industry: Mapped[str | None] = mapped_column(String(80), nullable=True)
    sector: Mapped[str | None] = mapped_column(String(60), nullable=True)
    tick_size: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    source: Mapped[str] = mapped_column(String(80))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResearchUniverseMembership(Base):
    """Which instruments were in an index, and from when.

    ``valid_to`` null means still a member. A row whose ``note`` says
    "current constituents only" records today's list, not the past: a backtest
    over that list is survivorship-biased and has to say so.
    """

    __tablename__ = "universe_membership"
    __table_args__ = (
        UniqueConstraint("universe", "instrument_key", "valid_from", name="uq_universe_membership"),
        {"schema": RESEARCH_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    universe: Mapped[str] = mapped_column(String(40))
    instrument_key: Mapped[str] = mapped_column(String(64))
    valid_from: Mapped[date] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    source: Mapped[str] = mapped_column(String(120))
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)


class ResearchDataset(Base):
    """A named, versioned set of historical bars and where it came from.

    BUILDING while files are being written; COMPLETE once ``content_sha256``
    -- a hash over every file's own hash -- is fixed. A research result names
    the dataset it ran on, so it can be reproduced or shown to be stale.
    """

    __tablename__ = "dataset"
    __table_args__ = {"schema": RESEARCH_SCHEMA}

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    source: Mapped[str] = mapped_column(String(80))
    timeframe: Mapped[str] = mapped_column(String(20))
    price_adjustment: Mapped[str] = mapped_column(String(30))
    benchmark_key: Mapped[str] = mapped_column(String(64))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="BUILDING", server_default="BUILDING")
    storage_path: Mapped[str] = mapped_column(String(255))
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    instrument_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    row_count: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ResearchDatasetFile(Base):
    __tablename__ = "dataset_file"
    __table_args__ = (
        UniqueConstraint("dataset_id", "instrument_key", "month", name="uq_dataset_file_month"),
        {"schema": RESEARCH_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    dataset_id: Mapped[UUID] = mapped_column(ForeignKey(f"{RESEARCH_SCHEMA}.dataset.id", ondelete="CASCADE"))
    instrument_key: Mapped[str] = mapped_column(String(64))
    month: Mapped[date] = mapped_column(Date)
    relative_path: Mapped[str] = mapped_column(String(255))
    rows: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    first_bar_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_bar_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResearchDatasetCoverage(Base):
    """One instrument's bars on one session, against the benchmark's bars that session."""

    __tablename__ = "dataset_coverage"
    __table_args__ = (
        Index("ix_dataset_coverage_dataset_session", "dataset_id", "session_date"),
        {"schema": RESEARCH_SCHEMA},
    )

    dataset_id: Mapped[UUID] = mapped_column(
        ForeignKey(f"{RESEARCH_SCHEMA}.dataset.id", ondelete="CASCADE"), primary_key=True
    )
    instrument_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_date: Mapped[date] = mapped_column(Date, primary_key=True)
    bars: Mapped[int] = mapped_column(Integer)
    expected_bars: Mapped[int] = mapped_column(Integer)
    missing_bars: Mapped[int] = mapped_column(Integer)
    duplicates: Mapped[int] = mapped_column(Integer)
    bad_ohlc: Mapped[int] = mapped_column(Integer)
    zero_volume: Mapped[int] = mapped_column(Integer)
    outside_session: Mapped[int] = mapped_column(Integer)


class ResearchHypothesis(Base):
    """A claim to be tested, written before any experiment on it is run."""

    __tablename__ = "hypothesis"
    __table_args__ = {"schema": RESEARCH_SCHEMA}

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    title: Mapped[str] = mapped_column(String(120))
    statement: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="OPEN", server_default="OPEN")
    created_by_user_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResearchExperiment(Base):
    """A pre-registered test: everything that decides the answer, fixed before it runs.

    DRAFT may be edited. QUEUED freezes it (``registered_at``). SELECTED means
    the selection period has been searched and ``chosen_parameters`` fixed.
    HOLDOUT_SCORED means the sealed period has been used, once, and
    ``verdict`` is PASSED or FAILED. FAILED_TO_RUN is a job that broke.
    """

    __tablename__ = "experiment"
    __table_args__ = {"schema": RESEARCH_SCHEMA}

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    hypothesis_id: Mapped[UUID] = mapped_column(ForeignKey(f"{RESEARCH_SCHEMA}.hypothesis.id", ondelete="RESTRICT"))
    name: Mapped[str] = mapped_column(String(120), unique=True)
    dataset_id: Mapped[UUID] = mapped_column(ForeignKey(f"{RESEARCH_SCHEMA}.dataset.id", ondelete="RESTRICT"))
    instruments: Mapped[list] = mapped_column(JSON, default=list)
    strategy: Mapped[dict] = mapped_column(JSON, default=dict)
    controls: Mapped[dict] = mapped_column(JSON, default=dict)
    execution: Mapped[dict] = mapped_column(JSON, default=dict)
    parameter_grid: Mapped[dict] = mapped_column(JSON, default=dict)
    variants: Mapped[int] = mapped_column(Integer)
    selection_start: Mapped[date] = mapped_column(Date)
    selection_end: Mapped[date] = mapped_column(Date)
    holdout_start: Mapped[date] = mapped_column(Date)
    holdout_end: Mapped[date] = mapped_column(Date)
    train_sessions: Mapped[int] = mapped_column(Integer)
    test_sessions: Mapped[int] = mapped_column(Integer)
    success_mean_r: Mapped[Decimal] = mapped_column(Numeric(8, 4))
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", server_default="DRAFT")
    chosen_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chosen_parameters: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    holdout_used: Mapped[bool] = mapped_column(default=False, server_default="false")
    verdict: Mapped[str | None] = mapped_column(String(20), nullable=True)
    registered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_user_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResearchExperimentResult(Base):
    """One stage's outcome -- SELECTION or HOLDOUT -- with the code and data it ran on."""

    __tablename__ = "experiment_result"
    __table_args__ = (
        UniqueConstraint("experiment_id", "kind", name="uq_experiment_result_kind"),
        {"schema": RESEARCH_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    experiment_id: Mapped[UUID] = mapped_column(ForeignKey(f"{RESEARCH_SCHEMA}.experiment.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))
    job_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    code_fingerprint: Mapped[str] = mapped_column(String(64))
    dataset_sha256: Mapped[str] = mapped_column(String(64))
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PortfolioBook(TimestampMixin, Base):
    """One monthly portfolio rule's paper account: its cash and its NIFTY SIP benchmark.

    One row per rule (``id`` is the variant, e.g. ``V1_MOM20``). Paper only:
    nothing reads this table to place an order.
    """

    __tablename__ = "portfolio_books"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    started_on: Mapped[date] = mapped_column(Date)
    cash: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    contributed: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    tax_paid: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    charges_paid: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    # The same contributions put into the NIFTY index at each fill day's open.
    benchmark_units: Mapped[Decimal] = mapped_column(Numeric(24, 8), default=Decimal("0"))


class PortfolioLot(TimestampMixin, Base):
    """One purchase on a portfolio book, FIFO for tax, closed whole when the share is sold."""

    __tablename__ = "portfolio_lots"
    __table_args__ = (Index("ix_portfolio_lots_book_status", "book_id", "status"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    book_id: Mapped[str] = mapped_column(ForeignKey("portfolio_books.id", ondelete="CASCADE"))
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    symbol: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(8), default="OPEN")
    quantity: Mapped[int] = mapped_column(Integer)
    buy_date: Mapped[date] = mapped_column(Date)
    buy_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    buy_charges: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    sell_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    sell_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    sell_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    proceeds: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    gain: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    short_term: Mapped[bool | None] = mapped_column(nullable=True)

    @property
    def basis(self) -> Decimal:
        return (self.buy_price * self.quantity + self.buy_charges).quantize(Decimal("0.01"))


class PortfolioRun(Base):
    """One month's rebalance on one book: what was decided, from which data, and what it cost."""

    __tablename__ = "portfolio_runs"
    __table_args__ = (UniqueConstraint("book_id", "month", name="uq_portfolio_runs_book_month"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    book_id: Mapped[str] = mapped_column(ForeignKey("portfolio_books.id", ondelete="CASCADE"), index=True)
    month: Mapped[date] = mapped_column(Date)  # first day of the month
    signal_date: Mapped[date] = mapped_column(Date)
    fill_date: Mapped[date] = mapped_column(Date)
    contribution: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    tax_paid: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    charges: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    cash_after: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    value_after: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    benchmark_value_after: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    # The trades with their reasons, the top of the ranking with its scores, and
    # anything skipped. The columns say how much; this says why.
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --- the Manual Desk (docs/plans/manual-desk-plan-2026-12-24.md) ----------------------
#
# Its own ledger, PAPER ONLY. Nothing reads these tables to place an order.


class ManualNews(Base):
    """One fact read from NSE: a filing, a bulk or block deal, a day's FII/DII, a day's surveillance list."""

    __tablename__ = "manual_news"
    __table_args__ = (
        UniqueConstraint("kind", "external_id", name="uq_manual_news_kind_external_id"),
        Index("ix_manual_news_kind_day", "kind", "day"),
        Index("ix_manual_news_token_day", "instrument_token", "day"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    kind: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str] = mapped_column(String(64))
    day: Mapped[date] = mapped_column(Date)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    instrument_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    symbol: Mapped[str | None] = mapped_column(String(40), nullable=True)
    category: Mapped[str | None] = mapped_column(String(120), nullable=True)
    headline: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ManualBrief(TimestampMixin, Base):
    """One analysis run: the facts it was given, what the model answered, and which model it was."""

    __tablename__ = "manual_briefs"
    __table_args__ = (UniqueConstraint("kind", "session_date", "attempt", name="uq_manual_briefs_kind_date_attempt"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    kind: Mapped[str] = mapped_column(String(16))  # DAILY, MORNING, WEEKLY
    session_date: Mapped[date] = mapped_column(Date, index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="QUEUED")
    provider: Mapped[str | None] = mapped_column(String(20), nullable=True)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    facts: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    failure_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ManualIdea(TimestampMixin, Base):
    """One share a brief named, kept and tracked whether or not it was taken."""

    __tablename__ = "manual_ideas"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    # Null for an idea Shamseer entered by hand.
    brief_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("manual_briefs.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    session_date: Mapped[date] = mapped_column(Date, index=True)
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    symbol: Mapped[str] = mapped_column(String(40))
    sector: Mapped[str] = mapped_column(String(64))
    list_name: Mapped[str] = mapped_column(String(16))  # BUY, WATCH, WEAK
    status: Mapped[str] = mapped_column(String(16), index=True)
    entry_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    entry_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    outcome_r: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    # Reasons, risks, confidence, source links, the levels chosen, and why the checks refused it.
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class ManualPosition(TimestampMixin, Base):
    """A holding: opened by a paper order, or one Shamseer bought elsewhere and entered to be watched."""

    __tablename__ = "manual_positions"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    source: Mapped[str] = mapped_column(String(8), default="PAPER")  # PAPER, OWN
    idea_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("manual_ideas.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    symbol: Mapped[str] = mapped_column(String(40))
    sector: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(8), default="OPEN", index=True)
    initial_quantity: Mapped[int] = mapped_column(Integer)
    open_quantity: Mapped[int] = mapped_column(Integer)
    entry_date: Mapped[date] = mapped_column(Date)
    entry_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    initial_stop: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    realized_pnl: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    charges: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    exit_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class ManualOrder(TimestampMixin, Base):
    """A paper order. Every entry is one a person approved (``approved_by_user_id``)."""

    __tablename__ = "manual_orders"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    idea_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("manual_ideas.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    position_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("manual_positions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    instrument_token: Mapped[str] = mapped_column(String(64), index=True)
    symbol: Mapped[str] = mapped_column(String(40))
    side: Mapped[str] = mapped_column(String(4))
    purpose: Mapped[str] = mapped_column(String(16))  # ENTRY, BOOK, EXIT
    order_type: Mapped[str] = mapped_column(String(16))  # MARKET, LIMIT, TRIGGER
    status: Mapped[str] = mapped_column(String(16), default="PENDING", index=True)
    quantity: Mapped[int] = mapped_column(Integer)
    limit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    trigger_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    approved_by_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class ManualFill(Base):
    """What a paper order was filled at, from a daily candle after it was submitted."""

    __tablename__ = "manual_fills"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("manual_orders.id", ondelete="RESTRICT"), index=True)
    position_id: Mapped[UUID] = mapped_column(ForeignKey("manual_positions.id", ondelete="RESTRICT"), index=True)
    session_date: Mapped[date] = mapped_column(Date)
    quantity: Mapped[int] = mapped_column(Integer)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    charges: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
