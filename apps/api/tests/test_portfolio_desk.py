"""Portfolio desk (Phase B): the rules agree with the Phase A study, and the paper ledger keeps its books.

The claim that matters most: on the same scores the app ranks exactly as the
pre-registered study did, so the paper desk is testing the rule that was
validated and not a near relative of it.
"""

import random
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from app.db.models import ApplicationSetting, PortfolioBook, PortfolioLot, PortfolioRun
from app.db.session import SessionLocal
from app.services import portfolio_desk as pd
from app.services import portfolio_runner as pr
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from app.services.swing_backtest import CostModel

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import portfolio_desk_study as study  # noqa: E402

COSTS = CostModel()


# --- the rules ----------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("variant", ["V1_MOM20", "V2_MOMLV20"])
def test_ranking_matches_the_study(seed, variant):
    rng = random.Random(seed)
    uni = {f"S{k:03d}": (rng.uniform(-0.5, 1.5), rng.uniform(0.01, 0.04), k + 1) for k in range(150)}
    scores = [pd.Score(f"T{sym}", sym, m, v) for sym, (m, v, _r) in uni.items()]
    assert [s.symbol for s in pd.rank(variant, scores)] == study.ranking(variant, uni)


def test_scores_match_the_study_formula():
    rng = random.Random(7)
    closes = [100.0]
    for _ in range(300):
        closes.append(closes[-1] * (1 + rng.gauss(0, 0.015)))
    mom, vol = pd.score_share([Decimal(str(c)) for c in closes])
    i = len(closes) - 1
    assert mom == pytest.approx(closes[i - 21] / closes[i - 252] - 1)
    rets = [closes[k] / closes[k - 1] - 1 for k in range(i - 251, i + 1)]
    mu = sum(rets) / len(rets)
    assert vol == pytest.approx((sum((r - mu) ** 2 for r in rets) / (len(rets) - 1)) ** 0.5)
    assert pd.score_share([Decimal("1")] * 252) is None


def test_eligibility():
    idx = [date(2030, 1, 1) + timedelta(days=k) for k in range(260)]
    full = idx[-253:]
    assert pd.eligible(full, Decimal("25"), idx[-1], idx)
    assert not pd.eligible(full, Decimal("19"), idx[-1], idx)  # below Rs 20
    assert not pd.eligible(full[:-1], Decimal("25"), idx[-1], idx)  # did not trade on the signal day
    gappy = [d for k, d in enumerate(full) if k % 9]  # misses about 28 of 252
    assert not pd.eligible(gappy + ([idx[-1]] if gappy[-1] != idx[-1] else []), Decimal("25"), idx[-1], idx)


def test_month_boundaries():
    days = [date(2027, 1, 28), date(2027, 1, 29), date(2027, 2, 1), date(2027, 2, 2), date(2027, 3, 1)]
    assert pd.first_sessions(days) == [(date(2027, 1, 29), date(2027, 2, 1)), (date(2027, 2, 2), date(2027, 3, 1))]


def _scores(n: int) -> list[pd.Score]:
    return [pd.Score(f"T{k}", f"S{k}", 1.0 - k / 100, 0.02) for k in range(n)]


def test_first_month_buys_twenty_with_whole_shares_and_never_overspends():
    ranking = pd.rank("V1_MOM20", _scores(60))
    opens = {s.token: Decimal("100") + k for k, s in enumerate(ranking)}
    plan = pd.plan_rebalance(ranking, {}, opens, {}, {s.token: s.symbol for s in ranking}, Decimal("100000"), COSTS)
    assert not plan.sells
    assert len({t.token for t in plan.buys}) == 20
    assert {t.token for t in plan.buys} == {s.token for s in ranking[:20]}
    spent = sum(t.value + t.charges for t in plan.buys)
    assert spent <= Decimal("100000") and plan.cash_after == (Decimal("100000") - spent).quantize(pd.PAISA)
    assert plan.cash_after >= 0 and all(isinstance(t.quantity, int) and t.quantity > 0 for t in plan.buys)


def test_sells_only_names_out_of_the_top_40_and_never_trims_winners():
    ranking = pd.rank("V1_MOM20", _scores(60))
    syms = {s.token: s.symbol for s in ranking}
    opens = {s.token: Decimal("100") for s in ranking}
    held = {s.token: 50 for s in ranking[:19]}  # in the top 20
    held[ranking[30].token] = 50  # rank 31: kept by the buffer
    held[ranking[45].token] = 50  # rank 46: sold
    held[ranking[0].token] = 500  # overweight: never trimmed
    plan = pd.plan_rebalance(ranking, held, opens, opens, syms, Decimal("100000"), COSTS)
    assert [t.token for t in plan.sells] == [ranking[45].token]
    assert plan.sells[0].reason == "left the top 40"
    assert ranking[0].token not in {t.token for t in plan.sells}
    assert all(t.side == "BUY" for t in plan.buys)


def test_a_holding_that_left_the_universe_is_sold():
    ranking = pd.rank("V1_MOM20", _scores(30))
    opens = {s.token: Decimal("100") for s in ranking}
    opens["GONE"] = Decimal("50")
    plan = pd.plan_rebalance(ranking, {"GONE": 10}, opens, {}, {}, Decimal("0"), COSTS)
    assert plan.sells[0].token == "GONE" and plan.sells[0].reason == "left the universe"


def test_tax_rules():
    assert pd.financial_year(date(2027, 3, 31)) == 2026 and pd.financial_year(date(2027, 4, 1)) == 2027
    assert pd.year_tax(Decimal("100000"), Decimal("0")) == Decimal("20000.00")
    assert pd.year_tax(Decimal("0"), Decimal("225000")) == Decimal("12500.00")
    assert pd.year_tax(Decimal("-50000"), Decimal("300000")) == Decimal("15625.00")
    assert pd.year_tax(Decimal("50000"), Decimal("-80000")) == Decimal("10000.00")
    # the same figures as the study
    assert float(pd.year_tax(Decimal("-50000"), Decimal("300000"))) == pytest.approx(study.fy_tax(-50_000, 300_000))


def test_sale_spread_over_lots_and_terms():
    lots = [("a", 10, Decimal("1000"), date(2026, 1, 1)), ("b", 30, Decimal("3300"), date(2027, 1, 1))]
    sales = pd.allocate_sale(lots, Decimal("4400"), date(2027, 3, 1))
    assert [s.proceeds for s in sales] == [Decimal("1100.00"), Decimal("3300.00")]
    assert [s.gain for s in sales] == [Decimal("100.00"), Decimal("0.00")]
    assert [s.short_term for s in sales] == [False, True]


def test_shares_after_a_confirmed_split():
    events = [(date(2027, 2, 1), Decimal("2"))]
    assert pd.shares_now(10, date(2027, 1, 5), events, date(2027, 3, 1)) == 20
    assert pd.shares_now(10, date(2027, 2, 5), events, date(2027, 3, 1)) == 10  # bought after the ex-date
    assert pd.shares_now(10, date(2027, 1, 5), events, date(2027, 1, 20)) == 10  # not yet


def test_xirr():
    assert pd.xirr([(date(2027, 1, 1), -100.0), (date(2028, 1, 1), 110.0)]) == pytest.approx(0.10, abs=1e-3)
    assert pd.xirr([(date(2027, 1, 1), -100.0)]) is None


def test_settings_validation():
    assert pr.PortfolioSettings().enabled is False
    assert pr.PortfolioSettings().variants == ["V1_MOM20", "V2_MOMLV20"]
    with pytest.raises(ValueError):
        pr.PortfolioSettings(variants=["NOPE"])
    with pytest.raises(ValueError):
        pr.PortfolioSettings(variants=[])
    with pytest.raises(ValueError):
        pr.PortfolioSettings(monthly_contribution=10)


# --- the paper ledger ------------------------------------------------------------------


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


def synthetic_market(n_shares: int = 40, start: date = date(2031, 1, 1), days: int = 420) -> pr.Market:
    rng = random.Random(11)
    sessions = [
        start + timedelta(days=k) for k in range(days * 7 // 5 + 10) if (start + timedelta(days=k)).weekday() < 5
    ][:days]
    index = [_bar("NIFTY", d, 100 + k * 0.1, 100 + k * 0.1) for k, d in enumerate(sessions)]
    raw = {}
    for s in range(n_shares):
        px, bars = 100.0, []
        drift = 0.0015 * (s % 7) - 0.003
        for d in sessions:
            o = px
            px = max(25.0, px * (1 + drift + rng.gauss(0, 0.01)))
            bars.append(_bar(f"T{s}", d, o, px))
        raw[f"T{s}"] = bars
    return pr.Market(index, raw, {}, {f"T{s}": f"S{s}" for s in range(n_shares)})


@pytest.fixture
async def ledger():
    async def wipe():
        async with SessionLocal() as session:
            await session.execute(delete(PortfolioRun))
            await session.execute(delete(PortfolioLot))
            await session.execute(delete(PortfolioBook))
            await session.execute(delete(ApplicationSetting).where(ApplicationSetting.key == pr.PORTFOLIO_KEY))
            await session.commit()

    await wipe()
    yield
    await wipe()


async def test_two_months_on_paper_keep_cash_lots_and_benchmark_straight(ledger, monkeypatch):
    market = synthetic_market()
    months = pd.first_sessions(market.index_days)
    eligible = [(s, f) for s, f in months if len(market.scores(s)) >= 30]
    assert len(eligible) >= 2
    (s1, f1), (_s2, f2) = eligible[0], eligible[1]

    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=pr.PORTFOLIO_KEY, value={"enabled": True, "monthly_contribution": 100000}))
        await session.commit()

    async def fake_load(_session, _token, _members, _since, _until):
        return market

    monkeypatch.setattr(pr, "load_market", fake_load)
    monkeypatch.setattr(pr, "MIN_MEMBERS_ON_FILL_DAY", 30)
    monkeypatch.setattr(pr, "MIN_SCORED", 30)
    members = [SimpleNamespace(instrument_token=f"T{s}", symbol=f"S{s}") for s in range(40)]

    first = await pr.run_due(SessionLocal, "NIFTY", members, f1, COSTS, today=s1)
    assert first["enabled"] and {r["book"] for r in first["ran"]} == {"V1_MOM20", "V2_MOMLV20"}
    again = await pr.run_due(SessionLocal, "NIFTY", members, f1, COSTS, today=s1)
    assert again["ran"] == []  # a month is never run twice
    await pr.run_due(SessionLocal, "NIFTY", members, f2, COSTS, today=s1)

    async with SessionLocal() as session:
        book = await session.get(PortfolioBook, "V1_MOM20")
        runs = list((await session.scalars(select(PortfolioRun).where(PortfolioRun.book_id == "V1_MOM20"))).all())
        lots = list((await session.scalars(select(PortfolioLot).where(PortfolioLot.book_id == "V1_MOM20"))).all())
    assert len(runs) == 2 and book.contributed == Decimal("200000.00")
    assert book.cash >= 0
    open_tokens = {lot.instrument_token for lot in lots if lot.status == "OPEN"}
    assert len(open_tokens) <= pd.N_HOLD
    spent = sum(lot.buy_price * lot.quantity + lot.buy_charges for lot in lots)
    received = sum(lot.proceeds or 0 for lot in lots)
    assert book.cash == (book.contributed - spent + received).quantize(pd.PAISA) or abs(
        book.cash - (book.contributed - spent + received)
    ) < Decimal("1")
    assert book.benchmark_units > 0
    for run in runs:
        assert run.detail["ranking"][0]["rank"] == 1 and run.value_after > 0
        assert all(t["side"] in ("BUY", "SELL") for t in run.detail["trades"])


async def test_switched_off_nothing_runs(ledger):
    result = await pr.run_due(SessionLocal, "NIFTY", [], date(2031, 3, 3), COSTS, today=date(2031, 1, 1))
    assert result == {"enabled": False}
    async with SessionLocal() as session:
        assert (await session.scalar(select(PortfolioBook.id))) is None


async def test_a_month_waits_when_history_is_missing(ledger, monkeypatch):
    market = synthetic_market(days=60)  # far less than a year
    async with SessionLocal() as session:
        session.add(ApplicationSetting(key=pr.PORTFOLIO_KEY, value={"enabled": True}))
        await session.commit()

    async def fake_load(*_args):
        return market

    monkeypatch.setattr(pr, "load_market", fake_load)
    monkeypatch.setattr(pr, "MIN_MEMBERS_ON_FILL_DAY", 30)
    members = [SimpleNamespace(instrument_token=f"T{s}", symbol=f"S{s}") for s in range(40)]
    result = await pr.run_due(SessionLocal, "NIFTY", members, market.index_days[-1], COSTS, today=market.index_days[0])
    assert result["ran"] == [] and "shares_with_a_year_of_history" in result["waiting"]


async def test_an_unconfirmed_bonus_neither_halves_a_holding_nor_its_score():
    # TECHM, 30 Nov 2026: a 1:1 bonus nobody had confirmed. The desk must see
    # twice the shares at half the price, and a momentum series without a crash.
    from app.db.models import MarketCandle

    token = "PD-SPLIT-TEST"
    days = [date(2031, 3, 3) + timedelta(days=k) for k in range(5)]
    closes = [1800, 1810, 1813.9, 950.5, 924.45]
    opens = [1795, 1800, 1810, 911, 950.5]

    async def wipe():
        async with SessionLocal() as session:
            await session.execute(delete(MarketCandle).where(MarketCandle.instrument_token == token))
            await session.commit()

    await wipe()
    try:
        async with SessionLocal() as session:
            for d, o, c in zip(days, opens, closes, strict=True):
                b = _bar(token, d, o, c)
                session.add(
                    MarketCandle(
                        instrument_token=token,
                        timeframe_seconds=86_400,
                        session_date=d,
                        opened_at=b.opened_at,
                        closed_at=b.closed_at,
                        open=b.open,
                        high=b.high,
                        low=b.low,
                        close=b.close,
                        volume=b.volume,
                        tick_count=1,
                    )
                )
            await session.commit()
        members = [SimpleNamespace(instrument_token=token, symbol="TECHM")]
        async with SessionLocal() as session:
            market = await pr.load_market(session, "NIFTY-NONE", members, days[0], days[-1])
            held = await pr.held_events(session, token, days[0])
        assert market.events[token] == [(days[3], Decimal("2"))]
        assert held == [(days[3], Decimal("2"))]
        assert market.adjusted[token][2].close == Decimal("906.95")  # 1813.9 halved
        assert pd.shares_now(10, days[1], market.events[token], days[4]) == 20
    finally:
        await wipe()
