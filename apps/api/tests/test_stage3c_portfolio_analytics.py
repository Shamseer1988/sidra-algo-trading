"""Stage 3C: portfolio analytics (curve, holding period, sectors) and the sleeve planner."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.api.routes import portfolio as portfolio_routes
from app.services import portfolio_analytics as pa


def test_growth_curve_is_unitised_so_contributions_do_not_hide_a_drawdown() -> None:
    points = [
        pa.MonthPoint(date(2026, 1, 1), 100_000, 100_000, 100_000),
        # Lost 10% before the next contribution: raw value still rises (90k + 100k = 190k).
        pa.MonthPoint(date(2026, 2, 1), 100_000, 190_000, 200_000),
        # Gained 10% on 190k = 209k, plus 100k.
        pa.MonthPoint(date(2026, 3, 1), 100_000, 309_000, 300_000),
    ]
    curve = pa.growth_curve(points)
    assert [row["nav_index"] for row in curve] == [100.0, 90.0, 99.0]
    assert [row["benchmark_index"] for row in curve] == [100.0, 100.0, 100.0]
    assert curve[1]["drawdown_pct"] == -10.0
    assert curve[2]["drawdown_pct"] == -1.0
    assert curve[2]["contributed"] == 300_000
    assert pa.max_drawdown_pct(curve) == -10.0
    assert pa.max_drawdown_pct([]) is None


def test_holding_period_tags_short_and_long_term() -> None:
    short = pa.holding_period(date(2026, 1, 1), date(2026, 12, 8))
    assert short["term"] == "STCG"
    assert short["days_to_ltcg"] == 366 - short["days_held"]
    # 365 days is still short-term; the 366th day is long-term.
    assert pa.holding_period(date(2025, 1, 1), date(2026, 1, 1))["term"] == "STCG"
    long = pa.holding_period(date(2025, 1, 1), date(2026, 1, 2))
    assert long == {"days_held": 366, "term": "LTCG", "days_to_ltcg": 0}


def test_live_holdings_weights_and_sector_allocation() -> None:
    lots = [
        {"token": "T1", "symbol": "HDFCBANK", "quantity": 10, "buy_date": "2026-01-02", "price": "1000"},
        {"token": "T2", "symbol": "ZZZUNMAPPED", "quantity": 5, "buy_date": "2025-01-02", "price": "200"},
        {"token": "T3", "symbol": "NOPRICE", "quantity": 1, "buy_date": "2026-11-02", "price": "50"},
    ]
    rows = pa.live_holdings(lots, {"T1": 1100.0, "T2": 300.0, "T3": None}, date(2026, 12, 8))
    total = pa.with_weights(rows, cash=6_500.0)
    assert total == 11_000 + 1_500 + 6_500
    hdfc, other, noprice = rows
    assert hdfc["pnl"] == 1_000 and hdfc["pnl_pct"] == 10.0 and hdfc["term"] == "STCG"
    assert hdfc["sector"] == "BANK"
    assert other["term"] == "LTCG" and other["sector"] == pa.UNMAPPED_GROUP
    assert noprice["value"] is None and noprice["weight_pct"] is None
    sectors = pa.sector_allocation(rows, 6_500.0)
    assert [s["sector"] for s in sectors] == ["BANK", pa.UNMAPPED_GROUP, "Cash"]
    assert round(sum(s["weight_pct"] for s in sectors), 1) == 100.0


def test_a_share_bought_after_its_last_close_is_valued_at_its_buying_price() -> None:
    """23 Dec 2026: bought at 88.97, valued at the 22 Dec close of 84.37, shown as a 5% loss."""
    lots = [{"token": "T1", "symbol": "MAHABANK", "quantity": 2, "buy_date": "2026-12-23", "price": "88.97"}]
    bought = date(2026, 12, 23)

    (row,) = pa.live_holdings(lots, {"T1": 84.37}, bought, {"T1": date(2026, 12, 22)})
    assert row["at_cost"] is True and row["value"] == 177.94
    assert row["pnl"] == 0 and row["pnl_pct"] == 0

    # The buying day's own close is a real price for it, gain or loss.
    (row,) = pa.live_holdings(lots, {"T1": 87.0}, bought, {"T1": bought})
    assert row["at_cost"] is False and row["value"] == 174.0 and row["pnl"] == -3.94

    # No candle at all stays unknown; it is not passed off as a price.
    (row,) = pa.live_holdings(lots, {"T1": None}, bought, {})
    assert row["at_cost"] is False and row["value"] is None


@pytest.mark.parametrize(
    ("closed_on", "gain", "as_of"),
    [(date(2026, 12, 22), -0.63, "2026-12-22"), (date(2026, 12, 23), -5.23, "2026-12-23")],
)
async def test_the_live_gain_uses_only_closes_from_the_buying_day_on(
    monkeypatch: pytest.MonkeyPatch, closed_on: date, gain: float, as_of: str
) -> None:
    from app.services import portfolio_live as pl
    from app.services import swing_data

    book = {
        "started_on": "2026-12-23",
        "contributed": "100000",
        "cash": "98910.40",
        "lots": [
            {"token": "NEW", "symbol": "MAHABANK", "quantity": 1, "buy_date": "2026-12-23", "price": "88.97"},
            {"token": "OLD", "symbol": "HDFCBANK", "quantity": 1, "buy_date": "2026-11-10", "price": "1000"},
        ],
    }
    bars = {
        "NEW": [SimpleNamespace(session_date=closed_on, close=84.37)],
        "OLD": [SimpleNamespace(session_date=date(2026, 12, 22), close=1000)],
    }
    session = AsyncMock()
    session.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: []))
    settings = SimpleNamespace(variant="V3_SHARPE_MOM20", enabled=False, mode="MANUAL")
    monkeypatch.setattr(pl, "live_settings", AsyncMock(return_value=settings))
    monkeypatch.setattr(pl, "book", AsyncMock(return_value=book))
    monkeypatch.setattr(swing_data, "load_daily_many", AsyncMock(return_value=bars))
    monkeypatch.setattr(portfolio_routes, "_today", lambda: date(2026, 12, 23))

    out = await portfolio_routes.live_analytics(session, None)
    assert out["book"]["gain"] == gain
    assert out["book"]["prices_as_of"] == as_of

    # Every share still at its buying price: no close is claimed.
    book["lots"] = book["lots"][:1]
    if closed_on < date(2026, 12, 23):
        out = await portfolio_routes.live_analytics(session, None)
        assert out["book"]["prices_as_of"] is None


def test_sleeve_plan_validation_and_presets() -> None:
    default = pa.SleevePlan()
    assert default.preset() == "V3_100" and default.rebalance_day == 1
    split = pa.SleevePlan(sleeves=pa.PRESETS["V3_60_V2_40"], rebalance_day=5)
    assert split.preset() == "V3_60_V2_40"
    for bad in (
        {"sleeves": [{"variant": "V3_SHARPE_MOM20", "weight": 90}]},
        {"sleeves": [{"variant": "NOPE", "weight": 100}]},
        {"sleeves": [{"variant": "V2_MOMLV20", "weight": 50}, {"variant": "V2_MOMLV20", "weight": 50}]},
        {"sleeves": pa.PRESETS["V3_100"], "rebalance_day": 29},
        {"sleeves": []},
    ):
        with pytest.raises(ValueError):
            pa.SleevePlan(**bad)


def test_blend_targets_splits_each_sleeve_equally_and_adds_overlaps() -> None:
    plan = pa.SleevePlan(sleeves=pa.PRESETS["V3_60_V2_40"])
    targets = pa.blend_targets(plan, {"V3_SHARPE_MOM20": ["A", "B", "C"], "V2_MOMLV20": ["C", "D"]})
    by_symbol = {row["symbol"]: row for row in targets}
    assert by_symbol["C"]["weight_pct"] == 40.0  # 20 from V3 + 20 from V2
    assert by_symbol["A"]["weight_pct"] == 20.0
    assert by_symbol["D"]["weight_pct"] == 20.0
    assert targets[0]["symbol"] == "C"
    assert round(sum(row["weight_pct"] for row in targets), 6) == 100.0


async def test_sleeves_route_reports_planner_only_and_rejects_bad_splits(monkeypatch: pytest.MonkeyPatch) -> None:
    session = AsyncMock()
    session.get = AsyncMock(return_value=None)
    session.add = lambda *_: None
    monkeypatch.setattr(
        portfolio_routes.pr,
        "preview",
        AsyncMock(return_value={"as_of": "2026-12-07", "variants": {"V3_SHARPE_MOM20": [{"symbol": "A"}]}}),
    )
    from app.services import portfolio_live as pl

    monkeypatch.setattr(pl, "live_settings", AsyncMock(return_value=SimpleNamespace(variant="V3_SHARPE_MOM20", plan_from_day=1)))
    out = await portfolio_routes.get_sleeves(session, SimpleNamespace(upstox_nifty_benchmark_key="NIFTY"), None)
    assert out["preset"] == "V3_100"
    assert out["applies_to_live"] is False
    assert out["targets"] == [{"symbol": "A", "weight_pct": 100.0, "sleeves": ["V3_SHARPE_MOM20"]}]

    monkeypatch.setattr(portfolio_routes, "record_revision", AsyncMock())
    user = SimpleNamespace(id="u1")
    with pytest.raises(HTTPException) as refused:
        await portfolio_routes.save_sleeves(
            portfolio_routes.SleevePlanRequest(
                sleeves=[{"variant": "V3_SHARPE_MOM20", "weight": 70}], reason="testing the planner"
            ),
            session,
            user,
        )
    assert refused.value.status_code == 422
    saved = await portfolio_routes.save_sleeves(
        portfolio_routes.SleevePlanRequest(
            sleeves=pa.PRESETS["V3_60_V2_40"], rebalance_day=3, reason="testing the planner"
        ),
        session,
        user,
    )
    assert saved["preset"] == "V3_60_V2_40" and saved["rebalance_day"] == 3
    session.commit.assert_awaited()
