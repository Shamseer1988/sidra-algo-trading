"""Phase 8 tests: Validated V3/V4 portfolio variants & automated corporate-actions sync."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import delete, select

from app.db.models import AuditLog, CorporateEvent, PortfolioBook, PortfolioLot, PortfolioRun
from app.db.session import SessionLocal
from app.services import corporate_actions_sync as cas
from app.services import portfolio_desk as pd
from app.services import portfolio_runner as pr
from app.services import research_studies
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from app.services.strategy_governance import EVIDENCE_BY_FAMILY
from app.services.swing_backtest import CostModel

COSTS = CostModel()


def _bar(token: str, d: date, o: float, c: float) -> CompletedCandle:
    return CompletedCandle(
        instrument_token=token,
        timeframe_seconds=86_400,
        opened_at=datetime.combine(d, time(9, 15), tzinfo=MARKET_TIMEZONE),
        closed_at=datetime.combine(d, time(15, 30), tzinfo=MARKET_TIMEZONE),
        open=Decimal(str(round(o, 2))),
        high=Decimal(str(round(max(o, c) * 1.01, 2))),
        low=Decimal(str(round(min(o, c) * 0.99, 2))),
        close=Decimal(str(round(c, 2))),
        volume=10_000,
        tick_count=1,
    )


# --- V3_SHARPE_MOM20 & V4_COMPACT_MOMLV12 Portfolio Rules ---------------------------------


def test_v3_sharpe_mom20_ranks_by_risk_adjusted_momentum_and_enforces_sector_cap():
    # Six banking stocks have highest Sharpe-MOM, followed by non-bank stocks.
    scores = [
        pd.Score("TB1", "BANK1", 0.60, 0.010),  # sharpe_mom highest
        pd.Score("TB2", "BANK2", 0.58, 0.010),
        pd.Score("TB3", "BANK3", 0.56, 0.010),
        pd.Score("TB4", "BANK4", 0.54, 0.010),
        pd.Score("TB5", "BANK5", 0.52, 0.010),
        pd.Score("TB6", "BANK6", 0.50, 0.010),
        # High raw momentum but extreme volatility -> lower Sharpe-MOM than STEADY1!
        pd.Score("TWILD", "WILD1", 0.80, 0.080),
        pd.Score("TSTEADY", "STEADY1", 0.40, 0.010),
    ] + [pd.Score(f"TU{i}", f"UNMAP{i}", 0.30 - i * 0.005, 0.015) for i in range(25)]

    sector_map = {f"BANK{i}": "BANKING" for i in range(1, 7)}
    sector_map["WILD1"] = "METALS"
    sector_map["STEADY1"] = "PHARMA"

    ranked = pd.rank("V3_SHARPE_MOM20", scores)
    syms_ranked = [s.symbol for s in ranked]
    assert syms_ranked.index("STEADY1") < syms_ranked.index("WILD1")

    buy_list, keep_set = pd.select_targets("V3_SHARPE_MOM20", ranked, sector_map=sector_map)
    assert len(buy_list) == 20
    assert len(keep_set) == min(40, len(scores))
    banks_picked = [s.symbol for s in buy_list if s.symbol.startswith("BANK")]
    assert banks_picked == ["BANK1", "BANK2", "BANK3", "BANK4"]
    # Unmapped stocks are never excluded (each gets its own unique group)
    assert any(s.symbol.startswith("UNMAP") for s in buy_list)


def test_v4_compact_momlv12_selects_12_with_max_2_per_sector_and_25_keep_buffer():
    scores = [
        pd.Score("TI1", "IT1", 0.55, 0.008),
        pd.Score("TI2", "IT2", 0.52, 0.009),
        pd.Score("TI3", "IT3", 0.50, 0.009),
        pd.Score("TI4", "IT4", 0.48, 0.010),
    ] + [pd.Score(f"TO{i}", f"OTH{i}", 0.45 - i * 0.01, 0.010 + i * 0.0005) for i in range(30)]
    sector_map = {f"IT{i}": "IT" for i in range(1, 5)}

    ranked = pd.rank("V4_COMPACT_MOMLV12", scores)
    buy_list, keep_set = pd.select_targets("V4_COMPACT_MOMLV12", ranked, sector_map=sector_map)
    assert len(buy_list) == 12
    assert len(keep_set) == 25
    assert [s.symbol for s in buy_list if s.symbol.startswith("IT")] == ["IT1", "IT2"]

    opens = {s.token: Decimal("100") for s in ranked}
    plan = pd.plan_rebalance(
        ranked,
        holdings={},
        opens=opens,
        signal_closes=opens,
        symbols={s.token: s.symbol for s in ranked},
        cash=Decimal("50000"),
        costs=COSTS,
        n_hold=12,
        n_keep=25,
        buy_candidates=buy_list,
    )
    assert len({t.token for t in plan.buys}) == 12
    assert {t.token for t in plan.buys} == {s.token for s in buy_list}
    assert plan.cash_after >= 0


def test_portfolio_settings_accepts_v3_and_v4_while_preserving_default():
    default = pr.PortfolioSettings()
    assert default.variants == ["V1_MOM20", "V2_MOMLV20"]
    upgraded = pr.PortfolioSettings(
        enabled=True,
        monthly_contribution=50_000,
        variants=["V3_SHARPE_MOM20", "V2_MOMLV20", "V4_COMPACT_MOMLV12"],
    )
    assert upgraded.variants == ["V3_SHARPE_MOM20", "V2_MOMLV20", "V4_COMPACT_MOMLV12"]
    assert pd.VARIANTS["V2_MOMLV20"].evidence == "VALIDATED"
    assert pd.VARIANTS["V3_SHARPE_MOM20"].evidence == "VALIDATED"
    assert pd.VARIANTS["V4_COMPACT_MOMLV12"].evidence == "VALIDATED"


async def test_portfolio_runner_executes_v3_and_v4_books():
    from tests.test_portfolio_desk import synthetic_market

    market = synthetic_market(n_shares=40)
    months = pd.first_sessions(market.index_days)
    signal, fill = next((s, f) for s, f in months if len(market.scores(s)) >= 30)

    async def wipe():
        async with SessionLocal() as session:
            await session.execute(delete(PortfolioRun).where(PortfolioRun.book_id.in_(("V3_SHARPE_MOM20", "V4_COMPACT_MOMLV12"))))
            await session.execute(delete(PortfolioLot).where(PortfolioLot.book_id.in_(("V3_SHARPE_MOM20", "V4_COMPACT_MOMLV12"))))
            await session.execute(delete(PortfolioBook).where(PortfolioBook.id.in_(("V3_SHARPE_MOM20", "V4_COMPACT_MOMLV12"))))
            await session.commit()

    await wipe()
    try:
        async with SessionLocal() as session:
            b3 = PortfolioBook(id="V3_SHARPE_MOM20", started_on=signal, cash=Decimal("0"), contributed=Decimal("0"), tax_paid=Decimal("0"), charges_paid=Decimal("0"), benchmark_units=Decimal("0"))
            b4 = PortfolioBook(id="V4_COMPACT_MOMLV12", started_on=signal, cash=Decimal("0"), contributed=Decimal("0"), tax_paid=Decimal("0"), charges_paid=Decimal("0"), benchmark_units=Decimal("0"))
            session.add_all([b3, b4])
            await session.flush()
            r3 = await pr.run_month(session, b3, market, signal, fill, Decimal("100000"), COSTS)
            r4 = await pr.run_month(session, b4, market, signal, fill, Decimal("50000"), COSTS)
            await session.commit()
        assert len({t["symbol"] for t in r3.detail["trades"]}) <= 20
        assert len({t["symbol"] for t in r4.detail["trades"]}) <= 12
        assert len(r4.detail["ranking"]) == 25
    finally:
        await wipe()


# --- Automated Corporate-Actions Sync (Gap 3) ---------------------------------------------


def test_candle_split_detector_confirms_techm_bonus_and_rejects_market_wide_gap():
    days = [date(2026, 11, 25), date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 30), date(2026, 12, 1)]
    techm_bars = [
        _bar("NSE_EQ|INE669C01036", days[0], 1795, 1800),
        _bar("NSE_EQ|INE669C01036", days[1], 1800, 1810),
        _bar("NSE_EQ|INE669C01036", days[2], 1810, 1813.9),
        _bar("NSE_EQ|INE669C01036", days[3], 911.0, 950.5),  # 1:1 bonus (~2.0x)
        _bar("NSE_EQ|INE669C01036", days[4], 950.5, 924.45),
    ]
    # Simulate 5 unrelated stocks ALL dropping 2x on 2026-02-02 (market-wide data artifact!)
    gap_bars = {
        f"NSE_EQ|BAD{i}": [
            _bar(f"NSE_EQ|BAD{i}", date(2026, 1, 30), 200, 200),
            _bar(f"NSE_EQ|BAD{i}", date(2026, 2, 2), 100, 102),
        ]
        for i in range(5)
    }
    bars = {"NSE_EQ|INE669C01036": techm_bars, **gap_bars}
    syms = {"NSE_EQ|INE669C01036": "TECHM", **{f"NSE_EQ|BAD{i}": f"BAD{i}" for i in range(5)}}

    cands, bad_dates = cas.detect_candidates_from_candles(bars, syms)
    assert bad_dates == [date(2026, 2, 2)]
    assert len(cands) == 1
    assert cands[0].symbol == "TECHM"
    assert cands[0].ex_date == date(2026, 11, 30)
    assert cands[0].price_factor == Decimal("2.000000")
    assert cands[0].confirmed is True


def test_bhavcopy_detector_confirms_canonical_and_rejects_budget_day_missing_session():
    members_by_isin = {
        "INE001": ("NSE_EQ|INE001", "SPLITCO"),
        "INE002": ("NSE_EQ|INE002", "BONUSCO"),
        "INE003": ("NSE_EQ|INE003", "DEMERGECO"),
        **{f"INE90{i}": (f"NSE_EQ|INE90{i}", f"GAP{i}") for i in range(6)},
    }
    members_by_sym = {v[1]: v for v in members_by_isin.values()}

    rows = [
        # Canonical 5:1 split on 2026-05-15
        ("2026-05-14", "SPLITCO", "INE001", 1000, 1010, 995, 1000.0, 998.0, 1e8),
        ("2026-05-15", "SPLITCO", "INE001", 201, 205, 198, 202.0, 200.0, 1e8),
        # Canonical 1:2 bonus (1.5x) on 2026-06-10
        ("2026-06-09", "BONUSCO", "INE002", 300, 305, 298, 300.0, 299.0, 1e8),
        ("2026-06-10", "BONUSCO", "INE002", 201, 204, 199, 202.0, 200.0, 1e8),
        # Non-standard demerger (1.38x) -> logged unconfirmed for operator review
        ("2026-07-09", "DEMERGECO", "INE003", 690, 695, 685, 690.0, 688.0, 1e8),
        ("2026-07-10", "DEMERGECO", "INE003", 502, 510, 495, 505.0, 500.0, 1e8),
    ]
    # Simulate missing Sunday Budget session 2026-02-01: 6 stocks show prevclose != Fri close on 2026-02-02
    for i in range(6):
        rows.append(("2026-01-30", f"GAP{i}", f"INE90{i}", 100, 102, 99, 100.0, 100.0, 1e7))
        # Even if one happens to look like 1.25x, the whole date 2026-02-02 must be rejected!
        pv = 80.0 if i == 0 else 96.0
        rows.append(("2026-02-02", f"GAP{i}", f"INE90{i}", pv, pv + 2, pv - 2, pv + 1, pv, 1e7))

    cands, bad_dates = cas.detect_candidates_from_bhavcopy_rows(rows, members_by_isin, members_by_sym)
    assert bad_dates == [date(2026, 2, 2)]
    by_sym = {c.symbol: c for c in cands}
    assert set(by_sym) == {"SPLITCO", "BONUSCO", "DEMERGECO"}
    assert by_sym["SPLITCO"].confirmed is True and by_sym["SPLITCO"].price_factor == Decimal("5.000000")
    assert by_sym["BONUSCO"].confirmed is True and by_sym["BONUSCO"].event_type == "BONUS"
    assert by_sym["DEMERGECO"].confirmed is False and by_sym["DEMERGECO"].source == "nse_bhavcopy_review"


async def test_upsert_corporate_events_is_idempotent_and_protects_manual_rows():
    tok_auto = "NSE_EQ|TEST_AUTO_CA_1"
    tok_man = "NSE_EQ|TEST_MAN_CA_2"

    async def wipe():
        async with SessionLocal() as session:
            await session.execute(
                delete(CorporateEvent).where(CorporateEvent.instrument_token.in_((tok_auto, tok_man)))
            )
            await session.execute(delete(AuditLog).where(AuditLog.event_type == "corporate_events.auto_synced"))
            await session.commit()

    await wipe()
    try:
        # Seed a manual unconfirmed row that must NEVER be overwritten by auto sync
        async with SessionLocal() as session:
            session.add(
                CorporateEvent(
                    instrument_token=tok_man,
                    symbol="MANCO",
                    event_type="SPLIT",
                    ex_date=date(2026, 8, 1),
                    price_factor=Decimal("2.000000"),
                    confirmed=False,
                    source="manual",
                    note="Operator reviewing",
                )
            )
            await session.commit()

        cands = [
            cas.CorporateActionCandidate(
                instrument_token=tok_auto,
                symbol="AUTOCO",
                event_type="SPLIT",
                ex_date=date(2026, 8, 1),
                price_factor=Decimal("2.000000"),
                confirmed=True,
                source="nse_bhavcopy_exact",
                note="Exact 2:1",
            ),
            cas.CorporateActionCandidate(
                instrument_token=tok_man,
                symbol="MANCO",
                event_type="SPLIT",
                ex_date=date(2026, 8, 1),
                price_factor=Decimal("2.000000"),
                confirmed=True,
                source="nse_bhavcopy_exact",
                note="Should not override manual",
            ),
        ]

        # Dry run writes nothing
        async with SessionLocal() as session:
            dry = await cas.upsert_corporate_events(session, cands, dry_run=True, scanned_instruments=2)
            assert dry.inserted == 1 and dry.skipped_existing == 1
            rows_after_dry = list((await session.scalars(select(CorporateEvent).where(CorporateEvent.instrument_token == tok_auto))).all())
            assert rows_after_dry == []

        # Real run inserts AUTOCO and skips manual MANCO
        async with SessionLocal() as session:
            rep = await cas.upsert_corporate_events(session, cands, dry_run=False, scanned_instruments=2)
            await session.commit()
            assert rep.inserted == 1 and rep.skipped_existing == 1

        # Second real run is 100% idempotent
        async with SessionLocal() as session:
            rep2 = await cas.upsert_corporate_events(session, cands, dry_run=False, scanned_instruments=2)
            assert rep2.inserted == 0 and rep2.updated == 0 and rep2.skipped_existing == 2
            man_row = await session.scalar(select(CorporateEvent).where(CorporateEvent.instrument_token == tok_man))
            assert man_row is not None and man_row.confirmed is False and man_row.source == "manual"
    finally:
        await wipe()


# --- Governance & Study Registry ----------------------------------------------------------


def test_governance_and_research_registry_include_phase8_validated_studies():
    for fid in ("V2_MOMLV20", "V3_SHARPE_MOM20", "V4_COMPACT_MOMLV12"):
        assert fid in EVIDENCE_BY_FAMILY
        assert EVIDENCE_BY_FAMILY[fid].audit_classification == "RETAIN"
        assert EVIDENCE_BY_FAMILY[fid].study_id == "alpha-campaign-19y-2026-12-08"

    by_id = {s.id: s for s in research_studies.registry()}
    assert by_id["alpha-campaign-19y-2026-12-08"].verdict == "PASS"
    assert by_id["alpha-campaign-19y-2026-12-08"].holdout == "spent"
    assert by_id["intraday-wide-stop-1m-2026-12-08"].verdict == "FAIL"
    assert by_id["intraday-wide-stop-1m-2026-12-08"].holdout == "sealed"


def test_builder_catalog_prioritizes_vetted_templates_and_flags_archived():
    from app.api.routes import strategy_builder as sb

    assert sb.VETTED_TEMPLATE_TYPES == ("gap-fade-vwap-v1", "results-orb-v1", "gap-fade-5m-v1")
    assert "live strategy uses" not in sb.ABOUT["rs-pullback-v1"].lower()
    assert sb.TEMPLATE_VERDICT["gap-fade-vwap-v1"] == "CONSISTENT · PAPER ONLY"
    assert sb.TEMPLATE_VERDICT["orb-retest-v1"] == "FAILED BACKTEST · RETIRED"

