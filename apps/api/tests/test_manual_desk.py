"""The Manual Desk, Phase 1: its settings, universe, NSE readers and history checks.

The claims that matter: nothing in it can reach a broker; a source that changed
or failed is reported, never read as a quiet day; every limit follows the
capital; and the history fetch waits for the market to close.
"""

from __future__ import annotations

import ast
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import BackgroundTasks, HTTPException
from pydantic import ValidationError
from sqlalchemy import delete, func, select

from app.api.routes import manual_desk as routes
from app.core.config import get_settings
from app.db.models import ApplicationSetting, AuditLog, ManualNews, MarketCandle
from app.db.session import SessionLocal
from app.services import swing_tools, watchlist_store
from app.services.manual_desk import collect, config, history, nse, universe
from app.services.market_calculations import MARKET_TIMEZONE

APP = Path(__file__).resolve().parents[1] / "app"
ADMIN = SimpleNamespace(id=None)
INFY = universe.Share("NSE_EQ|INE009A01021", "INFY", "Infosys Ltd.", "Information Technology")
TOKENS = ["NSE_EQ|INE000MANUA1", "NSE_EQ|INE000MANUA2", "NSE_EQ|INE000MANUA3"]
INDEX = "NSE_INDEX|Manual Test"
KEYS = (config.SETTINGS_KEY, collect.SOURCES_KEY, history.HISTORY_KEY, swing_tools.JOBS_KEY)
TODAY = date(2026, 12, 24)


async def _clear() -> None:
    async with SessionLocal() as session:
        await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key.in_(KEYS)))
        await session.execute(delete(ManualNews))
        await session.execute(delete(MarketCandle).where(MarketCandle.instrument_token.in_([*TOKENS, INDEX])))
        await session.commit()


@pytest.fixture
async def clean():
    await _clear()
    yield
    await _clear()


# --- it cannot reach a broker ---------------------------------------------------------------


def test_no_module_of_the_desk_imports_an_order_or_live_module():
    """Direct imports: the shared candle code brings its own, none of which the desk can name here."""
    banned = (
        "live",
        "oms",
        "broker",
        "upstox_orders",
        "fyers",
        "firstock",
        "zerodha",
        "upstox_oauth",
        "telegram_webhook",
    )
    files = [*(APP / "services" / "manual_desk").glob("*.py"), APP / "api" / "routes" / "manual_desk.py"]
    assert len(files) >= 7
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                names = [f"{node.module}.{alias.name}" for alias in node.names]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            for name in names:
                parts = name.split(".")
                assert not (parts[0] == "app" and any(p.startswith(banned) for p in parts)), (
                    f"{path.name} imports {name}"
                )


# --- settings -------------------------------------------------------------------------------


def test_the_approved_allocation_at_five_lakh_and_one_crore():
    assert config.limits(config.ManualDeskSettings()) == {
        "risk_per_trade": 3750,
        "max_position": 100_000,
        "max_sector": 150_000,
        "max_open_risk": 20_000,
        "monthly_loss_stop": 30_000,
    }
    assert config.limits(config.ManualDeskSettings(capital=10_000_000))["risk_per_trade"] == 75_000


@pytest.mark.parametrize(
    "bad",
    [
        {"capital": 0},
        {"capital": float("nan")},
        {"risk_per_trade_percent": 3, "max_open_risk_percent": 1},
        {"max_position_percent": 40},
        {"invested_weak_percent": 60},
        {"ai_model": "something-else"},
        {"candidates": 500},
        {"unknown": 1},
    ],
)
def test_settings_that_contradict_themselves_are_refused(bad):
    with pytest.raises(ValidationError):
        config.ManualDeskSettings(**bad)


async def test_the_desk_starts_off_and_a_save_is_kept_and_audited(clean):
    async with SessionLocal() as session:
        view = await routes.get_settings(session, ADMIN)
        assert view["settings"]["enabled"] is False and view["settings"]["capital"] == 500_000
        request = routes.ManualSettingsRequest(enabled=True, capital=2_000_000, reason="Paper with twenty lakh")
        await routes.save_settings(request, session, ADMIN)
    async with SessionLocal() as session:
        saved = await config.load(session)
        assert saved.enabled and saved.capital == 2_000_000
        row = await session.get(ApplicationSetting, config.SETTINGS_KEY)
        assert "reason" not in row.value
        audit = await session.scalar(
            select(AuditLog)
            .where(AuditLog.event_type == "settings.manual_desk_changed")
            .order_by(AuditLog.created_at.desc())
            .limit(1)
        )
        assert audit.metadata_json["reason"] == "Paper with twenty lakh"


# --- universe -------------------------------------------------------------------------------


def test_sectors_come_from_nse_and_a_changed_isin_is_found_by_symbol():
    assert universe.describe(INFY.instrument_token).sector == "Information Technology"
    moved = universe.describe("NSE_EQ|INE009A09999", symbol="INFY")
    assert (moved.instrument_token, moved.sector) == ("NSE_EQ|INE009A09999", "Information Technology")
    assert universe.describe("NSE_EQ|INE000MANUA1", "NEWCO").sector == universe.UNKNOWN_SECTOR


def test_every_top_traded_share_has_one_of_nses_sectors():
    nse_sectors = {row["Industry"] for row in universe._rows("nifty_total_market.csv")}
    for row in universe._rows("top_traded_500.csv"):
        assert universe.describe(f"NSE_EQ|{row['ISIN Code']}").sector in nse_sectors, row["Symbol"]


async def test_the_universe_is_the_saved_watchlist_without_indices(monkeypatch):
    async def saved(session):  # noqa: ANN001, ARG001
        return SimpleNamespace(instruments=[INFY.instrument_token, "NSE_INDEX|Nifty 50", INFY.instrument_token])

    monkeypatch.setattr(watchlist_store, "load", saved)
    found = await universe.shares(None, get_settings(), config.ManualDeskSettings())
    assert [share.symbol for share in found] == ["INFY"]
    assert len(await universe.shares(None, get_settings(), config.ManualDeskSettings(universe="NIFTY200"))) == 200


# --- reading NSE (shapes seen on 24 Dec 2026) -----------------------------------------------


def _filing(**changes) -> dict:
    return {
        "seq_id": "106896899",
        "an_dt": "24-Dec-2026 13:49:47",
        "symbol": "INFY",
        "sm_isin": "INE009A01021",
        "desc": "Bagging/Receiving of orders/contracts",
        "attchmntText": "Infosys Limited has informed the Exchange about an order",
        "attchmntFile": "https://nsearchives.nseindia.in/corporate/x.pdf",
    } | changes


def test_filings_keep_our_shares_and_drop_paperwork():
    rows = [
        _filing(),
        _filing(seq_id="2", desc="Trading Window"),
        _filing(seq_id="3", symbol="OTHER", sm_isin="INE999Z01011"),
        _filing(seq_id="4", attchmntFile="https://nseindia.com.evil.example/x.pdf"),
        _filing(seq_id="5", attchmntFile="javascript:alert(1)"),
    ]
    items = nse.parse_filings(rows, [INFY])
    assert [item.external_id for item in items] == ["106896899", "4", "5"]
    assert items[0].url == "https://nsearchives.nseindia.in/corporate/x.pdf"
    assert items[1].url is None and items[2].url is None
    assert items[0].published_at == datetime(2026, 12, 24, 13, 49, 47, tzinfo=MARKET_TIMEZONE)


FLOWS = [
    {"buyValue": "12905.22", "category": "DII", "date": "23-Dec-2026", "netValue": "160.5", "sellValue": "12744.72"},
    {
        "buyValue": "10,367.89",
        "category": "FII/FPI",
        "date": "23-Dec-2026",
        "netValue": "-14.33",
        "sellValue": "10382.22",
    },
]


def test_fii_dii():
    items = {item.category: item for item in nse.parse_fii_dii(FLOWS)}
    assert items["FII"].detail["net"] == -14.33 and "sold" in items["FII"].headline
    assert items["DII"].external_id == "2026-12-23:DII"


DEAL = {
    "buySell": "BUY",
    "clientName": "A FUND",
    "date": "23-Dec-2026",
    "name": "Infosys",
    "qty": "3340000",
    "remarks": None,
    "symbol": "INFY",
    "watp": "523.9",
}


def test_deals_have_a_stable_identity():
    body = {"BULK_DEALS_DATA": [DEAL, DEAL | {"symbol": "OTHER"}], "BLOCK_DEALS_DATA": [DEAL]}
    first, second = nse.parse_deals(body, [INFY]), nse.parse_deals(body, [INFY])
    assert [item.kind for item in first] == [nse.BULK, nse.BLOCK]
    assert [item.external_id for item in first] == [item.external_id for item in second]
    assert first[0].detail["value"] == 1_749_826_000


def _meeting(day: date, symbol: str = "INFY", **changes) -> dict:
    return {
        "bm_symbol": symbol,
        "bm_date": f"{day:%d-%b-%Y}",
        "bm_purpose": "Financial Results",
        "bm_desc": "To consider the financial results",
        "sm_isin": "INE009A01021",
        "bm_timestamp": "20-Dec-2026 18:00:00",
    } | changes


def _event(day: date, symbol: str = "INFY", **changes) -> dict:
    return {"symbol": symbol, "purpose": "Financial Results", "bm_desc": "", "date": f"{day:%d-%b-%Y}"} | changes


def _listed(symbol: str, isin: str) -> dict:
    return {"symbol": symbol, "isin": isin, "survDesc": "Stage I"}


ASM = {"longterm": {"data": [_listed("INFY", "INE009A01021")]}, "shortterm": {"data": []}}


def test_surveillance_is_one_record_a_day():
    item = nse.parse_surveillance(ASM, [_listed("AGSTRA", "INE583L01014")], TODAY)
    assert set(item.detail["shares"]) == {INFY.instrument_token, "NSE_EQ|INE583L01014"}


@pytest.mark.parametrize(
    "read",
    [
        lambda: nse.parse_filings({"error": "x"}, [INFY]),
        lambda: nse.parse_filings([{"renamed": 1}], [INFY]),
        lambda: nse.parse_filings([_filing(an_dt="yesterday")], [INFY]),
        lambda: nse.parse_fii_dii([]),
        lambda: nse.parse_fii_dii(FLOWS[:1]),
        lambda: nse.parse_deals([], [INFY]),
        lambda: nse.parse_surveillance({"longterm": {"data": []}, "shortterm": {"data": []}}, [], TODAY),
        lambda: nse.parse_surveillance({"longterm": {}, "shortterm": {"data": []}}, [], TODAY),
    ],
)
def test_an_unknown_answer_is_a_failure_not_a_quiet_day(read):
    with pytest.raises(nse.NseFormatError):
        read()


# --- collecting -----------------------------------------------------------------------------


@pytest.fixture
def exchange(monkeypatch):
    """NSE's website, answering as it did on 24 Dec 2026. ``broken`` paths return a 503."""
    broken: set[str] = set()
    bodies = {
        nse.COOKIE_PAGE: {},
        "/api/corporate-announcements": [_filing()],
        "/api/fiidiiTradeReact": FLOWS,
        "/api/snapshot-capital-market-largedeal": {"BULK_DEALS_DATA": [DEAL], "BLOCK_DEALS_DATA": []},
        "/api/reportASM": ASM,
        "/api/reportGSM": [],
        "/api/reportESM": [{"isin": "INE000ESM001", "symbol": "ESMCO", "survDesc": "ESM - Stage I"}],
        nse.FEED_PATHS[nse.BOARD]: [],
        nse.FEED_PATHS[nse.EVENTS]: [],
    }
    due = datetime.now(MARKET_TIMEZONE).date() + timedelta(days=10)
    bodies[nse.FEED_PATHS[nse.BOARD]] = [_meeting(due)]
    bodies[nse.FEED_PATHS[nse.EVENTS]] = [_event(due)]

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in broken:
            return httpx.Response(503)
        body = bodies[path]
        if path in nse.FEED_PATHS.values():
            asked = request.url.params
            since, to = (datetime.strptime(asked[name], "%d-%m-%Y").date() for name in ("from_date", "to_date"))
            name = "bm_date" if path == nse.FEED_PATHS[nse.BOARD] else "date"
            body = [row for row in body if since <= datetime.strptime(row[name], "%d-%b-%Y").date() <= to]
        return httpx.Response(200, json=body)

    async def shares(session, settings, desk):  # noqa: ANN001, ARG001
        return [INFY]

    # The real client, so its cookie read and its closing are part of what is tested.
    monkeypatch.setattr(nse, "open_client", partial(nse.open_client, httpx.MockTransport(answer)))
    monkeypatch.setattr(universe, "shares", shares)
    return broken


async def _count() -> int:
    """The facts stored; the notes of each read attempt are not counted."""
    async with SessionLocal() as session:
        query = select(func.count()).select_from(ManualNews).where(ManualNews.kind != nse.SOURCE_READ)
        return await session.scalar(query)


async def test_nothing_is_read_while_the_desk_is_off(clean, exchange):
    assert await collect.run(get_settings()) is None
    assert await _count() == 0


async def test_reading_twice_stores_once(clean, exchange):
    state = await collect.run(get_settings(), only_if_enabled=False)
    assert all(source["ok"] for source in state.values()) and set(state) == set(collect.SOURCES)
    stored = await _count()
    await collect.run(get_settings(), only_if_enabled=False)
    assert await _count() == stored == 6
    async with SessionLocal() as session:
        view = await collect.market_view(session, get_settings())
    assert [row["symbol"] for row in view["filings"]] == ["INFY"]
    assert view["surveillance"]["shares"] == [{"symbol": "INFY", "measure": "Stage I"}]
    assert len(view["flows"]) == 2 and len(view["deals"]) == 1


async def test_one_failed_source_keeps_its_last_good_time_and_the_others_go_on(clean, exchange):
    good = await collect.run(get_settings(), only_if_enabled=False)
    exchange.add("/api/reportGSM")  # half of the surveillance list is not a list
    state = await collect.run(get_settings(), only_if_enabled=False)
    assert state["surveillance"]["ok"] is False
    assert state["surveillance"]["last_ok"] == good["surveillance"]["last_ok"]
    assert state["filings"]["ok"] and state["deals"]["ok"]


async def test_nse_out_of_reach_fails_every_source(clean, exchange, monkeypatch):
    async def refuse():
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(nse, "open_client", refuse)
    state = await collect.run(get_settings(), only_if_enabled=False)
    assert [source["ok"] for source in state.values()] == [False] * 5


def test_a_missed_evening_is_caught_up_but_never_more_than_a_week():
    def since(day: int) -> date:
        return collect._since({"filings": {"last_ok": f"2026-12-{day:02d}T12:00:00+00:00"}}, TODAY)

    assert since(22) == date(2026, 12, 22)
    assert since(1) == collect._since({}, TODAY) == date(2026, 12, 17)


# --- price history --------------------------------------------------------------------------


def test_what_counts_as_enough_history():
    days = [TODAY - timedelta(days=n) for n in reversed(range(400))]
    assert history.judge(0, None, None, days) == "empty"
    assert history.judge(400, days[0], days[-1], days) == "ready"
    assert history.judge(395, days[0], days[-1], days) == "ready"
    assert history.judge(394, days[0], days[-1], days) == "gaps"
    assert history.judge(249, days[-249], days[-1], days) == "short"
    assert history.judge(399, days[0], days[-2], days) == "stale"


async def _candles(token: str, closes: list[int]) -> None:
    async with SessionLocal() as session:
        for back, close in enumerate(reversed(closes)):
            day = TODAY - timedelta(days=back)
            price = Decimal(close)
            session.add(
                MarketCandle(
                    instrument_token=token,
                    timeframe_seconds=86400,
                    session_date=day,
                    opened_at=datetime.combine(day, time(9, 15), tzinfo=MARKET_TIMEZONE),
                    closed_at=datetime.combine(day, time(15, 30), tzinfo=MARKET_TIMEZONE),
                    open=price,
                    high=price,
                    low=price,
                    close=price,
                    volume=1000,
                    tick_count=1,
                )
            )
        await session.commit()


async def test_history_and_splits_are_read_from_stored_candles(clean):
    await _candles(INDEX, [100] * 260)
    await _candles(TOKENS[0], [100] * 100 + [50] * 160)  # a 1:1 bonus
    await _candles(TOKENS[1], [100] * 3 + [80] * 3)  # a 1:4 bonus, or a bad day
    async with SessionLocal() as session:
        found = await history.histories(session, TOKENS, INDEX, TODAY)
        splits = await history.suspected_splits(session, TOKENS, TODAY)
    assert [found[token].status for token in TOKENS] == ["ready", "short", "empty"]
    assert [(row["factor"], row["adjusted"], row["confirmed"]) for row in splits] == [
        (1.25, False, False),
        (2.0, True, False),
    ]


async def _start_fetch() -> BackgroundTasks:
    background = BackgroundTasks()
    async with SessionLocal() as session:
        await routes.fetch_history(background, session, get_settings(), ADMIN)
    return background


async def test_the_fetch_is_refused_in_market_hours_and_never_runs_twice(clean, monkeypatch):
    monkeypatch.setattr(swing_tools, "market_hours", lambda now=None: True)
    with pytest.raises(HTTPException) as refused:
        await _start_fetch()
    assert refused.value.status_code == 409
    monkeypatch.setattr(swing_tools, "market_hours", lambda now=None: False)
    assert len((await _start_fetch()).tasks) == 1
    with pytest.raises(HTTPException, match="already running"):
        await _start_fetch()


async def test_the_fetch_asks_only_for_shares_that_need_it_and_sends_no_token(clean, monkeypatch):
    await _candles(INDEX, [100] * 260)
    await _candles(TOKENS[0], [100] * 260)
    asked = {}

    async def shares(session, settings, desk):  # noqa: ANN001, ARG001
        return [universe.describe(token) for token in TOKENS]

    async def backfill(tokens, start, end, *, access_token):  # noqa: ANN001
        asked.update(tokens=tokens, access_token=access_token, days=(end - start).days)
        return SimpleNamespace(total_stored=900, failures={})

    async def ready(session, tokens, benchmark, today):  # noqa: ANN001, ARG001
        return await real(session, tokens, INDEX, TODAY)

    real = history.histories
    monkeypatch.setattr(swing_tools, "market_hours", lambda now=None: False)
    monkeypatch.setattr(universe, "shares", shares)
    monkeypatch.setattr(history, "backfill_daily_range", backfill)
    monkeypatch.setattr(history, "histories", ready)
    await _start_fetch()
    await history.fetch(get_settings())
    assert asked == {"tokens": TOKENS[1:], "access_token": None, "days": history.HISTORY_DAYS - 1}
    async with SessionLocal() as session:
        job = await history.job_state(session)
    assert job["status"] == "done" and "900 new daily candles" in job["detail"]
