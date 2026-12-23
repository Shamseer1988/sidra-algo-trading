"""The monthly portfolio desk on paper: settings, the month's rebalance, and the read model.

Runs inside the swing worker, outside market hours, after the day's daily
candles are stored. Paper only: it writes the portfolio ledger
(``portfolio_books``, ``portfolio_lots``, ``portfolio_runs``) and nothing else.
It builds no order request and nothing in the order path reads these tables.

**When a month is run.** The rule decides on the last close of a month and fills
at the first session's open of the next (``portfolio_desk.first_sessions``).
That is done in the evening of the first session, once its daily candles are
final, so the decision only sees data up to the signal day and the fill uses
the open that actually printed. A month missed (the NAS was down) is run late
with the same two days; a month already recorded is never run again.

**When it starts.** A book is created the first time the desk runs while
switched on, with ``started_on`` today; its first month is the first fill day
on or after that.
"""

from __future__ import annotations

import bisect
from datetime import date, datetime, timedelta
from decimal import Decimal

import structlog
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApplicationSetting, CorporateEvent, PortfolioBook, PortfolioLot, PortfolioRun
from app.services import portfolio_desk as pd
from app.services.code_changes import change_for
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle
from app.services.swing_backtest import CostModel
from app.services.swing_data import (
    ADJUSTING_EVENTS,
    adjust_for_events,
    adjustments,
    confirmed_adjustments,
    confirmed_adjustments_many,
    load_daily,
    load_daily_many,
)

logger = structlog.get_logger("portfolio")

PORTFOLIO_KEY = "portfolio_desk"
DEFAULT_VARIANTS: tuple[str, ...] = ("V1_MOM20", "V2_MOMLV20")
HISTORY_DAYS = 420  # calendar days: 253 sessions of scores plus a margin
MIN_MEMBERS_ON_FILL_DAY = 180  # of the NIFTY 200: fewer means the day's candles are not all in yet
MIN_SCORED = 150  # shares with a full year of history on the signal day; fewer means history is missing


class PortfolioSettings(BaseModel):
    """Settings > Portfolio desk. Off by default; paper only whatever is chosen here."""

    enabled: bool = False
    monthly_contribution: float = Field(default=100_000, ge=1_000, le=10_000_000)
    variants: list[str] = Field(default_factory=lambda: list(DEFAULT_VARIANTS))

    @field_validator("variants")
    @classmethod
    def known_variants(cls, value: list[str]) -> list[str]:
        unknown = [v for v in value if v not in pd.VARIANTS]
        if unknown:
            raise ValueError(f"Unknown portfolio rules: {', '.join(unknown)}")
        if not value:
            raise ValueError("Choose at least one portfolio rule")
        return list(dict.fromkeys(value))


async def portfolio_settings(session: AsyncSession) -> PortfolioSettings:
    row = await session.get(ApplicationSetting, PORTFOLIO_KEY)
    return PortfolioSettings.model_validate(row.value if row and isinstance(row.value, dict) else {})


def month_of(day: date) -> date:
    return date(day.year, day.month, 1)


# ---------------------------------------------------------------- data


class Market:
    """Stored daily candles for the NIFTY 200 and the index, raw and adjusted, read once per run."""

    def __init__(
        self,
        index_bars: list[CompletedCandle],
        raw: dict[str, list[CompletedCandle]],
        events: dict[str, list[tuple[date, Decimal]]],
        symbols: dict[str, str],
    ) -> None:
        self.index = {bar.session_date: bar for bar in index_bars}
        self.index_days = sorted(self.index)
        self.raw = {token: {bar.session_date: bar for bar in bars} for token, bars in raw.items()}
        self.raw_days = {token: sorted(by_day) for token, by_day in self.raw.items()}
        self.adjusted = {
            token: adjust_for_events(bars, [_Event(d, f) for d, f in events.get(token, [])])
            for token, bars in raw.items()
        }
        self.events = events
        self.symbols = symbols

    def scores(self, signal_day: date) -> list[pd.Score]:
        out = []
        for token, bars in self.adjusted.items():
            upto = [bar for bar in bars if bar.session_date <= signal_day]
            if not upto:
                continue
            raw_close = self.raw[token][upto[-1].session_date].close
            if not pd.eligible([b.session_date for b in upto], raw_close, signal_day, self.index_days):
                continue
            sc = pd.score_share([b.close for b in upto])
            if sc is not None:
                out.append(pd.Score(token, self.symbols.get(token, token), sc[0], sc[1]))
        return out

    def open_on(self, token: str, day: date) -> Decimal | None:
        bar = self.raw.get(token, {}).get(day)
        return bar.open if bar else None

    def close_on_or_before(self, token: str, day: date) -> tuple[Decimal, date] | None:
        days = self.raw_days.get(token, [])

        k = bisect.bisect_right(days, day) - 1
        if k < 0:
            return None
        d = days[k]
        return self.raw[token][d].close, d

    def members_on(self, day: date) -> int:
        return sum(1 for by_day in self.raw.values() if day in by_day)


class _Event:
    def __init__(self, ex_date: date, price_factor: Decimal) -> None:
        self.ex_date = ex_date
        self.price_factor = price_factor


async def load_market(session: AsyncSession, index_token: str, members, since: date, until: date) -> Market:  # noqa: ANN001
    index_bars = await load_daily(session, index_token, from_date=since, to_date=until)
    raw = await load_daily_many(session, [m.instrument_token for m in members], from_date=since, to_date=until)
    rows = await session.scalars(
        select(CorporateEvent).where(
            CorporateEvent.confirmed.is_(True),
            CorporateEvent.event_type.in_(ADJUSTING_EVENTS),
            CorporateEvent.price_factor.is_not(None),
        )
    )
    confirmed: dict[str, list] = {}
    for ev in rows.all():
        confirmed.setdefault(ev.instrument_token, []).append(ev)
    # Confirmed splits and bonuses plus suspected ones (``swing_data.adjustments``):
    # an unconfirmed bonus must not halve a holding's value, nor its momentum score.
    events = {
        token: [(a.ex_date, a.price_factor) for a in found]
        for token, bars in raw.items()
        if (found := adjustments(bars, confirmed.get(token, [])))
    }
    return Market(index_bars, raw, events, {m.instrument_token: m.symbol for m in members})


# A few days before the purchase, so the first bar held has one before it to compare with.
HELD_EVENTS_MARGIN = timedelta(days=7)


async def held_events(session: AsyncSession, token: str, since: date) -> list[tuple[date, Decimal]]:
    """Splits and bonuses for one share since a date, confirmed or suspected, as (ex_date, factor)."""
    bars = await load_daily(session, token, from_date=since - HELD_EVENTS_MARGIN)
    return [(a.ex_date, a.price_factor) for a in adjustments(bars, await confirmed_adjustments(session, token))]


# ---------------------------------------------------------------- the month


async def _book(session: AsyncSession, variant: str, today: date) -> PortfolioBook:
    book = await session.get(PortfolioBook, variant)
    if book is None:
        book = PortfolioBook(
            id=variant,
            started_on=today,
            cash=Decimal("0"),
            contributed=Decimal("0"),
            tax_paid=Decimal("0"),
            charges_paid=Decimal("0"),
            benchmark_units=Decimal("0"),
        )
        session.add(book)
        await session.flush()
    return book


async def open_lots(session: AsyncSession, book_id: str) -> list[PortfolioLot]:
    """The book's open lots, under each share's current code. A month's run saves a move; a screen does not."""
    rows = await session.scalars(
        select(PortfolioLot)
        .where(PortfolioLot.book_id == book_id, PortfolioLot.status == "OPEN")
        .order_by(PortfolioLot.buy_date, PortfolioLot.created_at)
    )
    lots = list(rows.all())
    today = datetime.now(MARKET_TIMEZONE).date()
    for lot in lots:
        change = change_for(lot.instrument_token, today)
        if change is None:
            continue
        if lot.buy_date < change.ex_date:
            quantity = change.shares(lot.quantity)
            if quantity <= 0:
                continue
            # The new code's stored history is already in the new share count.
            lot.buy_price = (Decimal(lot.buy_price) * lot.quantity / quantity).quantize(Decimal("0.0001"))
            lot.quantity = quantity
        lot.instrument_token = change.new_token
    return lots


def holdings_now(lots: list[PortfolioLot], market: Market, day: date) -> dict[str, int]:
    held: dict[str, int] = {}
    for lot in lots:
        held[lot.instrument_token] = held.get(lot.instrument_token, 0) + pd.shares_now(
            lot.quantity, lot.buy_date, market.events.get(lot.instrument_token, []), day
        )
    return held


async def last_year_tax(session: AsyncSession, book_id: str, fill: date) -> Decimal:
    """In April, the tax on the financial year that just ended."""
    if fill.month != 4:
        return Decimal("0")
    year = pd.financial_year(fill) - 1
    start, end = date(year, 4, 1), date(year + 1, 3, 31)
    rows = await session.scalars(
        select(PortfolioLot).where(
            PortfolioLot.book_id == book_id,
            PortfolioLot.status == "CLOSED",
            PortfolioLot.sell_date >= start,
            PortfolioLot.sell_date <= end,
        )
    )
    st = lt = Decimal("0")
    for lot in rows.all():
        if lot.short_term:
            st += lot.gain or 0
        else:
            lt += lot.gain or 0
    return pd.year_tax(st, lt)


async def run_month(
    session: AsyncSession,
    book: PortfolioBook,
    market: Market,
    signal: date,
    fill: date,
    contribution: Decimal,
    costs: CostModel,
) -> PortfolioRun:
    """One book's rebalance for one month. The caller commits."""
    tax = await last_year_tax(session, book.id, fill)
    book.cash = Decimal(book.cash) + contribution - tax
    book.contributed = Decimal(book.contributed) + contribution
    book.tax_paid = Decimal(book.tax_paid) + tax

    lots = await open_lots(session, book.id)
    held = holdings_now(lots, market, fill)
    variant = pd.VARIANTS[book.id]
    ranking = pd.rank(book.id, market.scores(signal))
    buy_candidates, _keep_tokens = pd.select_targets(book.id, ranking)
    tokens = set(held) | {s.token for s in ranking[: variant.n_keep]} | {s.token for s in buy_candidates}
    opens = {t: px for t in tokens if (px := market.open_on(t, fill)) is not None}
    closes = {t: c[0] for t in tokens if (c := market.close_on_or_before(t, signal)) is not None}
    plan = pd.plan_rebalance(
        ranking,
        held,
        opens,
        closes,
        market.symbols,
        Decimal(book.cash),
        costs,
        n_hold=variant.n_hold,
        n_keep=variant.n_keep,
        buy_candidates=buy_candidates,
    )

    by_token: dict[str, list[PortfolioLot]] = {}
    for lot in lots:
        by_token.setdefault(lot.instrument_token, []).append(lot)
    for trade in plan.sells:
        token_lots = by_token.get(trade.token, [])
        rows = [
            (lot, pd.shares_now(lot.quantity, lot.buy_date, market.events.get(trade.token, []), fill))
            for lot in token_lots
        ]
        sales = pd.allocate_sale(
            [(lot.id, qty, lot.basis, lot.buy_date) for lot, qty in rows], trade.value - trade.charges, fill
        )
        for (lot, qty), sale in zip(rows, sales, strict=True):
            lot.status = "CLOSED"
            lot.sell_date = fill
            lot.sell_price = trade.price
            lot.sell_quantity = qty
            lot.proceeds = sale.proceeds
            lot.gain = sale.gain
            lot.short_term = sale.short_term
    for trade in plan.buys:
        session.add(
            PortfolioLot(
                book_id=book.id,
                instrument_token=trade.token,
                symbol=trade.symbol,
                status="OPEN",
                quantity=trade.quantity,
                buy_date=fill,
                buy_price=trade.price,
                buy_charges=trade.charges,
            )
        )
    charges = sum((t.charges for t in plan.sells + plan.buys), Decimal("0"))
    book.cash = plan.cash_after
    book.charges_paid = Decimal(book.charges_paid) + charges

    index_open = market.index[fill].open
    book.benchmark_units = Decimal(book.benchmark_units) + contribution * (1 - pd.INDEX_BUY_COST) / index_open

    held_after = dict(held)
    for t in plan.sells:
        held_after.pop(t.token, None)
    for t in plan.buys:
        held_after[t.token] = held_after.get(t.token, 0) + t.quantity
    value = Decimal(book.cash)
    for token, qty in held_after.items():
        c = market.close_on_or_before(token, fill)
        if c:
            value += c[0] * qty
    bench_value = Decimal(book.benchmark_units) * market.index[fill].close

    def trade_row(t: pd.Trade) -> dict:
        return {
            "side": t.side,
            "symbol": t.symbol,
            "token": t.token,
            "quantity": t.quantity,
            "price": float(t.price),
            "value": float(t.value),
            "charges": float(t.charges),
            "reason": t.reason,
        }

    run = PortfolioRun(
        book_id=book.id,
        month=month_of(fill),
        signal_date=signal,
        fill_date=fill,
        contribution=contribution,
        tax_paid=tax,
        charges=charges,
        cash_after=plan.cash_after,
        value_after=value.quantize(pd.PAISA),
        benchmark_value_after=bench_value.quantize(pd.PAISA),
        detail={
            "trades": [trade_row(t) for t in plan.sells + plan.buys],
            "ranking": [
                {"rank": i + 1, "symbol": s.symbol, "mom_pct": round(s.mom * 100, 2), "vol_pct": round(s.vol * 100, 3)}
                for i, s in enumerate(ranking[: variant.n_keep])
            ],
            "universe": len(ranking),
            "target_value": float(plan.target_value),
            "skipped": plan.skipped,
        },
    )
    session.add(run)
    return run


async def run_due(session_factory, index_token: str, members, final_day: date, costs: CostModel, today: date) -> dict:  # noqa: ANN001
    """Run every month that is due on every chosen book. Returns what happened, for the log."""
    async with session_factory() as session:
        settings = await portfolio_settings(session)
        if not settings.enabled:
            return {"enabled": False}
        books = [await _book(session, v, today) for v in settings.variants]
        await session.commit()
        starts = {b.id: b.started_on for b in books}
        done = {
            (r.book_id, r.month)
            for r in (await session.scalars(select(PortfolioRun).where(PortfolioRun.book_id.in_(list(starts))))).all()
        }
    earliest = min(starts.values())
    since = earliest - timedelta(days=HISTORY_DAYS)
    # Gap 3: automatically sync any recent high-confidence >=1.5x split/bonus from stored
    # daily candles into public.corporate_events before loading adjusted market series.
    try:
        from app.services.corporate_actions_sync import sync_corporate_actions_from_db_candles

        async with session_factory() as session:
            ca_report = await sync_corporate_actions_from_db_candles(
                session,
                members,
                from_date=final_day - timedelta(days=45),
                to_date=final_day,
                dry_run=False,
            )
            if ca_report.inserted > 0 or ca_report.updated > 0:
                await session.commit()
                logger.info(
                    "corporate_events.auto_synced",
                    inserted=ca_report.inserted,
                    updated=ca_report.updated,
                    skipped_gap_dates=ca_report.skipped_market_gap_dates,
                )
    except Exception:
        logger.exception("corporate_events.auto_sync_failed")

    async with session_factory() as session:
        market = await load_market(session, index_token, members, since, final_day)
    months = [(s, f) for s, f in pd.first_sessions(market.index_days) if f <= final_day]
    result: dict = {"enabled": True, "ran": [], "waiting": None}
    contribution = Decimal(str(settings.monthly_contribution))
    for signal, fill in months:
        due = [b for b in starts if fill >= starts[b] and (b, month_of(fill)) not in done]
        if not due:
            continue
        if market.members_on(fill) < MIN_MEMBERS_ON_FILL_DAY:
            result["waiting"] = {"fill_day": fill.isoformat(), "members_with_candles": market.members_on(fill)}
            break
        scored = len(market.scores(signal))
        if scored < MIN_SCORED:
            # A year of daily history is missing for most shares (backfill it in Swing > Data & events).
            # Running now would rank a handful of shares and call it the rule.
            result["waiting"] = {"fill_day": fill.isoformat(), "shares_with_a_year_of_history": scored}
            break
        for book_id in due:
            async with session_factory() as session:
                book = await session.get(PortfolioBook, book_id)
                run = await run_month(session, book, market, signal, fill, contribution, costs)
                await session.commit()
                result["ran"].append(
                    {"book": book_id, "month": run.month.isoformat(), "trades": len(run.detail["trades"])}
                )
                logger.info(
                    "portfolio.month_run", book=book_id, month=run.month.isoformat(), trades=len(run.detail["trades"])
                )
    return result


# ---------------------------------------------------------------- read model


async def overview(session: AsyncSession, index_token: str, members, today: date) -> dict:  # noqa: ANN001
    """What each book holds, worth at the last stored close, against the NIFTY SIP."""
    from app.services import portfolio_gold as pg
    from app.services import portfolio_gold_runner as pgr

    settings = await portfolio_settings(session)
    v3g = await pgr.book_view(session)
    books = list((await session.scalars(select(PortfolioBook).order_by(PortfolioBook.id))).all())
    symbols = {m.instrument_token: m.symbol for m in members}
    out = []
    index_last = (await load_daily(session, index_token, from_date=today - timedelta(days=15)))[-1:]
    lots_of = {book.id: await open_lots(session, book.id) for book in books}
    # Every held share's candles and splits, read once for all the books.
    recent = today - timedelta(days=15)
    bought = [lot.buy_date for lots in lots_of.values() for lot in lots]
    held = sorted({lot.instrument_token for lots in lots_of.values() for lot in lots})
    since = min([recent, *(day - HELD_EVENTS_MARGIN for day in bought)])
    daily = await load_daily_many(session, held, from_date=since)
    confirmed = await confirmed_adjustments_many(session, held)
    for book in books:
        lots = lots_of[book.id]
        tokens = sorted({lot.instrument_token for lot in lots})
        events: dict[str, list[tuple[date, Decimal]]] = {}
        for token in tokens:
            first = min(lot.buy_date for lot in lots if lot.instrument_token == token)
            bars = [bar for bar in daily[token] if bar.session_date >= first - HELD_EVENTS_MARGIN]
            events[token] = [(a.ex_date, a.price_factor) for a in adjustments(bars, confirmed[token])]
        holdings = []
        value = Decimal(book.cash)
        for token in tokens:
            mine = [lot for lot in lots if lot.instrument_token == token]
            qty = sum(pd.shares_now(lot.quantity, lot.buy_date, events.get(token, []), today) for lot in mine)
            basis = sum((lot.basis for lot in mine), Decimal("0"))
            last = [bar for bar in daily[token][-1:] if bar.session_date >= recent]
            close = last[0].close if last else None
            worth = close * qty if close is not None else None
            if worth is not None:
                value += worth
            holdings.append(
                {
                    "symbol": symbols.get(token, mine[0].symbol),
                    "quantity": qty,
                    "basis": float(basis),
                    "last_close": float(close) if close is not None else None,
                    "last_close_date": last[0].session_date.isoformat() if last else None,
                    "value": float(worth) if worth is not None else None,
                    "unrealised": float(worth - basis) if worth is not None else None,
                    "first_bought": min(lot.buy_date for lot in mine).isoformat(),
                }
            )
        for h in holdings:
            h["weight_pct"] = round(h["value"] / float(value) * 100, 2) if h["value"] and value else None
        runs = list(
            (
                await session.scalars(
                    select(PortfolioRun).where(PortfolioRun.book_id == book.id).order_by(PortfolioRun.month)
                )
            ).all()
        )
        bench_value = Decimal(book.benchmark_units) * index_last[0].close if index_last else Decimal("0")
        as_of = index_last[0].session_date if index_last else today
        flows = [(r.fill_date, -float(r.contribution)) for r in runs]
        x = pd.xirr([*flows, (as_of, float(value))]) if runs else None
        bx = pd.xirr([*flows, (as_of, float(bench_value))]) if runs else None
        realised = list(
            (
                await session.scalars(
                    select(PortfolioLot).where(PortfolioLot.book_id == book.id, PortfolioLot.status == "CLOSED")
                )
            ).all()
        )
        variant = pd.VARIANTS.get(book.id)
        gold_book = book.id == pg.BOOK_ID
        out.append(
            {
                "id": book.id,
                "name": v3g["name"] if gold_book else variant.name if variant else book.id,
                "evidence": v3g["evidence"] if gold_book else variant.evidence if variant else "",
                "evidence_note": v3g["note"] if gold_book else variant.note if variant else "",
                "active": v3g["active"] if gold_book else book.id in settings.variants and settings.enabled,
                "started_on": book.started_on.isoformat(),
                "months_run": len(runs),
                "contributed": float(book.contributed),
                "cash": float(book.cash),
                "value": float(value),
                "realised_gain": float(sum((lot.gain or 0 for lot in realised), Decimal("0"))),
                "tax_paid": float(book.tax_paid),
                "charges_paid": float(book.charges_paid),
                "xirr": x,
                "benchmark_value": float(bench_value),
                "benchmark_xirr": bx,
                "as_of": as_of.isoformat(),
                "holdings": sorted(holdings, key=lambda h: -(h["value"] or 0)),
                "last_run": _run_view(runs[-1]) if runs else None,
            }
        )
    return {"settings": settings.model_dump(), "paper_only": True, "books": out}


def _run_view(run: PortfolioRun) -> dict:
    return {
        "month": run.month.isoformat(),
        "signal_date": run.signal_date.isoformat(),
        "fill_date": run.fill_date.isoformat(),
        "contribution": float(run.contribution),
        "tax_paid": float(run.tax_paid),
        "charges": float(run.charges),
        "cash_after": float(run.cash_after),
        "value_after": float(run.value_after),
        "benchmark_value_after": float(run.benchmark_value_after),
        "detail": run.detail or {},
    }


async def runs(session: AsyncSession, book_id: str) -> list[dict]:
    rows = await session.scalars(
        select(PortfolioRun).where(PortfolioRun.book_id == book_id).order_by(PortfolioRun.month.desc())
    )
    return [_run_view(r) for r in rows.all()]


async def preview(session: AsyncSession, index_token: str, members, today: date) -> dict:  # noqa: ANN001
    """What each rule would choose from the last stored close. Information only: nothing is recorded."""
    market = await load_market(session, index_token, members, today - timedelta(days=HISTORY_DAYS), today)
    if not market.index_days:
        return {"as_of": None, "variants": {}}
    as_of = market.index_days[-1]
    scores = market.scores(as_of)
    return {
        "as_of": as_of.isoformat(),
        "universe": len(scores),
        "variants": {
            v: [
                {"rank": i + 1, "symbol": s.symbol, "mom_pct": round(s.mom * 100, 2), "vol_pct": round(s.vol * 100, 3)}
                for i, s in enumerate(pd.select_targets(v, pd.rank(v, scores))[0])
            ]
            for v in pd.VARIANTS
        },
    }
