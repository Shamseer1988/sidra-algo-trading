"""Add the Manual Desk's own tables: news, briefs, ideas, positions, orders and fills.

Approved by Shamseer on 24 December 2026
(docs/plans/manual-desk-plan-2026-12-24.md, section 13). Paper only.

**Safe to apply under a running deployment.** Six new tables; nothing that
exists is altered.

Revision ID: 0037_manual_desk
Revises: 0036_market_candle_warmup_index
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0037_manual_desk"
down_revision = "0036_market_candle_warmup_index"
branch_labels = None
depends_on = None


def _id() -> sa.Column:
    return sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True)


def _ref(name: str, target: str, *, ondelete: str = "RESTRICT", nullable: bool = True) -> sa.Column:
    return sa.Column(
        name, postgresql.UUID(as_uuid=True), sa.ForeignKey(f"{target}.id", ondelete=ondelete), nullable=nullable
    )


def _time(name: str, *, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _stamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _price(name: str, *, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.Numeric(18, 4), nullable=nullable)


def _money(name: str) -> sa.Column:
    return sa.Column(name, sa.Numeric(18, 2), nullable=False, server_default="0")


def upgrade() -> None:
    op.create_table(
        "manual_news",
        _id(),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("external_id", sa.String(64), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        _time("published_at"),
        sa.Column("instrument_token", sa.String(64), nullable=True),
        sa.Column("symbol", sa.String(40), nullable=True),
        sa.Column("category", sa.String(120), nullable=True),
        sa.Column("headline", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        _stamp("created_at"),
        sa.UniqueConstraint("kind", "external_id", name="uq_manual_news_kind_external_id"),
    )
    op.create_index("ix_manual_news_kind_day", "manual_news", ["kind", "day"])
    op.create_index("ix_manual_news_token_day", "manual_news", ["instrument_token", "day"])
    op.create_table(
        "manual_briefs",
        _id(),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(16), nullable=False, server_default="QUEUED"),
        sa.Column("provider", sa.String(20), nullable=True),
        sa.Column("model", sa.String(64), nullable=True),
        sa.Column("prompt_version", sa.String(32), nullable=True),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("failure_detail", sa.Text(), nullable=True),
        _time("started_at"),
        _time("finished_at"),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.UniqueConstraint("kind", "session_date", "attempt", name="uq_manual_briefs_kind_date_attempt"),
        sa.CheckConstraint("kind IN ('DAILY', 'MORNING', 'WEEKLY')", name="ck_manual_briefs_kind"),
    )
    op.create_index("ix_manual_briefs_session_date", "manual_briefs", ["session_date"])
    op.create_table(
        "manual_ideas",
        _id(),
        _ref("brief_id", "manual_briefs"),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("instrument_token", sa.String(64), nullable=False),
        sa.Column("symbol", sa.String(40), nullable=False),
        sa.Column("sector", sa.String(64), nullable=False),
        sa.Column("list_name", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("entry_type", sa.String(16), nullable=True),
        _price("entry_price"),
        _price("stop_price"),
        _price("target_price"),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("outcome_r", sa.Numeric(10, 4), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.CheckConstraint("list_name IN ('BUY', 'WATCH', 'WEAK')", name="ck_manual_ideas_list"),
    )
    for column in ("brief_id", "session_date", "instrument_token", "status"):
        op.create_index(f"ix_manual_ideas_{column}", "manual_ideas", [column])
    op.create_table(
        "manual_positions",
        _id(),
        sa.Column("source", sa.String(8), nullable=False, server_default="PAPER"),
        _ref("idea_id", "manual_ideas"),
        sa.Column("instrument_token", sa.String(64), nullable=False),
        sa.Column("symbol", sa.String(40), nullable=False),
        sa.Column("sector", sa.String(64), nullable=False),
        sa.Column("status", sa.String(8), nullable=False, server_default="OPEN"),
        sa.Column("initial_quantity", sa.Integer(), nullable=False),
        sa.Column("open_quantity", sa.Integer(), nullable=False),
        sa.Column("entry_date", sa.Date(), nullable=False),
        _price("entry_price", nullable=False),
        _price("initial_stop"),
        _price("stop_price"),
        _price("target_price"),
        _money("realized_pnl"),
        _money("charges"),
        sa.Column("exit_date", sa.Date(), nullable=True),
        sa.Column("exit_reason", sa.String(64), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.CheckConstraint("source IN ('PAPER', 'OWN')", name="ck_manual_positions_source"),
        sa.CheckConstraint("status IN ('OPEN', 'CLOSED')", name="ck_manual_positions_status"),
        sa.CheckConstraint(
            "initial_quantity > 0 AND open_quantity >= 0 AND open_quantity <= initial_quantity",
            name="ck_manual_positions_quantity",
        ),
    )
    for column in ("idea_id", "instrument_token", "status"):
        op.create_index(f"ix_manual_positions_{column}", "manual_positions", [column])
    op.create_table(
        "manual_orders",
        _id(),
        _ref("idea_id", "manual_ideas"),
        _ref("position_id", "manual_positions"),
        sa.Column("instrument_token", sa.String(64), nullable=False),
        sa.Column("symbol", sa.String(40), nullable=False),
        sa.Column("side", sa.String(4), nullable=False),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("order_type", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="PENDING"),
        sa.Column("quantity", sa.Integer(), nullable=False),
        _price("limit_price"),
        _price("trigger_price"),
        _price("stop_price"),
        _price("target_price"),
        _time("submitted_at", nullable=False),
        sa.Column("expires_on", sa.Date(), nullable=True),
        _ref("approved_by_user_id", "users", ondelete="SET NULL"),
        sa.Column("reason", sa.Text(), nullable=True),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.CheckConstraint("side IN ('BUY', 'SELL')", name="ck_manual_orders_side"),
        sa.CheckConstraint("quantity > 0", name="ck_manual_orders_quantity"),
    )
    for column in ("idea_id", "position_id", "instrument_token", "status"):
        op.create_index(f"ix_manual_orders_{column}", "manual_orders", [column])
    op.create_table(
        "manual_fills",
        _id(),
        _ref("order_id", "manual_orders", nullable=False),
        _ref("position_id", "manual_positions", nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        _price("price", nullable=False),
        sa.Column("charges", sa.Numeric(18, 2), nullable=False),
        _stamp("created_at"),
        sa.CheckConstraint("quantity > 0", name="ck_manual_fills_quantity"),
    )
    for column in ("order_id", "position_id"):
        op.create_index(f"ix_manual_fills_{column}", "manual_fills", [column])


def downgrade() -> None:
    for table in (
        "manual_fills",
        "manual_orders",
        "manual_positions",
        "manual_ideas",
        "manual_briefs",
        "manual_news",
    ):
        op.drop_table(table)
