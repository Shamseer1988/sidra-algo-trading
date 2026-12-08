"""Per-order operator approval over Telegram.

A human in the loop is only a safeguard if the loop is built correctly. The
three failures these tests are written against are: an approval that authorises
a submission made later under different conditions, an approval that can be
spent twice, and an approval that silently does nothing while the operator
believes an order was sent.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.db.models import LiveActivation, LiveOrderApproval, LiveOrderSubmission, PaperSignal
from app.db.session import SessionLocal
from app.services.broker_adapter import BrokerOrderDescription, UpstoxAdapter
from app.services.live_approval import (
    APPROVED,
    BLOCKED,
    EXPIRED,
    PENDING,
    REJECTED,
    SUBMITTED,
    approval_message,
    decide_live_approval,
    expire_stale_approvals,
    new_reference_id,
    request_live_approval,
)
from app.services.live_orders import LiveOrderRequest
from app.services.telegram import TelegramError

REQUEST = LiveOrderRequest(
    instrument_token="NSE_EQ|INE669E01016",
    side="BUY",
    quantity=10,
    order_type="LIMIT",
    product="INTRADAY",
    price=Decimal("418"),
)

# What the operator is shown: the broker's own name for the instrument.
DESCRIPTION = BrokerOrderDescription(
    True,
    exchange="NSE_EQ",
    symbol="IDEA-EQ",
    side="BUY",
    order_type="LIMIT",
    product="I",
    validity="DAY",
)

BROKER = "UPSTOX"


class FakeRedis:
    async def hgetall(self, _key: str) -> dict:
        return {}


class FakeClient:
    def __init__(self) -> None:
        self.placements: list[dict] = []

    async def order_margin(self, **_kwargs: object) -> dict:
        return {"final_margin": 4180.0}

    async def funds_and_margin(self, _segment: str = "SEC") -> dict:
        return {"equity": {"available_margin": 500000.0}}

    async def positions(self) -> list[dict]:
        """A flat account. The daily-limit gate reads this to work out the
        day's P&L, and an empty book is a day that has neither made nor lost."""
        return []

    async def place_order(self, **kwargs: object) -> object:
        self.placements.append(dict(kwargs))
        return ["24091500042"]


def adapter_for(client: FakeClient) -> UpstoxAdapter:
    return UpstoxAdapter(client)


def settings(expiry: int = 180) -> SimpleNamespace:
    return SimpleNamespace(live_approval_expiry_seconds=expiry)


def readiness(ready: bool):
    async def _inspect(_session: object, _settings: object) -> SimpleNamespace:
        return SimpleNamespace(overall_ready=ready, gates=[SimpleNamespace(key="runtime_mode", passed=ready)])

    return _inspect


def patch_green(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.live_risk.inspect_live_readiness", readiness(True))

    async def _recon_check(_session: object):
        from app.services.live_risk import LiveRiskCheck

        return LiveRiskCheck("reconciliation", True, "clean")

    monkeypatch.setattr("app.services.live_risk._reconciliation_check", _recon_check)


def patch_telegram(monkeypatch: pytest.MonkeyPatch, sent: list, raises: Exception | None = None) -> None:
    async def _send(_self, text, markup=None, parse_mode=None):  # noqa: ANN001
        if raises:
            raise raises
        sent.append((text, markup))
        return {"ok": True}

    monkeypatch.setattr("app.services.telegram.TelegramNotificationService.send_message", _send)


async def clean(session) -> None:  # noqa: ANN001
    await session.execute(delete(LiveOrderSubmission))
    await session.execute(delete(LiveOrderApproval))
    await session.execute(delete(LiveActivation))
    await session.execute(delete(PaperSignal).where(PaperSignal.instrument_token == REQUEST.instrument_token))
    await session.commit()


async def arm(session, minutes: int = 60) -> None:  # noqa: ANN001
    session.add(
        LiveActivation(reason="test", gate_snapshot={}, expires_at=datetime.now(UTC) + timedelta(minutes=minutes))
    )
    await session.commit()


async def pending_approval(session, *, expires_in: int = 180, broker: str = BROKER) -> LiveOrderApproval:  # noqa: ANN001
    approval = LiveOrderApproval(
        reference_id=new_reference_id(),
        instrument_token=REQUEST.instrument_token,
        broker=broker,
        trading_symbol=DESCRIPTION.symbol,
        exchange=DESCRIPTION.exchange,
        product=REQUEST.product,
        price_type=REQUEST.order_type,
        transaction_type=REQUEST.side,
        quantity=REQUEST.quantity,
        price=REQUEST.price,
        status=PENDING,
        expires_at=datetime.now(UTC) + timedelta(seconds=expires_in),
    )
    session.add(approval)
    await session.commit()
    await session.refresh(approval)
    return approval


# --- the request ----------------------------------------------------------


async def test_the_operator_is_told_what_they_are_approving(monkeypatch: pytest.MonkeyPatch) -> None:
    """A button with only a symbol on it trains people to tap yes."""
    sent: list = []
    patch_telegram(monkeypatch, sent)
    async with SessionLocal() as session:
        await clean(session)
        approval = await request_live_approval(
            session, settings(), request=REQUEST, description=DESCRIPTION, broker=BROKER
        )
        text = sent[0][0]
        assert "IDEA-EQ" in text
        assert "BUY" in text
        assert "10" in text
        assert "4180" in text  # notional
        assert "real money" in text
        assert approval.status == PENDING
        await clean(session)


async def test_the_approval_is_stored_before_the_message_goes_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reply must not arrive referencing an approval we have not stored."""
    stored_at_send_time: list = []

    async def _send(_self, text, markup=None, parse_mode=None):  # noqa: ANN001
        async with SessionLocal() as probe:
            rows = list((await probe.scalars(select(LiveOrderApproval))).all())
            stored_at_send_time.append(len(rows))
        return {"ok": True}

    monkeypatch.setattr("app.services.telegram.TelegramNotificationService.send_message", _send)
    async with SessionLocal() as session:
        await clean(session)
        await request_live_approval(session, settings(), request=REQUEST, description=DESCRIPTION, broker=BROKER)
        await clean(session)
    assert stored_at_send_time == [1]


async def test_an_undeliverable_alert_blocks_rather_than_looking_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pending row nobody was asked about reads as an operator who said nothing."""
    patch_telegram(monkeypatch, [], raises=TelegramError("bot token rejected"))
    async with SessionLocal() as session:
        await clean(session)
        approval = await request_live_approval(
            session, settings(), request=REQUEST, description=DESCRIPTION, broker=BROKER
        )
        assert approval.status == BLOCKED
        assert "Telegram alert failed" in approval.block_reason
        await clean(session)


# --- the decision ---------------------------------------------------------


async def decide(session, client, reference_id: str, action: str, mode: str = "TELEGRAM_APPROVAL"):  # noqa: ANN001
    return await decide_live_approval(
        session,
        settings(),
        adapter_for(client),
        FakeRedis(),
        reference_id=reference_id,
        action=action,
        decided_by="12345",
        approval_mode=mode,
    )


async def test_approval_revalidates_and_then_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_green(monkeypatch)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        await arm(session)
        approval = await pending_approval(session)
        result = await decide(session, client, approval.reference_id, "approve")
        assert result.status == SUBMITTED
        assert len(client.placements) == 1
        stored = await session.scalar(
            select(LiveOrderApproval).where(LiveOrderApproval.reference_id == approval.reference_id)
        )
        assert stored.status == SUBMITTED
        assert stored.revalidation_snapshot["authorized"] is True
        await clean(session)


async def test_rejection_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_green(monkeypatch)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        await arm(session)
        approval = await pending_approval(session)
        result = await decide(session, client, approval.reference_id, "reject")
        assert result.status == REJECTED
        assert client.placements == []
        await clean(session)


async def test_an_approval_cannot_be_spent_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    """A double tap, or a retried webhook delivery, must produce one order."""
    patch_green(monkeypatch)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        await arm(session)
        approval = await pending_approval(session)
        first = await decide(session, client, approval.reference_id, "approve")
        second = await decide(session, client, approval.reference_id, "approve")
        assert first.status == SUBMITTED
        assert second.status == SUBMITTED
        assert "Already" in second.detail
        assert len(client.placements) == 1
        await clean(session)


async def test_an_expired_approval_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The price it was requested at has stopped being the price."""
    patch_green(monkeypatch)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        await arm(session)
        approval = await pending_approval(session, expires_in=-1)
        result = await decide(session, client, approval.reference_id, "approve")
        assert result.status == EXPIRED
        assert client.placements == []
        await clean(session)


async def test_an_approval_that_fails_revalidation_sends_nothing_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Conditions moved between the ask and the answer. That is the whole point."""
    patch_green(monkeypatch)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        # Deliberately not armed: the operator says yes, the system still refuses.
        approval = await pending_approval(session)
        result = await decide(session, client, approval.reference_id, "approve")
        assert result.status == BLOCKED
        assert "blocked on revalidation" in result.detail
        assert client.placements == []
        stored = await session.scalar(
            select(LiveOrderApproval).where(LiveOrderApproval.reference_id == approval.reference_id)
        )
        assert stored.status == BLOCKED
        await clean(session)


async def test_an_unknown_reference_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_green(monkeypatch)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        result = await decide(session, client, "la-does-not-exist", "approve")
        assert result.status == BLOCKED
        assert client.placements == []


async def test_an_unrecognised_action_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_green(monkeypatch)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        await arm(session)
        approval = await pending_approval(session)
        result = await decide(session, client, approval.reference_id, "maybe")
        assert result.status == BLOCKED
        assert client.placements == []
        await clean(session)


async def test_the_submission_is_linked_back_to_the_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    """So an audit can go from an order at the broker to the person who allowed it."""
    patch_green(monkeypatch)
    async with SessionLocal() as session:
        await clean(session)
        await arm(session)
        approval = await pending_approval(session)
        result = await decide(session, FakeClient(), approval.reference_id, "approve")
        assert result.submission is not None
        assert result.submission.approval_reference == approval.reference_id
        await clean(session)


# --- housekeeping ---------------------------------------------------------


async def test_unanswered_approvals_are_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    """Otherwise the record stops distinguishing "not yet" from "never"."""
    async with SessionLocal() as session:
        await clean(session)
        await pending_approval(session, expires_in=-10)
        await pending_approval(session, expires_in=600)
        expired = await expire_stale_approvals(session)
        await session.commit()
        assert expired == 1
        statuses = {row.status for row in (await session.scalars(select(LiveOrderApproval))).all()}
        assert statuses == {EXPIRED, PENDING}
        await clean(session)


def test_the_message_names_the_side_in_words_and_says_where_it_is_going() -> None:
    """The row stores the side in the operator's language, not the broker's.

    And it names the broker, because two are now possible: an approval that does
    not say where the money goes is not an informed one.
    """
    from app.db.models import LiveOrderApproval

    # The real mapped class, not a stand-in. A SimpleNamespace here passed while
    # approval_message read a field the model did not have, which is how an
    # AttributeError reached a live order path once already this week.
    approval = LiveOrderApproval(
        reference_id="la-test",
        instrument_token="NSE_EQ|INE669E01016",
        transaction_type="SELL",
        broker="UPSTOX",
        quantity=5,
        trading_symbol="IDEA-EQ",
        exchange="NSE_EQ",
        price=Decimal("400"),
        product="INTRADAY",
        price_type="LIMIT",
        status=PENDING,
        expires_at=datetime.now(UTC),
    )
    text = approval_message(approval)
    assert "SELL" in text
    assert "UPSTOX" in text
    assert "B</b>" not in text
    # No resolved name given, so the broker's own symbol is used -- never
    # replaced by the token, which would be a worse name than the one we have.
    assert "IDEA-EQ" in text
    # The token stays visible, because it is what reconciliation matches on.
    assert "NSE_EQ|INE669E01016" in text


async def test_a_resolved_name_is_preferred_and_the_token_is_kept() -> None:
    """The point of the change: the message a person reads says TATASTEEL."""
    from app.db.models import LiveOrderApproval

    approval = LiveOrderApproval(
        reference_id="la-test-2",
        instrument_token="NSE_EQ|INE081A01020",
        transaction_type="SELL",
        broker="UPSTOX",
        quantity=67,
        # What Upstox puts here: the token again, which is why the old message
        # showed one and the paper alert for the same trade showed a name.
        trading_symbol="NSE_EQ|INE081A01020",
        exchange="NSE_EQ",
        price=Decimal("183.88"),
        product="INTRADAY",
        price_type="MARKET",
        status=PENDING,
        expires_at=datetime.now(UTC),
    )
    text = approval_message(approval, "TATASTEEL")
    assert "<b>TATASTEEL</b>" in text
    assert "NSE_EQ|INE081A01020" in text, "the token must stay readable somewhere"


async def test_the_token_is_not_printed_twice_when_it_is_the_only_name() -> None:
    """Nothing resolved and nothing better stored: say it once, not twice."""
    from app.db.models import LiveOrderApproval

    approval = LiveOrderApproval(
        reference_id="la-test-3",
        instrument_token="NSE_EQ|INE081A01020",
        transaction_type="SELL",
        broker="UPSTOX",
        quantity=67,
        trading_symbol="NSE_EQ|INE081A01020",
        exchange="NSE_EQ",
        price=Decimal("183.88"),
        product="INTRADAY",
        price_type="MARKET",
        status=PENDING,
        expires_at=datetime.now(UTC),
    )
    assert approval_message(approval).count("NSE_EQ|INE081A01020") == 1


async def test_an_approval_for_another_broker_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The selection can change between the question and the answer.

    Sending it anyway would place a real order at a broker the operator did not
    approve — with the same symbol, side, size and price they did read, which is
    exactly what makes it easy to miss.
    """
    patch_green(monkeypatch)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        await arm(session)
        approval = await pending_approval(session, broker="FIRSTOCK")
        result = await decide(session, client, approval.reference_id, "approve")
        assert result.status == BLOCKED
        assert "FIRSTOCK" in result.detail and "UPSTOX" in result.detail
        assert client.placements == []
        await clean(session)


def test_approved_is_not_the_same_as_submitted() -> None:
    """Distinct states, because a yes that the system then refused is not a send."""
    assert APPROVED != SUBMITTED


# --- what the approved order plans to risk --------------------------------
#
# The approval row holds the order, not the budget it was sized from, so the
# planned risk is read from the signal behind it at the moment the operator
# answers. An approval path that passed nothing would check the day's live
# allocation against every order except the one being approved.


async def signal_row(session, risk: str) -> PaperSignal:  # noqa: ANN001
    record = PaperSignal(
        signal_key=f"approval-{uuid4()}",
        instrument_token=REQUEST.instrument_token,
        session_date=datetime.now(UTC).date(),
        candle_opened_at=datetime.now(UTC),
        strategy_version="orb-retest-v1@15",
        side="LONG",
        entry_price=REQUEST.price,
        stop_price=Decimal("410"),
        target_price=Decimal("430"),
        quantity=REQUEST.quantity,
        risk_amount=Decimal(risk),
        score=90,
        score_breakdown={},
        strategy_snapshot={},
        indicator_snapshot={},
    )
    session.add(record)
    await session.commit()
    await session.refresh(record)
    return record


async def test_an_approved_order_over_the_days_allocation_is_blocked_on_revalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Capital 10000 at the default 4% is 400 for the day; this signal risks 500.

    The operator said yes, and the live allocation says no. Revalidation is
    where that is caught, which is the whole reason an approval is not
    permission to submit later.
    """
    patch_green(monkeypatch)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        await arm(session)
        signal = await signal_row(session, "500")
        approval = await pending_approval(session)
        approval.paper_signal_id = signal.id
        await session.commit()
        result = await decide(session, client, approval.reference_id, "approve")
        assert result.status == BLOCKED
        assert "this order needs 500" in result.detail
        assert client.placements == []
        await clean(session)


async def test_an_approved_order_inside_the_days_allocation_still_sends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reservation must not block the order it is reserving for."""
    patch_green(monkeypatch)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        await arm(session)
        signal = await signal_row(session, "86.08")
        approval = await pending_approval(session)
        approval.paper_signal_id = signal.id
        await session.commit()
        result = await decide(session, client, approval.reference_id, "approve")
        assert result.status == SUBMITTED
        assert len(client.placements) == 1
        await clean(session)


async def test_an_approved_swing_entry_reaches_the_risk_engine_as_swing_and_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The approval row carries no desk; the order must take it from the signal.

    Treated as intraday, an approved swing entry would be judged by the intraday
    limits and then closed by the intraday exits at the square-off. The swing
    desk admits only a line of an approved portfolio plan, so the risk engine
    refuses it -- and that refusal is only reachable if the desk made it
    through from the signal.
    """
    patch_green(monkeypatch)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        await arm(session)
        signal = await signal_row(session, "86.08")
        signal.desk = "SWING"
        approval = await pending_approval(session)
        approval.paper_signal_id = signal.id
        await session.commit()
        result = await decide(session, client, approval.reference_id, "approve")
        assert result.status == BLOCKED
        assert "No approved portfolio plan" in result.detail
        assert client.placements == []
        await clean(session)


async def test_a_strategy_switched_to_paper_after_the_question_is_not_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tap arrives after the strategy was moved to paper: the answer is stale.

    Audit finding F-15. The offer checked live_orders when it asked; nothing
    checked it again when the operator answered.
    """
    from app.services.strategy_registry import StrategyRegistry

    asked: list[str | None] = []

    async def withdrawn(_session, configuration_id):  # noqa: ANN001
        asked.append(configuration_id)
        return "Strategy Gap Fade has been switched to paper since this approval was asked."

    patch_green(monkeypatch)
    monkeypatch.setattr(StrategyRegistry, "withdrawn_from_live", withdrawn)
    client = FakeClient()
    async with SessionLocal() as session:
        await clean(session)
        await arm(session)
        signal = await signal_row(session, "86.08")
        signal.strategy_snapshot = {"configuration": {"id": "cfg-gap-fade", "live_orders": True}}
        approval = await pending_approval(session)
        approval.paper_signal_id = signal.id
        await session.commit()
        result = await decide(session, client, approval.reference_id, "approve")
        assert result.status == BLOCKED
        assert "switched to paper" in result.detail and "Nothing was sent" in result.detail
        assert asked == ["cfg-gap-fade"]
        assert client.placements == []
        await clean(session)


class _StoredStrategies:
    def __init__(self, items: list[dict]) -> None:
        self.items = items

    async def get(self, _model, _key):  # noqa: ANN001
        return SimpleNamespace(value=self.items)


@pytest.mark.parametrize(
    ("stored", "configuration_id", "refused"),
    [
        ({"enabled": True, "live_orders": True}, "cfg", None),
        ({"enabled": True, "live_orders": False}, "cfg", "switched to paper"),
        ({"enabled": False, "live_orders": True}, "cfg", "disabled"),
        # Not held by this store (a swing line) or no id: other gates own it.
        ({"enabled": False, "live_orders": False}, "someone-else", None),
        ({"enabled": False, "live_orders": False}, None, None),
    ],
)
async def test_withdrawn_from_live_refuses_only_on_evidence(stored, configuration_id, refused) -> None:  # noqa: ANN001
    from app.services.strategy_registry import StrategyRegistry

    item = {"id": "cfg", "name": "Gap Fade", "strategy_type": "gap-fade-vwap-v1", **stored}
    reason = await StrategyRegistry.withdrawn_from_live(_StoredStrategies([item]), configuration_id)
    if refused is None:
        assert reason is None
    else:
        assert reason is not None and refused in reason
