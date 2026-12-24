"""The 500 NSE shares with the most traded value, for the watchlist's paper list.

Read from ``app/data/top_traded_500.csv``: mean daily traded value over the 20
sessions up to the date in the file, series EQ, close of Rs 50 or more, funds
left out (their ISINs do not start INE). Built from NSE's bhavcopy. The ranking
moves: ``watchlist_refresh`` keeps the watchlist current, and starts from this file.
"""

import csv
from functools import lru_cache
from pathlib import Path

TOP_TRADED_FILE = Path(__file__).resolve().parents[1] / "data" / "top_traded_500.csv"


@lru_cache(maxsize=1)
def top_traded() -> tuple[tuple[str, ...], str]:
    """The instrument keys, most traded first, and the date the ranking was made to."""
    with TOP_TRADED_FILE.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    keys = tuple(f"NSE_EQ|{row['ISIN Code'].strip()}" for row in rows)
    if len(set(keys)) != len(keys) or not keys:
        raise RuntimeError("top_traded_500.csv is empty or lists a share twice")
    return keys, rows[0]["As Of"].strip()
