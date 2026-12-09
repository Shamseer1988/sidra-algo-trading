"""Swing desk Phase 3: the paper desk, run evening by evening against the database.

The claim that matters most: on the same candles, the paper desk makes exactly
the trades the backtest makes -- same days, same prices, same reasons, same net
rupees. A paper desk that disagreed with its own backtest would make the
backtest worthless as evidence for it.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from app import swing_worker
from app.db.models import ApplicationSetting, MarketCandle, SwingPaperPosition
from app.db.session import SessionLocal
from app.services.market_calculations import CompletedCandle
from app.services.swing_backtest import CostModel, SwingRules, run_backtest
from app.services.swing_data import MARKET_TIMEZONE
from app.services.swing_paper import (
    CANCELLED,
    CLOSED,
    OPEN,
    PLANNED,
    PROGRESS_KEY,
    day_is_complete,
    days_to_process,
    results_due,
    run_evening,
    summary_message,
)
from app.services.swing_strategies import SwingSetup
from app.swing_worker import last_final_day, market_quiet

START = date(2031, 6, 2)


def day(n: int) -> date:
    return START + timedelta(days=n)


def candle(token: str, n: int, o, h, l, c) -> CompletedCandle:  # noqa: E741
    d = day(n)
    return CompletedCandle(
        instrument_token=token,
        timeframe_seconds=86_400,
        opened_at=datetime.combine(d, time(9, 15), tzinfo=MARKET_TIMEZONE),
        closed_at=datetime.combine(d, time(15, 30), tzinfo=MARKET_TIMEZONE),
        open=Decimal(str(o)),
        high=Decimal(str(h)),
        low=Decimal(str(l)),
        close=Decimal(str(c)),
        volume=1000,
        tick_count=1,
    )


def series_for(token: str, days: int, overrides: dict[int, tuple]) -> list[CompletedCandle]:
    bars = [candle(token, n, 100, 100.5, 99.5, 100) for n in range(days)]
    for n, ohlc in overrides.items():
        bars[n] = candle(token, n, *ohlc)
    return bars


def stub(fires: dict[str, list[int]]):
    """Fires for a token on the given evenings: buy-stop 101, stop 96, target 111."""

    def fn(series, _bench, i):
        token = series.bars[i].instrument_token
        if series.bars[i].session_date not in {day(n) for n in fires.get(token, [])}:
            return None
        return SwingSetup(
            "stub", series.bars[i].session_date, Decimal("101"), Decimal("96"), Decimal("111"), 1.0, 12, "low10"
        )

    return fn


RULES = SwingRules(regime_sma=2, strategies=("stub",))
INDEX = [candle("NIFTY", n, 100 + n, 101 + n, 99 + n, 100 + n) for n in range(60)]


@pytest.fixture(autouse=True)
async def clean():
    async def wipe():
        async with SessionLocal() as session:
            await session.execute(delete(SwingPaperPosition))
            await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == PROGRESS_KEY))
            await session.commit()

    await wipe()
    yield
    await wipe()


async def paper_run(universe, strategy, *, days: int, events=(), costs=None, start: int = 0, new_entries: bool = True):
    """The desk, one evening at a time, each seeing only candles up to that evening."""
    for n in range(start, days):
        seen = {token: [bar for bar in bars if bar.session_date <= day(n)] for token, bars in universe.items()}
        index = [bar for bar in INDEX if bar.session_date <= day(n)]
        async with SessionLocal() as session:
            await run_evening(
                session,
                day(n),
                universe=seen,
                benchmark=index,
                sectors={token: token for token in universe},
                symbols={token: token for token in universe},
                events=events,
                rules=RULES,
                costs=costs or CostModel(),
                strategies={"stub": strategy},
                new_entries=new_entries,
            )
            await session.commit()
    async with SessionLocal() as session:
        return list((await session.scalars(select(SwingPaperPosition))).all())


# --- the paper desk agrees with the backtest --------------------------------------


async def test_the_paper_desk_makes_exactly_the_backtests_trades():
    universe = {
        # Fills day 6, half at 2R on day 8, then the 10-session low trail.
        "A": series_for(
            "A",
            40,
            {
                6: (100, 102, 99.5, 101.5),
                8: (102, 111.5, 101.5, 110),
                **{n: (110, 110.5, 109.5, 110) for n in range(9, 20)},
                # The target is touched again: a desk that forgot the half is
                # already sold would sell another half here.
                10: (110, 112, 109.5, 110),
                20: (109, 109.5, 104, 105),
            },
        ),
        # Fills day 6, gaps through the stop on day 9.
        "B": series_for("B", 40, {6: (100, 102, 99.5, 101.5), 9: (90, 91, 89, 90)}),
        # Plan on day 5 lapses; a second plan on day 12 gaps over the trigger.
        "C": series_for("C", 40, {13: (104, 105, 103, 104)}),
    }
    strategy = stub({"A": [5], "B": [5], "C": [5, 12]})

    backtest = run_backtest(
        universe, {t: t for t in universe}, INDEX[:40], rules=RULES, costs=CostModel(), strategies={"stub": strategy}
    )
    rows = await paper_run(universe, strategy, days=40)

    closed = sorted((row for row in rows if row.status == CLOSED), key=lambda row: row.instrument_token)
    expected = sorted((t for t in backtest.trades if t.exit_reason != "open at end"), key=lambda t: t.token)
    # A took half at 2R and reached its 12-session limit; B was stopped through a gap.
    assert [t.exit_reason for t in expected] == ["time", "stop"]
    assert expected[0].partial_done
    assert [
        (r.instrument_token, r.entry_date, r.entry_price, r.exit_date, r.exit_reason, r.net_pnl) for r in closed
    ] == [
        (t.token, t.entry_date, t.entry_price, t.exit_date, t.exit_reason, t.net_pnl.quantize(Decimal("0.01")))
        for t in expected
    ]
    lapsed = sorted(row.exit_reason for row in rows if row.status == CANCELLED)
    assert lapsed == sorted(["not triggered", "gapped above trigger"])
    assert backtest.skipped["not triggered"] == 1 and backtest.skipped["gapped above trigger"] == 1


async def test_the_partial_exit_records_the_price_it_actually_sold_at():
    universe = {"A": series_for("A", 30, {6: (100, 102, 99.5, 101.5), 8: (113, 114, 112, 113), 9: (90, 91, 89, 90)})}
    [row] = await paper_run(universe, stub({"A": [5]}), days=30)
    assert row.partial_exit_price == Decimal("113")  # gapped above the 111 target: sold at the open


# --- each evening once -----------------------------------------------------------------


async def test_running_the_same_evening_twice_changes_nothing():
    universe = {"A": series_for("A", 20, {6: (100, 102, 99.5, 101.5)})}
    strategy = stub({"A": [5]})
    await paper_run(universe, strategy, days=8)
    async with SessionLocal() as session:
        before = [
            (r.status, (r.snapshot or {}).get("state"))
            for r in (await session.scalars(select(SwingPaperPosition))).all()
        ]
    # The worker restarts and runs evening 7 again.
    async with SessionLocal() as session:
        seen = {"A": [b for b in universe["A"] if b.session_date <= day(7)]}
        await run_evening(
            session,
            day(7),
            universe=seen,
            benchmark=INDEX[:8],
            sectors={"A": "A"},
            symbols={"A": "A"},
            rules=RULES,
            strategies={"stub": strategy},
        )
        await session.commit()
        after = [
            (r.status, (r.snapshot or {}).get("state"))
            for r in (await session.scalars(select(SwingPaperPosition))).all()
        ]
    assert after == before


def test_a_first_run_starts_from_the_latest_day_not_the_whole_history():
    available = [day(n) for n in range(10)]
    assert days_to_process(available, None) == [day(9)]
    assert days_to_process(available, day(6)) == [day(7), day(8), day(9)]
    assert days_to_process(available, day(9)) == []


# --- results dates ---------------------------------------------------------------------


def results(token: str, n: int):
    return SimpleNamespace(event_type="RESULTS", ex_date=day(n), instrument_token=token)


def test_results_due_counts_calendar_days_ahead():
    assert results_due([results("A", 8)], day(5), 3) == {"A": f"results on {day(8).isoformat()}"}
    assert results_due([results("A", 9)], day(5), 3) == {}


async def test_no_plan_is_made_with_results_close_ahead():
    universe = {"A": series_for("A", 12, {})}
    rows = await paper_run(universe, stub({"A": [5]}), days=6, events=[results("A", 8)])
    assert rows == []


async def test_an_open_position_is_sold_at_the_next_open_before_results():
    universe = {"A": series_for("A", 20, {6: (100, 102, 99.5, 101.5)})}
    rows = await paper_run(universe, stub({"A": [5]}), days=12, events=[results("A", 11)])
    [row] = rows
    assert row.status == CLOSED and row.exit_reason == "results"
    assert row.exit_date == day(9)  # marked on evening 8 (results within 3 days), sold at the open of day 9


# --- the message, the worker's clock, and the boundary -------------------------------------


async def test_the_evening_message_says_paper_only_and_lists_the_plan():
    rows = await paper_run({"A": series_for("A", 8, {})}, stub({"A": [5]}), days=6)
    [row] = rows
    assert row.status == PLANNED
    from app.services.swing_paper import EveningReport

    text = summary_message(EveningReport(day=day(5), regime_ok=True, planned=[row]))
    assert "PAPER ONLY" in text and "No real order" in text
    assert "buy-stop 101" in text


@pytest.mark.parametrize(
    ("moment", "quiet"),
    [
        (datetime(2026, 11, 23, 10, 0, tzinfo=MARKET_TIMEZONE), True),
        (datetime(2026, 11, 23, 15, 45, tzinfo=MARKET_TIMEZONE), False),
        (datetime(2026, 11, 22, 11, 0, tzinfo=MARKET_TIMEZONE), False),
    ],
)
def test_the_worker_keeps_out_of_market_hours(moment, quiet):
    assert market_quiet(moment) is quiet


def test_todays_candle_is_trusted_only_after_six_in_the_evening():
    assert last_final_day(datetime(2026, 11, 23, 16, 0, tzinfo=MARKET_TIMEZONE)) == date(2026, 11, 22)
    assert last_final_day(datetime(2026, 11, 23, 18, 30, tzinfo=MARKET_TIMEZONE)) == date(2026, 11, 23)


@pytest.mark.parametrize("module", ["app/services/swing_paper.py", "app/swing_worker.py", "app/api/routes/swing.py"])
def test_the_paper_desk_has_no_path_to_an_order(module):
    source = (Path(__file__).resolve().parents[1] / module).read_text(encoding="utf-8")
    for forbidden in (
        "live_orders",
        "live_execution",
        "live_entry_bridge",
        "submit_live_order",
        "LiveOrderRequest",
        "upstox_orders",
    ):
        assert forbidden not in source, f"{module} mentions {forbidden}"


def test_status_values_match_the_database_constraint():
    assert {PLANNED, OPEN, CLOSED, CANCELLED} == {"PLANNED", "OPEN", "CLOSED", "CANCELLED"}


async def test_the_summary_shows_open_and_planned_positions_with_their_numbers():
    from app.api.routes.swing import summary

    universe = {"A": series_for("A", 12, {6: (100, 102, 99.5, 101.5)}), "B": series_for("B", 12, {})}
    await paper_run(universe, stub({"A": [5], "B": [9]}), days=10)
    async with SessionLocal() as session:
        for bar in universe["A"][:10]:
            session.add(
                MarketCandle(
                    instrument_token="A",
                    timeframe_seconds=86_400,
                    session_date=bar.session_date,
                    opened_at=bar.opened_at,
                    closed_at=bar.closed_at,
                    open=bar.open,
                    high=bar.high,
                    low=bar.low,
                    close=bar.close,
                    volume=bar.volume,
                    tick_count=1,
                )
            )
        await session.commit()
        try:
            result = await summary(None, session)
        finally:
            await session.execute(delete(MarketCandle).where(MarketCandle.instrument_token == "A"))
            await session.commit()
    assert result.paper_only is True
    assert result.strategies == ["swing-trend-pullback-v1"]
    assert "did not pass" in result.status_note.lower()
    [held] = result.open_positions
    assert held.symbol == "A" and held.entry_price == 101.0 and held.last_close == 100.0
    assert held.unrealised == pytest.approx(-1.0 * held.quantity)
    assert result.open_risk == pytest.approx((101 - 96) * held.quantity)
    assert [plan.symbol for plan in result.planned] == ["B"]
    assert result.planned[0].next_action == "Buy-stop at 101.0000 next session"


async def test_switched_off_the_desk_still_closes_what_it_holds_and_buys_nothing_new():
    """A switch never abandons a position: off cancels waiting plans, and manages the rest to its exit."""
    universe = {
        "A": series_for("A", 30, {6: (100, 102, 99.5, 101.5), 12: (90, 91, 89, 90)}),
        "B": series_for("B", 30, {}),
    }
    strategy = stub({"A": [5], "B": [8, 15]})
    await paper_run(universe, strategy, days=9)  # A bought on day 6; B planned on evening 8
    rows = await paper_run(universe, strategy, start=9, days=20, new_entries=False)
    by_symbol = {row.symbol: row for row in rows}
    assert by_symbol["A"].status == CLOSED and by_symbol["A"].exit_reason == "stop"
    assert by_symbol["A"].exit_date == day(12)
    assert by_symbol["B"].status == CANCELLED and by_symbol["B"].exit_reason == "desk switched off"
    assert len(rows) == 2  # B's setup on evening 15 made no new plan


def test_the_paper_desk_runs_trend_pullback_only_and_the_worker_says_so():
    """Base Breakout lost money in-sample and out; it does not run on paper."""
    from app.services.swing_paper import PAPER_STRATEGIES
    from app.services.swing_strategies import TREND_PULLBACK

    assert PAPER_STRATEGIES == (TREND_PULLBACK,)
    source = (Path(__file__).resolve().parents[1] / "app" / "swing_worker.py").read_text(encoding="utf-8")
    # The worker runs what the UI chose, read once per run; the default is PAPER_STRATEGIES.
    assert "strategies = await paper_strategies(session)" in source
    # ...and the limits from Settings > Swing trading, also read once per run.
    assert "rules = await swing_rules(session, strategies)" in source
    assert "rules=rules," in source


# --- an evening waits for its candles ------------------------------------------------

DAYS = [day(n) for n in range(6)]


def traded(full: int, short: int = 0) -> dict[str, set[date]]:
    """``full`` shares with every day; ``short`` more without the last one."""
    rows = {f"F{n}": set(DAYS) for n in range(full)}
    rows.update({f"S{n}": set(DAYS[:-1]) for n in range(short)})
    return rows


def test_the_index_and_a_few_shares_do_not_make_a_day():
    """25 Nov 2026: the scanner had stored 33 shares and the index; 167 were still to come."""
    assert not day_is_complete(DAYS[-1], DAYS, traded(33, 167))
    assert day_is_complete(DAYS[-1], DAYS, traded(200))
    # A few shares that never come (suspended, delisted) do not hold it up.
    assert day_is_complete(DAYS[-1], DAYS, traded(190, 10))
    assert not day_is_complete(DAYS[-1], DAYS, traded(189, 11))


def test_one_badly_filled_day_does_not_lower_the_bar_for_the_next():
    rows = {f"F{n}": set(DAYS) for n in range(33)}
    rows.update({f"S{n}": set(DAYS[:-2]) for n in range(167)})
    assert not day_is_complete(DAYS[-1], DAYS, rows)


def test_no_candles_at_all_is_never_a_complete_day():
    assert not day_is_complete(DAYS[-1], DAYS, {})
    assert not day_is_complete(DAYS[-1], DAYS, {"A": set()})


def test_a_held_share_is_waited_for_but_not_for_ever():
    rows = traded(199, 1)
    assert not day_is_complete(DAYS[-1], DAYS, rows, ["S0"])
    assert day_is_complete(DAYS[-1], DAYS, rows, ["F0"])
    # Once a later session exists, a share that still has no candle is not coming.
    assert day_is_complete(DAYS[-1], [*DAYS, day(6)], rows, ["S0"])


@pytest.fixture
def worker(monkeypatch):
    """``swing_worker.process`` on these candles instead of the database's."""
    bars: dict[str, list[CompletedCandle]] = {"NIFTY": INDEX[:6]}
    members = [SimpleNamespace(instrument_token=f"T{n}", industry=f"I{n}", symbol=f"T{n}") for n in range(20)]

    async def load(_session, token, *, from_date):  # noqa: ARG001
        return bars.get(token, [])

    async def load_many(_session, tokens, *, from_date):  # noqa: ARG001
        return {token: bars.get(token, []) for token in tokens}

    async def no_events(_session, tokens):
        return {token: [] for token in tokens}

    # The index through the adjusted loader, the shares raw (adjusted per evening).
    monkeypatch.setattr(swing_worker, "load_adjusted_daily", load)
    monkeypatch.setattr(swing_worker, "load_daily_many", load_many)
    monkeypatch.setattr(swing_worker, "confirmed_adjustments_many", no_events)
    monkeypatch.setattr(swing_worker, "nifty200", lambda: members)
    for member in members:
        bars[member.instrument_token] = series_for(member.instrument_token, 6, {})
    return bars


async def run_worker():
    now = datetime.combine(day(5), time(20, 0), tzinfo=MARKET_TIMEZONE)
    return await swing_worker.process(SimpleNamespace(upstox_nifty_benchmark_key="NIFTY"), now)


async def progress() -> str | None:
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, PROGRESS_KEY)
        return row.value["last_day"] if row else None


async def test_the_worker_leaves_an_incomplete_day_unmarked_and_runs_it_when_the_candles_come(worker):
    full = {token: list(bars) for token, bars in worker.items()}
    for n in range(10):
        worker[f"T{n}"] = worker[f"T{n}"][:-1]
    with pytest.raises(swing_worker.NotReady) as waiting:
        await run_worker()
    assert waiting.value.detail["candles"] == 10
    assert waiting.value.detail["expected"] == 20
    assert await progress() is None

    worker.update(full)
    reports = await run_worker()
    assert [report.day for report in reports] == [day(5)]
    assert await progress() == day(5).isoformat()


async def test_a_day_that_is_not_ready_stops_the_days_after_it(worker):
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=PROGRESS_KEY, value={"last_day": day(2).isoformat()}))
        await session.commit()
    # Day 4 is the hole; day 3 is ready, and so is day 5.
    for n in range(10):
        worker[f"T{n}"] = [bar for bar in worker[f"T{n}"] if bar.session_date != day(4)]
    with pytest.raises(swing_worker.NotReady) as waiting:
        await run_worker()
    assert [report.day for report in waiting.value.reports] == [day(3)]
    assert await progress() == day(3).isoformat()


async def test_without_a_token_nothing_counts_as_a_fetch(monkeypatch):
    from app.services import upstox_oauth

    async def none(_settings):
        return None

    monkeypatch.setattr(upstox_oauth, "load_access_token", none)
    logger = SimpleNamespace(warning=lambda *_a, **_k: None, info=lambda *_a, **_k: None)
    assert await swing_worker.refresh(SimpleNamespace(), logger, datetime.now(MARKET_TIMEZONE)) is False


# --- splits and bonuses -------------------------------------------------------------


def halved_after(token: str, days: int, ex: int, overrides: dict[int, tuple]) -> list[CompletedCandle]:
    """Raw candles of a share given a 1:1 bonus on day ``ex``: every price from then on halves."""
    bars = series_for(token, days, overrides)
    return [
        bar if n < ex else candle(token, n, bar.open / 2, bar.high / 2, bar.low / 2, bar.close / 2)
        for n, bar in enumerate(bars)
    ]


async def worker_like_run(raw, strategy, *, days: int):
    """As the swing worker runs it: raw candles, adjusted per evening for the splits known by then."""
    from app.services.swing_data import adjust_for_events, adjustments

    splits = {token: adjustments(bars, []) for token, bars in raw.items()}
    for n in range(days):
        known = {token: [e for e in found if e.ex_date <= day(n)] for token, found in splits.items()}
        seen = {
            token: adjust_for_events([bar for bar in bars if bar.session_date <= day(n)], known[token])
            for token, bars in raw.items()
        }
        async with SessionLocal() as session:
            await run_evening(
                session,
                day(n),
                universe=seen,
                benchmark=[bar for bar in INDEX if bar.session_date <= day(n)],
                sectors={token: token for token in raw},
                symbols={token: token for token in raw},
                rules=RULES,
                costs=CostModel(),
                strategies={"stub": strategy},
                adjustments=known,
            )
            await session.commit()
    async with SessionLocal() as session:
        return list((await session.scalars(select(SwingPaperPosition))).all())


async def test_a_bonus_while_held_is_restated_not_read_as_a_stop():
    # TECHM, 30 Nov 2026: bought, then a 1:1 bonus opened it at half the last close.
    raw = {"A": halved_after("A", 16, 10, {6: (100, 102, 99.5, 101.5)})}
    [row] = await worker_like_run(raw, stub({"A": [5]}), days=16)
    assert row.status == OPEN, row.exit_reason
    bought = (row.snapshot or {})["adjustments"][0]["quantity_before"]
    assert row.quantity == bought * 2
    assert row.entry_price == Decimal("50.5")  # 101 halved: the cost is unchanged
    assert row.initial_stop == Decimal("48") and row.stop_price == Decimal("48")
    assert row.target_price == Decimal("55.5")
    assert row.risk_amount == Decimal("5") * bought  # the rupees at risk did not change
    assert (row.snapshot or {})["state"]["remaining"] == row.quantity


async def test_a_bonus_between_the_plan_and_the_fill_restates_the_plan():
    # Planned on day 5 at a 101 buy-stop; the bonus is on day 6, the fill day.
    raw = {"A": halved_after("A", 10, 6, {6: (100, 102, 99.5, 101.5)})}
    [row] = await worker_like_run(raw, stub({"A": [5]}), days=8)
    assert row.status == OPEN
    assert row.entry_trigger == Decimal("50.5") and row.entry_price == Decimal("50.5")
    assert row.stop_price == Decimal("48")


def test_a_restatement_happens_once_and_only_after_the_purchase():
    from app.services.swing_paper import restate_for_split

    row = SwingPaperPosition(
        instrument_token="A",
        symbol="A",
        strategy_version="stub",
        status=OPEN,
        plan_date=day(5),
        entry_trigger=Decimal("101"),
        quantity=7,
        initial_stop=Decimal("96"),
        stop_price=Decimal("96"),
        target_price=Decimal("111"),
        risk_amount=Decimal("35"),
        max_holding_days=12,
        entry_price=Decimal("101"),
        entry_date=day(6),
        snapshot={"state": {"remaining": 7}},
    )
    assert not restate_for_split(row, day(6), Decimal("2"), day(9))  # on the buy day: bought in the new count
    assert not restate_for_split(row, day(12), Decimal("2"), day(9))  # not yet happened
    assert restate_for_split(row, day(8), Decimal("1.5"), day(9))
    assert row.quantity == 10  # 10.5 rounded down
    assert row.entry_price == Decimal("70.7000")  # 707 of cost over 10 shares
    assert row.stop_price == Decimal("64.0000")
    assert not restate_for_split(row, day(8), Decimal("1.5"), day(9))  # once


async def test_a_voided_trade_stays_in_the_history_but_not_in_the_closed_pnl():
    from app.api.routes.swing import history, summary
    from app.services.swing_paper import VOID_REASON

    async with SessionLocal() as session:
        for reason, pnl in ((VOID_REASON, "-9075.63"), ("stop", "-872.82")):
            session.add(
                SwingPaperPosition(
                    instrument_token=reason,
                    symbol=reason,
                    strategy_version="stub",
                    status=CLOSED,
                    plan_date=day(1),
                    entry_trigger=Decimal("101"),
                    quantity=10,
                    initial_stop=Decimal("96"),
                    stop_price=Decimal("96"),
                    risk_amount=Decimal("50"),
                    max_holding_days=12,
                    entry_price=Decimal("101"),
                    entry_date=day(2),
                    exit_date=day(3),
                    exit_reason=reason,
                    net_pnl=Decimal(pnl),
                )
            )
        await session.commit()
    async with SessionLocal() as session:
        result = await summary(None, session)
        shown = await history(None, session, limit=100)
    assert result.realised == pytest.approx(-872.82) and result.closed_trades == 1
    assert {row.exit_reason for row in shown} == {VOID_REASON, "stop"}


def test_the_void_script_finds_only_a_stop_on_an_ex_date_after_the_purchase():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "void_script", Path(__file__).resolve().parents[1] / "scripts" / "void_swing_split_exits.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    event = SimpleNamespace(ex_date=day(10), price_factor=Decimal("2"), confirmed=False)

    def row(**kw):
        base = {"status": "CLOSED", "exit_reason": "stop", "exit_date": day(10), "entry_date": day(6)}
        return SimpleNamespace(**{**base, **kw})

    assert module.split_exit(row(), [event]) is event
    assert module.split_exit(row(exit_reason="time"), [event]) is None
    assert module.split_exit(row(exit_date=day(11)), [event]) is None
    assert module.split_exit(row(entry_date=day(10)), [event]) is None
