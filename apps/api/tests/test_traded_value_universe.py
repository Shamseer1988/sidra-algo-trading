"""The committed most-traded list: whole, unique, and small enough to save."""

import csv

from app.services import watchlist_store
from app.services.swing_universe import nifty200
from app.services.traded_value_universe import TOP_TRADED_FILE, top_traded


def test_the_list_is_500_equities_and_fits_the_watchlist():
    keys, as_of = top_traded()
    assert len(keys) == len(set(keys)) == 500
    assert all(key.startswith("NSE_EQ|INE") and len(key) == 19 for key in keys)
    assert len(as_of) == 10
    assert len(keys) + 100 <= watchlist_store.MAX_SHARES


def test_a_share_in_both_lists_has_one_code():
    """Bosch's ISIN changed on 23 Dec 2026 and Upstox refused the old one: a change must reach both files."""
    with TOP_TRADED_FILE.open(newline="", encoding="utf-8") as handle:
        top = {row["Symbol"].strip(): f"NSE_EQ|{row['ISIN Code'].strip()}" for row in csv.DictReader(handle)}
    differ = {m.symbol for m in nifty200() if m.symbol in top and top[m.symbol] != m.instrument_token}
    assert differ == set()


def test_bosch_is_listed_by_its_new_code_only():
    keys = {*top_traded()[0], *(m.instrument_token for m in nifty200())}
    assert "NSE_EQ|INE323A01034" in keys
    assert "NSE_EQ|INE323A01026" not in keys
