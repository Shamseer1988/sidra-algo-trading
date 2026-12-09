"""Record the candle index the scanner's warm-up and daily loads use.

``ix_market_candles_warmup`` was created by hand on the production database and
never written down, so a database built from the migrations did not have it.
Approved by Shamseer on 9 December 2026.

**Safe to apply under a running deployment.** On production the index exists and
this does nothing. Only a database without it builds it, and that is a new one.

Revision ID: 0036_market_candle_warmup_index
Revises: 0035_one_entry_per_signal
"""

from alembic import op

revision = "0036_market_candle_warmup_index"
down_revision = "0035_one_entry_per_signal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_market_candles_warmup",
        "market_candles",
        ["timeframe_seconds", "session_date", "instrument_token", "opened_at"],
        if_not_exists=True,
    )


def downgrade() -> None:
    # Left in place: production had it before this revision did.
    pass
