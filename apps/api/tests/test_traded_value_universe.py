"""The committed most-traded list: whole, unique, and small enough to save."""

from app.services import watchlist_store
from app.services.traded_value_universe import top_traded


def test_the_list_is_500_equities_and_fits_the_watchlist():
    keys, as_of = top_traded()
    assert len(keys) == len(set(keys)) == 500
    assert all(key.startswith("NSE_EQ|INE") and len(key) == 19 for key in keys)
    assert len(as_of) == 10
    assert len(keys) + 100 <= watchlist_store.MAX_SHARES
