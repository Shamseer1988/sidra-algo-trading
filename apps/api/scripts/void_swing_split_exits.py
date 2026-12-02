"""Find swing paper trades stopped out by a split or bonus, and mark them void.

Before swing paper adjusted for splits it could not see, TECHM's 1:1 bonus
(ex 30 Nov 2026) opened at half the last close and was booked as a stop:
-Rs 9,076 on a position really worth about +Rs 400. This finds every such row:
a closed trade whose exit was a stop on the ex-date of a split or bonus
(confirmed, or suspected at 1.5x or more: ``swing_data.adjustments``) that came
after it was bought.

Without ``--apply`` it lists them and writes nothing. With it, each one's exit reason
becomes "corporate action" (void): its numbers stay as they were (the snapshot records
why and what the reason was), the paper history shows it as void, and it no
longer counts in the swing desk's closed P&L. Nothing is deleted. The intraday
desk and the live account are not touched.

    docker compose exec -T api python scripts/void_swing_split_exits.py
    docker compose exec -T api python scripts/void_swing_split_exits.py --apply
"""

import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

STOP_REASONS = ("stop", "stop same day", "breakeven stop")


def split_exit(row, events) -> object | None:  # noqa: ANN001
    """The split or bonus that caused this row's stop, or None."""
    if row.status != "CLOSED" or row.exit_reason not in STOP_REASONS or row.exit_date is None:
        return None
    for event in events:
        if event.ex_date == row.exit_date and row.entry_date is not None and row.entry_date < event.ex_date:
            return event
    return None


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="mark them void (default: list only)")
    args = parser.parse_args()

    from sqlalchemy import select

    from app.db.models import AuditLog, SwingPaperPosition
    from app.db.session import SessionLocal
    from app.services.swing_data import adjustments, confirmed_adjustments, load_daily
    from app.services.swing_paper import CLOSED, VOID_REASON

    async with SessionLocal() as session:
        rows = (await session.scalars(select(SwingPaperPosition).where(SwingPaperPosition.status == CLOSED))).all()
        found = []
        for row in rows:
            if row.exit_reason not in STOP_REASONS or row.entry_date is None or row.exit_date is None:
                continue
            bars = await load_daily(
                session, row.instrument_token, from_date=row.entry_date - timedelta(days=7), to_date=row.exit_date
            )
            events = adjustments(bars, await confirmed_adjustments(session, row.instrument_token))
            event = split_exit(row, events)
            if event is not None:
                found.append((row, event))

        if not found:
            print("No swing paper trade was stopped out by a split or bonus.")
            return 0
        print(f"{'share':<12}{'bought':<12}{'closed':<12}{'factor':>7}{'net P&L':>12}  confirmed")
        for row, event in found:
            print(
                f"{row.symbol:<12}{row.entry_date!s:<12}{row.exit_date!s:<12}{event.price_factor!s:>7}"
                f"{float(row.net_pnl or 0):>12,.2f}  {'yes' if event.confirmed else 'no (suspected)'}"
            )
        if not args.apply:
            print("\nNothing written. Run again with --apply to mark these void.")
            return 0
        for row, event in found:
            snapshot = dict(row.snapshot or {})
            snapshot["void"] = {
                "reason": "split or bonus read as a stop",
                "ex_date": event.ex_date.isoformat(),
                "factor": str(event.price_factor),
                "confirmed": event.confirmed,
                "status": row.status,
                "exit_reason_before": row.exit_reason,
                "at": datetime.now(UTC).isoformat(timespec="seconds"),
            }
            row.snapshot = snapshot
            # Status stays CLOSED (the table constrains it); the reason marks it void.
            row.exit_reason = VOID_REASON
            session.add(
                AuditLog(
                    user_id=None,
                    event_type="swing_paper.voided",
                    metadata_json={"symbol": row.symbol, "position": str(row.id), **snapshot["void"]},
                )
            )
        await session.commit()
        print(f"\nMarked {len(found)} void.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
