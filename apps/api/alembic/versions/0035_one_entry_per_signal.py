"""One live entry and one approval per signal, enforced by the database.

Audit finding F-08. "One live order per signal, ever" was enforced by a Redis
lock and a read-then-write check (``_already_handled``). Both are right, and
both are code: a lost lock, a second worker or a race between the read and the
write would leave nothing underneath to refuse the second row. Approved by
Shamseer on 9 December 2026 ("fix everything").

* ``live_order_approvals``: unique ``paper_signal_id`` where it is set. The
  code already treats any earlier approval row as "handled", so no legitimate
  path writes a second.
* ``live_order_submissions``: unique ``paper_signal_id`` among LIMIT rows. Not
  across all rows -- every protective stop, re-placed stop and market exit
  carries the entry's signal id, and history (28 Oct, 6 Nov 2026) has a
  corrective MARKET order on the entry side. Every live entry is LIMIT
  (``live_entry_order_type``); no exit path writes a LIMIT order. Checked
  against production on 9 Dec: no signal has two LIMIT rows, no approvals exist.

The rows are written before anything is sent (write-ahead), so a refused
duplicate fails before the broker hears of it.

**Safe to apply under a running deployment.** Two partial indexes on small
tables; nothing is altered or rewritten.

Revision ID: 0035_one_entry_per_signal
Revises: 0034_portfolio_desk
"""

import sqlalchemy as sa

from alembic import op

revision = "0035_one_entry_per_signal"
down_revision = "0034_portfolio_desk"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_live_order_approvals_signal",
        "live_order_approvals",
        ["paper_signal_id"],
        unique=True,
        postgresql_where=sa.text("paper_signal_id IS NOT NULL"),
    )
    op.create_index(
        "uq_live_order_submissions_signal_limit_entry",
        "live_order_submissions",
        ["paper_signal_id"],
        unique=True,
        postgresql_where=sa.text("paper_signal_id IS NOT NULL AND price_type = 'LIMIT'"),
    )


def downgrade() -> None:
    op.drop_index("uq_live_order_submissions_signal_limit_entry", table_name="live_order_submissions")
    op.drop_index("uq_live_order_approvals_signal", table_name="live_order_approvals")
