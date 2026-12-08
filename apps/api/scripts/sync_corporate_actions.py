"""Sync confirmed NSE NIFTY 200 corporate actions into ``public.corporate_events``.

Dry-run by default; pass ``--save`` to commit idempotent inserts/updates into PostgreSQL.
Supports scanning stored ``market_candles`` directly (works on NAS / VM 161 without Parquet)
and optionally merging exact exchange ``prevclose`` events from NSE bhavcopy CSVs or a
JSON export generated on the research VM.

Usage:
    python scripts/sync_corporate_actions.py                        # dry-run from DB candles
    python scripts/sync_corporate_actions.py --save                 # persist from DB candles
    python scripts/sync_corporate_actions.py --events-json f.json --save
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.session import SessionLocal  # noqa: E402
from app.services.corporate_actions_sync import (  # noqa: E402
    CorporateActionCandidate,
    sync_corporate_actions_from_db_candles,
    upsert_corporate_events,
)
from app.services.swing_universe import nifty200  # noqa: E402


async def _run(args: argparse.Namespace) -> int:
    members = nifty200()
    dry_run = not args.save
    from_d = date.fromisoformat(args.from_date) if args.from_date else None
    to_d = date.fromisoformat(args.to_date) if args.to_date else None

    async with SessionLocal() as session:
        if args.events_json:
            raw = json.loads(Path(args.events_json).read_text(encoding="utf-8"))
            cands = [
                CorporateActionCandidate(
                    instrument_token=str(item["instrument_token"]),
                    symbol=str(item["symbol"]),
                    event_type=str(item["event_type"]),
                    ex_date=date.fromisoformat(str(item["ex_date"])),
                    price_factor=Decimal(str(item["price_factor"])).quantize(Decimal("0.000001")),
                    confirmed=bool(item.get("confirmed", True)),
                    source=str(item.get("source", "nse_bhavcopy_exact")),
                    note=str(item.get("note", "Synced from NSE bhavcopy")),
                )
                for item in raw
            ]
            report = await upsert_corporate_events(
                session,
                cands,
                dry_run=dry_run,
                scanned_instruments=len(members),
            )
        else:
            report = await sync_corporate_actions_from_db_candles(
                session,
                members,
                from_date=from_d,
                to_date=to_d,
                dry_run=dry_run,
            )

        if not dry_run:
            await session.commit()

    print(json.dumps({"dry_run": dry_run, **report.as_dict()}, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true", help="Commit detected corporate actions to PostgreSQL.")
    parser.add_argument("--from-date", default=None, help="Optional ISO start date (YYYY-MM-DD).")
    parser.add_argument("--to-date", default=None, help="Optional ISO end date (YYYY-MM-DD).")
    parser.add_argument(
        "--events-json",
        default=None,
        help="Optional JSON list of pre-validated CorporateActionCandidate records (e.g. from bhavcopy audit).",
    )
    return asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
