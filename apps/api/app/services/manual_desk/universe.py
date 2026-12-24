"""The shares the Manual Desk looks at, each with its name and sector.

By default the saved intraday watchlist (about 500 shares), read as it is now, so
a change there is a change here. Read only: the watchlist is never written.

Sectors come from ``app/data/nifty_total_market.csv``, NSE's own Nifty Total
Market constituents file (``ind_niftytotalmarket_list.csv``, downloaded 24 Dec
2026). The 79 watchlist shares it does not list are in ``sector_additions.csv``,
placed by hand on 24 Dec 2026 under the same NSE sector names, by each company's
main business; NSE's file wins once it lists them. A share in neither is
``Unknown``; the sector limit counts all Unknown shares as ONE sector, so a
missing sector can never loosen the limit.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.services import watchlist_store
from app.services.manual_desk.config import ManualDeskSettings
from app.services.swing_universe import nifty200

DATA = Path(__file__).resolve().parents[2] / "data"
UNKNOWN_SECTOR = "Unknown"


@dataclass(frozen=True)
class Share:
    instrument_token: str
    symbol: str
    name: str
    sector: str


def _rows(filename: str) -> list[dict[str, str]]:
    with (DATA / filename).open(encoding="utf-8-sig", newline="") as handle:
        return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in csv.DictReader(handle)]


@lru_cache(maxsize=1)
def known_shares() -> dict[str, Share]:
    """Every share named in the bundled files, by instrument token."""
    found: dict[str, Share] = {}
    for row in _rows("top_traded_500.csv"):
        token = f"NSE_EQ|{row['ISIN Code']}"
        found[token] = Share(token, row["Symbol"], row["Symbol"], UNKNOWN_SECTOR)
    for row in _rows("sector_additions.csv"):
        token = f"NSE_EQ|{row['ISIN Code']}"
        found[token] = Share(token, row["Symbol"], row["Symbol"], row["Industry"])
    for row in _rows("nifty_total_market.csv"):
        token = f"NSE_EQ|{row['ISIN Code']}"
        found[token] = Share(token, row["Symbol"], row["Company Name"], row["Industry"] or UNKNOWN_SECTOR)
    for member in nifty200():
        found[member.instrument_token] = Share(
            member.instrument_token, member.symbol, member.name, member.industry or UNKNOWN_SECTOR
        )
    return found


@lru_cache(maxsize=1)
def _by_symbol() -> dict[str, Share]:
    """For a share whose ISIN changed (a split) since the files were downloaded."""
    return {s.symbol: s for s in known_shares().values() if s.sector != UNKNOWN_SECTOR}


def describe(token: str, symbol: str | None = None, name: str | None = None) -> Share:
    share = known_shares().get(token)
    if share is not None and share.sector != UNKNOWN_SECTOR:
        return share
    symbol = symbol or (share.symbol if share else token)
    same = _by_symbol().get(symbol)
    if same is not None:
        return Share(token, symbol, same.name, same.sector)
    return share or Share(token, symbol, name or symbol, UNKNOWN_SECTOR)


async def shares(session: AsyncSession, settings: Settings, desk: ManualDeskSettings) -> list[Share]:
    if desk.universe == "NIFTY200":
        return [describe(member.instrument_token) for member in nifty200()]
    saved = await watchlist_store.load(session)
    keys = saved.instruments if saved is not None else watchlist_store.env_instruments(settings)
    tokens = [key for key in dict.fromkeys(keys) if key.startswith("NSE_EQ|")]
    # Upstox's public list names a share none of the bundled files has.
    listed = await watchlist_store.catalogue() if any(t not in known_shares() for t in tokens) else {}
    return [
        describe(token, listing.symbol, listing.name) if (listing := listed.get(token)) else describe(token)
        for token in tokens
    ]
