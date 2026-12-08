"""Jan 2027 SIP launch readiness (Stage 1).

The claims: a 2027 calendar confirmed in the database is usable only with its
holiday list; a confirmed split restates live lots once; Residents on Zerodha
pay no brokerage and still get a realised-gains ledger with no TDS taken; the
NIFTY 200 is part of the instrument master's coverage only when asked; the
flagship rules have drawdown halts; and Account 1 / Account 2 reconcile only
against their own desk's submissions.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from app.services import portfolio_desk as pd
from app.services import portfolio_live as pl
from app.services import portfolio_manual as pm
from app.services.broker_adapter import BUY, SELL
from app.services.swing_backtest import CostModel
from app.services.trading_calendar import TradingCalendar


def _env(**over):
    base = {
        "nse_holiday_overrides": "",
        "nse_special_sessions": "",
        "calendar_confirmed_years": {2026},
    }
    base.update(over)
    return SimpleNamespace(**base)


# ---------------------------------------------------------------- calendar


def test_a_2027_year_confirmed_without_holidays_still_fails_closed():
    calendar = TradingCalendar.from_settings_and_overrides(_env(), {"confirmed_years": [2027], "holidays": []})
    assert not calendar.year_is_usable(2027)
    assert calendar.session_for(date(2027, 1, 4)) is None


def test_a_2027_year_confirmed_with_its_circular_trades_and_keeps_its_holidays_closed():
    overrides = {
        "confirmed_years": [2027],
        "holidays": [{"date": "2027-01-26", "label": "Republic Day"}],
    }
    calendar = TradingCalendar.from_settings_and_overrides(_env(), overrides)
    assert calendar.year_is_usable(2027)
    assert calendar.session_for(date(2027, 1, 4)) is not None  # Monday
    assert calendar.session_for(date(2027, 1, 26)) is None
    assert calendar.closed_reason(date(2027, 1, 26)) == "Republic Day"
    assert calendar.year_is_usable(2026)  # the built-in year is untouched


def test_no_overrides_is_exactly_the_env_calendar():
    calendar = TradingCalendar.from_settings_and_overrides(_env(), None)
    assert calendar.year_is_usable(2026) and not calendar.year_is_usable(2027)


# ---------------------------------------------------------------- splits on live lots


def _event(**over):
    base = {
        "id": uuid4(),
        "instrument_token": "NSE_EQ|TECHM",
        "symbol": "TECHM",
        "ex_date": date(2026, 11, 30),
        "event_type": "SPLIT",
        "price_factor": Decimal("2"),
        "confirmed": True,
    }
    base.update(over)
    return SimpleNamespace(**base)


def test_a_confirmed_split_restates_older_lots_once():
    book = {
        "lots": [
            {"token": "NSE_EQ|TECHM", "symbol": "TECHM", "quantity": 10, "buy_date": "2026-06-01", "price": "1500"},
            {"token": "NSE_EQ|TECHM", "symbol": "TECHM", "quantity": 4, "buy_date": "2026-12-01", "price": "760"},
        ]
    }
    notes = pl.apply_split_adjustments(book, [_event()], date(2026, 12, 8))
    assert notes and book["lots"][0]["quantity"] == 20 and Decimal(book["lots"][0]["price"]) == Decimal("750.00")
    assert book["lots"][1]["quantity"] == 4  # bought after the ex-date
    assert pl.apply_split_adjustments(book, [_event()], date(2026, 12, 9)) == []
    assert book["lots"][0]["quantity"] == 20


def test_an_unconfirmed_or_future_split_changes_nothing():
    book = {"lots": [{"token": "NSE_EQ|TECHM", "symbol": "TECHM", "quantity": 10, "buy_date": "2026-06-01", "price": "1500"}]}
    pl.apply_split_adjustments(book, [_event(confirmed=False), _event(ex_date=date(2027, 2, 1))], date(2026, 12, 8))
    assert book["lots"][0]["quantity"] == 10


# ---------------------------------------------------------------- residents on Zerodha


def test_resident_zerodha_delivery_pays_no_brokerage_but_dp_on_sales():
    costs = pm.ZerodhaResidentCosts()
    base = CostModel(brokerage_per_order=Decimal("0"), dp_charge_per_sale=Decimal("15.93"))
    value = Decimal("100000")
    assert costs.buy(value) == base.buy(value)
    assert costs.sell(value) - costs.buy(value) < value * Decimal("0.0015") + Decimal("16")


async def test_desk_costs_follow_the_tax_regime_on_zerodha():
    nri = await pm.desk_costs(None, SimpleNamespace(broker=pm.ZERODHA, tax_regime=pm.NRI_TDS))
    resident = await pm.desk_costs(None, SimpleNamespace(broker=pm.ZERODHA, tax_regime=pm.RESIDENT))
    assert isinstance(nri, pm.ZerodhaNriCosts) and isinstance(resident, pm.ZerodhaResidentCosts)


def test_a_resident_sale_is_ledgered_with_no_tds_taken():
    book = pl.new_book(Decimal("100000"), date(2026, 12, 28))
    book["lots"] = [{"token": "NSE_EQ|ABC", "symbol": "ABC", "quantity": 10, "buy_date": "2026-06-01", "price": "1000"}]
    book["cash"] = "0"
    plan = {
        "id": uuid4().hex,
        "lines": [
            {
                "n": 1,
                "side": SELL,
                "token": "NSE_EQ|ABC",
                "symbol": "ABC",
                "quantity": 10,
                "filled": 10,
                "applied": 0,
                "average_price": "1200",
                "limit_price": "1195",
                "ref_price": "1200",
                "status": "PENDING",
            }
        ],
    }
    costs = pm.ZerodhaResidentCosts()
    booked = pm.book_confirmed(book, plan, costs, date(2027, 1, 1), pm.RESIDENT)
    assert booked["tds"] == "0"
    value = Decimal("12000")
    assert Decimal(book["cash"]) == (value - costs.sell(value)).quantize(pm.PAISA)
    entry = book["tax"]["entries"][-1]
    assert entry["estimated"] == "0" and Decimal(entry["short_gain"]) > 0
    assert pm.tax_summary(book)["tds_estimated"] == "0"


# ---------------------------------------------------------------- flagship halts


def test_every_live_rule_has_a_drawdown_halt():
    for variant in ("V1_MOM20", "V2_MOMLV20", "V3_SHARPE_MOM20", "V4_COMPACT_MOMLV12"):
        assert variant in pl.HALT_BUYS_DRAWDOWN


def test_v3_is_a_valid_live_rule():
    assert pl.PortfolioLiveSettings(variant="V3_SHARPE_MOM20").variant == "V3_SHARPE_MOM20"


# ---------------------------------------------------------------- instrument master


def test_nifty200_coverage_is_checked_only_when_asked(monkeypatch):
    from app.services import upstox_instruments as ui

    monkeypatch.setattr(ui, "configured_subscriptions", lambda _s: [])
    monkeypatch.setattr(ui, "_nifty200_keys", lambda: {"NSE_EQ|NEW"})
    settings = SimpleNamespace(upstox_nifty_benchmark_key="NSE_INDEX|Nifty 50")
    record = SimpleNamespace(configured_keys={"NSE_INDEX|Nifty 50": {"tick_size": 0.05}}, missing_keys=[])
    assert ui._uncovered_keys(settings, record) == []
    assert ui._uncovered_keys(settings, record, include_nifty200=True) == ["NSE_EQ|NEW"]


# ---------------------------------------------------------------- two Upstox accounts


async def test_a_desk_tagged_adapter_reconciles_only_its_desks_submissions(monkeypatch):
    from app.services import live_reconciliation as lr

    subs = [
        SimpleNamespace(
            id=uuid4(), client_order_id="a", status="ACCEPTED", broker="UPSTOX", desk="INTRADAY",
            broker_order_numbers=["1"], instrument_token="X", trading_symbol="X", quantity=1, canonical_side="BUY",
        ),
        SimpleNamespace(
            id=uuid4(), client_order_id="b", status="UNKNOWN", broker="UPSTOX", desk="SWING",
            broker_order_numbers=[], instrument_token="Y", trading_symbol="Y", quantity=1, canonical_side="BUY",
        ),
    ]

    class Scalars:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    class Session:
        calls = 0

        async def scalars(self, _query):
            Session.calls += 1
            return Scalars([] if Session.calls == 1 else subs)

    class Adapter:
        name = "UPSTOX"
        desk = "INTRADAY"

        async def normalised_orders(self):
            return []

        async def normalised_positions(self):
            return []

    monkeypatch.setattr(lr, "record_fills", lambda *_a, **_k: 0)
    report = await lr.reconcile_live_execution(Session(), Adapter(), only_this_broker=True)
    # The swing desk's UNKNOWN belongs to Account 2, not this book.
    assert report.unknown_orders == 0


# ---------------------------------------------------------------- V3/V4 build_plan, NAV cap, SIP peak, ticks, stale


def _sector_scores():
    # Put 6 banking stocks at the top of the ranking alongside 25 non-banking names
    # so V3 (cap 4/sector) and V4 (cap 2/sector, 12 stocks) must both skip excess banks.
    from app.services.sectors import SECTORS

    banks = [s for s, sec in SECTORS.items() if sec == "BANK"][:6]
    others = [s for s, sec in SECTORS.items() if sec not in {"BANK", "NBFC"}][:30]
    out: list[pd.Score] = []
    for idx, sym in enumerate(banks + others):
        out.append(pd.Score(f"NSE_EQ|{sym}", sym, 2.0 - idx * 0.03, 0.015 + (idx % 3) * 0.002))
    return out


def _plan_inputs(variant: str, ranking: list[pd.Score], **over) -> pl.PlanInputs:
    refs = {s.token: Decimal("100") for s in ranking}
    base = {
        "variant": variant,
        "ranking": ranking,
        "lots": [],
        "refs": refs,
        "signal_closes": dict(refs),
        "symbols": {s.token: s.symbol for s in ranking},
        "cash": Decimal("500000"),
        "capital": Decimal("500000"),
        "peak_value": Decimal("500000"),
        "band": Decimal("0.005"),
        "broker_holdings": {},
    }
    base.update(over)
    return pl.PlanInputs(**base)


def test_v3_and_v4_live_build_plan_enforce_sector_caps_and_tick_rounding():
    from app.services.sectors import SECTORS

    v3_rank = pd.rank("V3_SHARPE_MOM20", _sector_scores())
    ticks = {s.token: Decimal("0.10") for s in v3_rank}
    v3_plan = pl.build_plan(_plan_inputs("V3_SHARPE_MOM20", v3_rank, ticks=ticks), CostModel())
    v3_buys = [line for line in v3_plan["lines"] if line["side"] == BUY]
    assert len({line["token"] for line in v3_buys}) == 20
    assert len({line["token"] for line in v3_buys if SECTORS.get(line["symbol"]) == "BANK"}) <= 4
    # BUY @ 100 + 0.5% = 100.50; verify all limit prices sit on 0.10 tick multiples
    assert all(Decimal(line["limit_price"]) % Decimal("0.10") == 0 for line in v3_buys)

    v4_rank = pd.rank("V4_COMPACT_MOMLV12", _sector_scores())
    v4_plan = pl.build_plan(_plan_inputs("V4_COMPACT_MOMLV12", v4_rank), CostModel())
    v4_buys = [line for line in v4_plan["lines"] if line["side"] == BUY]
    assert len({line["token"] for line in v4_buys}) == 12
    assert len({line["token"] for line in v4_buys if SECTORS.get(line["symbol"]) == "BANK"}) <= 2


def test_order_cap_scales_with_growing_sip_nav():
    # Starting capital is ₹1L, but by Month 12 book value is ₹20L with all cash sitting in a top name.
    ranking = pd.rank("V3_SHARPE_MOM20", [pd.Score(f"NSE_EQ|S{i:02d}", f"S{i:02d}", 1.0 - i / 100, 0.01) for i in range(45)])
    lots = [
        {"token": s.token, "symbol": s.symbol, "quantity": 950, "buy_date": "2026-06-01", "price": "100"}
        for s in ranking[:19]
    ]
    lots.append({"token": "NSE_EQ|OLD", "symbol": "OLD", "quantity": 1000, "buy_date": "2026-06-01", "price": "100"})
    refs = {lot["token"]: Decimal("100") for lot in lots}
    refs.update({s.token: Decimal("100") for s in ranking})
    broker = {lot["token"]: lot["quantity"] for lot in lots}
    plan = pl.build_plan(
        _plan_inputs(
            "V3_SHARPE_MOM20",
            ranking,
            lots=lots,
            refs=refs,
            signal_closes=dict(refs),
            symbols={**{s.token: s.symbol for s in ranking}, "NSE_EQ|OLD": "OLD"},
            cash=Decimal("200000"),
            capital=Decimal("100000"),
            peak_value=Decimal("2200000"),
            broker_holdings=broker,
        ),
        CostModel(),
    )
    # 10% of ~22L NAV = ₹2.2L cap (> 1000 * 100 = ₹1L), so OLD sells in 1 slice instead of 10 tiny ₹10k slices.
    old_sells = [line for line in plan["lines"] if line["symbol"] == "OLD"]
    assert len(old_sells) == 1 and old_sells[0]["quantity"] == 1000


def test_scale_peak_for_inflow_preserves_drawdown_ratio():
    book = {"peak_value": "200000.00", "last_value": "160000.00"}  # 20% drawdown before SIP
    pl._scale_peak_for_inflow(book, Decimal("100000"))
    new_val = Decimal("160000.00") + Decimal("100000")
    new_dd = Decimal("1") - new_val / Decimal(book["peak_value"])
    assert abs(new_dd - Decimal("0.20")) < Decimal("0.001")


# ---------------------------------------------------------------- UPSTOX execute + close hardening


async def test_execute_blocks_buys_until_synced_sells_finish_and_releases_rejected_buy_cash(monkeypatch):
    from app.services import portfolio_manual as pm

    sells_sent = []
    buys_sent = []

    async def fake_live_controls(_session):
        return SimpleNamespace(execution_approval_mode="MANUAL")

    async def fake_sync(_session, _adapter, _plan):
        return {}

    async def fake_submissions(_session, plan):
        out = {}
        for line in plan["lines"]:
            sid = line.get("submission_id")
            if not sid:
                continue
            out[sid] = SimpleNamespace(
                id=sid,
                status="REJECTED" if line["symbol"] == "BUY1" else "ACCEPTED",
                broker_status="REJECTED" if line["symbol"] == "BUY1" else "OPEN",
                broker_order_numbers=[sid],
            )
        return out

    async def fake_send(_session, _settings, _adapter, _redis, _controls, plan, line):
        line["status"] = pl.L_SENT
        line["submission_id"] = str(uuid4())
        if line["side"] == SELL:
            sells_sent.append(line["symbol"])
        else:
            buys_sent.append(line["symbol"])

    monkeypatch.setattr("app.services.live_risk.live_controls", fake_live_controls)
    monkeypatch.setattr(pl, "_sync", fake_sync)
    monkeypatch.setattr(pl, "_submissions", fake_submissions)
    monkeypatch.setattr(pl, "_send", fake_send)
    monkeypatch.setattr(pl, "live_settings", lambda _s: _async_return(pl.PortfolioLiveSettings(broker="ROUTED", mode="APPROVE_AND_SEND")))
    monkeypatch.setattr(pm, "desk_costs", lambda _s, _c: _async_return(CostModel()))
    monkeypatch.setattr(pl, "book", lambda _s: _async_return(pl.new_book(Decimal("12000"), date(2027, 1, 1))))

    # Part 1: sell sent -> subs says sell is OPEN -> buys must wait.
    plan1 = {
        "id": uuid4().hex,
        "lines": [
            {"n": 1, "side": SELL, "token": "T1", "symbol": "SELL1", "quantity": 10, "limit_price": "100", "status": pl.L_PENDING, "filled": 0, "applied": 0},
            {"n": 2, "side": BUY, "token": "T2", "symbol": "BUY1", "quantity": 100, "limit_price": "100", "status": pl.L_PENDING, "filled": 0, "applied": 0},
        ],
        "warnings": [],
    }
    await pl.execute(None, None, None, None, plan1)
    assert sells_sent == ["SELL1"] and buys_sent == []

    # Part 2: no open sells; ₹12,000 cash fits one ₹10,000 buy. BUY1 is synchronously REJECTED, freeing cash for BUY2!
    plan2 = {
        "id": uuid4().hex,
        "lines": [
            {"n": 1, "side": BUY, "token": "T2", "symbol": "BUY1", "quantity": 100, "limit_price": "100", "status": pl.L_PENDING, "filled": 0, "applied": 0},
            {"n": 2, "side": BUY, "token": "T3", "symbol": "BUY2", "quantity": 100, "limit_price": "100", "status": pl.L_PENDING, "filled": 0, "applied": 0},
        ],
        "warnings": [],
    }
    await pl.execute(None, None, None, None, plan2)
    assert buys_sent == ["BUY1", "BUY2"]


async def _async_return(val):
    return val


async def test_close_handles_failed_cancel_and_stale_day_rollover_and_books_tax(monkeypatch):
    from app.services import portfolio_manual as pm

    sub_id = str(uuid4())
    book_state = pl.new_book(Decimal("100000"), date(2026, 12, 28))
    book_state["lots"] = [{"token": "T1", "symbol": "SELL1", "quantity": 10, "buy_date": "2026-06-01", "price": "100"}]
    book_state["cash"] = "0"

    saved = {}

    async def fake_put(_s, _k, val):
        saved["book"] = val

    async def fake_save(_s, plan, _event=None):
        saved["plan"] = plan

    monkeypatch.setattr(pl, "live_settings", lambda _s: _async_return(pl.PortfolioLiveSettings(broker="ROUTED", mode="APPROVE_AND_SEND", tax_regime=pm.NRI_TDS)))
    monkeypatch.setattr(pm, "desk_costs", lambda _s, _c: _async_return(CostModel()))
    monkeypatch.setattr(pl, "book", lambda _s: _async_return(book_state))
    monkeypatch.setattr(pl, "_put", fake_put)
    monkeypatch.setattr(pl, "save_plan", fake_save)

    class FailCancelAdapter:
        async def normalised_orders(self):
            return [SimpleNamespace(broker_order_id="BRK1", client_order_id=None, status="PARTIAL", filled_quantity=5, average_price=Decimal("150"))]

        async def cancel(self, _oid):
            return False, "rate limited"

    sub = SimpleNamespace(
        id=sub_id,
        client_order_id="c1",
        status="ACCEPTED",
        broker_status="PARTIAL",
        broker_order_numbers=["BRK1"],
        filled_quantity=5,
        average_fill_price=Decimal("150"),
        fill_seen_at=None,
    )
    plan = {
        "id": uuid4().hex,
        "month": "2027-01",
        "lines": [
            {"n": 1, "side": SELL, "token": "T1", "symbol": "SELL1", "quantity": 10, "limit_price": "150", "status": pl.L_SENT, "submission_id": sub_id, "filled": 0, "applied": 0}
        ],
        "warnings": [],
    }
    monkeypatch.setattr(pl, "_submissions", lambda _s, _p: _async_return({sub_id: sub}))
    monkeypatch.setattr("app.services.live_fills.record_fills", lambda *_a, **_k: 1)

    await pl.close(None, FailCancelAdapter(), plan, date(2027, 1, 1), stale=False)
    assert plan["status"] == pl.CLOSING
    assert not plan["lines"][0].get("cancel_sent")  # failed cancel retries next tick!
    assert len(book_state["tax"]["entries"]) == 1  # NRI TDS booked incrementally on partial fill!

    # Next trading day: order is no longer in broker day book -> stale=True settles it instead of deadlocking CLOSING!
    class EmptyNextDayAdapter:
        async def normalised_orders(self):
            return []

    await pl.close(None, EmptyNextDayAdapter(), plan, date(2027, 1, 1), stale=True)
    assert plan["status"] == pl.CLOSED


# ---------------------------------------------------------------- 2027 RollingIndicatorEngine + readiness + calendar


def test_rolling_indicator_engine_accepts_2027_candles_with_confirmed_calendar():
    from zoneinfo import ZoneInfo

    from app.services.market_calculations import CompletedCandle
    from app.services.rolling_indicators import RollingIndicatorEngine

    ist = ZoneInfo("Asia/Kolkata")
    cal = TradingCalendar.from_settings_and_overrides(
        _env(), {"confirmed_years": [2027], "holidays": [{"date": "2027-01-26", "label": "Republic Day"}]}
    )
    eng = RollingIndicatorEngine(
        opening_range_minutes=15, fast_ema_period=9, slow_ema_period=21, volume_lookback=20, calendar=cal
    )
    opened = datetime(2027, 1, 4, 9, 15, tzinfo=ist).astimezone(UTC)
    bar = CompletedCandle(
        instrument_token="NSE_EQ|TEST",
        timeframe_seconds=60,
        opened_at=opened,
        closed_at=opened + timedelta(minutes=1),
        open=Decimal("100"),
        high=Decimal("102"),
        low=Decimal("99"),
        close=Decimal("101"),
        volume=1000,
        tick_count=5,
    )
    snap = eng.update(bar)
    assert snap["last_close"] == 101.0


async def test_live_readiness_passes_when_only_portfolio_desk_has_a_broker(monkeypatch):
    from app.api.routes.settings import DEFAULT_TRADING_CONTROLS
    from app.services import live_readiness

    class FakeSession:
        async def execute(self, _q):
            return object()

        async def scalar(self, q):
            from app.db.models import ExecutionReconciliation, LiveActivation

            ent = q.column_descriptions[0]["entity"]
            if ent is ExecutionReconciliation:
                return SimpleNamespace(safe_to_trade=True, detail="ok", created_at=datetime.now(UTC))
            if ent is LiveActivation:
                return SimpleNamespace(expires_at=datetime.now(UTC), revoked_at=None)
            return None

        async def get(self, _e, _k):
            return SimpleNamespace(value={**DEFAULT_TRADING_CONTROLS, "live_broker": "NONE", "portfolio_live_broker": "UPSTOX"})

    class FakeRedis:
        async def ping(self):
            return True

        async def aclose(self):
            return None

    monkeypatch.setattr(live_readiness.Redis, "from_url", lambda *_a, **_k: FakeRedis())
    env_live = SimpleNamespace(
        application_mode="LIVE", live_trading_enabled=True, live_compliance_approved=True, live_static_ip_verified=True, redis_url="redis://x"
    )
    report = await live_readiness.inspect_live_readiness(FakeSession(), env_live)
    gates = {g.key: g for g in report.gates}
    assert gates["broker_selected"].passed is True and "UPSTOX" in gates["broker_selected"].detail


async def test_save_calendar_rejects_bare_2027_confirmation_without_holidays():
    from fastapi import HTTPException

    from app.api.routes.portfolio import CalendarOverridesRequest, save_calendar

    try:
        await save_calendar(
            CalendarOverridesRequest(confirmed_years=[2027], holidays=[], reason="NSE 2027 circular check"),
            session=None,
            user=SimpleNamespace(id=uuid4()),
        )
    except HTTPException as exc:
        assert exc.status_code == 422
    else:
        raise AssertionError("Expected HTTP 422 when confirming 2027 without holidays")
