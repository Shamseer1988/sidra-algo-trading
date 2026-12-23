"""Shares whose exchange code (ISIN) changed, usually with a face-value split.

The broker answers only to the new code, and its history there is already in the
new share count. A holding recorded under the old code would have no price and
would not match the demat account, so each desk moves it to the new code with
``app/data/code_changes.csv``: one row per change, added in the same commit that
puts the new ISIN in ``nifty200.csv``. ``factor`` is new shares per old share (1
when only the code changed); ``ex_date`` is the new code's first trading day.
"""

import csv
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from functools import lru_cache
from pathlib import Path

CODE_CHANGES_FILE = Path(__file__).resolve().parents[1] / "data" / "code_changes.csv"


@dataclass(frozen=True)
class CodeChange:
    old_token: str
    new_token: str
    symbol: str
    ex_date: date
    price_factor: Decimal

    def shares(self, quantity: int) -> int:
        """Old shares in the new count, rounded down: the exchange pays cash for a fraction."""
        return int((Decimal(quantity) * self.price_factor).to_integral_value(rounding=ROUND_FLOOR))

    def note(self) -> str:
        return (
            f"{self.symbol}: the share's code changed on {self.ex_date:%d %b %Y}; shares x{self.price_factor}, "
            "price divided by the same. Compare the quantity with your Demat holdings."
        )


@lru_cache(maxsize=1)
def code_changes() -> dict[str, CodeChange]:
    """Every known change by its old token."""
    with CODE_CHANGES_FILE.open(newline="", encoding="utf-8") as handle:
        found = [
            CodeChange(
                f"NSE_EQ|{row['old_isin'].strip()}",
                f"NSE_EQ|{row['new_isin'].strip()}",
                row["symbol"].strip(),
                date.fromisoformat(row["ex_date"].strip()),
                Decimal(row["factor"].strip()),
            )
            for row in csv.DictReader(handle)
        ]
    if len({c.old_token for c in found}) != len(found) or any(c.price_factor <= 0 for c in found):
        raise RuntimeError("code_changes.csv lists an old code twice or has a bad factor")
    return {c.old_token: c for c in found}


def change_for(token: str, day: date) -> CodeChange | None:
    """The change ``token`` has been through by ``day``, if any."""
    change = code_changes().get(token)
    return change if change is not None and change.ex_date <= day else None


def is_code_change(new_token: str, ex_date: date) -> bool:
    """Whether a split seen on this day is a code change, whose stored history is already adjusted."""
    return any(c.new_token == new_token and c.ex_date == ex_date for c in code_changes().values())
