"""V3G 70/30 paper book: the band, ETF costs, trims, lot splits, and months on the paper ledger."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from app.db.models import ApplicationSetting, PortfolioBook, PortfolioLot, PortfolioRun
from app.db.session import SessionLocal
from app.services import portfolio_desk as pd
from app.services import portfolio_gold as pg
from app.services import portfolio_gold_runner as pgr
from app.services import portfolio_runner as pr
from app.services.swing_backtest import CostModel
from tests.test_portfolio_desk import _bar, synthetic_market

COSTS = CostModel()
D = Decimal


# --- pure rules ---------------------------------------------------------------------


def test_band_is_seven_points_either_side_of_thirty():
    assert pg.needs_rebalance(D("0"), D("500000"), D("0"), first=True)
    assert not pg.needs_rebalance(D("70"), D("0"), D("30"), first=False)
    assert not pg.needs_rebalance(D("63"), D("0"), D("37"), first=False)  # exactly 7 off: no
    assert pg.needs_rebalance(D("62.9"), D("0"), D("37.1"), first=False)
    assert pg.needs_rebalance(D("77.1"), D("0"), D("22.9"), first=False)
    assert not pg.needs_rebalance(D("0"), D("0"), D("0"), first=False)


def test_cash_counts_with_the_stock_sleeve():
    # 60 stocks + 10 cash = 70; gold 30 -> on target.
    assert pg.gold_weight(D("60"), D("10"), D("30")) == D("0.3")


def test_goldbees_pays_no_stt():
    value = D("150000")
    stt = COSTS.buy(value) - pg.etf_costs(COSTS).buy(value)
    assert stt == value * COSTS.stt_rate
    assert pg.etf_costs(COSTS).sell(value) == COSTS.sell(value) - value * COSTS.stt_rate


def test_gold_buy_is_whole_units_and_never_overspends():
    fill = pg.gold_buy(D("150000"), D("100.00"), COSTS)
    assert fill is not None and fill.quantity > 0
    assert fill.price == D("100.00") * (1 + pg.ETF_SLIPPAGE)
    assert fill.cost_of_buy <= D("150000")
    assert fill.cost_of_buy + fill.price > D("150000") - D("100")  # nearly all used
    assert pg.gold_buy(D("50"), D("100"), COSTS) is None


def test_trims_are_pro_rata_whole_shares_with_a_minimum():
    held = {"A": 100, "B": 10, "C": 3}
    opens = {"A": D("500"), "B": D("500"), "C": D("100")}
    out = pg.trim_quantities(held, opens, 0.15)
    assert out == {"A": 15}  # B: 1 share = 500 < 1,000; C: 0 shares
    assert pg.trim_quantities(held, opens, 0.15, round_up=True) == {"A": 15, "B": 2, "C": 1}
    assert pg.trim_quantities(held, opens, 1.0) == held


def test_rebalance_gap_signs():
    target, gap = pg.rebalance_amounts(D("80"), D("0"), D("20"))
    assert target == D("30.00") and gap == D("10.00")
    _t, gap = pg.rebalance_amounts(D("55"), D("5"), D("40"))
    assert gap == D("-10.00")


def test_settings_default_off_and_five_lakh():
    s = pg.V3GSettings()
    assert s.enabled is False and s.capital == 500_000
    with pytest.raises(ValueError):
        pg.V3GSettings(capital=1_000)


# --- lots -----------------------------------------------------------------------------


class _Session:
    def __init__(self) -> None:
        self.added: list = []

    def add(self, row) -> None:  # noqa: ANN001
        self.added.append(row)


def _lot(qty: int, bought: date, price: str = "100", charges: str = "20") -> PortfolioLot:
    return PortfolioLot(
        book_id=pg.BOOK_ID,
        instrument_token="T",
        symbol="S",
        status="OPEN",
        quantity=qty,
        buy_date=bought,
        buy_price=D(price),
        buy_charges=D(charges),
    )


def test_a_partial_sale_splits_the_lot_and_keeps_totals():
    a, b = _lot(10, date(2031, 1, 2)), _lot(10, date(2031, 2, 2))
    takes = pgr.lot_takes([a, b], 15, [], date(2031, 3, 3))
    assert [(t[1], t[2]) for t in takes] == [(10, 10), (10, 5)]
    session = _Session()
    fill = pg.Fill(15, D("110"), D("30"))
    pgr.close_takes(session, takes, fill, date(2031, 3, 3))
    assert a.status == "CLOSED" and a.sell_quantity == 10
    assert b.status == "OPEN" and b.quantity == 5 and b.buy_charges == D("10.00")
    (part,) = session.added
    assert part.status == "CLOSED" and part.quantity == 5 and part.buy_charges == D("10.00")
    assert a.proceeds + part.proceeds == fill.net_sale
    assert part.gain == part.proceeds - (D("100") * 5 + D("10.00"))


def test_a_lot_changed_by_a_split_is_never_cut():
    lot = _lot(10, date(2031, 1, 2))
    takes = pgr.lot_takes([lot], 5, [(date(2031, 2, 1), D("2"))], date(2031, 3, 3))
    assert takes == [(lot, 20, 20)]  # sold whole rather than cut


# --- months on the paper ledger ------------------------------------------------------------


@pytest.fixture
async def ledger():
    async def wipe():
        async with SessionLocal() as session:
            await session.execute(delete(PortfolioRun))
            await session.execute(delete(PortfolioLot))
            await session.execute(delete(PortfolioBook))
            await session.execute(
                delete(ApplicationSetting).where(ApplicationSetting.key.in_((pr.PORTFOLIO_KEY, pg.SETTINGS_KEY)))
            )
            await session.commit()

    await wipe()
    yield
    await wipe()


def _gold(market: pr.Market, path) -> list:  # noqa: ANN001
    bars, px = [], 100.0
    for k, d in enumerate(market.index_days):
        o = px
        px = path(k, px)
        bars.append(_bar(pg.GOLD_TOKEN, d, o, px))
    return bars


async def _run_months(monkeypatch, market, gold, n_months: int) -> list[dict]:  # noqa: ANN001
    async def fake_market(*_args):
        return market

    async def fake_daily(_session, token, *, from_date=None, to_date=None):  # noqa: ANN001
        bars = gold if token == pg.GOLD_TOKEN else [market.index[d] for d in market.index_days]
        return [
            b
            for b in bars
            if (from_date is None or b.session_date >= from_date) and (to_date is None or b.session_date <= to_date)
        ]

    monkeypatch.setattr(pr, "load_market", fake_market)
    monkeypatch.setattr(pgr, "load_daily", fake_daily)
    monkeypatch.setattr(pr, "MIN_MEMBERS_ON_FILL_DAY", 30)
    monkeypatch.setattr(pr, "MIN_SCORED", 30)
    members = [SimpleNamespace(instrument_token=f"T{s}", symbol=f"S{s}") for s in range(40)]
    months = [(s, f) for s, f in pd.first_sessions(market.index_days) if len(market.scores(s)) >= 30][:n_months]
    assert len(months) == n_months
    out = []
    for _s, f in months:
        out.append(await pgr.run_due(SessionLocal, "NIFTY", members, f, COSTS, today=months[0][0]))
    return out


async def _state():
    async with SessionLocal() as session:
        book = await session.get(PortfolioBook, pg.BOOK_ID)
        runs = list(
            (
                await session.scalars(
                    select(PortfolioRun).where(PortfolioRun.book_id == pg.BOOK_ID).order_by(PortfolioRun.month)
                )
            ).all()
        )
        lots = list((await session.scalars(select(PortfolioLot).where(PortfolioLot.book_id == pg.BOOK_ID))).all())
    return book, runs, lots


def _cash_reconciles(book: PortfolioBook, lots: list[PortfolioLot]) -> None:
    spent = sum(lot.buy_price * lot.quantity + lot.buy_charges for lot in lots)
    received = sum(lot.proceeds or 0 for lot in lots)
    expected = book.contributed - spent + received - book.tax_paid
    assert abs(book.cash - expected) < D("1"), (book.cash, expected)


async def test_switched_off_nothing_runs(ledger):
    result = await pgr.run_due(SessionLocal, "NIFTY", [], date(2031, 3, 3), COSTS, today=date(2031, 1, 1))
    assert result == {"enabled": False}
    async with SessionLocal() as session:
        assert (await session.scalar(select(PortfolioBook.id))) is None


async def test_first_month_builds_70_30_with_one_lump_sum(ledger, monkeypatch):
    market = synthetic_market()
    gold = _gold(market, lambda k, px: px * 1.0002)
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=pg.SETTINGS_KEY, value={"enabled": True, "capital": 500000}))
        await session.commit()
    results = await _run_months(monkeypatch, market, gold, 3)
    assert all(len(r["ran"]) == 1 for r in results)
    book, runs, lots = await _state()
    assert book.contributed == D("500000.00")  # once, not each month
    assert [r.contribution for r in runs] == [D("500000.00"), D("0.00"), D("0.00")]
    first = runs[0].detail
    assert first["rebalanced"] is True
    assert 0.29 <= first["gold_weight_after"] <= 0.305
    open_stocks = {
        lot.instrument_token for lot in lots if lot.status == "OPEN" and lot.instrument_token != pg.GOLD_TOKEN
    }
    assert 15 <= len(open_stocks) <= pd.N_HOLD
    assert runs[1].detail["rebalanced"] is False  # gold barely moved: inside the band
    assert book.cash >= 0
    _cash_reconciles(book, lots)
    # Only its own book: the paper desk's books are not created.
    async with SessionLocal() as session:
        assert set((await session.scalars(select(PortfolioBook.id))).all()) == {pg.BOOK_ID}
    again = await _run_months(monkeypatch, market, gold, 3)
    assert all(r["ran"] == [] for r in again)  # a month is never run twice


async def test_gold_rally_sells_gold_back_to_thirty(ledger, monkeypatch):
    market = synthetic_market()
    # Gold flat for the first month, then up 80% within the second.
    days = market.index_days
    first_fill = next(f for s, f in pd.first_sessions(days) if len(market.scores(s)) >= 30)
    k0 = days.index(first_fill)
    gold = _gold(market, lambda k, px: px * (1.03 if k0 + 3 <= k < k0 + 23 else 1.0))
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=pg.SETTINGS_KEY, value={"enabled": True, "capital": 500000}))
        await session.commit()
    await _run_months(monkeypatch, market, gold, 2)
    book, runs, lots = await _state()
    second = runs[1].detail
    assert second["gold_weight_at_signal"] > 0.37 and second["rebalanced"] is True
    assert any(t["symbol"] == pg.GOLD_SYMBOL and t["side"] == "SELL" for t in second["trades"])
    assert 0.27 <= second["gold_weight_after"] <= 0.31
    _cash_reconciles(book, lots)


async def test_gold_crash_trims_stocks_pro_rata_and_buys_gold(ledger, monkeypatch):
    market = synthetic_market()
    days = market.index_days
    first_fill = next(f for s, f in pd.first_sessions(days) if len(market.scores(s)) >= 30)
    k0 = days.index(first_fill)
    gold = _gold(market, lambda k, px: px * (0.97 if k0 + 3 <= k < k0 + 18 else 1.0))
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=pg.SETTINGS_KEY, value={"enabled": True, "capital": 500000}))
        await session.commit()
    await _run_months(monkeypatch, market, gold, 2)
    book, runs, lots = await _state()
    second = runs[1].detail
    assert second["gold_weight_at_signal"] < 0.23 and second["rebalanced"] is True
    trims = [t for t in second["trades"] if t["reason"].startswith("rebalance: stocks")]
    assert trims and all(t["value"] >= 1000 for t in trims)
    assert any(t["symbol"] == pg.GOLD_SYMBOL and t["side"] == "BUY" for t in second["trades"])
    assert 0.28 <= second["gold_weight_after"] <= 0.31
    assert book.cash >= 0
    _cash_reconciles(book, lots)


async def test_waits_for_the_goldbees_candle(ledger, monkeypatch):
    market = synthetic_market()
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=pg.SETTINGS_KEY, value={"enabled": True, "capital": 500000}))
        await session.commit()
    results = await _run_months(monkeypatch, market, [], 1)
    assert results[0]["ran"] == [] and results[0]["waiting"]["goldbees_candle"] == "missing"
