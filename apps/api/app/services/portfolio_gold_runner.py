"""The V3G 70/30 paper book: settings, the month's run, and its ledger. PAPER ONLY.

Rules: ``portfolio_gold``. Runs in the swing worker outside market hours, next
to the monthly paper desk (``portfolio_runner``), and on the same tables
(``portfolio_books``, ``portfolio_lots``, ``portfolio_runs``) under its own book
id, ``V3G_70_30``. It builds no order request and nothing in the order path
reads these tables. It never touches the paper desk's own books, the live
portfolio desk, or any other strategy.

**Capital.** One lump sum (₹5 lakh by default), paid in at the first month,
with no monthly contribution. The NIFTY benchmark gets the same lump sum at
the same open. Changing the capital later does not add money to a book that
has started.

**When a month is run.** As the paper desk: decided on the last close of a
month, filled at the first session's open, recorded in the evening of that
first session once its daily candles are final. A month already recorded is
never run again; a missed month is run late with the same two days.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApplicationSetting, PortfolioBook, PortfolioLot, PortfolioRun
from app.services import portfolio_desk as pd
from app.services import portfolio_gold as pg
from app.services import portfolio_runner as pr
from app.services.market_calculations import CompletedCandle
from app.services.swing_backtest import CostModel
from app.services.swing_data import load_daily

logger = structlog.get_logger("portfolio.v3g")

GOLD_LOOKBACK = timedelta(days=20)
TAX_PAD = Decimal("60")  # the study's allowance for the sale's own charges


async def v3g_settings(session: AsyncSession) -> pg.V3GSettings:
    row = await session.get(ApplicationSetting, pg.SETTINGS_KEY)
    return pg.V3GSettings.model_validate(row.value if row and isinstance(row.value, dict) else {})


# ---------------------------------------------------------------- lots


def lot_takes(
    lots: list[PortfolioLot], quantity: int, events: list[tuple[date, Decimal]], day: date
) -> list[tuple[PortfolioLot, int, int]]:
    """FIFO (lot, shares now, shares taken) for a sale of ``quantity`` shares.

    A lot changed by a split or bonus since its purchase is never cut in two: it
    is sold whole, so the sale can come out a little larger than asked.
    """
    out: list[tuple[PortfolioLot, int, int]] = []
    remaining = quantity
    for lot in lots:
        if remaining <= 0:
            break
        if lot.status == "CLOSED":  # sold earlier in this month's run, e.g. for April tax
            continue
        now = pd.shares_now(lot.quantity, lot.buy_date, events, day)
        if now <= 0:
            continue
        take = min(now, remaining)
        if take < now and now != lot.quantity:
            take = now
        out.append((lot, now, take))
        remaining -= take
    return out


def close_takes(session: AsyncSession, takes: list[tuple[PortfolioLot, int, int]], fill: pg.Fill, day: date) -> None:
    """Record one sale on its lots: whole lots closed, a part split off as its own closed lot."""
    total = sum(take for _, _, take in takes)
    for lot, now, take in takes:
        proceeds = (fill.net_sale * take / total).quantize(pd.PAISA) if total else Decimal("0")
        short = pd.is_short_term(lot.buy_date, day)
        if take >= now:
            lot.status = "CLOSED"
            lot.sell_date = day
            lot.sell_price = fill.price
            lot.sell_quantity = now
            lot.proceeds = proceeds
            lot.gain = (proceeds - lot.basis).quantize(pd.PAISA)
            lot.short_term = short
            continue
        # A part of a lot with no split since purchase: shares now == lot.quantity.
        charges_sold = (Decimal(lot.buy_charges) * take / lot.quantity).quantize(pd.PAISA)
        part = PortfolioLot(
            book_id=lot.book_id,
            instrument_token=lot.instrument_token,
            symbol=lot.symbol,
            status="CLOSED",
            quantity=take,
            buy_date=lot.buy_date,
            buy_price=lot.buy_price,
            buy_charges=charges_sold,
            sell_date=day,
            sell_price=fill.price,
            sell_quantity=take,
            proceeds=proceeds,
            gain=(proceeds - (Decimal(lot.buy_price) * take + charges_sold)).quantize(pd.PAISA),
            short_term=short,
        )
        session.add(part)
        lot.quantity = lot.quantity - take
        lot.buy_charges = Decimal(lot.buy_charges) - charges_sold


# ---------------------------------------------------------------- the month


class Month:
    """One month's working state: cash, holdings, and the trades made, in order."""

    def __init__(self, session: AsyncSession, market: pr.Market, fill: date, cash: Decimal, costs: CostModel) -> None:
        self.session, self.market, self.fill, self.cash, self.costs = session, market, fill, cash, costs
        self.trades: list[dict] = []
        self.charges = Decimal("0")
        self.skipped: list[str] = []

    def record(self, side: str, token: str, symbol: str, fill: pg.Fill, reason: str) -> None:
        self.charges += fill.charges
        self.trades.append(
            {
                "side": side,
                "symbol": symbol,
                "token": token,
                "quantity": fill.quantity,
                "price": float(fill.price),
                "value": float(fill.value),
                "charges": float(fill.charges),
                "reason": reason,
            }
        )

    def sell_stock(self, lots: list[PortfolioLot], token: str, qty: int, open_px: Decimal, reason: str) -> int:
        events = self.market.events.get(token, [])
        takes = lot_takes(lots, qty, events, self.fill)
        qty = sum(t for _, _, t in takes)
        fill = pg.stock_sell(qty, open_px, self.costs, pd.SLIPPAGE)
        if fill is None:
            return 0
        close_takes(self.session, takes, fill, self.fill)
        self.cash += fill.net_sale
        self.record("SELL", token, self.market.symbols.get(token, token), fill, reason)
        return qty

    def sell_gold(self, lots: list[PortfolioLot], units: int, open_px: Decimal, reason: str) -> int:
        takes = lot_takes(lots, units, [], self.fill)
        units = sum(t for _, _, t in takes)
        fill = pg.gold_sell(units, open_px, self.costs)
        if fill is None:
            return 0
        close_takes(self.session, takes, fill, self.fill)
        self.cash += fill.net_sale
        self.record("SELL", pg.GOLD_TOKEN, pg.GOLD_SYMBOL, fill, reason)
        return units


def _gold_bar(bars: list[CompletedCandle], day: date) -> CompletedCandle | None:
    return next((b for b in bars if b.session_date == day), None)


def _gold_close_on_or_before(bars: list[CompletedCandle], day: date) -> Decimal | None:
    upto = [b for b in bars if b.session_date <= day]
    return upto[-1].close if upto else None


async def run_month(
    session: AsyncSession,
    book: PortfolioBook,
    market: pr.Market,
    gold_bars: list[CompletedCandle],
    signal: date,
    fill: date,
    contribution: Decimal,
    costs: CostModel,
) -> PortfolioRun:
    """V3G's month on one book. The caller commits."""
    spec = pd.VARIANTS[pg.STOCK_VARIANT]
    gold_open_bar = _gold_bar(gold_bars, fill)
    gold_signal_close = _gold_close_on_or_before(gold_bars, signal)
    if gold_open_bar is None or gold_signal_close is None:
        raise ValueError("GOLDBEES daily candle missing for the signal or fill day")
    g_open = gold_open_bar.open

    first = Decimal(book.contributed) == 0
    tax = await pr.last_year_tax(session, book.id, fill)
    book.contributed = Decimal(book.contributed) + contribution
    m = Month(session, market, fill, Decimal(book.cash) + contribution, costs)

    lots = await pr.open_lots(session, book.id)
    gold_lots = [lot for lot in lots if lot.instrument_token == pg.GOLD_TOKEN]
    stock_lots: dict[str, list[PortfolioLot]] = {}
    for lot in lots:
        if lot.instrument_token != pg.GOLD_TOKEN:
            stock_lots.setdefault(lot.instrument_token, []).append(lot)
    held = pr.holdings_now([lot for v in stock_lots.values() for lot in v], market, fill)
    gold_units = sum(lot.quantity for lot in gold_lots)

    ranking = pd.rank(pg.STOCK_VARIANT, market.scores(signal))
    buy_candidates, keep = pd.select_targets(pg.STOCK_VARIANT, ranking)
    tokens = set(held) | {s.token for s in ranking[: spec.n_keep]} | {s.token for s in buy_candidates}
    opens = {t: px for t in tokens if (px := market.open_on(t, fill)) is not None}
    closes = {t: c[0] for t in tokens if (c := market.close_on_or_before(t, signal)) is not None}

    # The month-end check, at the signal day's close (the contribution counts as stock-sleeve cash).
    stock_at_signal = sum((closes.get(t, Decimal("0")) * q for t, q in held.items()), Decimal("0"))
    gold_before = pg.gold_weight(stock_at_signal, m.cash, gold_units * gold_signal_close)
    rebalance = pg.needs_rebalance(stock_at_signal, m.cash, gold_units * gold_signal_close, first=first)

    # 1. V3's exits: a holding that left the top 40 (or the universe) is sold whole.
    ranked = {s.token for s in ranking}
    for token in sorted(held):
        if token in keep:
            continue
        if token not in opens:
            m.skipped.append(f"{market.symbols.get(token, token)}: no open price to sell at; kept")
            continue
        reason = "left the universe" if token not in ranked else f"left the top {spec.n_keep}"
        m.sell_stock(stock_lots[token], token, held.pop(token), opens[token], reason)

    # 2. April: last financial year's tax, from cash; GOLDBEES first, then shares pro rata.
    m.cash -= tax
    if m.cash < 0 and gold_units > 0:
        need = pg.gold_units_for(-m.cash * Decimal("1.01") + TAX_PAD, g_open)
        gold_units -= m.sell_gold(gold_lots, min(gold_units, need), g_open, "tax")
    if m.cash < 0:
        stock_open = sum((opens[t] * q for t, q in held.items() if t in opens), Decimal("0"))
        frac = min(1.0, float(-m.cash * Decimal("1.03") / max(stock_open, Decimal("1"))))
        for token, qty in pg.trim_quantities(held, opens, frac, round_up=True).items():
            if m.cash >= 0:
                break
            held[token] -= m.sell_stock(stock_lots[token], token, qty, opens[token], "tax")

    # 3. Sleeves back to 70/30 at this open, only when gold was more than 7 points off.
    held = {t: q for t, q in held.items() if q > 0}
    reserve = Decimal("0")
    if rebalance:
        stock_open = sum((opens[t] * q for t, q in held.items() if t in opens), Decimal("0"))
        _target, gap = pg.rebalance_amounts(stock_open, m.cash, gold_units * g_open)
        if gap < 0:
            units = min(gold_units, int(-gap / (g_open * (1 - pg.ETF_SLIPPAGE))))
            gold_units -= m.sell_gold(gold_lots, units, g_open, "rebalance: gold above 30%")
        elif gap > 0:
            nav = stock_open + m.cash + gold_units * g_open
            slot = nav * pg.STOCK_WEIGHT / spec.n_hold
            room = max(0, spec.n_hold - len(held))
            entrants = min(room, sum(1 for s in buy_candidates if s.token not in held))
            want = gap + entrants * slot - m.cash
            if want > 0 and stock_open > 0:
                frac = min(1.0, float(want / stock_open))
                for token, qty in pg.trim_quantities(held, opens, frac).items():
                    held[token] -= m.sell_stock(
                        stock_lots[token], token, qty, opens[token], "rebalance: stocks above 70%"
                    )
                held = {t: q for t, q in held.items() if q > 0}
            reserve = max(Decimal("0"), min(gap, m.cash))

    # 4. V3's buys and top-ups with the stock sleeve's cash (the gold reserve held back).
    plan = pd.plan_rebalance(
        ranking,
        held,
        opens,
        closes,
        market.symbols,
        m.cash - reserve,
        costs,
        n_hold=spec.n_hold,
        n_keep=spec.n_keep,
        buy_candidates=buy_candidates,
    )
    for t in plan.sells:  # none expected: every holding left is a keeper
        m.skipped.append(f"{t.symbol}: unexpected sell in the plan; ignored")
    for t in plan.buys:
        session.add(
            PortfolioLot(
                book_id=book.id,
                instrument_token=t.token,
                symbol=t.symbol,
                status="OPEN",
                quantity=t.quantity,
                buy_date=fill,
                buy_price=t.price,
                buy_charges=t.charges,
            )
        )
        held[t.token] = held.get(t.token, 0) + t.quantity
        m.record("BUY", t.token, t.symbol, pg.Fill(t.quantity, t.price, t.charges), t.reason)
    m.skipped.extend(plan.skipped)
    m.cash = plan.cash_after + reserve

    # 5. GOLDBEES with the reserve.
    if reserve > 0:
        gfill = pg.gold_buy(reserve, g_open, costs)
        if gfill is not None:
            session.add(
                PortfolioLot(
                    book_id=book.id,
                    instrument_token=pg.GOLD_TOKEN,
                    symbol=pg.GOLD_SYMBOL,
                    status="OPEN",
                    quantity=gfill.quantity,
                    buy_date=fill,
                    buy_price=gfill.price,
                    buy_charges=gfill.charges,
                )
            )
            m.cash -= gfill.cost_of_buy
            gold_units += gfill.quantity
            m.record(
                "BUY", pg.GOLD_TOKEN, pg.GOLD_SYMBOL, gfill, "rebalance: gold to 30%" if not first else "gold sleeve"
            )

    book.cash = m.cash.quantize(pd.PAISA)
    book.tax_paid = Decimal(book.tax_paid) + tax
    book.charges_paid = Decimal(book.charges_paid) + m.charges
    index_open = market.index[fill].open
    book.benchmark_units = Decimal(book.benchmark_units) + contribution * (1 - pd.INDEX_BUY_COST) / index_open

    stock_close = Decimal("0")
    for token, qty in held.items():
        c = market.close_on_or_before(token, fill)
        if c:
            stock_close += c[0] * qty
    gold_close = gold_open_bar.close * gold_units
    value = Decimal(book.cash) + stock_close + gold_close
    run = PortfolioRun(
        book_id=book.id,
        month=pr.month_of(fill),
        signal_date=signal,
        fill_date=fill,
        contribution=contribution,
        tax_paid=tax,
        charges=m.charges.quantize(pd.PAISA),
        cash_after=book.cash,
        value_after=value.quantize(pd.PAISA),
        benchmark_value_after=(Decimal(book.benchmark_units) * market.index[fill].close).quantize(pd.PAISA),
        detail={
            "trades": m.trades,
            "ranking": [
                {"rank": i + 1, "symbol": s.symbol, "mom_pct": round(s.mom * 100, 2), "vol_pct": round(s.vol * 100, 3)}
                for i, s in enumerate(ranking[: spec.n_keep])
            ],
            "universe": len(ranking),
            "target_value": float(plan.target_value),
            "skipped": m.skipped,
            "rebalanced": rebalance,
            "gold_weight_at_signal": float(gold_before) if gold_before is not None else None,
            "gold_weight_after": float(gold_close / value) if value > 0 else None,
            "gold_units": gold_units,
        },
    )
    session.add(run)
    return run


async def run_due(session_factory, index_token: str, members, final_day: date, costs: CostModel, today: date) -> dict:  # noqa: ANN001
    """Run V3G's due month(s). Returns what happened, for the log."""
    async with session_factory() as session:
        cfg = await v3g_settings(session)
        if not cfg.enabled:
            return {"enabled": False}
        book = await session.get(PortfolioBook, pg.BOOK_ID)
        if book is None:
            book = PortfolioBook(
                id=pg.BOOK_ID,
                started_on=today,
                cash=Decimal("0"),
                contributed=Decimal("0"),
                tax_paid=Decimal("0"),
                charges_paid=Decimal("0"),
                benchmark_units=Decimal("0"),
            )
            session.add(book)
            await session.commit()
        started = book.started_on
        done = {
            r.month
            for r in (await session.scalars(select(PortfolioRun).where(PortfolioRun.book_id == pg.BOOK_ID))).all()
        }
        index_bars = await load_daily(session, index_token, from_date=started - timedelta(days=40), to_date=final_day)
    index_days = [bar.session_date for bar in index_bars]
    months = [
        (s, f) for s, f in pd.first_sessions(index_days) if started <= f <= final_day and pr.month_of(f) not in done
    ]
    result: dict = {"enabled": True, "ran": [], "waiting": None}
    if not months:
        return result
    async with session_factory() as session:
        market = await pr.load_market(
            session, index_token, members, months[0][0] - timedelta(days=pr.HISTORY_DAYS), final_day
        )
        gold_bars = await load_daily(session, pg.GOLD_TOKEN, from_date=months[0][0] - GOLD_LOOKBACK, to_date=final_day)
    for signal, fill in months:
        if market.members_on(fill) < pr.MIN_MEMBERS_ON_FILL_DAY:
            result["waiting"] = {"fill_day": fill.isoformat(), "members_with_candles": market.members_on(fill)}
            break
        scored = len(market.scores(signal))
        if scored < pr.MIN_SCORED:
            result["waiting"] = {"fill_day": fill.isoformat(), "shares_with_a_year_of_history": scored}
            break
        if _gold_bar(gold_bars, fill) is None or _gold_close_on_or_before(gold_bars, signal) is None:
            result["waiting"] = {"fill_day": fill.isoformat(), "goldbees_candle": "missing"}
            break
        async with session_factory() as session:
            book = await session.get(PortfolioBook, pg.BOOK_ID)
            contribution = Decimal(str(cfg.capital)) if Decimal(book.contributed) == 0 else Decimal("0")
            run = await run_month(session, book, market, gold_bars, signal, fill, contribution, costs)
            await session.commit()
        result["ran"].append({"book": pg.BOOK_ID, "month": run.month.isoformat(), "trades": len(run.detail["trades"])})
        logger.info("portfolio.v3g_month_run", month=run.month.isoformat(), trades=len(run.detail["trades"]))
    return result


async def book_view(session: AsyncSession) -> dict:
    """What the overview needs to label the V3G book."""
    cfg = await v3g_settings(session)
    return {"name": pg.NAME, "evidence": pg.EVIDENCE, "note": pg.NOTE, "active": cfg.enabled}
