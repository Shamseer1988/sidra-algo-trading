"""The demotion rule: -6R in the first 10 live trades, or mean + 2SE below 0R from 20 trades."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import delete, select

from app.db.models import ApplicationSetting, AuditLog
from app.db.session import SessionLocal
from app.services import demotion_rule as dr
from app.services.strategy_registry import STRATEGIES_KEY, StrategyConfiguration


def test_a_young_strategy_inside_the_fuse_stays_live():
    v = dr.judge([-1.0, -1.0, 0.5, -1.0])
    assert not v.demote and v.trades == 4 and "full test starts at 20" in v.reason


def test_the_early_fuse_trips_at_minus_six_in_the_first_ten():
    v = dr.judge([-1.0] * 6)
    assert v.demote and "Early fuse" in v.reason
    assert not dr.judge([-1.0] * 5 + [0.0]).demote


def test_the_fuse_looks_only_at_the_first_ten():
    # +2R over the first ten, then -7R: the fuse is not what judges this
    rs = [1.0, 1.0] + [0.0] * 8 + [-1.0] * 7
    v = dr.judge(rs)
    assert not v.demote  # 17 trades: the full test has not started


def test_from_twenty_trades_mean_plus_two_se_below_zero_demotes():
    losing = [-1.0, 0.5] * 10 + [-1.0] * 4  # 24 trades, mean -0.33R, steady
    v = dr.judge(losing)
    assert v.trades == 24 and v.upper_r < 0 and v.demote


def test_a_noisy_breakeven_record_is_not_demoted():
    rs = [2.0, -1.0, -1.0] * 8  # mean 0, wide spread
    v = dr.judge(rs)
    assert not v.demote and v.upper_r > 0


# ---------------------------------------------------------------- against Postgres


def _config(strategy_id: str, strategy_type: str, live: bool) -> dict:
    return StrategyConfiguration(
        id=strategy_id, name=f"Test {strategy_id}", strategy_type=strategy_type, enabled=True, live_orders=live
    ).model_dump()


@pytest.fixture
async def stored():
    async with SessionLocal() as session:
        before = await session.get(ApplicationSetting, STRATEGIES_KEY)
        saved = None if before is None else before.value
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == dr.STATE_KEY))
        await session.commit()
    yield
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, STRATEGIES_KEY)
        if saved is None and row is not None:
            await session.delete(row)
        elif row is not None:
            row.value = saved
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == dr.STATE_KEY))
        await session.commit()


@pytest.mark.asyncio
async def test_a_failing_live_strategy_is_moved_to_paper_and_logged(monkeypatch, stored):
    types = ("vwap-pullback-v1", "ema-momentum-v1")
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, STRATEGIES_KEY)
        value = [_config("a", types[0], True), _config("b", types[1], True)]
        if row is None:
            session.add(ApplicationSetting(key=STRATEGIES_KEY, value=value))
        else:
            row.value = value
        await session.commit()

    async def fake_trades(_session, _since, _today):
        day = date(2026, 12, 10)
        stamp = datetime(2026, 12, 10, 6, tzinfo=UTC)
        return {
            types[0]: [(day, stamp, -1.0)] * 6,  # the fuse
            types[1]: [(day, stamp, 0.5)] * 3,
            "rs-pullback-v1": [(day, stamp, -1.0)] * 9,  # not live: not judged
        }

    monkeypatch.setattr(dr, "live_r_by_family", fake_trades)
    async with SessionLocal() as session:
        results = await dr.run(session, date(2026, 12, 11))
        assert {r["strategy_type"]: r["demote"] for r in results} == {types[0]: True, types[1]: False}
        stored_now = {
            item["strategy_type"]: item for item in (await session.get(ApplicationSetting, STRATEGIES_KEY)).value
        }
        assert stored_now[types[0]]["live_orders"] is False and stored_now[types[0]]["enabled"] is True
        assert stored_now[types[1]]["live_orders"] is True
        logged = await session.scalar(
            select(AuditLog).where(AuditLog.event_type == "strategy.auto_demoted").order_by(AuditLog.created_at.desc())
        )
        assert logged is not None and logged.metadata_json["strategy_type"] == types[0]
        assert (await dr.state(session))["last"][types[1]]["trades"] == 3


@pytest.mark.asyncio
async def test_trades_before_the_strategy_was_made_live_again_are_not_counted(monkeypatch, stored):
    kind = "vwap-pullback-v1"
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, STRATEGIES_KEY)
        value = [_config("a", kind, True)]
        if row is None:
            session.add(ApplicationSetting(key=STRATEGIES_KEY, value=value))
        else:
            row.value = value
        await dr.restart_count(session, kind, date(2026, 12, 15))
        await session.commit()

    async def fake_trades(_session, _since, _today):
        stamp = datetime(2026, 12, 10, 6, tzinfo=UTC)
        return {kind: [(date(2026, 12, 10), stamp, -1.0)] * 8 + [(date(2026, 12, 16), stamp, 0.2)]}

    monkeypatch.setattr(dr, "live_r_by_family", fake_trades)
    async with SessionLocal() as session:
        results = await dr.run(session, date(2026, 12, 17))
        assert results[0]["demote"] is False and results[0]["trades"] == 1


def test_the_rule_never_counts_before_it_existed():
    assert dr.since_for({"since": {"x": "2026-11-01"}}, "x") == dr.RULE_START
    assert dr.since_for({}, "x") == dr.RULE_START
    assert dr.since_for({"since": {"x": "2027-01-05"}}, "x") == date(2027, 1, 5)
