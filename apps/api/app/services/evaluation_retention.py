"""Keep ``scanner_evaluations`` bounded, on a schedule. Audit finding F-14.

Every candle of every watched share writes one evaluation per strategy, each
carrying its indicator and strategy snapshots. 556k rows from November and
December 2026 came to 3.2 GB, all of it in the nightly backup. The prune script
(``scripts/prune_scanner_evaluations.py``) existed and was never scheduled.

The same rules as that script, because they are the safe ones:

* ACCEPTED evaluations are never deleted -- every signal's evaluation stays.
* Only rows whose session is older than ``KEEP_DAYS`` go; ``why_no_trade`` and
  the daily review read recent days, not last quarter.
* Deleted in bounded batches, so no long lock while the API is serving.
* Nothing else is touched: signals, orders, fills, candles and audit logs are
  other tables and this module never names them.

``market_indicator_snapshots`` is kept to the same 30 days (approved by Shamseer
on 9 December 2026). It had 724k rows and 1.2 GB after two months. Its only
reader is the paper desk, which asks for the current session's; every signal and
evaluation carries its own copy of the indicators it was decided on, and any
snapshot can be computed again from the candles, which are never pruned.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import text

from app.db.session import SessionLocal

KEEP_DAYS = 30
MINIMUM_KEEP_DAYS = 3
BATCH_SIZE = 5000
# A ceiling on one run, so a first run against a large backlog cannot keep
# deleting into the next morning; the rest goes the following evening.
MAX_BATCHES_PER_RUN = 200


def cutoff_for(today: date, keep_days: int = KEEP_DAYS) -> date:
    if keep_days < MINIMUM_KEEP_DAYS:
        raise ValueError(f"Refusing to keep fewer than {MINIMUM_KEEP_DAYS} days of evaluations.")
    return today - timedelta(days=keep_days)


async def prune_old_evaluations(keep_days: int = KEEP_DAYS, batch_size: int = BATCH_SIZE) -> int:
    """Delete old non-ACCEPTED evaluations. Returns how many rows went."""
    return await _delete_in_batches(
        "DELETE FROM scanner_evaluations WHERE id IN ("
        "  SELECT id FROM scanner_evaluations"
        "  WHERE session_date < :cutoff AND status <> 'ACCEPTED'"
        "  LIMIT :batch_size)",
        keep_days,
        batch_size,
    )


async def prune_old_snapshots(keep_days: int = KEEP_DAYS, batch_size: int = BATCH_SIZE) -> int:
    """Delete old indicator snapshots. Returns how many rows went."""
    return await _delete_in_batches(
        "DELETE FROM market_indicator_snapshots WHERE id IN ("
        "  SELECT id FROM market_indicator_snapshots WHERE session_date < :cutoff LIMIT :batch_size)",
        keep_days,
        batch_size,
    )


async def _delete_in_batches(statement: str, keep_days: int, batch_size: int) -> int:
    cutoff = cutoff_for(datetime.now(UTC).date(), keep_days)
    deleted = 0
    for _ in range(MAX_BATCHES_PER_RUN):
        async with SessionLocal() as session:
            result = await session.execute(text(statement), {"cutoff": cutoff, "batch_size": batch_size})
            removed = result.rowcount or 0
            await session.commit()
        deleted += removed
        if removed < batch_size:
            break
    return deleted
