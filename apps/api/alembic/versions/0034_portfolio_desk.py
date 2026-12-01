"""Add the monthly portfolio desk's paper ledger: books, lots and runs.

Approved by Shamseer on 2 December 2026 as the one migration Phase B needs
(docs/plans/development-phases-2026-12-02.md, B3).

``portfolio_books`` holds each rule's paper cash and its NIFTY SIP benchmark;
``portfolio_lots`` holds every purchase, FIFO for capital gains tax;
``portfolio_runs`` records each month's rebalance and why.

**Safe to apply under a running deployment.** Three new tables; nothing that
exists is altered.

Revision ID: 0034_portfolio_desk
Revises: 0033_research_experiments
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0034_portfolio_desk"
down_revision = "0033_research_experiments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "portfolio_books",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("started_on", sa.Date(), nullable=False),
        sa.Column("cash", sa.Numeric(18, 2), nullable=False, server_default="0"),
        sa.Column("contributed", sa.Numeric(18, 2), nullable=False, server_default="0"),
        sa.Column("tax_paid", sa.Numeric(18, 2), nullable=False, server_default="0"),
        sa.Column("charges_paid", sa.Numeric(18, 2), nullable=False, server_default="0"),
        sa.Column("benchmark_units", sa.Numeric(24, 8), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "portfolio_lots",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("book_id", sa.String(32), sa.ForeignKey("portfolio_books.id", ondelete="CASCADE"), nullable=False),
        sa.Column("instrument_token", sa.String(64), nullable=False),
        sa.Column("symbol", sa.String(40), nullable=False),
        sa.Column("status", sa.String(8), nullable=False, server_default="OPEN"),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("buy_date", sa.Date(), nullable=False),
        sa.Column("buy_price", sa.Numeric(18, 4), nullable=False),
        sa.Column("buy_charges", sa.Numeric(18, 2), nullable=False),
        sa.Column("sell_date", sa.Date(), nullable=True),
        sa.Column("sell_price", sa.Numeric(18, 4), nullable=True),
        sa.Column("sell_quantity", sa.Integer(), nullable=True),
        sa.Column("proceeds", sa.Numeric(18, 2), nullable=True),
        sa.Column("gain", sa.Numeric(18, 2), nullable=True),
        sa.Column("short_term", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('OPEN', 'CLOSED')", name="ck_portfolio_lots_status"),
        sa.CheckConstraint("quantity > 0", name="ck_portfolio_lots_quantity"),
    )
    op.create_index("ix_portfolio_lots_instrument_token", "portfolio_lots", ["instrument_token"])
    op.create_index("ix_portfolio_lots_book_status", "portfolio_lots", ["book_id", "status"])
    op.create_table(
        "portfolio_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("book_id", sa.String(32), sa.ForeignKey("portfolio_books.id", ondelete="CASCADE"), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("signal_date", sa.Date(), nullable=False),
        sa.Column("fill_date", sa.Date(), nullable=False),
        sa.Column("contribution", sa.Numeric(18, 2), nullable=False),
        sa.Column("tax_paid", sa.Numeric(18, 2), nullable=False, server_default="0"),
        sa.Column("charges", sa.Numeric(18, 2), nullable=False, server_default="0"),
        sa.Column("cash_after", sa.Numeric(18, 2), nullable=False),
        sa.Column("value_after", sa.Numeric(18, 2), nullable=False),
        sa.Column("benchmark_value_after", sa.Numeric(18, 2), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("book_id", "month", name="uq_portfolio_runs_book_month"),
    )
    op.create_index("ix_portfolio_runs_book_id", "portfolio_runs", ["book_id"])


def downgrade() -> None:
    op.drop_table("portfolio_runs")
    op.drop_table("portfolio_lots")
    op.drop_table("portfolio_books")
