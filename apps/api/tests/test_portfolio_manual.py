"""The monthly SIP desk in manual mode.

The claims: a tradebook CSV from Kite or Console is read by column name; the
day's trades are matched to the plan lines and nothing is booked until
confirmed; a confirm cannot un-book or book shares the desk never held; the NRI
TDS is estimated as Zerodha nets it and the actual figure replaces it; a sale's
provisional TDS is not spent the same day; Zerodha cannot be an order broker;
and a whole manual day runs without any order path being touched.
"""

import inspect
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete

from app.db.models import ApplicationSetting
from app.db.session import SessionLocal
from app.services import portfolio_desk as pd
from app.services import portfolio_live as pl
from app.services import portfolio_manual as pm
from app.services import zerodha_read as zr
from app.services.broker_adapter import BUY, SELL
from app.services.swing_backtest import CostModel
from app.services.trading_calendar import MARKET_TIMEZONE

DAY = date(2027, 1, 1)
COSTS = CostModel()

CONSOLE_CSV = """symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time
ABC,INE000A01011,2027-01-01,NSE,EQ,EQ,sell,false,7.000000,1412.300000,1,11,2027-01-01T09:20:01
ABC,INE000A01011,2027-01-01,NSE,EQ,EQ,sell,false,5.000000,1412.300000,2,11,2027-01-01T09:20:02
DEF,INE000D01011,2027-01-01,NSE,EQ,EQ,buy,false,7.000000,702.850000,3,12,2027-01-01T09:31:00
GHI,INE000G01011,2027-01-01,NSE,EQ,EQ,buy,false,10.000000,318.400000,4,13,2027-01-01T09:40:00
XYZ,INE000X01011,2027-01-01,NSE,EQ,EQ,buy,false,3.000000,95.100000,5,14,2027-01-01T10:00:00
OLD,INE000O01011,2026-12-31,NSE,EQ,EQ,buy,false,1.000000,10.000000,6,15,2026-12-31T10:00:00
"""

KITE_ORDERS_CSV = """Time,Type,Instrument,Product,Qty.,Avg. price,Status
2027-01-01 09:31:00,BUY,DEF,CNC,7/7,702.85,COMPLETE
2027-01-01 09:40:00,BUY,GHI,CNC,10/15,318.40,CANCELLED
2027-01-01 09:41:00,BUY,JKL,CNC,0/4,0.00,REJECTED
"""


def line(n: int, side: str, symbol: str, quantity: int, **over) -> dict:
    base = {
        "n": n,
        "side": side,
        "token": f"NSE_EQ|{symbol}",
        "symbol": symbol,
        "quantity": quantity,
        "ref_price": "100",
        "limit_price": "100.50",
        "status": "PENDING",
        "filled": 0,
        "average_price": None,
        "applied": 0,
    }
    base.update(over)
    return base


def plan_of(lines: list[dict], **over) -> dict:
    base = {
        "id": uuid4().hex,
        "created_on": DAY.isoformat(),
        "created_at": datetime.now(UTC).isoformat(),
        "month": "2027-01",
        "variant": "V1_MOM20",
        "mode": pm.MANUAL,
        "status": pm.OPEN,
        "lines": lines,
        "warnings": [],
        "sell_limits": {"NSE_EQ|ABC": 12},
    }
    base.update(over)
    return base


PLAN_LINES = [
    line(1, SELL, "ABC", 6),
    line(2, SELL, "ABC", 6),
    line(3, BUY, "DEF", 7),
    line(4, BUY, "GHI", 15),
    line(5, BUY, "JKL", 4),
]


# ---------------------------------------------------------------- reading trades


def test_a_console_tradebook_is_read_by_column_name_and_other_days_are_left_out():
    trades, warnings = pm.parse_tradebook(CONSOLE_CSV, DAY)
    assert [(t["symbol"], t["side"], t["quantity"]) for t in trades] == [
        ("ABC", SELL, 7),
        ("ABC", SELL, 5),
        ("DEF", BUY, 7),
        ("GHI", BUY, 10),
        ("XYZ", BUY, 3),
    ]
    assert any("another date" in w for w in warnings)


def test_a_kite_orders_export_counts_the_filled_part_and_skips_rejected_orders():
    trades, warnings = pm.parse_tradebook(KITE_ORDERS_CSV, DAY)
    assert [(t["symbol"], t["quantity"], t["price"]) for t in trades] == [
        ("DEF", 7, Decimal("702.85")),
        ("GHI", 10, Decimal("318.40")),
    ]
    assert any("not executed" in w for w in warnings)


def test_a_file_without_the_needed_columns_is_refused_with_where_to_export_it():
    with pytest.raises(ValueError, match="Tradebook"):
        pm.parse_tradebook("name,amount\nx,1\n", DAY)


def test_trades_are_spread_over_the_plan_lines_and_the_rest_is_outside_the_desk():
    trades, _ = pm.parse_tradebook(CONSOLE_CSV, DAY)
    trades.append({"symbol": "DEF", "side": BUY, "quantity": 2, "price": Decimal("700"), "product": "MIS"})
    reading = pm.match_fills(PLAN_LINES, trades, "CSV")
    got = {row["n"]: (row["filled"], row["average_price"]) for row in reading["lines"]}
    assert got == {
        1: (6, "1412.30"),
        2: (6, "1412.30"),
        3: (7, "702.85"),
        4: (10, "318.40"),
        5: (0, None),
    }
    outside = {(row["symbol"], row["note"]) for row in reading["outside"]}
    assert outside == {("XYZ", "not in the plan"), ("DEF", "MIS, not delivery")}


def test_more_than_planned_goes_onto_the_last_line_of_that_share():
    trades = [{"symbol": "ABC-EQ", "side": SELL, "quantity": 14, "price": Decimal("100")}]
    reading = pm.match_fills(PLAN_LINES, trades, "KITE")
    assert [row["filled"] for row in reading["lines"][:2]] == [6, 8]


def test_kite_trades_and_holdings_are_normalised_to_desk_tokens():
    rows = [
        {"tradingsymbol": "DEF", "exchange": "NSE", "transaction_type": "BUY", "quantity": 7, "average_price": 702.85},
        {"tradingsymbol": "NIFTY", "exchange": "NFO", "transaction_type": "BUY", "quantity": 50, "average_price": 1},
    ]
    assert [(t["symbol"], t["quantity"]) for t in zr.normalise_trades(rows)] == [("DEF", 7)]
    held = zr.normalise_holdings([{"isin": "INE000D01011", "quantity": 5, "t1_quantity": 2}])
    assert held == {"NSE_EQ|INE000D01011": 7}


# ---------------------------------------------------------------- confirming


def test_a_confirm_cannot_unbook_needs_a_price_and_cannot_sell_what_the_desk_never_held():
    plan = plan_of([dict(x) for x in PLAN_LINES])
    plan["lines"][2]["applied"] = 7
    problems = pm.apply_reading(plan, [{"n": 3, "filled": 5, "average_price": "700"}])
    assert "already booked" in problems[0]
    assert "average price" in pm.apply_reading(plan, [{"n": 4, "filled": 10, "average_price": None}])[0]
    oversold = pm.apply_reading(
        plan, [{"n": 2, "filled": 9, "average_price": "100"}, {"n": 1, "filled": 6, "average_price": "100"}]
    )
    assert "not the desk's" in oversold[0]
    assert plan["lines"][0]["filled"] == 0  # nothing was put on the plan


def test_an_edited_line_is_marked_manual_and_an_unchanged_one_keeps_its_source():
    plan = plan_of([dict(x) for x in PLAN_LINES])
    trades, _ = pm.parse_tradebook(CONSOLE_CSV, DAY)
    plan["reading"] = pm.match_fills(plan["lines"], trades, "CSV")
    assert (
        pm.apply_reading(
            plan, [{"n": 3, "filled": 7, "average_price": "702.85"}, {"n": 4, "filled": 12, "average_price": "318"}]
        )
        == []
    )
    assert plan["lines"][2]["fill_source"] == "CSV"
    assert plan["lines"][3]["fill_source"] == "MANUAL" and plan["lines"][3]["filled"] == 12


# ---------------------------------------------------------------- NRI tax and charges


def test_short_term_gains_take_23_92_percent_and_a_loss_carries_within_the_year():
    tds, carry = pm.day_tds(Decimal("10000"), Decimal("0"), {})
    assert tds == Decimal("2392.00") and carry == {"st_loss": "0", "lt_loss": "0"}
    tds, carry = pm.day_tds(Decimal("-4000"), Decimal("0"), {})
    assert tds == 0 and carry["st_loss"] == "4000"
    # a short-term loss offsets a later long-term gain, with no ₹1.25 lakh exemption
    tds, carry = pm.day_tds(Decimal("0"), Decimal("10000"), carry)
    assert tds == (Decimal("6000") * pm.LTCG_TDS).quantize(pm.PAISA)
    # a long-term loss does not offset a short-term gain
    tds, carry = pm.day_tds(Decimal("1000"), Decimal("-500"), {})
    assert tds == Decimal("239.20") and carry["lt_loss"] == "500"


def test_a_confirmed_sale_books_lots_cash_and_estimated_tds_and_the_actual_replaces_it():
    book = pl.new_book(Decimal("100000"), date(2026, 12, 28))
    book["lots"] = [{"token": "NSE_EQ|ABC", "symbol": "ABC", "quantity": 12, "buy_date": "2026-06-01", "price": "1000"}]
    book["cash"] = "0"
    plan = plan_of([line(1, SELL, "ABC", 12, filled=12, average_price="1412.30")])
    booked = pm.book_confirmed(book, plan, COSTS, DAY, pm.NRI_TDS)
    value = Decimal("1412.30") * 12
    gain = (value - COSTS.sell(value)) - Decimal("12000")
    tds = (gain.quantize(pm.PAISA) * pm.STCG_TDS).quantize(pm.PAISA)
    assert Decimal(booked["tds"]) == tds
    assert book["lots"] == []
    assert Decimal(book["cash"]) == (value - COSTS.sell(value) - tds).quantize(pm.PAISA)
    before = Decimal(book["cash"])
    change = pm.set_actual_tds(book, DAY, tds - 100)
    assert change == 100 and Decimal(book["cash"]) == before + 100
    pm.add_refund(book, date(2027, 8, 1), Decimal("500"), "LTCG exemption")
    summary = pm.tax_summary(book)
    assert Decimal(summary["tds_actual"]) == tds - 100 and summary["refunds"] == "500"
    # booking again adds nothing
    again = pm.book_confirmed(book, plan, COSTS, DAY, pm.NRI_TDS)
    assert again["tds"] == "0" and again["cash_change"] == "0.00"


def test_zerodha_nri_brokerage_is_half_a_percent_up_to_100_an_order():
    costs = pm.ZerodhaNriCosts()
    # CostModel charges a flat ₹20; the NRI plan 0.5% capped at ₹100, both with 18% GST.
    for value, brokerage in ((Decimal("5000"), Decimal("25")), (Decimal("100000"), Decimal("100"))):
        assert abs(costs.buy(value) - COSTS.buy(value) - (brokerage - 20) * Decimal("1.18")) < Decimal("0.0001")


def test_sale_money_held_back_for_provisional_tds_shrinks_only_the_buys():
    ranking = pd.rank("V1_MOM20", [pd.Score(f"NSE_EQ|T{i:03d}", f"S{i:03d}", 1.0 - i / 100, 0.01) for i in range(50)])
    refs = {s.token: Decimal("100") for s in ranking}
    out = "NSE_EQ|T049"
    lots = [{"token": out, "symbol": "S049", "quantity": 1000, "buy_date": "2026-01-01", "price": "90"}]
    base = {
        "variant": "V1_MOM20",
        "ranking": ranking,
        "lots": lots,
        "refs": refs,
        "signal_closes": dict(refs),
        "symbols": {s.token: s.symbol for s in ranking},
        "cash": Decimal("20000"),
        "capital": Decimal("500000"),
        "peak_value": Decimal("120000"),
        "band": Decimal("0.005"),
        "broker_holdings": {out: 1000},
    }
    plain = pl.build_plan(pl.PlanInputs(**base), COSTS)
    held = pl.build_plan(pl.PlanInputs(**base, sale_reserve=pm.PROVISIONAL_TDS), COSTS)

    def spend(plan: dict, side: str) -> Decimal:
        return sum(Decimal(x["limit_price"]) * x["quantity"] for x in plan["lines"] if x["side"] == side)

    assert spend(held, SELL) == spend(plain, SELL)
    assert spend(held, BUY) <= spend(plain, BUY) - Decimal("20000")
    assert any("provisional TDS" in w for w in held["warnings"])


# ---------------------------------------------------------------- safety


def test_zerodha_is_read_only_so_it_cannot_be_used_to_send():
    with pytest.raises(ValidationError, match="read-only"):
        pl.PortfolioLiveSettings(mode="APPROVE_AND_SEND", broker="ZERODHA")
    assert pl.PortfolioLiveSettings(mode="APPROVE_AND_SEND", broker="ROUTED").mode == "APPROVE_AND_SEND"
    from app.api.routes.settings import LIVE_BROKERS

    assert "ZERODHA" not in LIVE_BROKERS
    public = [name for name in dir(zr.KiteReader) if not name.startswith("_")]
    assert set(public) == {"connect", "profile", "holdings", "trades"}


def test_the_manual_module_never_reaches_an_order_path():
    source = inspect.getsource(pm) + inspect.getsource(zr)
    for name in ("submit_live_order", "live_order_adapter", "place_order", ".cancel(", "execute("):
        assert name not in source


@pytest.mark.asyncio
async def test_the_risk_gate_refuses_every_order_while_a_manual_plan_is_open(monkeypatch):
    plan = plan_of([line(1, BUY, "DEF", 7, status="SENDING")])

    async def current(_session):  # noqa: ANN001
        return plan

    monkeypatch.setattr(pl, "current_plan", current)
    monkeypatch.setattr("app.services.trade_counter.current_session_date", lambda: DAY)
    order = SimpleNamespace(instrument_token="NSE_EQ|DEF", side=BUY, quantity=7, order_type="LIMIT", product="DELIVERY")
    ok, _ = await pl.plan_line_check(None, order)
    assert not ok


# ---------------------------------------------------------------- a whole manual day, against Postgres


class Calendar:
    def session_for(self, day: date):  # noqa: ANN201
        return object() if day.weekday() < 5 else None


async def _clean() -> None:
    async with SessionLocal() as session:
        await session.execute(
            delete(ApplicationSetting).where(ApplicationSetting.key.in_([pl.PLAN_KEY, pl.BOOK_KEY, pl.SETTINGS_KEY]))
        )
        await session.commit()


@pytest.mark.asyncio
async def test_a_manual_day_plans_reads_confirms_and_closes_without_touching_an_order(monkeypatch):
    await _clean()
    settings = SimpleNamespace(application_mode="PAPER", live_trading_enabled=False)
    async with SessionLocal() as session:
        await pl._put(session, pl.SETTINGS_KEY, {"enabled": True, "capital": 100000})
        await session.commit()

    async def no_orders(*_args, **_kwargs):
        raise AssertionError("manual mode must not reach an order path")

    monkeypatch.setattr("app.services.live_execution.submit_live_order", no_orders)
    monkeypatch.setattr("app.services.live_execution_gateway.live_order_adapter", no_orders)
    sent: list[str] = []

    async def telegram(_settings, text):  # noqa: ANN001
        sent.append(text)

    monkeypatch.setattr(pm, "_send", telegram)

    async def fake_propose(session, _settings, _calendar, today, *, skip_broker_check=False):  # noqa: ANN001
        book_value = await pl.book(session)
        book_value["months"].setdefault(pl.month_key(today), {"attempts": 0})["attempts"] = 1
        await pl._put(session, pl.BOOK_KEY, book_value)
        plan = plan_of([line(1, BUY, "DEF", 7), line(2, BUY, "GHI", 15)], created_on=today.isoformat(), sell_limits={})
        await pl.save_plan(session, plan, "proposed")
        return plan

    monkeypatch.setattr(pl, "propose", fake_propose)

    class Reader:
        async def trades(self):
            return [
                {
                    "tradingsymbol": "DEF",
                    "exchange": "NSE",
                    "transaction_type": "BUY",
                    "quantity": 7,
                    "average_price": 702.85,
                    "product": "CNC",
                },
                {
                    "tradingsymbol": "GHI",
                    "exchange": "NSE",
                    "transaction_type": "BUY",
                    "quantity": 10,
                    "average_price": 318.40,
                    "product": "CNC",
                },
            ]

    async def connect(_settings):  # noqa: ANN001
        return Reader()

    async def effective(value):  # noqa: ANN001
        return value

    monkeypatch.setattr(zr.KiteReader, "connect", staticmethod(connect))
    monkeypatch.setattr("app.services.credential_store.effective_settings", effective)

    at = lambda h, m: datetime(2027, 1, 1, h, m, tzinfo=MARKET_TIMEZONE)  # noqa: E731
    # The trading runtime is paper and live trading is off: manual mode still runs.
    assert await pl.tick(settings, Calendar(), at(9, 0)) == "proposed"
    assert "place these on Kite" in sent[-1]
    assert await pl.tick(settings, Calendar(), at(9, 2)) == "open"
    assert await pl.tick(settings, Calendar(), at(15, 36)) == "read"
    assert await pl.tick(settings, Calendar(), at(15, 38)) == "open"  # read once

    async with SessionLocal() as session:
        plan = await pl.current_plan(session)
        assert plan["status"] == pm.OPEN and plan["lines"][0]["applied"] == 0  # read, not booked
        with pytest.raises(ValueError, match="not yet confirmed"):
            await pm.close_day(session, plan["id"], False, None, "done for today")
        edits = [
            {"n": r["n"], "filled": r["filled"], "average_price": r["average_price"]} for r in plan["reading"]["lines"]
        ]
        plan = await pm.confirm(session, plan["id"], edits, None, DAY)
        book_value = await pl.book(session)
        assert {(lot["symbol"], lot["quantity"]) for lot in book_value["lots"]} == {("DEF", 7), ("GHI", 10)}
        plan = await pm.close_day(session, plan["id"], False, None, "GHI did not fill in full")
        assert plan["status"] == pl.CLOSED
        assert "done" not in (await pl.book(session))["months"]["2027-01"]  # GHI's rest comes back next day
    await _clean()


@pytest.mark.asyncio
async def test_a_refused_manual_plan_does_not_use_an_attempt_and_is_tried_again(monkeypatch):
    await _clean()
    settings = SimpleNamespace(application_mode="PAPER", live_trading_enabled=False)
    async with SessionLocal() as session:
        await pl._put(session, pl.SETTINGS_KEY, {"enabled": True, "capital": 100000})
        await session.commit()

    async def telegram(_settings, text):  # noqa: ANN001
        return None

    monkeypatch.setattr(pm, "_send", telegram)

    async def not_logged_in(_settings):  # noqa: ANN001
        raise zr.ZerodhaError("Not logged in to Zerodha today.")

    async def effective(value):  # noqa: ANN001
        return value

    monkeypatch.setattr(zr.KiteReader, "connect", staticmethod(not_logged_in))
    monkeypatch.setattr("app.services.credential_store.effective_settings", effective)

    class Market:
        index_days = [date(2026, 12, 31)]
        symbols: dict = {}

        def members_on(self, _day):  # noqa: ANN001
            return 200

        def scores(self, _day):  # noqa: ANN001
            return [pd.Score(f"NSE_EQ|T{i:03d}", f"S{i:03d}", 1.0 - i / 100, 0.01) for i in range(200)]

        def close_on_or_before(self, _token, _day):  # noqa: ANN001
            return (Decimal("100"), _day)

    async def load_market(*_args, **_kwargs):
        return Market()

    monkeypatch.setattr("app.services.portfolio_runner.load_market", load_market)
    monkeypatch.setattr("app.services.swing_universe.nifty200", lambda: [])
    settings.upstox_nifty_benchmark_key = "NSE_INDEX|Nifty 50"

    at = lambda h, m: datetime(2027, 1, 1, h, m, tzinfo=MARKET_TIMEZONE)  # noqa: E731
    assert await pl.tick(settings, Calendar(), at(9, 0)) == "proposed"
    async with SessionLocal() as session:
        plan = await pl.current_plan(session)
        assert plan["status"] == pl.REJECTED and "Not logged in" in plan["refused"]
        assert (await pl.book(session))["months"]["2027-01"]["attempts"] == 0
    assert await pl.tick(settings, Calendar(), at(9, 4)) == "idle"  # not every two minutes
    assert await pl.tick(settings, Calendar(), at(9, 16)) == "proposed"
    await _clean()
