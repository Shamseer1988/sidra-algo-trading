"""The intraday desk's drawdown breaker: -5% halves risk, -10% halts, -3% a week halts to Monday."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services import drawdown_breaker as db
from app.services import live_entry_bridge as bridge
from app.services import live_risk
from app.services.drawdown_breaker import HALTED, OK, REDUCED, WEEK_HALTED, evaluate

pytestmark = pytest.mark.real_drawdown_breaker

CAP = Decimal("100000")
MON = date(2027, 1, 4)  # a Monday
START = date(2027, 1, 1)


def days(*nets: float, first: date = date(2027, 1, 1)) -> dict[date, Decimal]:
    return {first + timedelta(days=k): Decimal(str(v)) for k, v in enumerate(nets)}


def test_inside_every_limit_is_ok_at_full_size():
    s = evaluate(days(500, -1000, 300), CAP, MON, START)
    assert s.level == OK and s.risk_multiplier == 1 and not s.blocks_entries
    assert s.peak_net == Decimal("500.00") and s.drawdown_rs == Decimal("700.00")


def test_five_percent_below_the_peak_halves_the_risk():
    # +2,000, then four losing days of 1,750: 7,000 below the peak, inside the week limit
    nets = {
        date(2026, 12, 28): Decimal("2000"),
        **{date(2026, 12, 29) + timedelta(days=k): Decimal("-1750") for k in range(4)},
    }
    s = evaluate(nets, CAP, MON, date(2026, 12, 28))
    assert s.level == REDUCED and s.risk_multiplier == Decimal("0.5") and not s.blocks_entries
    assert s.drawdown_rs == Decimal("7000.00")


def test_ten_percent_below_the_peak_halts_and_stays_halted():
    nets = {date(2026, 12, 1) + timedelta(days=k): Decimal("-1000") for k in range(10)}
    s = evaluate(nets, CAP, date(2026, 12, 20), date(2026, 12, 1))
    assert s.level == HALTED and s.blocks_entries and s.risk_multiplier == 0
    # nothing trades while halted, so the next day it is still halted
    assert evaluate(nets, CAP, date(2026, 12, 21), date(2026, 12, 1)).level == HALTED


def test_the_drawdown_is_from_the_peak_not_from_the_start():
    nets = days(8000, -6000)  # up 8,000 then down 6,000: still +2,000 overall
    s = evaluate(nets, CAP, date(2027, 1, 2), START)
    assert s.level == REDUCED and s.drawdown_rs == Decimal("6000.00")


def test_three_percent_lost_this_week_halts_until_monday():
    nets = {MON: Decimal("-1600"), MON + timedelta(days=1): Decimal("-1500")}
    s = evaluate(nets, CAP, MON + timedelta(days=1), START)
    assert s.level == WEEK_HALTED and s.blocks_entries
    # the next Monday the week starts again (the drawdown is 3,100: inside 5%)
    assert evaluate(nets, CAP, MON + timedelta(days=7), START).level == OK


def test_days_before_the_baseline_are_not_counted():
    nets = {date(2026, 12, 1): Decimal("-20000"), MON: Decimal("100")}
    assert evaluate(nets, CAP, MON, START).level == OK
    assert evaluate(nets, CAP, MON, date(2026, 11, 30)).level == HALTED


def test_limits_scale_with_the_capital():
    nets = {date(2026, 12, 21): Decimal("-6000")}  # an earlier week, so only the drawdown counts
    assert evaluate(nets, Decimal("100000"), MON, date(2026, 12, 1)).level == REDUCED
    assert evaluate(nets, Decimal("50000"), MON, date(2026, 12, 1)).level == HALTED


def test_no_capital_is_a_halt_not_a_pass():
    assert evaluate({}, Decimal("0"), MON, START).level == HALTED


def test_scale_quantity_rounds_down():
    assert db.scale_quantity(63, Decimal("0.5")) == 31
    assert db.scale_quantity(1, Decimal("0.5")) == 0
    assert db.scale_quantity(10, Decimal("1")) == 10


def _signal():
    from tests.test_live_entry_bridge import signal

    return signal("LONG", entry="449.85", stop="444.00", quantity=63, risk="370")


def test_reduced_size_halves_quantity_and_risk_budget_on_both_order_types():
    from tests.test_live_entry_bridge import controls

    sig = _signal()
    full = bridge._order_request(sig, controls(order_type="MARKET"), Decimal("0.05"))
    half = bridge._order_request(sig, controls(order_type="MARKET"), Decimal("0.05"), Decimal("0.5"))
    assert (full.quantity, half.quantity) == (63, 31)
    lim_full = bridge._order_request(sig, controls(order_type="LIMIT"), Decimal("0.05"))
    lim_half = bridge._order_request(sig, controls(order_type="LIMIT"), Decimal("0.05"), Decimal("0.5"))
    assert 0 < lim_half.quantity <= lim_full.quantity // 2 + 1
    with pytest.raises(ValueError):
        bridge._order_request(_signal_qty(1), controls(order_type="MARKET"), Decimal("0.05"), Decimal("0.5"))


def _signal_qty(q: int):
    from tests.test_live_entry_bridge import signal

    return signal("LONG", entry="449.85", stop="444.00", quantity=q, risk="5")


@pytest.mark.asyncio
async def test_the_gate_refuses_when_halted_and_when_the_record_cannot_be_read(monkeypatch: pytest.MonkeyPatch):
    async def halted(_session, _controls, today=None):
        return evaluate(days(*([-1000] * 11)), CAP, date(2027, 1, 20), START)

    monkeypatch.setattr(db, "current_state", halted)
    check = await live_risk._drawdown_breaker_check(None, SimpleNamespace(account_capital=100000))
    assert not check.passed and "10%" in check.detail and check.data["level"] == HALTED

    async def broken(_session, _controls, today=None):
        raise RuntimeError("database down")

    monkeypatch.setattr(db, "current_state", broken)
    check = await live_risk._drawdown_breaker_check(None, SimpleNamespace(account_capital=100000))
    assert not check.passed and "could not be read" in check.detail

    async def fine(_session, _controls, today=None):
        return evaluate({}, CAP, MON, START)

    monkeypatch.setattr(db, "current_state", fine)
    assert (await live_risk._drawdown_breaker_check(None, SimpleNamespace(account_capital=100000))).passed


@pytest.mark.asyncio
async def test_the_bridge_sends_half_size_when_reduced_and_nothing_when_halted(monkeypatch: pytest.MonkeyPatch):
    from tests.test_live_entry_bridge import FakeRedis, FakeSession, controls, readiness, settings

    state = SimpleNamespace(submitted=None)

    async def fake_controls(_s):
        return controls(approval="AUTOMATIC", order_type="MARKET")

    async def no(_s, _i):
        return False

    async def ready(_s, _t):
        return readiness()

    class Adapter:
        name = "UPSTOX"

        async def describe(self, _order):
            return SimpleNamespace(resolved=True, detail="")

    async def adapter(_s, _t):
        return Adapter()

    async def submit(_s, _t, _a, _r, *, approval_mode, request, paper_signal_id, candidate_risk, cost_risk):
        state.submitted = SimpleNamespace(request=request, candidate_risk=candidate_risk)
        return SimpleNamespace(authorized=True, reason="ok"), SimpleNamespace(status="SENT")

    async def protect(*_a):
        return SimpleNamespace(protected=True, detail="", quantity=31, step="stopped")

    async def tick(_s, _t):
        return Decimal("0.05")

    async def quiet(*_a, **_k):
        return None

    for name, value in {
        "_controls": fake_controls,
        "_already_handled": no,
        "inspect_live_readiness": ready,
        "live_order_adapter": adapter,
        "submit_live_order": submit,
        "protect_after_fill": protect,
        "instrument_tick_size": tick,
        "_announce_automatic": quiet,
        "_announce_refusal": quiet,
    }.items():
        monkeypatch.setattr(bridge, name, value)

    async def reduced(_session, _controls, today=None):
        return evaluate(days(7000, -6000), CAP, date(2027, 1, 2), START)

    monkeypatch.setattr(db, "current_state", reduced)
    out = await bridge.offer_live_entry(FakeSession(), settings(), FakeRedis(), _signal())
    assert out.acted and state.submitted.request.quantity == 31
    assert state.submitted.candidate_risk == Decimal("185.0")

    state.submitted = None

    async def halted(_session, _controls, today=None):
        return evaluate(days(*([-1000] * 11)), CAP, date(2027, 1, 20), START)

    monkeypatch.setattr(db, "current_state", halted)
    out = await bridge.offer_live_entry(FakeSession(), settings(), FakeRedis(), _signal())
    assert not out.acted and out.step == "breaker" and state.submitted is None


@pytest.mark.asyncio
async def test_status_and_reset_against_the_database():
    """With no live trades the desk is inside its limits; a reset moves the baseline and is audited."""
    from sqlalchemy import delete, select

    from app.api.routes import safety
    from app.db.models import ApplicationSetting, AuditLog
    from app.db.session import SessionLocal
    from app.services.trade_counter import current_session_date

    async with SessionLocal() as session:
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == db.SETTING_KEY))
        await session.commit()
        status = await safety._breaker_response(session)
        assert status.level == OK and not status.blocks_entries
        assert status.baseline_date == db.BREAKER_START.isoformat()

        out = await safety.drawdown_breaker_reset(
            safety.DrawdownBreakerReset(reason="capital raised to 1 lakh for 2027"),
            session,
            SimpleNamespace(id=None),
        )
        assert out.last_reset_reason == "capital raised to 1 lakh for 2027"
        # The reset counts from today, which on 4 Dec 2026 is BREAKER_START itself.
        assert out.baseline_date == current_session_date().isoformat()
        logged = await session.scalar(
            select(AuditLog).where(AuditLog.event_type == "drawdown_breaker.reset").order_by(AuditLog.created_at.desc())
        )
        assert logged is not None and logged.metadata_json["previous_baseline_date"] == db.BREAKER_START.isoformat()
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == db.SETTING_KEY))
        await session.commit()


def test_reset_requires_a_reason():
    from pydantic import ValidationError

    from app.api.routes import safety

    with pytest.raises(ValidationError):
        safety.DrawdownBreakerReset(reason="ok")
