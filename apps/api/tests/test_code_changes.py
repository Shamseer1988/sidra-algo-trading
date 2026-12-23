"""A held share whose exchange code changes with a split, as Bosch's did on 23 Dec 2026 (1:20)."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.db.models import ApplicationSetting, PortfolioBook, PortfolioLot, SwingPaperPosition
from app.db.session import SessionLocal
from app.services import portfolio_desk as pd
from app.services import portfolio_live as pl
from app.services import portfolio_runner as pr
from app.services.code_changes import change_for, code_changes
from app.services.corporate_actions_sync import CorporateActionCandidate, upsert_corporate_events
from app.services.swing_backtest import CostModel
from app.services.swing_paper import OPEN, move_to_new_codes
from app.services.swing_universe import nifty200

OLD, NEW = "NSE_EQ|INE323A01026", "NSE_EQ|INE323A01034"
EX_DATE = date(2026, 12, 23)
LATER = date(2027, 1, 11)


def lot(**over) -> dict:  # noqa: ANN003
    return {
        "token": OLD,
        "symbol": "BOSCHLTD",
        "quantity": 2,
        "buy_date": "2026-12-10",
        "price": "56000.00",
        **over,
    }


def plan(lots: list[dict], broker: dict[str, int], cash: str = "44000", refs: dict | None = None) -> dict:
    scores = [pd.Score(NEW, "BOSCHLTD", 2.0, 0.01)]
    scores += [pd.Score(f"NSE_EQ|T{i:03d}", f"S{i:03d}", 1 - i / 100, 0.01) for i in range(49)]
    ranking = pd.rank("V1_MOM20", scores)
    prices = {s.token: Decimal("100") for s in ranking} | {NEW: Decimal("2800")} | (refs or {})
    inputs = pl.PlanInputs(
        variant="V1_MOM20",
        ranking=ranking,
        lots=lots,
        refs=prices,
        signal_closes=dict(prices),
        symbols={s.token: s.symbol for s in ranking},
        cash=Decimal(cash),
        capital=Decimal("156000"),
        peak_value=Decimal("156000"),
        band=Decimal("0.005"),
        broker_holdings=broker,
    )
    return pl.build_plan(inputs, CostModel())


def test_the_list_agrees_with_the_nifty_200():
    members = {m.instrument_token: m.symbol for m in nifty200()}
    for change in code_changes().values():
        assert change.old_token not in members
        assert members.get(change.new_token, change.symbol) == change.symbol


def test_a_change_counts_from_its_first_day():
    assert change_for(OLD, date(2026, 12, 22)) is None
    assert change_for(OLD, EX_DATE).new_token == NEW
    assert change_for(NEW, LATER) is None


def test_a_live_lot_moves_once_and_keeps_its_cost():
    book = {"lots": [lot()]}
    pl.apply_code_changes(book, LATER)
    pl.apply_code_changes(book, LATER)
    [held] = book["lots"]
    assert (held["token"], held["quantity"], Decimal(held["price"])) == (NEW, 40, Decimal("2800"))
    assert held["buy_date"] == "2026-12-10"  # the tax clock does not restart
    assert len(book["code_change_notes"]) == 1


def test_the_same_split_recorded_as_an_event_is_not_counted_twice():
    event = type("Event", (), {"instrument_token": NEW, "symbol": "BOSCHLTD", "ex_date": EX_DATE})()
    event.event_type, event.confirmed, event.price_factor = "SPLIT", True, Decimal("20")
    book = {"lots": [lot()]}
    pl.apply_code_changes(book, LATER)
    assert pl.apply_split_adjustments(book, [event], LATER) == []
    assert book["lots"][0]["quantity"] == 40
    # Restated under the old code already: only the code is left to change.
    book = {"lots": [lot(quantity=40, price="2800.00")], "applied_corporate_events": [f"{OLD}:2026-12-23:SPLIT"]}
    pl.apply_code_changes(book, LATER)
    assert (book["lots"][0]["token"], book["lots"][0]["quantity"]) == (NEW, 40)


def test_a_moved_lot_is_valued_reconciles_and_is_not_a_loss():
    book = {"lots": [lot()]}
    pl.apply_code_changes(book, LATER)
    made = plan(book["lots"], {NEW: 40})
    assert made["refused"] is None
    assert Decimal(made["value"]) == Decimal("156000.00")
    assert not made["buys_halted"]


def test_a_held_share_with_no_price_refuses_the_plan():
    """Before: worth nothing, so a false 72% loss, or the same share bought again under its new code."""
    made = plan([lot()], {OLD: 2})
    assert "No stored price for BOSCHLTD" in made["refused"]
    assert made["lines"] == []


def test_a_new_code_the_app_does_not_know_is_named_in_the_refusal():
    made = plan([lot()], {NEW: 40}, refs={OLD: Decimal("56000")})
    assert "do not reconcile" in made["refused"]
    assert "under a new code (INE323A01034)" in made["refused"]
    other = plan([lot()], {"NSE_EQ|INE999A01011": 40}, refs={OLD: Decimal("56000")})
    assert "new code" not in other["refused"]


@pytest.fixture
async def clean():
    async def wipe() -> None:
        async with SessionLocal() as session:
            keys = (pl.BOOK_KEY, pl.PLAN_KEY)
            await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key.in_(keys)))
            await session.execute(delete(PortfolioBook).where(PortfolioBook.id == "CODE-TEST"))
            await session.execute(delete(SwingPaperPosition).where(SwingPaperPosition.instrument_token.in_((OLD, NEW))))
            await session.commit()

    await wipe()
    yield
    await wipe()


@pytest.mark.parametrize(
    "status, token", [(None, NEW), ("CLOSED", NEW), ("REJECTED", NEW), ("OPEN", OLD), ("CLOSING", OLD)]
)
async def test_the_live_book_waits_for_an_open_plan_written_with_the_old_code(clean, status, token):
    async with SessionLocal() as session:
        await pl._put(session, pl.BOOK_KEY, {"lots": [lot()]})
        if status:
            await pl._put(session, pl.PLAN_KEY, {"status": status, "lines": [{"token": OLD}]})
        await session.flush()
        book = await pl.book(session)
    assert book["lots"][0]["token"] == token


async def test_a_paper_lot_moves_and_keeps_its_cost(clean):
    async with SessionLocal() as session:
        zero = Decimal("0")
        book = PortfolioBook(id="CODE-TEST", started_on=date(2026, 12, 1), cash=zero, contributed=zero)
        book.tax_paid = book.charges_paid = book.benchmark_units = zero
        session.add(book)
        await session.flush()
        held = PortfolioLot(book_id="CODE-TEST", instrument_token=OLD, symbol="BOSCHLTD", status="OPEN", quantity=2)
        held.buy_date, held.buy_price, held.buy_charges = date(2026, 12, 10), Decimal("56000"), Decimal("100")
        session.add(held)
        await session.commit()
        await pr.open_lots(session, "CODE-TEST")
        await session.commit()
    async with SessionLocal() as session:
        [found] = await pr.open_lots(session, "CODE-TEST")
    assert (found.instrument_token, found.quantity, found.basis) == (NEW, 40, Decimal("112100.00"))


async def test_a_paper_swing_position_moves_with_its_stop(clean):
    async with SessionLocal() as session:
        row = SwingPaperPosition(id=uuid4(), instrument_token=OLD, symbol="BOSCHLTD", status=OPEN, quantity=2)
        row.strategy_version, row.plan_date, row.entry_date = "code-test", date(2026, 12, 9), date(2026, 12, 10)
        row.entry_trigger = row.entry_price = Decimal("56000")
        row.initial_stop = row.stop_price = Decimal("54000")
        row.risk_amount, row.max_holding_days, row.snapshot = Decimal("4000"), 12, {}
        session.add(row)
        await session.commit()
        assert await move_to_new_codes(session, date(2026, 12, 22)) == []
        assert len(await move_to_new_codes(session, EX_DATE)) == 1
        await session.commit()
        assert await move_to_new_codes(session, LATER) == []
    async with SessionLocal() as session:
        found = await session.scalar(select(SwingPaperPosition).where(SwingPaperPosition.instrument_token == NEW))
    assert (found.quantity, found.entry_price, found.stop_price) == (40, Decimal("2800"), Decimal("2700"))


async def test_a_code_change_is_not_also_recorded_as_a_split_event():
    found = CorporateActionCandidate(NEW, "BOSCHLTD", "SPLIT", EX_DATE, Decimal("10"), True, "nse_bhavcopy_exact", "x")
    async with SessionLocal() as session:
        report = await upsert_corporate_events(session, [found], dry_run=True)
    assert report.inserted == 0
