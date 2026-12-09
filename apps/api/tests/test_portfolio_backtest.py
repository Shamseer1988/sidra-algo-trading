"""Monthly portfolio > Backtest: request checks, result shaping, the queue and the routes.

The simulation itself is the 19-year study's and runs only on the research VM,
against the bhavcopy lake; these tests drive everything around it with fakes.
"""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.routes import portfolio as portfolio_routes
from app.services import portfolio_backtest as pbt
from app.services import research_jobs


def _request(**extra) -> pbt.BacktestRequest:
    return pbt.BacktestRequest(
        **{"variant": "V3_SHARPE_MOM20", "start_date": date(2015, 1, 1), "end_date": date(2020, 1, 1), **extra}
    )


def _raw(months=("2015-01-30", "2015-02-27", "2015-03-31"), rets=(0.10, -0.20, 0.05), excess=(0.05, -0.10, 0.0)):
    return {
        "months": len(months),
        "total_contributed_rs": 100000.0,
        "final_nav_rs": 92400.0,
        "total_fees_rs": 1200.0,
        "total_tax_rs": 0.0,
        "portfolio": {"cagr_pct": 12.0, "max_dd_pct": 20.0, "sharpe": 0.9},
        "nifty50": {"cagr_pct": 9.0, "max_dd_pct": 10.0},
        "excess_cagr_pct": 3.0,
        "_monthly_dates": list(months),
        "_monthly_rets": list(rets),
        "_excess_rets": list(excess),
    }


def test_every_desk_rule_maps_to_the_study_rule_that_validated_it():
    assert pbt.STUDY_NAMES == {
        "V1_MOM20": "P1_MOM20_BASE",
        "V2_MOMLV20": "P2_MOMLV20_BASE",
        "V3_SHARPE_MOM20": "P3_SHARPE_MOM_SECCAP20",
        "V4_COMPACT_MOMLV12": "P7_COMPACT_MOMLV12",
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"variant": "P4_DUAL_SHARPE_MOM20"},
        {"start_date": date(2009, 12, 31)},
        {"start_date": date(2019, 6, 1)},  # under a year
        {"initial_capital": 5_000},
        {"monthly_sip": -1},
    ],
)
def test_a_bad_request_is_refused(extra):
    with pytest.raises(ValidationError):
        _request(**extra)


def test_the_curve_compounds_months_and_measures_drawdown_on_the_index():
    points = pbt.curve(["2015-01-30", "2015-02-27", "2015-03-31"], [0.10, -0.20, 0.05], [0.05, -0.10, 0.0], 100000, 0)
    assert [p["month"] for p in points] == ["2015-01", "2015-02", "2015-03"]
    assert [p["nav_index"] for p in points] == [110.0, 88.0, 92.4]
    # NIFTY's month is the rule's minus its excess: +5%, -10%, +5%.
    assert [p["benchmark_index"] for p in points] == [105.0, 94.5, 99.225]
    assert points[1]["drawdown_pct"] == -20.0
    assert points[2]["drawdown_pct"] == -16.0
    assert points[-1]["value"] == 92400.0 and points[-1]["contributed"] == 100000


def test_a_sip_buys_units_from_the_second_month_without_moving_the_index():
    points = pbt.curve(["2015-01-30", "2015-02-27"], [0.0, 0.0], [0.0, 0.0], 100000, 10000)
    assert [p["contributed"] for p in points] == [100000, 110000]
    assert [p["value"] for p in points] == [100000.0, 110000.0]
    assert [p["nav_index"] for p in points] == [100.0, 100.0]


def test_years_compound_their_months_against_nifty():
    rows = pbt.yearly(["2015-11-30", "2015-12-31", "2016-01-29"], [0.10, 0.10, -0.05], [0.10, 0.0, 0.0])
    assert rows[0] == {"year": 2015, "months": 2, "return_pct": 21.0, "nifty_pct": 10.0, "excess_pct": 11.0}
    assert rows[1]["year"] == 2016 and rows[1]["return_pct"] == -5.0 and rows[1]["excess_pct"] == 0.0


def test_the_summary_carries_the_study_figures_and_the_caveat():
    out = pbt.summarise(_raw(), _request())
    assert out["variant"] == "V3_SHARPE_MOM20" and out["study_name"] == "P3_SHARPE_MOM_SECCAP20"
    assert out["portfolio"]["cagr_pct"] == 12.0 and out["nifty"]["cagr_pct"] == 9.0
    assert out["first_month"] == "2015-01" and out["last_month"] == "2015-03"
    assert len(out["curve"]) == 3 and out["years"][0]["year"] == 2015
    assert "not new evidence" in out["note"]


def test_a_simulation_without_months_is_an_error_not_an_empty_success():
    with pytest.raises(pbt.PortfolioBacktestError):
        pbt.summarise(_raw(months=(), rets=(), excess=()), _request())


async def test_the_job_reports_bad_input_as_input_error(monkeypatch):
    from app.services.research_runs import HANDLERS, ResearchInputError

    assert HANDLERS[pbt.BACKTEST_JOB] is pbt.backtest_job
    with pytest.raises(ResearchInputError):
        await pbt.backtest_job(AsyncMock(), {"variant": "NOPE", "end_date": "2020-01-01"}, None, None)
    monkeypatch.setattr(pbt, "run", lambda request: pbt.summarise(_raw(), request))
    out = await pbt.backtest_job(AsyncMock(), _request().model_dump(mode="json"), None, None)
    assert out["detail"].startswith("V3_SHARPE_MOM20: CAGR 12.0% vs NIFTY 9.0%")
    assert out["run"]["variant"] == "V3_SHARPE_MOM20"


async def test_a_second_run_is_refused_while_one_is_queued(monkeypatch):
    session = AsyncMock()
    session.scalar = AsyncMock(return_value="busy-id")
    with pytest.raises(pbt.PortfolioBacktestError):
        await pbt.enqueue(session, None, _request())
    session.scalar = AsyncMock(return_value=None)
    queued = AsyncMock(return_value="job")
    monkeypatch.setattr(research_jobs, "enqueue", queued)
    assert await pbt.enqueue(session, "u1", _request()) == "job"
    assert queued.call_args.args[1] == pbt.BACKTEST_JOB
    assert queued.call_args.kwargs["timeout_seconds"] == pbt.TIMEOUT_SECONDS


def test_a_finished_run_shows_its_result_and_a_failed_one_its_reason():
    done = SimpleNamespace(
        id="1",
        status=research_jobs.SUCCEEDED,
        created_at=None,
        finished_at=None,
        payload={"variant": "V3_SHARPE_MOM20"},
        result={"detail": "ok", "run": {"variant": "V3_SHARPE_MOM20"}},
        failure_detail=None,
    )
    assert pbt.view(done, True)["result"] == {"variant": "V3_SHARPE_MOM20"}
    failed = SimpleNamespace(**{**done.__dict__, "status": research_jobs.FAILED, "failure_detail": "no lake"})
    shown = pbt.view(failed, True)
    assert shown["status"] == "failed" and shown["detail"] == "no lake" and shown["result"] is None
    queued = SimpleNamespace(**{**done.__dict__, "status": research_jobs.QUEUED})
    assert "after 3:40 PM" in pbt.view(queued, False)["detail"]


async def test_the_route_queues_with_an_audit_entry_and_refuses_bad_input(monkeypatch):
    session = AsyncMock()
    added = []
    session.add = added.append
    monkeypatch.setattr(portfolio_routes, "_research_gate_open", AsyncMock(return_value=True))
    monkeypatch.setattr(pbt, "recent", AsyncMock(return_value=[]))
    queued = AsyncMock()
    monkeypatch.setattr(pbt, "enqueue", queued)
    user = SimpleNamespace(id="u1")
    with pytest.raises(HTTPException) as refused:
        await portfolio_routes.queue_portfolio_backtest({"variant": "NOPE"}, session, None, user)
    assert refused.value.status_code == 422
    out = await portfolio_routes.queue_portfolio_backtest(
        {"variant": "V3_SHARPE_MOM20", "start_date": "2015-01-01", "initial_capital": 100000, "monthly_sip": 100000},
        session,
        None,
        user,
    )
    assert queued.await_count == 1
    assert added[0].event_type == "portfolio.backtest_queued"
    assert [v["id"] for v in out["variants"]] == list(pbt.STUDY_NAMES)
    monkeypatch.setattr(pbt, "enqueue", AsyncMock(side_effect=pbt.PortfolioBacktestError("busy")))
    with pytest.raises(HTTPException) as busy:
        await portfolio_routes.queue_portfolio_backtest({"variant": "V3_SHARPE_MOM20"}, session, None, user)
    assert busy.value.status_code == 409
