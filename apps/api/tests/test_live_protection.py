"""Every way a position can end up unprotected, and what happens instead.

On the first live day this system opened a real short and had no way to close
it: no stop, no target, no square-off, and a reconciliation gate that then
refused every further order including an exit. These tests are the record of
what must never happen again.

The cases that matter most are not the happy one. They are: a partial fill
sizing the stop wrongly, an unreadable position getting a guessed stop, and an
UNKNOWN submission being retried into two resting stops -- each of which turns a
protective order into one that opens a position.
"""

from dataclasses import dataclass
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services import live_protection as module


@dataclass
class FakeDescription:
    resolved: bool = True
    exchange: str = "NSE_EQ"
    symbol: str = "RVNL"
    detail: str = ""


class FakeAdapter:
    name = "UPSTOX"

    def __init__(self, positions, submit_results=None, description=None) -> None:
        self._positions = positions
        self._submit_results = list(submit_results or [])
        self._description = description or FakeDescription()
        self.submitted: list = []
        self.position_reads = 0
        self.cancelled: list = []
        self.cancel_result: tuple = (True, "")
        # What the broker's order book says about our orders. Empty means the
        # book does not know them, which is how a rejected order reads.
        self.orders: list = []

    async def normalised_positions(self):
        self.position_reads += 1
        step = self._positions[min(self.position_reads - 1, len(self._positions) - 1)]
        return step

    async def normalised_orders(self):
        if isinstance(self.orders, Exception):
            raise self.orders
        return self.orders

    async def cancel(self, broker_order_id: str):
        self.cancelled.append(broker_order_id)
        if isinstance(self.cancel_result, Exception):
            raise self.cancel_result
        return self.cancel_result

    async def describe(self, order):  # noqa: ANN001
        return self._description

    async def submit(self, order, description):  # noqa: ANN001
        self.submitted.append(order)
        if not self._submit_results:
            return SimpleNamespace(
                status="ACCEPTED", broker_order_ids=["x1"], detail="", failure_code=None, failure_name=None
            )
        result = self._submit_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def book_row(order_id: str = "2610050001", status: str = "REJECTED", message: str | None = None):
    from app.services.broker_adapter import BrokerOrderRecord

    return BrokerOrderRecord(
        broker_order_id=order_id,
        client_order_id="sidra-1",
        status=status,
        symbol="RVNL",
        side="SELL",
        order_type="LIMIT",
        quantity=10,
        filled_quantity=0,
        status_message=message,
    )


def accepted(order_id: str = "stop-1"):
    return SimpleNamespace(
        status="ACCEPTED", broker_order_ids=[order_id], detail="", failure_code=None, failure_name=None
    )


def rejected(detail: str = "margin"):
    return SimpleNamespace(status="REJECTED", broker_order_ids=[], detail=detail, failure_code="X", failure_name=None)


def unknown(detail: str = "timeout"):
    return SimpleNamespace(status="UNKNOWN", broker_order_ids=[], detail=detail, failure_code=None, failure_name=None)


def position(net, symbol: str = "RVNL", token: str | None = "NSE_EQ|INE415G01027"):
    """A real BrokerPositionRecord, not a stand-in.

    Built from the actual dataclass because the matching logic lives on it. A
    SimpleNamespace here would have passed while the live system could not join
    an order to the position it had just opened.
    """
    from app.services.broker_adapter import BrokerPositionRecord

    return [BrokerPositionRecord(symbol=symbol, net_quantity=net, day_pnl=None, instrument_token=token, raw={})]


class FakeSession:
    def __init__(self, signal, tick_paise: float | None = None) -> None:
        self._signal = signal
        self._tick_paise = tick_paise
        self.added: list = []
        self.commits = 0
        # Stops recorded today, as covering_stops reads them. Empty by default:
        # nothing else is resting on the share.
        self.stops: list = []

    async def get(self, _model, _pk):
        return self._signal

    async def scalars(self, _statement):
        return SimpleNamespace(all=lambda: list(self.stops))

    async def scalar(self, _statement):
        """The instrument master, as instrument_tick_size reads it.

        None means no master has been fetched, which falls the caller back to
        the segment default -- the behaviour every test below was written
        against.
        """
        if self._tick_paise is None:
            return None
        from app.db.models import InstrumentMasterRefresh

        return InstrumentMasterRefresh(
            provider="UPSTOX",
            source_url="test",
            payload_sha256="x",
            instrument_count=1,
            configured_keys={self._signal.instrument_token: {"tick_size": self._tick_paise}},
            missing_keys=[],
        )

    def add(self, value) -> None:
        self.added.append(value)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.commits += 1

    async def refresh(self, _value) -> None:
        return None


def signal(stop: str = "2850.00", token: str = "NSE_EQ|INE415G01027"):
    return SimpleNamespace(id=uuid4(), instrument_token=token, stop_price=Decimal(stop), side="SHORT", desk="INTRADAY")


def submission(
    product: str = "INTRADAY",
    symbol: str = "RVNL",
    token: str = "NSE_EQ|INE415G01027",
    numbers: list | None = None,
):
    """The real mapped class, not a stand-in.

    A SimpleNamespace here is precisely what let two live bugs through: it
    answers for ``instrument_token`` and ``canonical_product`` whatever the code
    asks, so neither "that column does not exist" nor "that value is the
    broker's word, not ours" could ever surface. The real row derives both from
    request_snapshot, exactly as prepare_submission writes it.

    ``product`` is deliberately the broker's "I" on the column and the canonical
    value in the snapshot, because that difference is the whole defect.
    """
    from app.db.models import LiveOrderSubmission

    return LiveOrderSubmission(
        client_order_id="sidra-1",
        paper_signal_id=uuid4(),
        broker="UPSTOX",
        exchange="NSE_EQ",
        trading_symbol=symbol,
        product="I",
        price_type="MARKET",
        transaction_type="SELL",
        quantity=10,
        broker_order_numbers=numbers if numbers is not None else [],
        request_snapshot={"canonical": {"instrumentToken": token, "product": product}},
    )


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch):
    async def instant(_seconds):
        return None

    monkeypatch.setattr(module.asyncio, "sleep", instant)


@pytest.fixture(autouse=True)
def _fake_prepare(monkeypatch: pytest.MonkeyPatch):
    async def prepare(_session, _request, _description, **kwargs):
        return SimpleNamespace(client_order_id=kwargs["client_order_id"], status="PREPARED")

    monkeypatch.setattr(module, "prepare_submission", prepare)
    monkeypatch.setattr(module, "apply_outcome", lambda *_a, **_k: None)


async def protect(adapter, *, sig=None, sub=None, stops=None):
    sig = sig or signal()
    session = FakeSession(sig)
    session.stops = list(stops or [])
    return await module.protect_after_fill(session, SimpleNamespace(), adapter, sub or submission())


# --- the position is protected ----------------------------------------------


@pytest.mark.asyncio
async def test_a_short_is_protected_by_a_buy_stop() -> None:
    adapter = FakeAdapter([position(Decimal("-143"))], [accepted()])
    outcome = await protect(adapter)
    assert outcome.protected is True
    assert outcome.step == "stopped"
    order = adapter.submitted[0]
    assert order.side == "BUY"
    assert order.quantity == 143
    assert order.order_type == "SL-M"
    assert order.trigger_price == Decimal("2850.00")


@pytest.mark.asyncio
async def test_a_long_is_protected_by_a_sell_stop() -> None:
    adapter = FakeAdapter([position(Decimal("50"))], [accepted()])
    outcome = await protect(adapter)
    assert outcome.protected is True
    assert adapter.submitted[0].side == "SELL"
    assert adapter.submitted[0].quantity == 50


@pytest.mark.asyncio
async def test_a_structural_stop_reaches_the_broker_on_the_tick_grid() -> None:
    """The fifth live failure of this path, and the first with no vocabulary in it.

    A long in BAJFINANCE filled at ₹995.40 and the stop behind it was rejected:
    "You've entered an invalid trigger price ... in multiples of the tick size
    as mentioned by the Exchange." The trigger was ``977.9632`` -- a structural
    level stored to four decimal places that nothing had ever asked to be a
    tradable price. The position was left open with nothing behind it.
    """
    adapter = FakeAdapter([position(Decimal("12"))], [accepted()])
    outcome = await protect(adapter, sig=signal(stop="977.9632"))

    assert outcome.protected is True
    sent = adapter.submitted[0]
    assert sent.trigger_price == Decimal("978.00")
    assert sent.trigger_price % Decimal("0.05") == 0


@pytest.mark.asyncio
async def test_the_operator_is_told_the_price_the_broker_was_given() -> None:
    """The alert said "Stop at 977.9632" on a day the broker rejected exactly
    that. A number announced that the broker never saw is its own small lie,
    and it is the one an operator would check the order book against."""
    adapter = FakeAdapter([position(Decimal("12"))], [accepted()])
    outcome = await protect(adapter, sig=signal(stop="977.9632"))

    assert "978.00" in outcome.detail
    assert "977.9632" not in outcome.detail


@pytest.mark.asyncio
async def test_rounding_a_stop_never_widens_what_the_trade_can_lose() -> None:
    """A long's stop rounds up, toward the entry. On a short it rounds down.

    Either way the correction can only reduce the loss, never increase it --
    which is why this is one rule and not a round-to-nearest.
    """
    long_adapter = FakeAdapter([position(Decimal("12"))], [accepted()])
    await protect(long_adapter, sig=signal(stop="977.9632"))
    assert long_adapter.submitted[0].side == "SELL"
    assert long_adapter.submitted[0].trigger_price >= Decimal("977.9632")

    short_adapter = FakeAdapter([position(Decimal("-12"))], [accepted()])
    await protect(short_adapter, sig=signal(stop="977.9632"))
    assert short_adapter.submitted[0].side == "BUY"
    assert short_adapter.submitted[0].trigger_price <= Decimal("977.9632")


@pytest.mark.asyncio
async def test_the_stop_is_sized_from_the_broker_not_the_order() -> None:
    """A partial fill sized from the order would leave the excess to OPEN a
    position in the opposite direction when the stop triggered."""
    adapter = FakeAdapter([position(Decimal("-60"))], [accepted()])
    await protect(adapter)
    assert adapter.submitted[0].quantity == 60


@pytest.mark.asyncio
async def test_the_fill_is_waited_for_rather_than_assumed() -> None:
    """A market order fills fast, but not before the next line runs."""
    adapter = FakeAdapter([position(Decimal("0")), position(Decimal("0")), position(Decimal("-143"))], [accepted()])
    outcome = await protect(adapter)
    assert outcome.protected is True
    assert adapter.position_reads >= 3
    assert adapter.submitted[0].quantity == 143


# --- nothing to protect ------------------------------------------------------


@pytest.mark.asyncio
async def test_nothing_filled_places_no_stop() -> None:
    adapter = FakeAdapter([position(Decimal("0"))])
    outcome = await protect(adapter)
    assert outcome.protected is True
    assert outcome.step == "flat"
    assert adapter.submitted == []


# --- the dangerous cases -----------------------------------------------------


@pytest.mark.asyncio
async def test_an_entry_that_did_not_fill_is_withdrawn() -> None:
    """A limit entry that produced no position is still a live order.

    Left resting it can fill an hour later, at a price nobody re-checked, with
    no stop behind it and no risk budget consulted. Once entries are priced,
    "nothing filled" stops being a non-event.
    """
    adapter = FakeAdapter([[]])
    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))

    assert outcome.protected is True
    assert outcome.step == "flat"
    assert adapter.cancelled == ["2610050001"]
    assert "withdrawn" in outcome.detail


@pytest.mark.asyncio
async def test_an_entry_that_cannot_be_withdrawn_is_escalated() -> None:
    """Worse than an unfilled order is an unfilled order nobody knows is live."""
    adapter = FakeAdapter([[]])
    adapter.cancel_result = (False, "order already in progress")
    adapter.orders = [book_row(status="OPEN")]
    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))

    assert "could not be withdrawn" in outcome.detail
    assert "by hand" in outcome.detail


@pytest.mark.asyncio
async def test_a_broker_that_raises_on_cancel_does_not_crash_the_safety_path() -> None:
    adapter = FakeAdapter([[]])
    adapter.cancel_result = RuntimeError("connection reset")
    adapter.orders = [book_row(status="OPEN")]
    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))

    assert outcome.protected is False
    assert outcome.step == "entry_still_working"
    assert "connection reset" in outcome.detail


@pytest.mark.asyncio
async def test_a_submission_with_no_broker_order_has_nothing_to_withdraw() -> None:
    adapter = FakeAdapter([[]])
    outcome = await protect(adapter, sub=submission())

    assert adapter.cancelled == []
    assert outcome.detail == "Nothing filled; there is no position to protect."


@pytest.mark.asyncio
async def test_an_unreadable_position_is_escalated_not_guessed() -> None:
    """A stop for a guessed quantity can open a position rather than close one."""
    adapter = FakeAdapter([position(None)])
    outcome = await protect(adapter)
    assert outcome.protected is False
    assert outcome.step == "unreadable"
    assert adapter.submitted == []


@pytest.mark.asyncio
async def test_an_unknown_stop_is_never_retried_or_flattened() -> None:
    """The regression that matters most.

    UNKNOWN means a stop may already be resting. A second attempt could leave
    two, and when one triggers the other opens a reversed position. Flattening
    could do the same. Only the order book settles this.
    """
    adapter = FakeAdapter([position(Decimal("-143"))], [unknown()])
    outcome = await protect(adapter)
    assert outcome.protected is False
    assert outcome.step == "unknown_stop"
    assert len(adapter.submitted) == 1
    assert outcome.flattened is False


@pytest.mark.asyncio
async def test_a_rejected_stop_is_retried_once_then_the_position_is_closed() -> None:
    adapter = FakeAdapter([position(Decimal("-143"))], [rejected(), rejected(), accepted("close-1")])
    outcome = await protect(adapter)
    assert outcome.protected is False
    assert outcome.step == "flattened"
    assert outcome.flattened is True
    assert len(adapter.submitted) == 3
    closing = adapter.submitted[-1]
    assert closing.order_type == "MARKET"
    assert closing.side == "BUY"
    assert closing.quantity == 143


@pytest.mark.asyncio
async def test_a_position_that_can_neither_be_stopped_nor_closed_is_escalated() -> None:
    adapter = FakeAdapter([position(Decimal("-143"))], [rejected(), rejected(), rejected("no route")])
    outcome = await protect(adapter)
    assert outcome.protected is False
    assert outcome.step == "exposed"
    assert "by hand" in outcome.detail


@pytest.mark.asyncio
async def test_an_unnameable_instrument_does_not_silently_pass() -> None:
    adapter = FakeAdapter(
        [position(Decimal("-143"))], [accepted()], description=FakeDescription(resolved=False, detail="no mapping")
    )
    outcome = await protect(adapter)
    assert outcome.protected is False
    assert adapter.submitted == []


@pytest.mark.asyncio
async def test_a_raising_broker_is_treated_as_unknown_not_retried() -> None:
    adapter = FakeAdapter([position(Decimal("-143"))], [RuntimeError("connection reset")])
    outcome = await protect(adapter)
    assert outcome.protected is False
    assert outcome.step == "unknown_stop"
    assert len(adapter.submitted) == 1


@pytest.mark.asyncio
async def test_a_submission_without_a_signal_cannot_invent_a_stop_price() -> None:
    sub = submission()
    sub.paper_signal_id = None
    outcome = await module.protect_after_fill(FakeSession(None), SimpleNamespace(), FakeAdapter([]), sub)
    assert outcome.protected is False
    assert outcome.step == "no_signal"


@pytest.mark.asyncio
async def test_an_unexpected_error_never_escapes() -> None:
    class Exploding(FakeAdapter):
        async def normalised_positions(self):
            raise RuntimeError("boom")

    outcome = await protect(Exploding([]))
    assert outcome.protected is False
    assert outcome.step == "error"
    assert "boom" in outcome.detail


# --- reachability -----------------------------------------------------------
#
# The live path was unreachable once already: request_live_approval and
# submit_live_order were complete, tested and never called. The same shape of
# defect here means a position opens with no stop behind it, so the pairing is
# asserted rather than assumed.


def _service_sources() -> dict[str, str]:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "app"
    return {str(path.relative_to(root)): path.read_text() for path in root.rglob("*.py")}


# Submitters that deliberately place no stop, each with the decision behind it.
# Named one by one so a new path cannot slip in unprotected by accident.
NO_STOP_BY_DESIGN = {
    # The monthly portfolio desk holds DELIVERY shares for a month with no stop
    # orders: approved by Shamseer on 3 Dec 2026. Its limits are the approved
    # plan, its cash, 10% per order and its own drawdown breaker.
    "services/portfolio_live.py",
    # The live swing desk (7 Dec 2026) protects every holding with its own
    # DELIVERY SL sell, placed by its minute job right after a fill and again
    # each morning (``swing_live.Tick.protect``), sized from its own book;
    # ``protect_after_fill`` places an intraday SL-M from the day's position,
    # which would be the wrong product for a delivery holding. Its stops are
    # tested in test_swing_live.py.
    "services/swing_live.py",
}


def test_every_path_that_submits_an_entry_also_protects_it() -> None:
    sources = _service_sources()
    definition = "async def submit_live_order("
    submitters = {
        name: text for name, text in sources.items() if "submit_live_order(" in text and definition not in text
    }
    for name in NO_STOP_BY_DESIGN:
        assert name in submitters, f"{name} is exempt from protection but no longer submits; remove the exemption"
        submitters.pop(name)
    assert submitters, "nothing submits a live order; the entry path is unreachable again"
    for name, text in submitters.items():
        assert "protect_after_fill" in text, (
            f"{name} submits a live entry and never calls protect_after_fill. "
            "A position opened without a stop behind it is what this module exists to prevent."
        )


def test_protection_does_not_route_an_exit_through_the_entry_gates() -> None:
    """An exit must be placeable when every entry gate is refusing.

    The daily loss limit, a stale reconciliation and a lapsed activation are all
    reasons not to open a position and none is a reason to leave one open. If
    this module ever called submit_live_order, a stop would be refused exactly
    when it is needed most.
    """
    source = _service_sources()["services/live_protection.py"]
    # A call, not a mention: the docstring names it to explain why it is absent.
    assert "submit_live_order(" not in source
    assert "prepare_submission(" in source and "send_prepared_order(" in source


# --- the 30-Sep live failure ------------------------------------------------
#
# A real BHARTIARTL short filled at the broker and this returned "Nothing
# filled; there is no position to protect." No stop was placed behind a live
# position. The cause was not the fill poll being too short: it polled six
# times over nine seconds and compared the wrong two strings every time.
#
# An order is placed against an instrument token. The Upstox position book
# reports a tradable name. UpstoxAdapter.describe() puts the token in `symbol`,
# so the submission's trading_symbol was "NSE_EQ|INE397D01024" while the
# position book said "BHARTIARTL" -- and _held_quantity's symbol comparison can
# only fail by returning zero, which reads exactly like "flat".


def bharti_position(net=Decimal("-7")):
    """The position book row as Upstox actually returned it that morning."""
    from app.services.broker_adapter import BrokerPositionRecord

    return [
        BrokerPositionRecord(
            symbol="BHARTIARTL",
            net_quantity=net,
            day_pnl=Decimal("1.40"),
            instrument_token="NSE_EQ|INE397D01024",
            raw={},
        )
    ]


def bharti_submission():
    """The submission as describe() actually wrote it: token in the symbol field."""
    return submission(symbol="NSE_EQ|INE397D01024", token="NSE_EQ|INE397D01024")


@pytest.mark.asyncio
async def test_a_filled_short_is_protected_when_the_broker_names_it_differently() -> None:
    """The regression. A live position must never be read as an unfilled order."""
    adapter = FakeAdapter([bharti_position()])
    outcome = await protect(
        adapter,
        sig=signal(stop="1779.02", token="NSE_EQ|INE397D01024"),
        sub=bharti_submission(),
    )

    assert outcome.protected is True
    assert outcome.step == "stopped", f"expected a stop to be placed, got {outcome.step}: {outcome.detail}"
    assert outcome.quantity == 7
    assert adapter.submitted, "no protective order reached the broker"
    placed = adapter.submitted[0]
    # A short is closed by buying, and the stop is sized from the broker's book.
    assert placed.side == "BUY"
    assert placed.quantity == 7


@pytest.mark.asyncio
async def test_a_genuinely_unfilled_order_is_still_reported_flat() -> None:
    """The fix must not make every unfilled order look like a position."""
    adapter = FakeAdapter([[]])
    outcome = await protect(adapter, sub=bharti_submission())
    assert outcome.step == "flat"
    assert adapter.submitted == []


@pytest.mark.asyncio
async def test_a_position_in_another_instrument_is_not_mistaken_for_ours() -> None:
    """Matching must stay specific; a wrong match would stop the wrong position."""
    from app.services.broker_adapter import BrokerPositionRecord

    other = [
        BrokerPositionRecord(
            symbol="RELIANCE",
            net_quantity=Decimal("-50"),
            day_pnl=None,
            instrument_token="NSE_EQ|INE002A01018",
            raw={},
        )
    ]
    adapter = FakeAdapter([other])
    outcome = await protect(adapter, sub=bharti_submission())
    assert outcome.step == "flat"
    assert adapter.submitted == []


def test_two_unidentifiable_rows_do_not_match_each_other() -> None:
    """Empty must never equal empty, or every unknown position matches every order."""
    from app.services.broker_adapter import BrokerPositionRecord

    blank = BrokerPositionRecord(symbol="", net_quantity=Decimal("1"), instrument_token=None)
    assert blank.identifies(None, None) is False
    assert blank.identifies("", "") is False


# --- the attribute must exist on the real model -----------------------------
#
# The 01-Oct failure. protect_after_fill read submission.instrument_token,
# LiveOrderSubmission had no such attribute, and the AttributeError surfaced as
# "NOT PROTECTED" on a live short that then had no stop behind it.
#
# Every test above uses a stand-in submission, and the stand-in was given the
# attribute by the same hand that wrote the code depending on it. That is not a
# test of anything: it asserts that I spelled a name consistently in two files I
# wrote minutes apart. These use the real mapped class, so the name has to exist
# where production reads it.


def test_the_real_submission_model_exposes_the_instrument_token() -> None:
    """The guard. A stand-in cannot answer this question."""
    from app.db.models import LiveOrderSubmission

    record = LiveOrderSubmission(
        client_order_id="sidra-real-1",
        broker="UPSTOX",
        exchange="NSE_EQ",
        trading_symbol="NSE_EQ|INE081A01020",
        product="I",
        price_type="MARKET",
        transaction_type="SELL",
        quantity=67,
        request_snapshot={"canonical": {"instrumentToken": "NSE_EQ|INE081A01020"}},
    )
    assert record.instrument_token == "NSE_EQ|INE081A01020"


def test_a_submission_with_no_snapshot_reads_none_rather_than_raising() -> None:
    """Older rows, and rows written before the send, have no canonical block.

    None is the honest answer and lets the symbol fallback decide. Raising here
    is what left a position unprotected.
    """
    from app.db.models import LiveOrderSubmission

    assert LiveOrderSubmission(client_order_id="x", request_snapshot={}).instrument_token is None
    assert LiveOrderSubmission(client_order_id="y", request_snapshot=None).instrument_token is None


def test_prepare_submission_writes_the_keys_the_properties_read() -> None:
    """The two halves must agree, or the properties read nothing.

    Behavioural rather than textual. The first version of this asserted that a
    particular string appeared in models.py, and broke the moment the two
    canonical readers were refactored to share a helper -- a test that fails on
    a rename it should not care about, while saying nothing about whether the
    keys still match. This builds a row the way the writer writes one and reads
    it back the way production reads it.
    """
    import re
    from pathlib import Path

    from app.db.models import LiveOrderSubmission

    writer = (Path(__file__).resolve().parents[1] / "app" / "services" / "live_orders.py").read_text()
    canonical = writer[writer.index('"canonical": {') :]
    canonical = canonical[: canonical.index("}")]
    # The keys prepare_submission actually writes, taken from its source.
    keys = dict(re.findall(r'"(\w+)":\s*request\.(\w+)', canonical))
    assert "instrumentToken" in keys and "product" in keys, keys

    record = LiveOrderSubmission(
        client_order_id="sidra-keys",
        request_snapshot={"canonical": {key: f"value-of-{key}" for key in keys}},
    )
    assert record.instrument_token == "value-of-instrumentToken"
    assert record.canonical_product == "value-of-product"


# --- a partially filled entry ------------------------------------------------
#
# Half of this was invisible. The stop below was sized to what filled and the
# rest of the limit went on working; when it filled twenty minutes later the
# position was larger than the stop behind it, and the minute sweep saw a
# working stop and held -- it checked that a stop existed, not that it covered
# anything. A limit for 2 that filled 1 could run the second share naked to the
# square-off.


@pytest.mark.asyncio
async def test_a_partial_fill_has_its_remainder_withdrawn_before_a_stop_goes_down() -> None:
    adapter = FakeAdapter([position(Decimal("-4"))])
    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))

    # The entry was for 10 and 4 filled. The rest comes off the book first, so
    # the exposure stops growing before anything else is attempted.
    assert adapter.cancelled == ["2610050001"]
    assert outcome.protected is True
    assert outcome.quantity == 4


@pytest.mark.asyncio
async def test_the_stop_is_sized_from_a_second_reading_not_the_first() -> None:
    """The remainder can fill while the cancellation is in flight. A stop sized
    to the earlier reading leaves the same gap, one share smaller."""
    adapter = FakeAdapter([position(Decimal("-4")), position(Decimal("-7"))])
    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))

    assert outcome.quantity == 7
    assert adapter.submitted[0].quantity == 7


@pytest.mark.asyncio
async def test_a_remainder_that_will_not_withdraw_still_leaves_the_filled_part_stopped() -> None:
    """The rest may still fill, so the operator is told -- but shares already
    held do not wait for that with nothing behind them."""
    adapter = FakeAdapter([position(Decimal("-4"))])
    adapter.cancel_result = (False, "order already in progress")
    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))

    assert outcome.protected is False
    assert outcome.step == "partial_unwithdrawn"
    assert [order.quantity for order in adapter.submitted] == [4]
    assert "by hand" in outcome.detail


@pytest.mark.asyncio
async def test_a_full_fill_withdraws_nothing() -> None:
    """The entry is finished. Asking the broker to cancel it would be a request
    that can only fail."""
    adapter = FakeAdapter([position(Decimal("-10"))])
    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))

    assert adapter.cancelled == []
    assert outcome.protected is True
    assert outcome.quantity == 10


@pytest.mark.asyncio
async def test_a_position_larger_than_the_order_is_not_treated_as_partial() -> None:
    """Whatever else is going on, it is not an entry with something left to
    withdraw, and cancelling on that reading would be acting on a guess."""
    adapter = FakeAdapter([position(Decimal("-12"))])
    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))

    assert adapter.cancelled == []
    assert outcome.quantity == 12


# --- an entry the exchange refused after the API accepted it -----------------
#
# On 7 October a PAYTM entry came back ACCEPTED with an order id and was then
# refused by the exchange. The cancellation that followed failed -- an order
# already rejected cannot be cancelled -- and this path reported "it may still
# be live at the broker, cancel it by hand", about an order that no longer
# existed. The broker's own words were sitting in the order book, unread: "you
# have entered an invalid order price". The operator found them by opening the
# broker's app.


@pytest.mark.asyncio
async def test_a_rejected_entry_is_not_reported_as_still_live() -> None:
    adapter = FakeAdapter([[]])
    adapter.cancel_result = (False, "Cancel of already cancelled/rejected/completed order is not allowed")
    adapter.orders = [book_row(message="You have entered an invalid order price")]

    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))

    assert outcome.step == "flat"
    assert "still working" not in outcome.detail
    assert "by hand" not in outcome.detail
    # The reason, in the broker's own words, instead of in the broker's app.
    assert "invalid order price" in outcome.detail


@pytest.mark.asyncio
async def test_an_entry_still_working_is_still_escalated() -> None:
    """The protection the book check must not remove: an order that really is
    resting can still fill with no stop behind it."""
    adapter = FakeAdapter([[]])
    adapter.cancel_result = (False, "rate limited")
    adapter.orders = [book_row(status="OPEN")]

    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))

    assert outcome.protected is False
    assert "still working at the broker" in outcome.detail
    assert "by hand" in outcome.detail


@pytest.mark.asyncio
async def test_an_unreadable_book_escalates_rather_than_assuming() -> None:
    adapter = FakeAdapter([[]])
    adapter.cancel_result = (False, "rate limited")
    adapter.orders = RuntimeError("book unavailable")

    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))
    assert "by hand" in outcome.detail


@pytest.mark.asyncio
async def test_an_order_the_book_has_never_heard_of_is_not_a_hanging_risk() -> None:
    adapter = FakeAdapter([[]])
    adapter.cancel_result = (False, "not found")
    adapter.orders = []

    outcome = await protect(adapter, sub=submission(numbers=["2610050001"]))
    assert "by hand" not in outcome.detail


# --- a second trade on a share that already has a stop ----------------------
#
# 28 October: IDFCFIRSTB was bought 198 and stopped for 198, then bought 198
# again and stopped for 396 -- the whole net position -- while the first stop
# still rested. Both triggered, 594 were sold against 396 held, and the account
# was short 198 for seven minutes. JSWSTEEL did the same on 6 November.


def resting_stop(*, side="SELL", quantity=198, token="NSE_EQ|INE415G01027", number="old-stop", signal_id=None):
    from app.db.models import LiveOrderSubmission

    return LiveOrderSubmission(
        client_order_id=f"sidra-{number}",
        paper_signal_id=signal_id or uuid4(),
        broker="UPSTOX",
        exchange="NSE_EQ",
        trading_symbol="RVNL",
        product="I",
        price_type="SL-M",
        transaction_type=side,
        quantity=quantity,
        status="ACCEPTED",
        broker_order_numbers=[number],
        request_snapshot={"canonical": {"instrumentToken": token, "side": side, "orderType": "SL-M"}},
    )


def working(number="old-stop"):
    return book_row(order_id=number, status="OPEN")


@pytest.mark.asyncio
async def test_a_second_entry_is_stopped_only_for_what_the_first_stop_does_not_cover() -> None:
    adapter = FakeAdapter([position(Decimal("396"))], [accepted()])
    adapter.orders = [working()]
    outcome = await protect(adapter, stops=[resting_stop()])
    assert outcome.protected is True
    assert len(adapter.submitted) == 1
    assert adapter.submitted[0].quantity == 198


@pytest.mark.asyncio
async def test_a_position_already_fully_covered_gets_no_further_stop() -> None:
    adapter = FakeAdapter([position(Decimal("198"))], [accepted()])
    adapter.orders = [working()]
    outcome = await protect(adapter, stops=[resting_stop()])
    assert outcome.protected is True
    assert outcome.step == "covered"
    assert adapter.submitted == []


@pytest.mark.asyncio
async def test_a_stop_the_broker_has_finished_with_covers_nothing() -> None:
    adapter = FakeAdapter([position(Decimal("396"))], [accepted()])
    adapter.orders = [book_row(order_id="old-stop", status="COMPLETE")]
    await protect(adapter, stops=[resting_stop()])
    assert adapter.submitted[0].quantity == 396


@pytest.mark.asyncio
async def test_a_stop_on_another_share_covers_nothing() -> None:
    adapter = FakeAdapter([position(Decimal("396"))], [accepted()])
    adapter.orders = [working()]
    await protect(adapter, stops=[resting_stop(token="NSE_EQ|INE092T01019")])
    assert adapter.submitted[0].quantity == 396


@pytest.mark.asyncio
async def test_a_stop_on_the_entry_side_covers_nothing() -> None:
    """A resting order on the same side as the position adds to it rather than
    closing it, so it is no cover."""
    adapter = FakeAdapter([position(Decimal("396"))], [accepted()])
    adapter.orders = [working()]
    await protect(adapter, stops=[resting_stop(side="BUY")])
    assert adapter.submitted[0].quantity == 396


@pytest.mark.asyncio
async def test_an_unreadable_book_counts_recorded_stops_as_working() -> None:
    """Under-stopped until the next sweep reads the book is recoverable. Two
    stops for more than is held reverses the position."""
    adapter = FakeAdapter([position(Decimal("396"))], [accepted()])
    adapter.orders = RuntimeError("book down")
    await protect(adapter, stops=[resting_stop()])
    assert adapter.submitted[0].quantity == 198


# --- the desk decides what an unreadable product means (step 0.2, change 2) ---
#
# An intraday entry whose product cannot be read is protected as INTRADAY,
# exactly as before. A swing entry is not: an INTRADAY sell-stop behind delivery
# shares opens a short when it triggers, so nothing is placed and the operator
# is told.


def _swing_long(product: str | None):
    sig = signal(stop="2700.00")
    sig.side = "LONG"
    sig.desk = "SWING"
    sub = submission()
    sub.transaction_type = "BUY"
    sub.desk = "SWING"
    canonical = {"instrumentToken": "NSE_EQ|INE415G01027"}
    if product is not None:
        canonical["product"] = product
    sub.request_snapshot = {"canonical": canonical}
    return sig, sub


@pytest.mark.asyncio
async def test_an_intraday_entry_with_no_readable_product_is_still_stopped_as_intraday() -> None:
    sub = submission()
    sub.request_snapshot = {"canonical": {"instrumentToken": "NSE_EQ|INE415G01027"}}
    adapter = FakeAdapter([position(Decimal("-143"))], [accepted()])
    outcome = await protect(adapter, sub=sub)
    assert outcome.step == "stopped"
    assert adapter.submitted[0].product == "INTRADAY"


@pytest.mark.asyncio
async def test_a_swing_entry_with_no_readable_product_gets_no_guessed_stop() -> None:
    sig, sub = _swing_long(None)
    adapter = FakeAdapter([position(Decimal("10"))], [accepted()])
    outcome = await protect(adapter, sig=sig, sub=sub)
    assert outcome.protected is False
    assert outcome.step == "product_unknown"
    assert "short" in outcome.detail
    assert adapter.submitted == []


@pytest.mark.asyncio
async def test_a_swing_stop_is_delivery_and_recorded_on_the_swing_desk(monkeypatch: pytest.MonkeyPatch) -> None:
    desks = []

    async def prepare(_session, request, _description, **kwargs):
        desks.append(request.desk)
        return SimpleNamespace(client_order_id=kwargs["client_order_id"], status="PREPARED")

    monkeypatch.setattr(module, "prepare_submission", prepare)
    sig, sub = _swing_long("DELIVERY")
    adapter = FakeAdapter([position(Decimal("10"))], [accepted()])
    outcome = await protect(adapter, sig=sig, sub=sub)
    assert outcome.step == "stopped"
    assert adapter.submitted[0].product == "DELIVERY"
    assert desks == ["SWING"]


@pytest.mark.asyncio
async def test_a_stop_the_sweep_placed_first_for_this_trade_is_counted() -> None:
    """The minute sweep and the scanner both protect a fresh fill; one stop is enough."""
    sub = submission()
    adapter = FakeAdapter([position(Decimal("-10"))], [accepted()])
    adapter.orders = [working()]
    outcome = await protect(adapter, sub=sub, stops=[resting_stop(side="BUY", quantity=10, signal_id=sub.paper_signal_id)])
    assert outcome.step == "covered"
    assert adapter.submitted == []
