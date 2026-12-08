"""Safe retention/compaction tool for old non-accepted ``scanner_evaluations`` rows.

Dry-run by default: reports how many rows and estimated MB would be reclaimed
without modifying the database. Pass ``--apply`` to delete in small chunks.

Safety guarantees:
- NEVER deletes ``status == 'ACCEPTED'`` evaluations (every signal's evaluation
  remains permanently in the database).
- NEVER touches ``paper_signals``, ``paper_orders``, ``paper_fills``,
  ``paper_positions``, ``live_order_submissions``, ``oms_*``, ``audit_logs``,
  or ``market_candles``.
- Deletes in bounded batches (default 5,000 rows per transaction) so table
  locks stay minimal.

Usage:
    python scripts/prune_scanner_evaluations.py --keep-days 14
    python scripts/prune_scanner_evaluations.py --keep-days 14 --apply
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from app.db.session import SessionLocal  # noqa: E402


async def run(keep_days: int, batch_size: int, apply: bool) -> int:
    if keep_days < 3:
        raise SystemExit("Refusing to prune with --keep-days < 3; keep at least 3 days of telemetry.")
    cutoff: date = datetime.now(UTC).date() - timedelta(days=keep_days)

    async with SessionLocal() as session:
        size_before = await session.scalar(text("SELECT pg_size_pretty(pg_total_relation_size('scanner_evaluations'))"))
        total_rows = int(await session.scalar(text("SELECT COUNT(*) FROM scanner_evaluations")) or 0)
        accepted_rows = int(
            await session.scalar(text("SELECT COUNT(*) FROM scanner_evaluations WHERE status = 'ACCEPTED'")) or 0
        )
        eligible = int(
            await session.scalar(
                text(
                    "SELECT COUNT(*) FROM scanner_evaluations "
                    "WHERE session_date < :cutoff AND status <> 'ACCEPTED'"
                ),
                {"cutoff": cutoff},
            )
            or 0
        )

    print("========================================================================")
    print("SCANNER EVALUATIONS RETENTION CHECK")
    print("========================================================================")
    print(f"  mode                    : {'APPLY (delete in batches)' if apply else 'DRY-RUN (read-only)'}")
    print(f"  cutoff session_date     : < {cutoff.isoformat()} (keep_days={keep_days})")
    print(f"  table size before       : {size_before}")
    print(f"  total rows              : {total_rows:,}")
    print(f"  ACCEPTED rows (kept)    : {accepted_rows:,}")
    print(f"  eligible non-ACCEPTED   : {eligible:,}")

    if not apply or eligible == 0:
        if not apply and eligible > 0:
            print("\n  Dry-run complete. Re-run with --apply to delete eligible non-ACCEPTED rows.")
        return 0

    deleted_total = 0
    while True:
        async with SessionLocal() as session:
            result = await session.execute(
                text(
                    "DELETE FROM scanner_evaluations "
                    "WHERE id IN ("
                    "  SELECT id FROM scanner_evaluations "
                    "  WHERE session_date < :cutoff AND status <> 'ACCEPTED' "
                    "  LIMIT :batch_size"
                    ")"
                ),
                {"cutoff": cutoff, "batch_size": batch_size},
            )
            removed = result.rowcount or 0
            await session.commit()
        deleted_total += removed
        if removed == 0:
            break
        if deleted_total % (batch_size * 10) == 0 or removed < batch_size:
            print(f"  deleted {deleted_total:,} / {eligible:,} rows...")

    async with SessionLocal() as session:
        remaining = int(await session.scalar(text("SELECT COUNT(*) FROM scanner_evaluations")) or 0)
        remaining_accepted = int(
            await session.scalar(text("SELECT COUNT(*) FROM scanner_evaluations WHERE status = 'ACCEPTED'")) or 0
        )
    print(f"\n  Deleted                 : {deleted_total:,} non-ACCEPTED rows")
    print(f"  Remaining total rows    : {remaining:,}")
    print(f"  Remaining ACCEPTED rows : {remaining_accepted:,} (unchanged)")
    print("  Tip: run `VACUUM ANALYZE scanner_evaluations;` during a quiet window to update planner stats.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely prune old non-ACCEPTED scanner_evaluations rows.")
    parser.add_argument("--keep-days", type=int, default=14, help="Retain full evaluation rows for this many days (min 3).")
    parser.add_argument("--batch-size", type=int, default=5000, help="Rows deleted per transaction.")
    parser.add_argument("--apply", action="store_true", help="Actually delete eligible rows (default is dry-run).")
    args = parser.parse_args()
    return asyncio.run(run(args.keep_days, args.batch_size, args.apply))


if __name__ == "__main__":
    raise SystemExit(main())
