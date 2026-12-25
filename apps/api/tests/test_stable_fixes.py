"""A broker that gave up waiting has not refused the order."""

import pytest

from app.services.upstox_orders import UpstoxOrderClient, UpstoxTransportUnknown


@pytest.mark.parametrize("status_code", [408, 500, 504])
def test_an_unanswered_order_is_unknown_not_refused(status_code: int) -> None:
    client = UpstoxOrderClient.__new__(UpstoxOrderClient)
    client._access_token = None
    client._redact = lambda text: text
    with pytest.raises(UpstoxTransportUnknown):
        client._raise_for_error("POST", "/v3/order/place", status_code, {})
