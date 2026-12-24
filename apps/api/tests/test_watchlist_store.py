"""Strategies > Subscriptions: the intraday watchlist and benchmark from the screen.

The claims that matter: with nothing saved every reader sees ``.env``; a saved
list replaces both the subscriptions and the benchmark; a search shows NSE's
official company name so a share cannot be added by mistake; only known NSE
equities and listed benchmarks can be saved; and a save needs a confirmation
and a reason and is audited with what was added and removed.
"""

from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.api.routes import watchlist as routes
from app.core.config import get_settings
from app.db.models import ApplicationSetting, AuditLog, User, UserRole
from app.db.session import SessionLocal
from app.services import user_admin, watchlist_store
from app.services.watchlist_store import Listing, SavedWatchlist

ADANIPORTS = "NSE_EQ|INE742F01042"
OUTSIDE = "NSE_EQ|INE000TEST01"


@pytest.fixture(autouse=True)
def small_master(monkeypatch):
    """Upstox's list stood in for by two entries; no download in tests."""

    async def master(force=False):
        return (
            {
                OUTSIDE: Listing(OUTSIDE, "TESTCO", "TEST COMPANY LIMITED", False, "Upstox NSE list"),
                ADANIPORTS: Listing(ADANIPORTS, "ADANIPORTS", "ADANI PORT & SEZ LTD", False, "Upstox NSE list"),
            },
            {"NSE_INDEX|Nifty 50": "Nifty 50", "NSE_INDEX|Nifty Bank": "Nifty Bank"},
        )

    monkeypatch.setattr(watchlist_store, "_upstox_master", master)


@pytest.fixture
async def admin():
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, watchlist_store.WATCHLIST_KEY)
        saved = row.value if row is not None else None
        user = await user_admin.create_user(
            session, f"wl-{uuid4().hex[:10]}@test.invalid", "correct horse battery", UserRole.ADMIN
        )
        await session.commit()
        await session.refresh(user)
    yield user
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, watchlist_store.WATCHLIST_KEY)
        if saved is None and row is not None:
            await session.delete(row)
        elif saved is not None:
            if row is None:
                session.add(ApplicationSetting(key=watchlist_store.WATCHLIST_KEY, value=saved))
            else:
                row.value, row.updated_by_user_id = saved, None
        await session.execute(delete(AuditLog).where(AuditLog.user_id == user.id))
        await session.flush()
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


def test_nothing_saved_means_the_environment_applies():
    settings = get_settings()
    assert watchlist_store.apply(settings, None) is settings


def test_a_saved_list_replaces_the_subscriptions_and_the_benchmark():
    settings = get_settings().model_copy(update={"upstox_subscriptions": "NSE_EQ|A,NSE_EQ|B"})
    applied = watchlist_store.apply(
        settings, SavedWatchlist(instruments=[ADANIPORTS, OUTSIDE], benchmark="NSE_INDEX|Nifty Bank")
    )
    assert applied.upstox_subscriptions == f"{ADANIPORTS},{OUTSIDE}"
    assert applied.upstox_nifty_benchmark_key == "NSE_INDEX|Nifty Bank"
    assert settings.upstox_subscriptions == "NSE_EQ|A,NSE_EQ|B"


async def test_a_symbol_search_shows_the_official_company_name():
    (first, *_) = await watchlist_store.search("adaniports")
    assert first.symbol == "ADANIPORTS"
    assert first.name == "Adani Ports and Special Economic Zone Ltd."
    assert first.in_nifty200 and first.instrument_key == ADANIPORTS


async def test_a_name_search_finds_the_share_and_nifty200_comes_first():
    results = await watchlist_store.search("adani ports")
    assert results[0].symbol == "ADANIPORTS"
    outside = await watchlist_store.search("TESTCO")
    assert outside[0].instrument_key == OUTSIDE and not outside[0].in_nifty200
    assert await watchlist_store.search("a") == []


@pytest.mark.parametrize(
    ("instruments", "benchmark", "message"),
    [
        ([], "NSE_INDEX|Nifty 50", "at least one"),
        (["NSE_EQ|NOT-A-REAL-KEY"], "NSE_INDEX|Nifty 50", "Not an NSE equity"),
        ([ADANIPORTS], "NSE_INDEX|Made Up", "benchmark"),
        ([ADANIPORTS], "NSE_INDEX|Nifty 500", "does not list"),
    ],
)
async def test_unknown_shares_and_benchmarks_are_refused(instruments, benchmark, message):
    with pytest.raises(watchlist_store.WatchlistError, match=message):
        await watchlist_store.validate(instruments, benchmark)


async def test_duplicates_are_dropped_and_order_is_kept():
    saved = await watchlist_store.validate([OUTSIDE, ADANIPORTS, OUTSIDE], "NSE_INDEX|Nifty 50")
    assert saved.instruments == [OUTSIDE, ADANIPORTS]


async def test_a_save_needs_confirmation(admin):
    async with SessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await routes.save(
                routes.SaveRequest(instruments=[ADANIPORTS], benchmark="NSE_INDEX|Nifty 50", reason="x"),
                session,
                get_settings(),
                admin,
            )
    assert refused.value.status_code == 422


async def test_a_save_is_stored_audited_and_shown_and_reset_returns_to_env(admin):
    settings = get_settings().model_copy(update={"upstox_subscriptions": OUTSIDE})
    async with SessionLocal() as session:
        view = await routes.save(
            routes.SaveRequest(
                instruments=[OUTSIDE, ADANIPORTS], benchmark="NSE_INDEX|Nifty 50", reason="add ports", confirm=True
            ),
            session,
            settings,
            admin,
        )
    assert view.source == "screen"
    assert [share.symbol for share in view.shares] == ["TESTCO", "ADANIPORTS"]
    assert view.shares[1].name == "Adani Ports and Special Economic Zone Ltd."
    async with SessionLocal() as session:
        entry = await session.scalar(
            select(AuditLog).where(AuditLog.user_id == admin.id, AuditLog.event_type == "watchlist.updated")
        )
    assert entry.metadata_json["added"] == [ADANIPORTS] and entry.metadata_json["removed"] == []
    assert entry.metadata_json["reason"] == "add ports"
    async with SessionLocal() as session:
        reset = await routes.use_server_file(session, settings, admin)
    assert reset.source == "server file"
    assert [share.instrument_key for share in reset.shares] == [OUTSIDE]


def test_a_share_is_named_by_its_own_nse_index():
    assert watchlist_store.index_of("NSE_EQ|INE062A01020", "SBIN") == "NIFTY 50"
    assert watchlist_store.index_of(ADANIPORTS, "ADANIPORTS") == "NIFTY 50"
    assert watchlist_store.index_of("NSE_EQ|INE131A01031", "GMDCLTD") in {"NIFTY SMALLCAP 250", "NIFTY MICROCAP 250"}
    assert watchlist_store.index_of("NSE_EQ|INE000NEW001", "BOSCHLTD") == "NIFTY NEXT 50"  # a new ISIN after a split
    assert watchlist_store.index_of(OUTSIDE, "TESTCO") is None


# --- the live-eligible list (3 Dec 2026) ----------------------------------------------
#
# Growing the scan to the NIFTY 200 for paper strategies must never hand those
# shares to a strategy with live orders. A list longer than LIVE_CHOICE_ABOVE must
# name its live-eligible shares or say that all are, a save that leaves them out keeps the saved
# ones, and the scanner offers a live strategy only those.


def test_a_paper_strategy_sees_everything_and_a_live_one_only_its_list():
    live = frozenset({ADANIPORTS})
    assert watchlist_store.may_evaluate(False, OUTSIDE, live)
    assert watchlist_store.may_evaluate(True, ADANIPORTS, live)
    assert not watchlist_store.may_evaluate(True, OUTSIDE, live)
    assert watchlist_store.may_evaluate(True, OUTSIDE, None)  # no list saved: as before
    assert not watchlist_store.may_evaluate(True, OUTSIDE, frozenset())


def test_a_list_saved_before_the_field_existed_keeps_every_share_live():
    old = SavedWatchlist.model_validate({"instruments": [OUTSIDE, ADANIPORTS], "benchmark": "NSE_INDEX|Nifty 50"})
    assert watchlist_store.live_eligible(old) is None
    assert watchlist_store.live_eligible(None) is None


async def test_live_list_must_be_inside_the_watchlist():
    with pytest.raises(watchlist_store.WatchlistError, match="also be in the watchlist"):
        await watchlist_store.validate([ADANIPORTS], "NSE_INDEX|Nifty 50", [OUTSIDE])
    saved = await watchlist_store.validate([OUTSIDE, ADANIPORTS], "NSE_INDEX|Nifty 50", [ADANIPORTS])
    assert saved.live_instruments == [ADANIPORTS]


async def test_a_long_list_needs_a_live_list(monkeypatch):
    many = [f"NSE_EQ|INE{k:09d}" for k in range(505)]

    async def master(force=False):
        return ({k: Listing(k, k[-5:], k, False, "Upstox NSE list") for k in many}, {"NSE_INDEX|Nifty 50": "Nifty 50"})

    monkeypatch.setattr(watchlist_store, "_upstox_master", master)
    with pytest.raises(watchlist_store.WatchlistError, match="needs its live-eligible list"):
        await watchlist_store.validate(many, "NSE_INDEX|Nifty 50")
    saved = await watchlist_store.validate(many, "NSE_INDEX|Nifty 50", many[:33])
    assert len(saved.instruments) == len(many) and len(saved.live_instruments) == 33
    saved = await watchlist_store.validate(many, "NSE_INDEX|Nifty 50", many)  # as many as the list holds
    assert len(saved.live_instruments) == 505 and not saved.live_all
    saved = await watchlist_store.validate(many, "NSE_INDEX|Nifty 50", live_all=True)
    assert saved.live_instruments is None and watchlist_store.live_eligible(saved) is None
    with pytest.raises(watchlist_store.WatchlistError, match="not both"):
        await watchlist_store.validate(many, "NSE_INDEX|Nifty 50", many[:33], live_all=True)


async def test_every_share_live_is_only_ever_said_outright(admin):
    async def save(**live):
        async with SessionLocal() as session:
            return await routes.save(
                routes.SaveRequest(
                    instruments=[OUTSIDE, ADANIPORTS],
                    benchmark="NSE_INDEX|Nifty 50",
                    reason="live choice",
                    confirm=True,
                    **live,
                ),
                session,
                get_settings(),
                admin,
            )

    assert not (await save(live_instruments=[ADANIPORTS])).live_all
    # Neither an older screen nor "not all" on its own widens a chosen list.
    assert (await save()).live_instruments == [ADANIPORTS]
    assert (await save(live_all=False)).live_instruments == [ADANIPORTS]
    view = await save(live_all=True)
    assert view.live_all and view.live_instruments is None and all(s.live_eligible for s in view.shares)
    assert (await save()).live_all  # left out: the choice is kept
    view = await save(live_instruments=[])
    assert view.live_instruments == [] and not view.live_all and not any(s.live_eligible for s in view.shares)


async def test_the_screen_says_when_the_ranking_narrows_live_strategies(admin, monkeypatch):
    from app.services import universe

    async def on(_settings):
        return True

    async def off(_settings):
        return False

    async def size(_settings):
        return 33

    monkeypatch.setattr(universe, "configured_universe_size", size)
    async with SessionLocal() as session:
        monkeypatch.setattr(universe, "ranking_is_on", on)
        assert (await routes._view(session, get_settings())).live_ranked_to == 33
        monkeypatch.setattr(universe, "ranking_is_on", off)
        assert (await routes._view(session, get_settings())).live_ranked_to is None


async def test_a_save_without_a_live_list_keeps_the_saved_one(admin):
    settings = get_settings()
    async with SessionLocal() as session:
        await routes.save(
            routes.SaveRequest(
                instruments=[OUTSIDE, ADANIPORTS],
                benchmark="NSE_INDEX|Nifty 50",
                reason="live only ports",
                confirm=True,
                live_instruments=[ADANIPORTS],
            ),
            session,
            settings,
            admin,
        )
    async with SessionLocal() as session:
        view = await routes.save(
            routes.SaveRequest(
                instruments=[OUTSIDE, ADANIPORTS], benchmark="NSE_INDEX|Nifty 50", reason="older screen", confirm=True
            ),
            session,
            settings,
            admin,
        )
    assert view.live_instruments == [ADANIPORTS]
    assert {s.instrument_key: s.live_eligible for s in view.shares} == {OUTSIDE: False, ADANIPORTS: True}


async def test_the_scanner_offers_a_live_strategy_only_live_eligible_shares(admin):
    from types import SimpleNamespace

    from app.services.scanner_orchestration import PaperScannerOrchestrator

    async with SessionLocal() as session:
        await routes.save(
            routes.SaveRequest(
                instruments=[OUTSIDE, ADANIPORTS],
                benchmark="NSE_INDEX|Nifty 50",
                reason="scope",
                confirm=True,
                live_instruments=[ADANIPORTS],
            ),
            session,
            get_settings(),
            admin,
        )
    scanner = PaperScannerOrchestrator.__new__(PaperScannerOrchestrator)
    scanner._live = {"date": None, "tokens": None}
    scanner._logger = SimpleNamespace(exception=lambda *a, **k: None)
    from datetime import date

    scope = await scanner._live_scope(date(2026, 12, 3))
    assert scope == frozenset({ADANIPORTS})
    assert not watchlist_store.may_evaluate(True, OUTSIDE, scope)
    assert watchlist_store.may_evaluate(False, OUTSIDE, scope)
