"""The trading record, the way a broker statement reads it.

Four surfaces over one service: a range total, a day-by-day list, a trade list,
and one trade in full. Plus exports, because a record that cannot leave the
application is not much of a record — an accountant does not log in.

Every response carries gross, charges and net separately, and a reconciliation
status per day and per trade. Nothing here ever writes.
"""

import csv
import io
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.api.deps import AppSettings, CurrentUser, DbSession, require_roles
from app.db.models import AuditLog, User, UserRole
from app.services import broker_day_figures, broker_trades, execution_quality, trade_history
from app.services.trading_calendar import MARKET_TIMEZONE

router = APIRouter(prefix="/history", tags=["History"])

# A month, which is the window an operator actually reviews. Long enough to hold
# a losing streak in view, short enough that the page is not a download.
DEFAULT_WINDOW_DAYS = 30
MAX_WINDOW_DAYS = 400


def _today() -> date:
    return datetime.now(UTC).astimezone(MARKET_TIMEZONE).date()


def _range(from_date: date | None, to_date: date | None) -> tuple[date, date]:
    end = to_date or _today()
    begin = from_date or end - timedelta(days=DEFAULT_WINDOW_DAYS)
    if begin > end:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The start of the range is after its end.")
    if (end - begin).days > MAX_WINDOW_DAYS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"That range covers {(end - begin).days} days; {MAX_WINDOW_DAYS} is the most this screen will load "
            "at once. Narrow it, or use the export.",
        )
    return begin, end


class TradeResponse(BaseModel):
    position_id: UUID
    signal_id: UUID
    session_date: str
    instrument_token: str
    script_name: str
    side: str
    strategy_version: str
    status: str
    execution_mode: str
    is_open: bool
    quantity: int
    open_quantity: int
    entry_price: Decimal | None
    exit_price: Decimal | None
    stop_price: Decimal
    target_price: Decimal
    opened_at: str | None
    closed_at: str | None
    gross_pnl: Decimal
    charges: Decimal
    net_pnl: Decimal
    unrealized_pnl: Decimal
    risk_amount: Decimal
    r_multiple: Decimal | None
    reconciliation: str
    reconciliation_label: str
    reconciliation_note: str
    # Whose fills the prices above are. A LIVE row showing the simulator's
    # prices invites a comparison against the broker's own app that it is
    # guaranteed to lose, so the screen is told which it is holding.
    price_source: str
    slippage: Decimal | None
    broker: str | None


class DayResponse(BaseModel):
    session_date: str
    trades: int
    open_trades: int
    wins: int
    losses: int
    scratches: int
    win_rate_percent: Decimal | None
    gross_pnl: Decimal
    charges: Decimal
    net_pnl: Decimal
    unrealized_pnl: Decimal
    best_trade: Decimal | None
    worst_trade: Decimal | None
    live_trades: int
    halt_reason: str | None
    reconciliation: str
    reconciliation_label: str
    reconciliation_note: str
    broker: str | None
    broker_realized_pnl: Decimal | None
    broker_charges: Decimal | None
    broker_net_pnl: Decimal | None
    broker_fetched_at: str | None
    reconstructed: bool


class OverviewResponse(BaseModel):
    from_date: str
    to_date: str
    trading_days: int
    trades: int
    open_trades: int
    wins: int
    losses: int
    scratches: int
    win_rate_percent: Decimal | None
    gross_pnl: Decimal
    charges: Decimal
    net_pnl: Decimal
    best_day: Decimal | None
    worst_day: Decimal | None
    largest_win: Decimal | None
    largest_loss: Decimal | None
    average_win: Decimal | None
    average_loss: Decimal | None
    profit_factor: Decimal | None
    expectancy: Decimal | None
    charges_as_percent_of_gross: Decimal | None
    halted_days: int
    live_trades: int
    reconciliation_counts: dict[str, int]
    reconciliation_labels: dict[str, str]
    broker_realized_pnl: Decimal | None
    broker_charges: Decimal | None
    broker_net_pnl: Decimal | None
    broker_days: int
    days_pending_broker: int


class OrderResponse(BaseModel):
    order_id: UUID
    client_order_id: str
    order_role: str
    order_type: str
    side: str
    status: str
    quantity: int
    filled_quantity: int
    average_fill_price: Decimal | None
    limit_price: Decimal | None
    stop_price: Decimal | None
    fee_total: Decimal
    rejection_reason: str | None
    created_at: str


class FillResponse(BaseModel):
    fill_id: UUID
    order_id: UUID
    side: str
    quantity: int
    price: Decimal
    gross_value: Decimal
    slippage_amount: Decimal
    brokerage: Decimal
    stt: Decimal
    exchange_charge: Decimal
    gst: Decimal
    sebi_charge: Decimal
    stamp_duty: Decimal
    total_fees: Decimal
    occurred_at: str


class TradeDetailResponse(BaseModel):
    trade: TradeResponse
    orders: list[OrderResponse]
    fills: list[FillResponse]


def _stamp(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _trade(record: trade_history.TradeRecord) -> TradeResponse:
    return TradeResponse(
        position_id=record.position_id,
        signal_id=record.signal_id,
        session_date=record.session_date.isoformat(),
        instrument_token=record.instrument_token,
        script_name=record.script_name,
        side=record.side,
        strategy_version=record.strategy_version,
        status=record.status,
        execution_mode=record.execution_mode,
        is_open=record.is_open,
        quantity=record.quantity,
        open_quantity=record.open_quantity,
        entry_price=record.entry_price,
        exit_price=record.exit_price,
        stop_price=record.stop_price,
        target_price=record.target_price,
        opened_at=_stamp(record.opened_at),
        closed_at=_stamp(record.closed_at),
        gross_pnl=record.gross_pnl,
        charges=record.charges,
        net_pnl=record.net_pnl,
        unrealized_pnl=record.unrealized_pnl,
        risk_amount=record.risk_amount,
        r_multiple=record.r_multiple,
        reconciliation=record.reconciliation,
        reconciliation_label=trade_history.STATUS_LABELS[record.reconciliation],
        reconciliation_note=record.reconciliation_note,
        price_source=record.price_source,
        slippage=record.slippage,
        broker=record.broker,
    )


def _day(summary: trade_history.DaySummary) -> DayResponse:
    return DayResponse(
        session_date=summary.session_date.isoformat(),
        trades=summary.trades,
        open_trades=summary.open_trades,
        wins=summary.wins,
        losses=summary.losses,
        scratches=summary.scratches,
        win_rate_percent=summary.win_rate_percent,
        gross_pnl=summary.gross_pnl,
        charges=summary.charges,
        net_pnl=summary.net_pnl,
        unrealized_pnl=summary.unrealized_pnl,
        best_trade=summary.best_trade,
        worst_trade=summary.worst_trade,
        live_trades=summary.live_trades,
        halt_reason=summary.halt_reason,
        reconciliation=summary.reconciliation,
        reconciliation_label=trade_history.STATUS_LABELS[summary.reconciliation],
        reconciliation_note=summary.reconciliation_note,
        broker=summary.broker,
        broker_realized_pnl=summary.broker_realized_pnl,
        broker_charges=summary.broker_charges,
        broker_net_pnl=summary.broker_net_pnl,
        broker_fetched_at=_stamp(summary.broker_fetched_at),
        reconstructed=summary.reconstructed,
    )


@router.get("/overview", response_model=OverviewResponse)
async def overview(
    session: DbSession,
    _: CurrentUser,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    mode: str | None = Query(default=None, description="PAPER, LIVE, or omitted for both."),
    broker: str | None = Query(default=None, description="Narrow to one broker's account."),
    strategy: Annotated[str | None, Query(description="One strategy family, any revision.")] = None,
) -> OverviewResponse:
    begin, end = _range(from_date, to_date)
    records = await trade_history.load_trades(
        session, begin, end, execution_mode=mode, broker=broker, strategy=strategy
    )
    days = await trade_history.summarise_days(
        session, records, begin, end, broker=broker, execution_mode=mode, strategy=strategy
    )
    totals = trade_history.summarise_range(records, days, begin, end)
    return OverviewResponse(
        from_date=totals.from_date.isoformat(),
        to_date=totals.to_date.isoformat(),
        trading_days=totals.trading_days,
        trades=totals.trades,
        open_trades=totals.open_trades,
        wins=totals.wins,
        losses=totals.losses,
        scratches=totals.scratches,
        win_rate_percent=totals.win_rate_percent,
        gross_pnl=totals.gross_pnl,
        charges=totals.charges,
        net_pnl=totals.net_pnl,
        best_day=totals.best_day,
        worst_day=totals.worst_day,
        largest_win=totals.largest_win,
        largest_loss=totals.largest_loss,
        average_win=totals.average_win,
        average_loss=totals.average_loss,
        profit_factor=totals.profit_factor,
        expectancy=totals.expectancy,
        charges_as_percent_of_gross=totals.charges_as_percent_of_gross,
        halted_days=totals.halted_days,
        live_trades=totals.live_trades,
        reconciliation_counts=totals.reconciliation_counts,
        reconciliation_labels=trade_history.STATUS_LABELS,
        broker_realized_pnl=totals.broker_realized_pnl,
        broker_charges=totals.broker_charges,
        broker_net_pnl=totals.broker_net_pnl,
        broker_days=totals.broker_days,
        days_pending_broker=totals.days_pending_broker,
    )


class QualityResponse(BaseModel):
    """Execution quality for a range: fill rate, slippage, and what a trade is worth."""

    from_date: str
    to_date: str
    verdict: str
    notes: list[str]
    signals: int
    accepted: int
    refused: int
    refusals: dict[str, int]
    sent: int
    filled: int
    unknown_fills: int
    fill_rate_percent: Decimal | None
    acceptance_percent: Decimal | None
    entry_slippage_trades: int
    entry_slippage_average: Decimal | None
    entry_slippage_worst: Decimal | None
    trade_slippage_trades: int
    trade_slippage_total: Decimal
    trade_slippage_average: Decimal | None
    trades: int
    wins: int
    losses: int
    scratches: int
    win_rate_percent: Decimal | None
    break_even_win_rate_percent: Decimal | None
    average_win: Decimal | None
    average_loss: Decimal | None
    gross_per_trade: Decimal | None
    net_per_trade: Decimal | None
    average_r: Decimal | None
    gross: Decimal
    charges_estimated: Decimal
    charges_broker: Decimal | None
    charges_per_trade: Decimal | None
    charges_percent_of_gross: Decimal | None
    charge_days_settled: int
    charge_days_pending: int
    strategies: list[dict]


@router.get("/quality", response_model=QualityResponse)
async def quality(
    session: DbSession,
    _: CurrentUser,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    broker: str | None = Query(default=None, description="Narrow to one broker's account."),
) -> QualityResponse:
    """How well the system traded, as opposed to what it traded.

    Live only, and not optional: a paper trade has no broker fill behind it, so
    including one would dilute every figure here with a trade that cost nothing
    and filled perfectly.
    """
    begin, end = _range(from_date, to_date)
    records = await trade_history.load_trades(session, begin, end, execution_mode="LIVE", broker=broker)
    days = await trade_history.summarise_days(session, records, begin, end, broker=broker, execution_mode="LIVE")
    report = await execution_quality.build_report(session, begin, end, records, days)
    return QualityResponse(
        from_date=report.from_date.isoformat(),
        to_date=report.to_date.isoformat(),
        verdict=report.verdict,
        notes=report.notes,
        signals=report.funnel.signals,
        accepted=report.funnel.accepted,
        refused=report.funnel.refused,
        refusals=report.funnel.refusals,
        sent=report.funnel.sent,
        filled=report.funnel.filled,
        unknown_fills=report.funnel.unknown,
        fill_rate_percent=report.funnel.fill_rate_percent,
        acceptance_percent=report.funnel.acceptance_percent,
        entry_slippage_trades=report.slippage.entry_trades,
        entry_slippage_average=report.slippage.entry_average,
        entry_slippage_worst=report.slippage.entry_worst,
        trade_slippage_trades=report.slippage.trade_trades,
        trade_slippage_total=report.slippage.trade_total,
        trade_slippage_average=report.slippage.trade_average,
        trades=report.expectancy.trades,
        wins=report.expectancy.wins,
        losses=report.expectancy.losses,
        scratches=report.expectancy.scratches,
        win_rate_percent=report.expectancy.win_rate_percent,
        break_even_win_rate_percent=report.expectancy.break_even_win_rate_percent,
        average_win=report.expectancy.average_win,
        average_loss=report.expectancy.average_loss,
        gross_per_trade=report.expectancy.gross_per_trade,
        net_per_trade=report.expectancy.net_per_trade,
        average_r=report.expectancy.average_r,
        gross=report.charges.gross,
        charges_estimated=report.charges.estimated,
        charges_broker=report.charges.broker,
        charges_per_trade=report.charges.per_trade,
        charges_percent_of_gross=report.charges.percent_of_gross,
        charge_days_settled=report.charges.broker_days,
        charge_days_pending=report.charges.days_pending,
        strategies=[
            {
                "strategy_version": row.strategy_version,
                "trades": row.trades,
                "wins": row.wins,
                "net": str(row.net),
                "net_per_trade": str(row.net_per_trade) if row.net_per_trade is not None else None,
                "average_r": str(row.average_r) if row.average_r is not None else None,
            }
            for row in report.strategies
        ],
    )


@router.get("/daily", response_model=list[DayResponse])
async def daily(
    session: DbSession,
    _: CurrentUser,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    mode: str | None = Query(default=None, description="PAPER, LIVE, or omitted for both."),
    broker: str | None = Query(default=None, description="Narrow to one broker's account."),
    strategy: Annotated[str | None, Query(description="One strategy family, any revision.")] = None,
) -> list[DayResponse]:
    begin, end = _range(from_date, to_date)
    records = await trade_history.load_trades(
        session, begin, end, execution_mode=mode, broker=broker, strategy=strategy
    )
    summaries = await trade_history.summarise_days(
        session, records, begin, end, broker=broker, execution_mode=mode, strategy=strategy
    )
    return [_day(summary) for summary in summaries]


class BrokerTradeResponse(BaseModel):
    """One matched buy/sell pair, as the broker reported it.

    No stop, no target, no risk and no net: the first three are ours and are not
    in any broker report, and the fourth cannot exist because no broker
    publishes a per-trade cost. Absent rather than zero, as everywhere else.
    """

    session_date: str
    broker: str
    script_name: str
    isin: str | None
    trade_type: str | None
    quantity: int | None
    buy_price: Decimal | None
    sell_price: Decimal | None
    gross_pnl: Decimal | None
    fetched_at: str | None


@router.get("/broker-trades", response_model=list[BrokerTradeResponse])
async def broker_trade_rows(
    session: DbSession,
    _: CurrentUser,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    broker: str | None = Query(default=None, description="Narrow to one broker's account."),
) -> list[BrokerTradeResponse]:
    """The broker's own trades for a range, out of the reports already stored.

    No request reaches the broker here. These rows were downloaded with the day
    figures and kept; this reads them back, which is why it works for a session
    whose local record no longer exists.
    """
    begin, end = _range(from_date, to_date)
    rows = await broker_trades.load_broker_trades(session, begin, end, broker=broker)
    return [
        BrokerTradeResponse(
            session_date=row.session_date.isoformat(),
            broker=row.broker,
            script_name=row.script_name,
            isin=row.isin,
            trade_type=row.trade_type,
            quantity=row.quantity,
            buy_price=row.buy_price,
            sell_price=row.sell_price,
            gross_pnl=row.gross_pnl,
            fetched_at=_stamp(row.fetched_at),
        )
        for row in rows
    ]


class StrategyResponse(BaseModel):
    strategy: str
    execution_mode: str
    trades: int
    open_trades: int
    wins: int
    losses: int
    scratches: int
    win_rate_percent: Decimal | None
    gross_pnl: Decimal
    charges: Decimal
    net_pnl: Decimal
    average_r: Decimal | None
    best_trade: Decimal | None
    worst_trade: Decimal | None


@router.get("/strategies", response_model=list[StrategyResponse])
async def strategies(
    session: DbSession,
    _: CurrentUser,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
) -> list[StrategyResponse]:
    """Each strategy's live and paper results over the range, side by side and never summed."""
    begin, end = _range(from_date, to_date)
    records = await trade_history.load_trades(session, begin, end)
    return [
        StrategyResponse.model_validate(row, from_attributes=True)
        for row in trade_history.summarise_strategies(records)
    ]


@router.get("/trades", response_model=list[TradeResponse])
async def trades(
    session: DbSession,
    _: CurrentUser,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    session_date: date | None = Query(default=None),
    instrument_token: str | None = Query(default=None),
    strategy_version: str | None = Query(default=None),
    mode: str | None = Query(default=None, description="PAPER, LIVE, or omitted for both."),
    broker: str | None = Query(default=None, description="Narrow to one broker's account."),
    strategy: Annotated[str | None, Query(description="One strategy family, any revision.")] = None,
) -> list[TradeResponse]:
    begin, end = (session_date, session_date) if session_date else _range(from_date, to_date)
    records = await trade_history.load_trades(
        session,
        begin,
        end,
        instrument_token=instrument_token,
        strategy_version=strategy_version,
        execution_mode=mode,
        broker=broker,
        strategy=strategy,
    )
    return [_trade(record) for record in records]


@router.get("/trades/{position_id}", response_model=TradeDetailResponse)
async def trade_detail(session: DbSession, _: CurrentUser, position_id: UUID) -> TradeDetailResponse:
    found = await trade_history.load_trade_detail(session, position_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such trade.")
    record, orders, fills = found
    return TradeDetailResponse(
        trade=_trade(record),
        orders=[
            OrderResponse(
                order_id=order.order_id,
                client_order_id=order.client_order_id,
                order_role=order.order_role,
                order_type=order.order_type,
                side=order.side,
                status=order.status,
                quantity=order.quantity,
                filled_quantity=order.filled_quantity,
                average_fill_price=order.average_fill_price,
                limit_price=order.limit_price,
                stop_price=order.stop_price,
                fee_total=order.fee_total,
                rejection_reason=order.rejection_reason,
                created_at=order.created_at.isoformat(),
            )
            for order in orders
        ],
        fills=[
            FillResponse(
                fill_id=fill.fill_id,
                order_id=fill.order_id,
                side=fill.side,
                quantity=fill.quantity,
                price=fill.price,
                gross_value=fill.gross_value,
                slippage_amount=fill.slippage_amount,
                brokerage=fill.brokerage,
                stt=fill.stt,
                exchange_charge=fill.exchange_charge,
                gst=fill.gst,
                sebi_charge=fill.sebi_charge,
                stamp_duty=fill.stamp_duty,
                total_fees=fill.total_fees,
                occurred_at=fill.occurred_at.isoformat(),
            )
            for fill in fills
        ],
    )


# --- exports --------------------------------------------------------------

# The trade sheet's columns, in the order an accountant reads them. Gross,
# charges and net are three columns and never one: a spreadsheet that carried
# only "P&L" would be re-derived wrongly by whoever opened it next.
TRADE_COLUMNS = (
    ("session_date", "Session date"),
    ("script_name", "Instrument"),
    ("side", "Side"),
    ("strategy_version", "Strategy"),
    ("execution_mode", "Mode"),
    ("quantity", "Quantity"),
    ("entry_price", "Entry"),
    ("exit_price", "Exit"),
    ("stop_price", "Stop"),
    ("target_price", "Target"),
    ("gross_pnl", "Gross P&L"),
    ("charges", "Charges"),
    ("net_pnl", "Net P&L"),
    # An export read against a broker contract note needs to say which prices
    # it is carrying, for the same reason the screen does.
    ("price_source", "Prices from"),
    ("slippage", "Slippage vs model"),
    ("r_multiple", "R multiple"),
    ("risk_amount", "Risk planned"),
    ("status", "Position status"),
    ("opened_at", "Opened"),
    ("closed_at", "Closed"),
    ("reconciliation_label", "Reconciliation"),
    ("reconciliation_note", "Reconciliation note"),
    ("position_id", "Position id"),
)

DAY_COLUMNS = (
    ("session_date", "Session date"),
    ("trades", "Trades"),
    ("wins", "Wins"),
    ("losses", "Losses"),
    ("scratches", "Scratches"),
    ("win_rate_percent", "Win rate %"),
    ("gross_pnl", "Gross P&L"),
    ("charges", "Charges"),
    ("net_pnl", "Net P&L"),
    ("best_trade", "Best trade"),
    ("worst_trade", "Worst trade"),
    ("live_trades", "Live trades"),
    ("halt_reason", "Day ended by"),
    ("reconciliation_label", "Reconciliation"),
    ("reconstructed", "Rebuilt from broker"),
    ("broker", "Broker"),
    ("broker_realized_pnl", "Broker realised"),
    ("broker_charges", "Broker charges"),
    ("broker_net_pnl", "Broker net"),
    ("broker_fetched_at", "Broker figures fetched"),
    ("reconciliation_note", "Reconciliation note"),
)


def _cell(value):
    """A value a spreadsheet will not mangle.

    Decimals become floats because openpyxl writes a Decimal as a string, and a
    column of text right-aligned to look like money is the kind of thing nobody
    notices until they sum it.
    """
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _rows(items, columns) -> list[list]:
    return [[_cell(getattr(item, key)) for key, _ in columns] for item in items]


async def _sheets(session, begin: date, end: date, mode: str | None, strategy: str | None):
    records = await trade_history.load_trades(session, begin, end, execution_mode=mode, strategy=strategy)
    days = await trade_history.summarise_days(
        session, records, begin, end, execution_mode=mode, strategy=strategy
    )
    totals = trade_history.summarise_range(records, days, begin, end)
    return [_trade(record) for record in records], [_day(summary) for summary in days], totals


@router.get("/export.csv")
async def export_csv(
    session: DbSession,
    _: CurrentUser,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    mode: Annotated[str | None, Query(description="PAPER, LIVE, or omitted for both.")] = None,
    strategy: Annotated[str | None, Query(description="One strategy family, any revision.")] = None,
) -> StreamingResponse:
    """The trade list as CSV. One sheet's worth, because CSV holds one table."""
    begin, end = _range(from_date, to_date)
    trades_out, _days, _totals = await _sheets(session, begin, end, mode, strategy)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([label for _, label in TRADE_COLUMNS])
    writer.writerows(_rows(trades_out, TRADE_COLUMNS))
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="trade-history-{begin}-to-{end}.csv"'},
    )


@router.get("/export.xlsx")
async def export_xlsx(
    session: DbSession,
    _: CurrentUser,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    mode: Annotated[str | None, Query(description="PAPER, LIVE, or omitted for both.")] = None,
    strategy: Annotated[str | None, Query(description="One strategy family, any revision.")] = None,
) -> StreamingResponse:
    """Three sheets: the summary, the days, the trades.

    The summary sheet leads with a line saying charges are estimated locally,
    because a spreadsheet outlives the screen it was exported from and will be
    read by somebody who never saw the reconciliation column.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font

    begin, end = _range(from_date, to_date)
    trades_out, days_out, totals = await _sheets(session, begin, end, mode, strategy)

    book = Workbook()
    summary = book.active
    summary.title = "Summary"
    summary.append(["Trading history", f"{begin} to {end}"])
    if mode or strategy:
        summary.append(["Filtered to", ", ".join(part for part in (mode, strategy) if part)])
    summary.append([])
    summary.append(
        [
            "Charges shown are this system's estimate from the published rate card, except where a broker "
            "figure is recorded against the day. Brokers report charges aggregated over a date range, never "
            "per trade."
        ]
    )
    summary.append([])
    for label, value in (
        ("Trading days", totals.trading_days),
        ("Trades", totals.trades),
        ("Open at export", totals.open_trades),
        ("Wins", totals.wins),
        ("Losses", totals.losses),
        ("Scratches", totals.scratches),
        ("Win rate %", totals.win_rate_percent),
        ("Gross P&L", totals.gross_pnl),
        ("Charges", totals.charges),
        ("Net P&L", totals.net_pnl),
        ("Charges as % of gross", totals.charges_as_percent_of_gross),
        ("Best day", totals.best_day),
        ("Worst day", totals.worst_day),
        ("Largest win", totals.largest_win),
        ("Largest loss", totals.largest_loss),
        ("Average win", totals.average_win),
        ("Average loss", totals.average_loss),
        ("Profit factor", totals.profit_factor),
        ("Expectancy a trade", totals.expectancy),
        ("Days ended by a limit", totals.halted_days),
        ("Live trades", totals.live_trades),
    ):
        summary.append([label, _cell(value)])
    summary["A1"].font = Font(bold=True)

    for title, items, columns in (("Days", days_out, DAY_COLUMNS), ("Trades", trades_out, TRADE_COLUMNS)):
        sheet = book.create_sheet(title)
        sheet.append([label for _, label in columns])
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = "A2"
        for row in _rows(items, columns):
            sheet.append(row)

    buffer = io.BytesIO()
    book.save(buffer)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="trade-history-{begin}-to-{end}.xlsx"'},
    )


# --- the broker's own figures --------------------------------------------


class BrokerFetchResponse(BaseModel):
    session_date: str
    broker: str
    realized_pnl: Decimal | None
    charges: Decimal | None
    turnover: Decimal | None
    trade_count: int | None
    fetched_at: str
    note: str


@router.post("/broker-figures/{session_date}", response_model=BrokerFetchResponse)
async def fetch_broker_figures(
    session_date: date,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.TRADER)),
) -> BrokerFetchResponse:
    """Ask the broker what one session was worth, and record it beside our own.

    Read-only at the broker: this goes through the report client, which has no
    method that can place, modify or cancel an order. The result is appended to
    ``broker_day_snapshots``; nothing is written back into the local record.

    Re-running it on a day already fetched is normal and expected. A broker's
    own figures settle over hours, and each fetch is kept so that a day which
    moves from MISMATCH to MATCHED leaves evidence of having moved.
    """
    if session_date > _today():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That session has not happened yet.")

    from app.services.live_execution_gateway import upstox_token_for
    from app.services.upstox_orders import UpstoxError, UpstoxReportClient, UpstoxSession

    token = await upstox_token_for(settings, session)
    if not token:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Upstox has no stored access token. Authorise it in the Upstox console first.",
        )

    client = UpstoxReportClient(settings, UpstoxSession(access_token=token))
    try:
        figures = await broker_day_figures.fetch_upstox_day(client, session_date)
    except UpstoxError as error:
        # Relayed rather than swallowed: "the token expired" and "that financial
        # year has no data" need different actions from the operator, and a
        # generic failure message would send them looking in the wrong place.
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Upstox refused the report request: {error}") from error

    snapshot = await broker_day_figures.record(session, session_date, figures)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="history.broker_figures_fetched",
            metadata_json={
                "session_date": session_date.isoformat(),
                "broker": snapshot.broker,
                "trade_count": figures.trade_count,
            },
        )
    )
    await session.commit()
    await session.refresh(snapshot)

    return BrokerFetchResponse(
        session_date=session_date.isoformat(),
        broker=snapshot.broker,
        realized_pnl=figures.realized_pnl,
        charges=figures.charges,
        turnover=figures.turnover,
        trade_count=figures.trade_count,
        fetched_at=snapshot.fetched_at.isoformat(),
        note=(
            "Recorded beside the local figures, not over them. Charges from this report are the day's "
            "total; the broker publishes no per-trade charge, so per-trade costs stay locally estimated."
        ),
    )
