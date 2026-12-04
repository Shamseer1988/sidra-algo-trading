"""The trading record: what was taken, what it cost, and whether the broker agrees.

Three things this module refuses to do, each because the alternative is a way of
being quietly wrong about money.

**Gross, charges and net are always carried separately.** A single "P&L" figure
is the most common way a trading record lies. A day that made ₹900 before costs
and ₹340 after is not a ₹900 day, and a strategy judged on gross is being judged
on a number nobody can withdraw. Every row here carries all three.

**Charges are labelled as estimates, because they are.** Upstox reports charges
aggregated over a date range and never per trade; Firstock does not report them
per trade either. Per-trade costs in this system are therefore computed locally
from the published rate card and always will be. ``ESTIMATED_CHARGES`` is the
normal steady state for a reconciled day, not a fault — which is why it is a
distinct status rather than a flavour of MISMATCH.

**Broker figures never overwrite local ones.** They live in
``broker_day_snapshots`` and are compared, not merged. The local figure is what
this system believed at the time, which is the thing an audit is actually asking
about; replacing it would leave nothing to audit.

A note on what a "trade" is. One row per ``PaperPosition``, which is one entry
and its exit — not one order and not one fill. That matches how a trader counts
("I took four trades today") and it matches the daily ceiling in
``trade_counter``, which counts an entry's first fill. Counting orders would
double every trade; counting fills would multiply them by however many partials
the simulator produced.
"""

from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BrokerDaySnapshot,
    LiveOrderSubmission,
    PaperFill,
    PaperOrder,
    PaperPosition,
    PaperSignal,
    SessionHalt,
)
from app.services.live_fills import FillSide, SignalFills, fills_by_signal
from app.services.trade_counter import LIVE_PLACED_STATUSES

# Reconciliation vocabulary. Four states, and the distinction between the middle
# two is the one that matters: "we have not asked the broker yet" and "the broker
# does not publish this per trade" are different situations with different fixes.
MATCHED = "MATCHED"
ESTIMATED_CHARGES = "ESTIMATED_CHARGES"
BROKER_DATA_PENDING = "BROKER_DATA_PENDING"
MISMATCH = "MISMATCH"
# A fifth, and a different kind of thing from the other four. They each say what
# a comparison found; this one says there was nothing to compare. A day we hold
# no local record of -- after a history purge, or on a deployment rebuilt from a
# backup that did not include it -- exists only in the broker's report. Calling
# that MATCHED would claim an agreement nobody tested, and calling it anything
# else would send the operator looking for a local record that is not there.
RECONSTRUCTED = "RECONSTRUCTED"

STATUS_LABELS = {
    MATCHED: "Matched",
    ESTIMATED_CHARGES: "Estimated charges",
    BROKER_DATA_PENDING: "Broker data pending",
    MISMATCH: "Mismatch",
    RECONSTRUCTED: "Reconstructed from broker",
}

# One rupee. Rounding differs between our rate card and the broker's — they round
# per order, per scrip and per segment in an order nobody publishes — so sub-rupee
# disagreement is arithmetic, not a discrepancy. Anything larger is worth a look.
TOLERANCE = Decimal("1.00")

PAPER = "PAPER"
LIVE = "LIVE"

# Whose prices a row is carrying. The distinction is not cosmetic: a LIVE row
# showing the simulator's fills invites exactly the comparison against the
# broker's app that it is guaranteed to lose.
MODEL = "MODEL"
BROKER = "BROKER"

CLOSED_STATUSES = frozenset({"CLOSED", "FLATTENED", "EXITED"})


def _money(value) -> Decimal:
    return Decimal(str(value or 0))


@dataclass(frozen=True)
class TradeRecord:
    """One position, from entry to exit, with its money broken out."""

    position_id: UUID
    signal_id: UUID
    session_date: date
    instrument_token: str
    script_name: str
    side: str
    strategy_version: str
    status: str
    execution_mode: str
    quantity: int
    open_quantity: int
    entry_price: Decimal | None
    exit_price: Decimal | None
    stop_price: Decimal
    target_price: Decimal
    opened_at: datetime | None
    closed_at: datetime | None
    gross_pnl: Decimal
    charges: Decimal
    net_pnl: Decimal
    unrealized_pnl: Decimal
    risk_amount: Decimal
    reconciliation: str
    reconciliation_note: str
    # Where the prices above came from. BROKER means the fills were read back
    # from the order book; MODEL means they are the simulator's, either because
    # the trade was paper or because no fill has been recorded for it yet.
    # Which broker this trade reached, or None for a paper one. On the record
    # rather than looked up per screen: an account's P&L is a question about one
    # account, and a figure that summed two brokers would be true of neither.
    broker: str | None = None
    price_source: str = MODEL
    # The simulator's gross, kept alongside even when the broker's is shown.
    # Their difference is slippage, and it is the number that was invisible for
    # as long as only one of them reached the screen.
    modelled_gross_pnl: Decimal = Decimal("0")
    # False for a live trade the simulator never opened a position for (see
    # ``_live_only_records``). There is no modelled figure to measure slippage
    # against, and reporting zero would claim the fills matched a model that
    # did not exist.
    has_model: bool = True
    # The stop the trade was sized from (the signal's). ``stop_price`` is the position's stop
    # NOW, which the live exit manager moves (to break-even, for one); R measured against a
    # moved stop is meaningless -- on 4 Dec 2026 TATASTEEL showed +111.67R for a +1.05R trade.
    # None where unknown; readers then fall back to ``stop_price``.
    planned_stop: Decimal | None = None

    @property
    def slippage(self) -> Decimal | None:
        """Broker gross minus modelled gross, where both are known.

        Negative means the fills were worse than the model assumed, which is
        the usual direction and the honest one to show.
        """
        if self.price_source != BROKER or not self.has_model:
            return None
        return (self.gross_pnl - self.modelled_gross_pnl).quantize(Decimal("0.01"))

    @property
    def is_open(self) -> bool:
        return self.open_quantity > 0 or self.status not in CLOSED_STATUSES

    @property
    def r_multiple(self) -> Decimal | None:
        """Net result as a multiple of the risk that was planned for it.

        Net, not gross. An R measured before costs flatters every strategy by
        exactly the amount it costs to run, which is the amount that decides
        whether it is worth running.
        """
        if self.risk_amount <= 0 or self.is_open:
            return None
        return (self.net_pnl / self.risk_amount).quantize(Decimal("0.01"))


@dataclass
class DaySummary:
    """One session: the day as a trader would read it off a broker statement."""

    session_date: date
    trades: int = 0
    open_trades: int = 0
    wins: int = 0
    losses: int = 0
    scratches: int = 0
    gross_pnl: Decimal = Decimal("0")
    charges: Decimal = Decimal("0")
    net_pnl: Decimal = Decimal("0")
    # Carried separately because the day's net includes it while a position is
    # still open, and a figure that moves with the market should not be read as
    # money that was made.
    unrealized_pnl: Decimal = Decimal("0")
    best_trade: Decimal | None = None
    worst_trade: Decimal | None = None
    live_trades: int = 0
    halt_reason: str | None = None
    reconciliation: str = ESTIMATED_CHARGES
    reconciliation_note: str = ""
    broker_realized_pnl: Decimal | None = None
    broker_charges: Decimal | None = None
    broker_fetched_at: datetime | None = None
    broker: str | None = None
    # True when every figure on this day came from the broker because we hold no
    # local record of it. The flag travels to the screen so the day can say so:
    # a reconstructed day has no stop, no target and no strategy behind it, and
    # reading one as though it were our own record would be reading an audit
    # trail that does not exist.
    reconstructed: bool = False

    @property
    def broker_net_pnl(self) -> Decimal | None:
        """The day as the broker's own statement nets it, or None.

        Both halves or nothing. A broker that reported a realised figure but no
        charges has not told us what the day was worth, and subtracting zero
        charges from it would publish a net that is too flattering by exactly
        the amount the day cost — the error always points the same way.

        Computed here rather than in the browser for the reason every other
        total in this system is: a figure assembled from two Decimals by
        JavaScript arithmetic is the one that ends up disagreeing with the
        statement it claims to be quoting.
        """
        if self.broker_realized_pnl is None or self.broker_charges is None:
            return None
        return self.broker_realized_pnl - self.broker_charges

    @property
    def win_rate_percent(self) -> Decimal | None:
        decided = self.wins + self.losses
        if not decided:
            return None
        return (Decimal(self.wins) * 100 / Decimal(decided)).quantize(Decimal("0.01"))


@dataclass
class Overview:
    """A date range, totalled. Every figure here is net unless it says otherwise."""

    from_date: date
    to_date: date
    trading_days: int = 0
    trades: int = 0
    open_trades: int = 0
    wins: int = 0
    losses: int = 0
    scratches: int = 0
    gross_pnl: Decimal = Decimal("0")
    charges: Decimal = Decimal("0")
    net_pnl: Decimal = Decimal("0")
    best_day: Decimal | None = None
    worst_day: Decimal | None = None
    largest_win: Decimal | None = None
    largest_loss: Decimal | None = None
    average_win: Decimal | None = None
    average_loss: Decimal | None = None
    profit_factor: Decimal | None = None
    expectancy: Decimal | None = None
    charges_as_percent_of_gross: Decimal | None = None
    halted_days: int = 0
    live_trades: int = 0
    reconciliation_counts: dict[str, int] = field(default_factory=dict)
    # The same range as the broker's own statements add it up, over the days the
    # broker has reported both a realised figure and charges for. ``broker_days``
    # and ``days_pending_broker`` are carried beside it because a total over four
    # of a month's nineteen sessions is not a month, and a reader given only the
    # total has no way to tell which they are looking at.
    broker_realized_pnl: Decimal | None = None
    broker_charges: Decimal | None = None
    broker_net_pnl: Decimal | None = None
    broker_days: int = 0
    days_pending_broker: int = 0

    @property
    def win_rate_percent(self) -> Decimal | None:
        decided = self.wins + self.losses
        if not decided:
            return None
        return (Decimal(self.wins) * 100 / Decimal(decided)).quantize(Decimal("0.01"))


# --- reconciliation -------------------------------------------------------


def reconcile_day(
    *,
    live_trades: int,
    local_gross: Decimal,
    local_charges: Decimal,
    snapshot: BrokerDaySnapshot | None,
) -> tuple[str, str]:
    """Decide what the broker's figures say about a day, and say it in words.

    The interesting case is the third one. Our charges are an estimate and are
    admitted to be; a broker figure that differs from the estimate is new
    information about the estimate, not evidence that the trades are wrong. So a
    charge difference on its own stays ESTIMATED_CHARGES and carries the delta,
    while a P&L difference is a real MISMATCH — it means the fills, quantities or
    prices are not what we recorded, and that is worth stopping for.
    """
    if live_trades == 0:
        return (
            ESTIMATED_CHARGES,
            "Paper session. Charges are this system's estimate from the published rate card, "
            "and there is no broker side to match them against.",
        )
    if snapshot is None:
        return (
            BROKER_DATA_PENDING,
            f"{live_trades} live trade{'s were' if live_trades != 1 else ' was'} taken. "
            "The broker's own figures for this day have not been fetched yet.",
        )

    broker_pnl = None if snapshot.realized_pnl is None else _money(snapshot.realized_pnl)
    broker_charges = None if snapshot.charges is None else _money(snapshot.charges)
    if broker_pnl is None and broker_charges is None:
        return (
            BROKER_DATA_PENDING,
            f"A snapshot from {snapshot.broker} ({snapshot.source}) exists for this day but reported "
            "neither a realised figure nor charges.",
        )

    notes: list[str] = []
    if broker_pnl is not None:
        delta = broker_pnl - local_gross
        if abs(delta) > TOLERANCE:
            return (
                MISMATCH,
                f"{snapshot.broker} reports ₹{broker_pnl} realised against our ₹{local_gross} "
                f"(off by ₹{delta}). Our figures are unchanged; this needs explaining before the "
                "day is trusted.",
            )
        notes.append(f"realised P&L agrees with {snapshot.broker} within ₹{TOLERANCE}")

    if broker_charges is not None:
        delta = broker_charges - local_charges
        if abs(delta) > TOLERANCE:
            return (
                ESTIMATED_CHARGES,
                f"{snapshot.broker} charged ₹{broker_charges} against our estimate of ₹{local_charges} "
                f"(off by ₹{delta}). The broker's figure is the real cost; the local estimate is kept "
                "as recorded.",
            )
        notes.append(f"charges agree with {snapshot.broker} within ₹{TOLERANCE}")

    if broker_charges is None:
        return (
            ESTIMATED_CHARGES,
            f"{snapshot.broker} reported a realised figure but no charges for this day, so the cost "
            "shown is still this system's estimate. " + ("; ".join(notes).capitalize() + "." if notes else ""),
        )

    return MATCHED, ("; ".join(notes).capitalize() + ".") if notes else "Agrees with the broker."


def trade_reconciliation(record_mode: str, day_status: str, day_note: str) -> tuple[str, str]:
    """A trade's status, which is its day's status only if the trade was live.

    A paper trade on a day that also had live trades is not pending anything and
    cannot mismatch: there is no broker order behind it to compare. Inheriting
    the day's status would mark simulated rows as awaiting broker data that will
    never mention them.
    """
    if record_mode == PAPER:
        return (
            ESTIMATED_CHARGES,
            "Simulated. Charges are this system's estimate from the published rate card.",
        )
    if day_status in {MATCHED, MISMATCH}:
        return day_status, day_note
    return day_status, day_note


# --- loading --------------------------------------------------------------


async def live_brokers_by_signal(session: AsyncSession, from_date: date, to_date: date) -> dict[UUID, str]:
    """Which broker each live signal reached, for the signals that reached one.

    Keyed off ``LiveOrderSubmission`` rather than a flag on the position, because
    the submission record is the only thing written on the path that talks to a
    broker. A position marked live by anything else would be a claim nobody
    checked.

    The broker comes with it because "what did I make" is a question about an
    account, and an operator with two brokers connected has two accounts. A
    figure that summed them would be true of neither.
    """
    rows = await session.execute(
        select(LiveOrderSubmission.paper_signal_id, LiveOrderSubmission.broker)
        .join(PaperSignal, PaperSignal.id == LiveOrderSubmission.paper_signal_id)
        .where(
            LiveOrderSubmission.status.in_(LIVE_PLACED_STATUSES),
            LiveOrderSubmission.paper_signal_id.is_not(None),
            PaperSignal.session_date >= from_date,
            PaperSignal.session_date <= to_date,
        )
    )
    # One trade writes several submissions and they all carry the same broker,
    # so last-one-wins is the same answer as first-one-wins. A blank broker on an
    # older row is dropped rather than recorded as a broker named "".
    return {signal_id: broker for signal_id, broker in rows.all() if broker}


async def live_signal_ids(session: AsyncSession, from_date: date, to_date: date) -> set[UUID]:
    """Signals that reached a broker. Kept for callers that do not need which."""
    return set(await live_brokers_by_signal(session, from_date, to_date))


async def latest_broker_snapshots(
    session: AsyncSession, from_date: date, to_date: date, *, broker: str | None = None
) -> dict[date, BrokerDaySnapshot]:
    """The most recent snapshot per session date.

    The table is append-only, so a day commonly holds several. The newest is the
    one to compare against; the older ones remain as the record of how the
    broker's own figures settled.

    ``broker`` narrows it to one account. Without it, a day on which two brokers
    were used returns whichever was fetched last — and comparing that against a
    record filtered to the *other* broker reports a mismatch that is an artefact
    of reading one account's statement against another's trades.
    """
    statement = select(BrokerDaySnapshot).where(
        BrokerDaySnapshot.session_date >= from_date, BrokerDaySnapshot.session_date <= to_date
    )
    if broker:
        statement = statement.where(BrokerDaySnapshot.broker == broker.upper())
    rows = (
        await session.scalars(
            statement.order_by(BrokerDaySnapshot.session_date.asc(), BrokerDaySnapshot.fetched_at.asc())
        )
    ).all()
    # Ascending, so the last write per date wins and the newest survives.
    return {row.session_date: row for row in rows}


@dataclass(frozen=True)
class _PricedTrade:
    """One position's money, after deciding whose fills to believe."""

    entry_price: Decimal | None
    exit_price: Decimal | None
    gross: Decimal
    net: Decimal
    source: str


def _price_trade(position: PaperPosition, fills: SignalFills | None) -> _PricedTrade:
    """The broker's fills where they exist, the simulator's where they do not.

    The broker is preferred for one reason: it is what happened. The simulator
    fills at a completed candle's price, which is a model of a fill and differs
    from a real one by the spread, the slice and the queue -- on a live day that
    difference was ₹1.42 a share on one trade, and reading it as the result was
    what sent an operator to compare two screens that could not agree.

    Preferred, never merged. Both sides of the round trip have to be filled and
    priced before the broker's figure is used at all: half a trade priced by the
    broker and half by the model would be a third number, true of nothing. And
    the modelled figures are not edited -- they stay on the position row, and
    the record carries both so the difference can be read as the slippage it is.
    """
    modelled_gross = _money(position.realized_pnl)
    unrealized = _money(position.unrealized_pnl)
    charges = _money(position.fees_total)

    broker_gross = fills.gross if fills else None
    if broker_gross is None:
        return _PricedTrade(
            entry_price=None if position.average_entry_price is None else _money(position.average_entry_price),
            exit_price=None if position.average_exit_price is None else _money(position.average_exit_price),
            gross=modelled_gross,
            net=_money(position.total_pnl),
            source=MODEL,
        )

    assert fills is not None
    return _PricedTrade(
        entry_price=fills.entry(position.side).price,
        exit_price=fills.exit(position.side).price,
        gross=broker_gross,
        # The same composition the simulator uses for total_pnl, with the
        # broker's gross in place of its own: realised, plus whatever is still
        # moving, less what it cost.
        net=broker_gross + unrealized - charges,
        source=BROKER,
    )


async def _live_submissions(session: AsyncSession, signal_ids: set[UUID]) -> dict[UUID, list[LiveOrderSubmission]]:
    """Every placed submission behind each of these signals, oldest first."""
    if not signal_ids:
        return {}
    rows = (
        await session.scalars(
            select(LiveOrderSubmission)
            .where(
                LiveOrderSubmission.paper_signal_id.in_(signal_ids),
                LiveOrderSubmission.status.in_(LIVE_PLACED_STATUSES),
            )
            .order_by(LiveOrderSubmission.created_at.asc())
        )
    ).all()
    grouped: dict[UUID, list[LiveOrderSubmission]] = {}
    for row in rows:
        if row.paper_signal_id is not None:
            grouped.setdefault(row.paper_signal_id, []).append(row)
    return grouped


def _never_filled(submissions: dict[UUID, list[LiveOrderSubmission]]) -> set[UUID]:
    """Signals the broker has answered for, every order of which filled nothing.

    Answered is the operative word. A submission whose fill was never recorded
    (``filled_quantity`` is None) is not known to be unfilled -- it predates
    the fill columns, or the sweep has not run -- and is left counted as live
    rather than guessed out of the record.
    """
    return {
        signal_id
        for signal_id, rows in submissions.items()
        if rows and all(row.filled_quantity is not None and row.filled_quantity == 0 for row in rows)
    }


async def traded_live_ids(session: AsyncSession, from_date: date, to_date: date) -> set[UUID]:
    """Signals ``load_trades`` reports as LIVE, so another screen can agree on which those are."""
    placed = await live_signal_ids(session, from_date, to_date)
    return placed - _never_filled(await _live_submissions(session, placed))


async def _signals(
    session: AsyncSession,
    signal_ids: set[UUID],
    instrument_token: str | None,
    strategy_version: str | None,
) -> list[PaperSignal]:
    if not signal_ids:
        return []
    statement = select(PaperSignal).where(PaperSignal.id.in_(signal_ids))
    if instrument_token:
        statement = statement.where(PaperSignal.instrument_token == instrument_token)
    if strategy_version:
        statement = statement.where(PaperSignal.strategy_version == strategy_version)
    return list((await session.scalars(statement)).all())


def _pool_by_instrument(
    fills: dict[UUID, SignalFills], instruments: dict[UUID, tuple[date, str, str]]
) -> dict[UUID, SignalFills]:
    """Settle exits that one signal's order made on another signal's behalf.

    Two entries on one share on one day leave the broker one net position, and
    the second signal's stop or exit is sized to all of it. On 3 November
    HDFCBANK was bought twice, 19 shares each; the first stop was cancelled and
    the second signal's exit sold all 38. Per signal that read as one trade
    bought and never sold -- so priced by the model -- and one that sold twice
    what it bought, so priced on half its quantity.

    Only exits move, and only between signals on the same share, day and side.
    A signal whose exits exceed its own entry hands the excess, at its own
    average price, to a signal whose entry has not been fully exited. Entries
    never move: an entry is the signal's own decision, and reattributing one
    would invent a trade. Quantity and money are conserved -- nothing is
    added, it is only attributed -- and a remainder nobody is short of stays
    where it was.
    """
    groups: dict[tuple[date, str, str], list[UUID]] = {}
    for signal_id in fills:
        key = instruments.get(signal_id)
        if key is not None:
            groups.setdefault(key, []).append(signal_id)

    settled = dict(fills)
    for (_, _, side), members in groups.items():
        if len(members) < 2:
            continue
        exit_attr = BUY_SIDE if side.upper() == "SHORT" else SELL_SIDE
        entry_attr = SELL_SIDE if exit_attr == BUY_SIDE else BUY_SIDE
        for taker in members:
            for giver in members:
                if giver != taker:
                    settled[giver], settled[taker] = _hand_over(
                        settled[giver], settled[taker], exit_attr=exit_attr, entry_attr=entry_attr
                    )
    return settled


BUY_SIDE = "buy"
SELL_SIDE = "sell"


def _hand_over(
    giver: SignalFills, taker: SignalFills, *, exit_attr: str, entry_attr: str
) -> tuple[SignalFills, SignalFills]:
    """Move ``giver``'s exits beyond its own entry to cover ``taker``'s unexited entry."""
    give_exit: FillSide = getattr(giver, exit_attr)
    surplus = give_exit.quantity - getattr(giver, entry_attr).quantity
    shortfall = getattr(taker, entry_attr).quantity - getattr(taker, exit_attr).quantity
    moved = min(surplus, shortfall)
    if moved <= 0 or give_exit.price is None:
        return giver, taker

    kept = FillSide(quantity=give_exit.quantity - moved, price=give_exit.price)
    taken = _combine(getattr(taker, exit_attr), FillSide(quantity=moved, price=give_exit.price))
    return replace(giver, **{exit_attr: kept}), replace(taker, **{exit_attr: taken})


def _combine(first: FillSide, second: FillSide) -> FillSide:
    quantity = first.quantity + second.quantity
    priced = [part for part in (first, second) if part.quantity > 0 and part.price is not None]
    if not priced:
        return FillSide(quantity=quantity, price=None)
    weighted = sum(part.quantity * part.price for part in priced) / sum(part.quantity for part in priced)
    return FillSide(quantity=quantity, price=Decimal(str(weighted)).quantize(Decimal("0.0001")))


async def _live_only_records(
    session: AsyncSession,
    signals: list[PaperSignal],
    *,
    fills: dict[UUID, SignalFills],
    submissions: dict[UUID, list[LiveOrderSubmission]],
    names: dict[str, str],
    brokers: dict[UUID, str],
) -> list[TradeRecord]:
    """A trade for each live signal that has fills at the broker and no position.

    Built from the broker's fills alone, because they are all there is. The
    charges are this system's rate-card estimate on those fills, the same
    estimate a simulated position carries, so the day's local cost stays one
    kind of number. ``position_id`` is the signal's id: there is no position,
    and the signal is what the drill-down can still find.

    Reconciliation is filled in by the caller, which owns the day verdicts.
    """
    if not signals:
        return []

    from app.db.models import ApplicationSetting
    from app.services.paper_execution import (
        DEFAULT_PAPER_EXECUTION_CONTROLS,
        PAPER_EXECUTION_KEY,
        PaperExecutionControls,
        transaction_costs,
    )

    setting = await session.get(ApplicationSetting, PAPER_EXECUTION_KEY)
    controls = PaperExecutionControls.model_validate(setting.value if setting else DEFAULT_PAPER_EXECUTION_CONTROLS)

    records: list[TradeRecord] = []
    for signal in signals:
        filled = fills.get(signal.id)
        if filled is None:
            continue
        entry = filled.entry(signal.side)
        exit_ = filled.exit(signal.side)
        if entry.quantity <= 0:
            continue

        charges = Decimal("0")
        for leg, part in (("SELL", filled.sell), ("BUY", filled.buy)):
            if part.quantity > 0 and part.price is not None:
                charges += transaction_costs(part.price, part.quantity, leg, controls).total
        charges = charges.quantize(Decimal("0.01"))

        gross = filled.gross or Decimal("0")
        open_quantity = abs(entry.quantity - exit_.quantity)
        rows = submissions.get(signal.id, [])
        filled_rows = [row for row in rows if row.filled_quantity]
        entry_word = "SELL" if signal.side.upper() == "SHORT" else "BUY"
        opened = next((row.created_at for row in filled_rows if row.canonical_side == entry_word), None)
        closed = (
            max((row.created_at for row in filled_rows if row.canonical_side != entry_word), default=None)
            if open_quantity == 0
            else None
        )

        records.append(
            TradeRecord(
                position_id=signal.id,
                signal_id=signal.id,
                session_date=signal.session_date,
                instrument_token=signal.instrument_token,
                script_name=names.get(signal.instrument_token, signal.instrument_token),
                side=signal.side,
                strategy_version=signal.strategy_version,
                status="CLOSED" if open_quantity == 0 else "OPEN",
                execution_mode=LIVE,
                quantity=entry.quantity,
                open_quantity=open_quantity,
                entry_price=entry.price,
                exit_price=exit_.price if exit_.quantity else None,
                stop_price=_money(signal.stop_price),
                target_price=_money(signal.target_price),
                opened_at=opened,
                closed_at=closed,
                gross_pnl=gross,
                charges=charges,
                net_pnl=gross - charges,
                unrealized_pnl=Decimal("0"),
                risk_amount=_money(signal.risk_amount),
                reconciliation=BROKER_DATA_PENDING,
                reconciliation_note="",
                price_source=BROKER,
                modelled_gross_pnl=Decimal("0"),
                broker=brokers.get(signal.id),
                has_model=False,
                planned_stop=_money(signal.stop_price),
            )
        )
    return records


def strategy_family(version: str) -> str:
    """``rs-pullback-v1@8`` -> ``rs-pullback-v1``. Every saved revision of one strategy is one strategy to a reader."""
    return version.split("@", 1)[0]


async def load_trades(
    session: AsyncSession,
    from_date: date,
    to_date: date,
    *,
    instrument_token: str | None = None,
    strategy_version: str | None = None,
    execution_mode: str | None = None,
    broker: str | None = None,
    strategy: str | None = None,
) -> list[TradeRecord]:
    """Every position in the range, as trades, newest first.

    ``execution_mode`` and ``broker`` narrow the record to one account's worth.
    The ``execution_mode`` filter is applied after the day verdicts are computed,
    deliberately: a day's reconciliation against the broker is a fact about the
    live trades of that day, and recomputing it from a paper-only subset would
    report a mismatch that is only an artefact of the filter.

    ``strategy`` is a family (``rs-pullback-v1``, any revision) and is applied
    late for the same reason as the mode.

    ``broker`` is different, and is applied on both sides *before* the verdict.
    A statement is one account's, so an UPSTOX day compared against a record
    that also holds Firstock trades disagrees by the whole of the Firstock side.
    """
    statement = (
        select(PaperPosition, PaperSignal)
        .join(PaperSignal, PaperSignal.id == PaperPosition.paper_signal_id)
        .where(PaperPosition.session_date >= from_date, PaperPosition.session_date <= to_date)
    )
    if instrument_token:
        statement = statement.where(PaperPosition.instrument_token == instrument_token)
    if strategy_version:
        statement = statement.where(PaperPosition.strategy_version == strategy_version)

    rows = (
        await session.execute(
            statement.order_by(PaperPosition.session_date.desc(), PaperPosition.opened_at.desc().nulls_last())
        )
    ).all()

    live_brokers = await live_brokers_by_signal(session, from_date, to_date)
    submissions = await _live_submissions(session, set(live_brokers))

    # A signal whose every order the broker answered with a fill of nothing --
    # an entry rejected, or a limit that expired unfilled -- never put a share
    # on the account. Counting it live gave it the simulator's P&L on a day the
    # broker's statement has no such trade (7 Oct, 26 Oct, 5 Nov). It is a
    # paper trade, and is reported as one.
    for signal_id in _never_filled(submissions):
        live_brokers.pop(signal_id, None)
    live_ids = set(live_brokers)
    snapshots = await latest_broker_snapshots(session, from_date, to_date, broker=broker)

    def on_account(signal_id: UUID) -> bool:
        """Did this signal reach the account the verdict is about?"""
        if signal_id not in live_ids:
            return False
        return not broker or (live_brokers.get(signal_id) or "").upper() == broker.upper()

    # What the broker actually filled, for the live signals in range. Recorded
    # by ``live_fills`` from the order book reconciliation already reads; absent
    # for a trade whose fills were never seen, which is why every use below
    # falls back rather than assuming.
    fills = await fills_by_signal(session, live_ids)

    # Live signals the simulator never opened a position for. The paper journal
    # and the live path have separate caps, so the paper side can refuse a
    # signal the live side places -- and a record built from positions alone
    # then has no row for a trade that really happened at the broker. Eight
    # such trades were missing between 23 Oct and 9 Nov, and with them their
    # P&L, while the broker's charges for them were still being counted.
    positioned = {signal.id for _, signal in rows}
    live_only_signals = await _signals(session, live_ids - positioned, instrument_token, strategy_version)

    instruments = {signal.id: (signal.session_date, signal.instrument_token, signal.side) for _, signal in rows}
    instruments.update(
        {signal.id: (signal.session_date, signal.instrument_token, signal.side) for signal in live_only_signals}
    )
    fills = _pool_by_instrument(fills, instruments)

    # Resolved before the day verdicts, not after. The day's gross has to be the
    # sum of the rows the operator can see, and a verdict computed from the
    # modelled figures while the rows showed the broker's would be a
    # reconciliation of one number against a different one.
    priced = {position.id: _price_trade(position, fills.get(signal.id)) for position, signal in rows}

    # The day's verdict is computed once per date from the whole day, then each
    # trade reads it. Computing it per trade would ask the same question of the
    # same broker snapshot once per row and could answer differently for two
    # trades on the same day.
    from app.services.trading_symbols import resolve_script_names

    names = await resolve_script_names(
        session,
        {position.instrument_token for position, _ in rows} | {signal.instrument_token for signal in live_only_signals},
    )
    live_only = await _live_only_records(
        session,
        live_only_signals,
        fills=fills,
        submissions=submissions,
        names=names,
        brokers=live_brokers,
    )

    # Live only, on both sides of the comparison. The broker's figure covers
    # the trades that reached the broker and nothing else, so measuring it
    # against a day that also contains paper trades reports a mismatch on
    # every day that had one of each -- a stop-and-investigate instruction
    # raised by arithmetic rather than by anything being wrong.
    live_totals: dict[date, list[Decimal]] = {}

    def count_live(session_date: date, gross: Decimal, charges: Decimal) -> None:
        total = live_totals.setdefault(session_date, [Decimal("0"), Decimal("0"), Decimal("0")])
        total[0] += 1
        total[1] += gross
        total[2] += charges

    for position, signal in rows:
        live_totals.setdefault(position.session_date, [Decimal("0"), Decimal("0"), Decimal("0")])
        if on_account(signal.id):
            count_live(position.session_date, priced[position.id].gross, _money(position.fees_total))
    for record in live_only:
        if on_account(record.signal_id):
            count_live(record.session_date, record.gross_pnl, record.charges)

    day_verdicts: dict[date, tuple[str, str]] = {
        session_date: reconcile_day(
            live_trades=int(count),
            local_gross=gross,
            local_charges=charges,
            snapshot=snapshots.get(session_date),
        )
        for session_date, (count, gross, charges) in live_totals.items()
    }

    records: list[TradeRecord] = []
    for record in live_only:
        status, note = trade_reconciliation(LIVE, *day_verdicts[record.session_date])
        records.append(replace(record, reconciliation=status, reconciliation_note=note))

    for position, signal in rows:
        mode = LIVE if signal.id in live_ids else PAPER
        day_status, day_note = day_verdicts[position.session_date]
        status, note = trade_reconciliation(mode, day_status, day_note)
        money = priced[position.id]
        records.append(
            TradeRecord(
                position_id=position.id,
                signal_id=signal.id,
                session_date=position.session_date,
                instrument_token=position.instrument_token,
                script_name=names.get(position.instrument_token, position.instrument_token),
                side=position.side,
                strategy_version=position.strategy_version,
                status=position.status,
                execution_mode=mode,
                quantity=position.initial_quantity,
                open_quantity=position.open_quantity,
                entry_price=money.entry_price,
                exit_price=money.exit_price,
                stop_price=_money(position.stop_price),
                target_price=_money(position.target_price),
                opened_at=position.opened_at,
                closed_at=position.closed_at,
                gross_pnl=money.gross,
                charges=_money(position.fees_total),
                net_pnl=money.net,
                unrealized_pnl=_money(position.unrealized_pnl),
                risk_amount=_money(signal.risk_amount),
                reconciliation=status,
                reconciliation_note=note,
                price_source=money.source,
                modelled_gross_pnl=_money(position.realized_pnl),
                broker=live_brokers.get(signal.id),
                planned_stop=_money(signal.stop_price),
            )
        )

    # Newest first, as the docstring promises, now that live-only rows are in.
    records.sort(key=lambda item: (item.session_date, item.opened_at is not None, item.opened_at), reverse=True)

    wanted = (execution_mode or "").upper()
    if wanted in (PAPER, LIVE):
        records = [record for record in records if record.execution_mode == wanted]
    if broker:
        records = [record for record in records if (record.broker or "").upper() == broker.upper()]
    if strategy:
        records = [record for record in records if strategy_family(record.strategy_version) == strategy]
    return records


# --- aggregation ----------------------------------------------------------

# A trade that netted less than this either way is neither a win nor a loss. An
# exit at the entry price after costs is a scratch, and counting it as a loss
# (net is a few paise negative) would understate every win rate in the system.
SCRATCH = Decimal("1.00")


def _classify(net: Decimal) -> str:
    if net > SCRATCH:
        return "win"
    if net < -SCRATCH:
        return "loss"
    return "scratch"


async def summarise_days(
    session: AsyncSession,
    records: list[TradeRecord],
    from_date: date,
    to_date: date,
    *,
    broker: str | None = None,
    execution_mode: str | None = None,
    strategy: str | None = None,
) -> list[DaySummary]:
    """One row per session date that had activity, newest first.

    ``broker`` picks which account's statement the days are read against, and
    must be the same one ``load_trades`` was given, or the two halves of the
    comparison describe different accounts.

    ``execution_mode`` must also be the one ``load_trades`` was given. It is
    used for one thing: deciding whether a day the broker reported and we hold
    no record of belongs on the screen. It does in a live or unfiltered view,
    because it is a day that really was traded; it does not in a paper view,
    where nothing reached a broker by definition.

    ``strategy`` must match ``load_trades`` too. A broker statement covers the
    whole account, so a one-strategy view carries no broker figures, and each
    day takes the verdict its own trades were already given from the whole day.
    """
    halts = {
        (row.session_date, row.mode): row
        for row in (
            await session.scalars(
                select(SessionHalt).where(SessionHalt.session_date >= from_date, SessionHalt.session_date <= to_date)
            )
        ).all()
    }
    snapshots = await latest_broker_snapshots(session, from_date, to_date, broker=broker)

    days: dict[date, DaySummary] = {}
    for record in records:
        day = days.setdefault(record.session_date, DaySummary(session_date=record.session_date))
        day.trades += 1
        day.gross_pnl += record.gross_pnl
        day.charges += record.charges
        day.net_pnl += record.net_pnl
        day.unrealized_pnl += record.unrealized_pnl
        if record.execution_mode == LIVE:
            day.live_trades += 1
        if record.is_open:
            day.open_trades += 1
            continue
        outcome = _classify(record.net_pnl)
        if outcome == "win":
            day.wins += 1
        elif outcome == "loss":
            day.losses += 1
        else:
            day.scratches += 1
        day.best_trade = record.net_pnl if day.best_trade is None else max(day.best_trade, record.net_pnl)
        day.worst_trade = record.net_pnl if day.worst_trade is None else min(day.worst_trade, record.net_pnl)

    for session_date, day in days.items():
        # A live halt and a paper halt can both exist for one date. The live one
        # is reported first because it is the one that stopped real money.
        halt = halts.get((session_date, LIVE)) or halts.get((session_date, PAPER))
        if halt is not None:
            day.halt_reason = f"{halt.mode}: {halt.reason} at ₹{_money(halt.session_pnl)}"
        if strategy:
            own = [record for record in records if record.session_date == session_date]
            lead = next((record for record in own if record.execution_mode == LIVE), own[0])
            day.reconciliation, day.reconciliation_note = lead.reconciliation, lead.reconciliation_note
            continue
        snapshot = snapshots.get(session_date)
        day.reconciliation, day.reconciliation_note = reconcile_day(
            live_trades=day.live_trades,
            local_gross=day.gross_pnl,
            local_charges=day.charges,
            snapshot=snapshot,
        )
        # Attached only to a day that actually traded on the account. A paper-only
        # view of a day is not a day the broker has anything to say about, and a
        # broker's realised figure shown under a column of simulated trades reads
        # as a claim that the simulation made that money.
        if snapshot is not None and day.live_trades:
            day.broker = snapshot.broker
            day.broker_fetched_at = snapshot.fetched_at
            day.broker_realized_pnl = None if snapshot.realized_pnl is None else _money(snapshot.realized_pnl)
            day.broker_charges = None if snapshot.charges is None else _money(snapshot.charges)

    if not strategy and (execution_mode or "").upper() != PAPER:
        for session_date, snapshot in snapshots.items():
            if session_date in days or not (from_date <= session_date <= to_date):
                continue
            rebuilt = _reconstructed_day(session_date, snapshot)
            if rebuilt is not None:
                days[session_date] = rebuilt

    return sorted(days.values(), key=lambda item: item.session_date, reverse=True)


def _reconstructed_day(session_date: date, snapshot: BrokerDaySnapshot) -> DaySummary | None:
    """A day built from the broker's report alone, because nothing local remains.

    Without this a purged history shows an empty calendar even with every
    broker snapshot fetched back: days were only ever seeded from local
    positions, and a broker snapshot was an annotation on a day that already
    existed. A session that really happened then reads as a session that did
    not, which is the one thing a trading record must never do.

    Returns None for a snapshot that reported neither a realised figure nor
    charges. That is a day the broker was asked about and said nothing useful
    for, and drawing it as a ₹0 session would invent a flat day out of silence.
    """
    realised = None if snapshot.realized_pnl is None else _money(snapshot.realized_pnl)
    charges = None if snapshot.charges is None else _money(snapshot.charges)
    if realised is None and charges is None:
        return None

    gross = realised or Decimal("0")
    cost = charges or Decimal("0")
    count = snapshot.trade_count or 0
    return DaySummary(
        session_date=session_date,
        # The broker counts matched buy/sell pairs, which is its own notion of a
        # trade and need not equal ours -- two entries in one scrip on one day
        # can come back as a single pair. It is the only count that exists for
        # this day, and it is the broker's, which is what the day is.
        trades=count,
        live_trades=count,
        gross_pnl=gross,
        charges=cost,
        net_pnl=gross - cost,
        reconstructed=True,
        broker=snapshot.broker,
        broker_fetched_at=snapshot.fetched_at,
        broker_realized_pnl=realised,
        broker_charges=charges,
        reconciliation=RECONSTRUCTED,
        reconciliation_note=(
            f"Rebuilt from {snapshot.broker}'s own report. This system holds no local record of this "
            "session, so there is nothing to reconcile against and no stop, target or strategy behind "
            "the figures."
            + ("" if charges is not None else f" {snapshot.broker} has not published this day's charges yet.")
        ),
    )


def summarise_range(records: list[TradeRecord], days: list[DaySummary], from_date: date, to_date: date) -> Overview:
    """The range, totalled.

    ``profit_factor`` and ``expectancy`` are computed from net figures and are
    left as None rather than as a placeholder when there is nothing to divide by.
    A profit factor of 0 for a range with no losing trades would read as a
    catastrophe; a profit factor that is simply absent reads as what it is.
    """
    overview = Overview(from_date=from_date, to_date=to_date)
    closed = [record for record in records if not record.is_open]
    wins = [record.net_pnl for record in closed if _classify(record.net_pnl) == "win"]
    losses = [record.net_pnl for record in closed if _classify(record.net_pnl) == "loss"]

    overview.trading_days = len(days)
    overview.trades = len(records)
    overview.open_trades = sum(1 for record in records if record.is_open)
    overview.wins = len(wins)
    overview.losses = len(losses)
    overview.scratches = len(closed) - len(wins) - len(losses)
    overview.gross_pnl = sum((record.gross_pnl for record in records), start=Decimal("0"))
    overview.charges = sum((record.charges for record in records), start=Decimal("0"))
    overview.net_pnl = sum((record.net_pnl for record in records), start=Decimal("0"))
    overview.live_trades = sum(1 for record in records if record.execution_mode == LIVE)
    overview.halted_days = sum(1 for day in days if day.halt_reason)

    if days:
        overview.best_day = max(day.net_pnl for day in days)
        overview.worst_day = min(day.net_pnl for day in days)
    if wins:
        overview.largest_win = max(wins)
        overview.average_win = (sum(wins, start=Decimal("0")) / len(wins)).quantize(Decimal("0.01"))
    if losses:
        overview.largest_loss = min(losses)
        overview.average_loss = (sum(losses, start=Decimal("0")) / len(losses)).quantize(Decimal("0.01"))

    won = sum(wins, start=Decimal("0"))
    lost = abs(sum(losses, start=Decimal("0")))
    if lost > 0:
        overview.profit_factor = (won / lost).quantize(Decimal("0.01"))
    if closed:
        overview.expectancy = (sum((record.net_pnl for record in closed), start=Decimal("0")) / len(closed)).quantize(
            Decimal("0.01")
        )
    if overview.gross_pnl > 0:
        # Only meaningful against a gross profit. Against a gross loss the ratio
        # is a number that looks like a percentage and means nothing.
        overview.charges_as_percent_of_gross = (overview.charges * 100 / overview.gross_pnl).quantize(Decimal("0.01"))

    counts: dict[str, int] = {}
    for day in days:
        counts[day.reconciliation] = counts.get(day.reconciliation, 0) + 1
    overview.reconciliation_counts = counts

    # Totalled over the days the broker has settled, and left as None when there
    # are none. Zero would read as "the broker says the period was flat", which
    # is the opposite of "the broker has not said".
    settled = [day for day in days if day.broker_net_pnl is not None]
    overview.broker_days = len(settled)
    overview.days_pending_broker = sum(1 for day in days if day.live_trades and day.broker_net_pnl is None)
    if settled:
        overview.broker_realized_pnl = sum(
            (day.broker_realized_pnl or Decimal("0") for day in settled), start=Decimal("0")
        )
        overview.broker_charges = sum((day.broker_charges or Decimal("0") for day in settled), start=Decimal("0"))
        overview.broker_net_pnl = overview.broker_realized_pnl - overview.broker_charges
    return overview


@dataclass
class StrategySummary:
    """One strategy on one ledger, over a range. Open trades count in ``trades`` and the money, not in the rate."""

    strategy: str
    execution_mode: str
    trades: int = 0
    open_trades: int = 0
    wins: int = 0
    losses: int = 0
    scratches: int = 0
    gross_pnl: Decimal = Decimal("0")
    charges: Decimal = Decimal("0")
    net_pnl: Decimal = Decimal("0")
    best_trade: Decimal | None = None
    worst_trade: Decimal | None = None
    average_r: Decimal | None = None

    @property
    def win_rate_percent(self) -> Decimal | None:
        closed = self.wins + self.losses + self.scratches
        return (Decimal(self.wins) * 100 / closed).quantize(Decimal("0.01")) if closed else None


def summarise_strategies(records: list[TradeRecord]) -> list[StrategySummary]:
    """One row per strategy and ledger. Live and paper are never added together."""
    rows: dict[tuple[str, str], StrategySummary] = {}
    multiples: dict[tuple[str, str], list[Decimal]] = {}
    for record in records:
        key = (strategy_family(record.strategy_version), record.execution_mode)
        row = rows.setdefault(key, StrategySummary(*key))
        row.trades += 1
        row.gross_pnl += record.gross_pnl
        row.charges += record.charges
        row.net_pnl += record.net_pnl
        if record.is_open:
            row.open_trades += 1
            continue
        outcome = _classify(record.net_pnl)
        if outcome == "win":
            row.wins += 1
        elif outcome == "loss":
            row.losses += 1
        else:
            row.scratches += 1
        row.best_trade = record.net_pnl if row.best_trade is None else max(row.best_trade, record.net_pnl)
        row.worst_trade = record.net_pnl if row.worst_trade is None else min(row.worst_trade, record.net_pnl)
        if record.r_multiple is not None:
            multiples.setdefault(key, []).append(record.r_multiple)
    for key, values in multiples.items():
        rows[key].average_r = (sum(values, start=Decimal("0")) / len(values)).quantize(Decimal("0.01"))
    return sorted(rows.values(), key=lambda row: (row.strategy, row.execution_mode))


# --- one trade, in full ---------------------------------------------------


@dataclass(frozen=True)
class OrderLine:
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
    created_at: datetime


@dataclass(frozen=True)
class FillLine:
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
    occurred_at: datetime


async def load_trade_detail(
    session: AsyncSession, position_id: UUID
) -> tuple[TradeRecord, list[OrderLine], list[FillLine]] | None:
    """One trade with the orders and fills behind it, for the drill-down.

    The fill breakdown is itemised — brokerage, STT, exchange, GST, SEBI, stamp
    duty — rather than rolled into one "charges" figure, because when a local
    estimate disagrees with a broker's bill the only useful next question is
    which line is wrong.
    """
    position = await session.get(PaperPosition, position_id)
    if position is None:
        # A live trade the simulator never opened a position for carries its
        # signal's id instead (``_live_only_records``). It has no paper orders
        # or fills to itemise; the broker's fills are on the record itself.
        signal = await session.get(PaperSignal, position_id)
        if signal is None:
            return None
        records = await load_trades(session, signal.session_date, signal.session_date)
        record = next((item for item in records if item.position_id == position_id), None)
        return None if record is None else (record, [], [])

    records = await load_trades(session, position.session_date, position.session_date)
    record = next((item for item in records if item.position_id == position_id), None)
    if record is None:
        return None

    orders = (
        await session.scalars(
            select(PaperOrder)
            .where(PaperOrder.paper_signal_id == position.paper_signal_id)
            .order_by(PaperOrder.created_at.asc())
        )
    ).all()
    order_ids = [order.id for order in orders]
    fills = (
        (
            await session.scalars(
                select(PaperFill).where(PaperFill.paper_order_id.in_(order_ids)).order_by(PaperFill.occurred_at.asc())
            )
        ).all()
        if order_ids
        else []
    )

    return (
        record,
        [
            OrderLine(
                order_id=order.id,
                client_order_id=order.client_order_id,
                order_role=order.order_role,
                order_type=order.order_type,
                side=order.side,
                status=order.status,
                quantity=order.quantity,
                filled_quantity=order.filled_quantity,
                average_fill_price=None if order.average_fill_price is None else _money(order.average_fill_price),
                limit_price=None if order.limit_price is None else _money(order.limit_price),
                stop_price=None if order.stop_price is None else _money(order.stop_price),
                fee_total=_money(order.fee_total),
                rejection_reason=order.rejection_reason,
                created_at=order.created_at,
            )
            for order in orders
        ],
        [
            FillLine(
                fill_id=fill.id,
                order_id=fill.paper_order_id,
                side=fill.side,
                quantity=fill.quantity,
                price=_money(fill.price),
                gross_value=_money(fill.gross_value),
                slippage_amount=_money(fill.slippage_amount),
                brokerage=_money(fill.brokerage),
                stt=_money(fill.stt),
                exchange_charge=_money(fill.exchange_charge),
                gst=_money(fill.gst),
                sebi_charge=_money(fill.sebi_charge),
                stamp_duty=_money(fill.stamp_duty),
                total_fees=_money(fill.total_fees),
                occurred_at=fill.occurred_at,
            )
            for fill in fills
        ],
    )
