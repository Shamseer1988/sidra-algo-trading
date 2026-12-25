"""Per-order authorisation for live submission.

Phase 2 of the live-execution layer, and the last thing that says no before an
order would reach a broker. It authorises nothing today: the readiness gates in
``live_readiness`` are still closed, and this engine requires them.

**This module must never import the paper risk engine, and the paper engine must
never import this one.** They answer superficially similar questions and the
temptation to share code is real, but a bug in paper sizing that merely produces
a wrong journal entry becomes a wrong live order the moment the code path is
shared. Duplication is the cheaper mistake here.

The engine is deny-by-default in structure, not merely by intent. It collects a
list of checks and authorises only when every one of them passed. A check that
raises, a check that is skipped, or a new check added without wiring it into the
result all produce a refusal rather than an approval.

What it deliberately does not do: size the order, choose a price, or submit
anything. It answers one question — may this specific order be sent right now —
and the answer defaults to no.

The daily profit target and loss limit are checked here too, against the
broker's own position book rather than the paper ledger. They are the same two
numbers an operator set for paper, and they are deliberately measured from a
different source: paper P&L is a simulation, and refusing a real order because a
simulation had a good morning is a refusal nobody could act on.

For the same reason, the three remaining portfolio limits — concurrent open
positions, open exposure, and the day's risk allocation — are enforced here from
live data: open positions and exposure from the broker's own book, allocation
from the risk the day's live submissions were sized from. They were previously
enforced only by the paper risk engine, which meant the live account was bounded
by a simulation. The two agree while nothing diverges and are unrelated the
moment anything does: a paper position for an order the broker refused held a
live slot, and a live fill the paper engine never saw held none.

The operator's share-price band is checked here as well, through the shared
``price_band`` module — two numbers and a comparison, no ledger of either kind.
It was enforced only in the paper risk engine while that engine was the one
every signal had to pass; the scanner now offers the live path an entry the
paper engine refused, so a band left behind in paper would stop applying to the
one account where it costs money.
"""

from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import ApplicationSetting, ExecutionReconciliation, LiveOrderSubmission
from app.services import daily_limits
from app.services.broker_adapter import BrokerAdapter, BrokerOrder, BrokerOrderDescription
from app.services.desks import INTRADAY_DESK, SWING_DESK, desk_allows_live, desk_enabled, normalise_desk
from app.services.live_readiness import inspect_live_readiness
from app.services.trade_counter import (
    LIVE_COMMITTED_STATUSES,
    current_session_date,
    session_bounds_utc,
)

# A reconciliation older than this tells us about an account that may since have
# changed. Short enough that a stale pass cannot authorise a whole session.
RECONCILIATION_MAX_AGE = timedelta(minutes=15)

APPROVAL_MODES_PERMITTING_SUBMISSION = frozenset({"TELEGRAM_APPROVAL", "AUTOMATIC"})


@dataclass(frozen=True)
class LiveRiskCheck:
    key: str
    passed: bool
    detail: str
    # Structured facts behind the verdict, for callers that need the numbers
    # rather than the sentence. Parsing them back out of ``detail`` would be a
    # fragility worth avoiding: the prose is for operators, this is for code.
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LiveRiskDecision:
    authorized: bool
    reason: str
    checked_at: datetime
    checks: list[LiveRiskCheck] = field(default_factory=list)

    @property
    def failures(self) -> list[LiveRiskCheck]:
        return [check for check in self.checks if not check.passed]

    def snapshot(self) -> dict[str, Any]:
        return {
            "authorized": self.authorized,
            "reason": self.reason,
            "checked_at": self.checked_at.isoformat(),
            "checks": [asdict(check) for check in self.checks],
        }


async def _reconciliation_check(session: AsyncSession) -> LiveRiskCheck:
    """Require a recent live reconciliation that cleared the account for trading."""
    record = await session.scalar(
        select(ExecutionReconciliation)
        .where(ExecutionReconciliation.mode == "LIVE")
        .order_by(ExecutionReconciliation.created_at.desc())
        .limit(1)
    )
    if record is None:
        return LiveRiskCheck("reconciliation", False, "No live reconciliation has ever been recorded.")
    if not record.safe_to_trade:
        return LiveRiskCheck("reconciliation", False, f"Latest reconciliation blocked trading: {record.detail}")

    created_at = record.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    age = datetime.now(UTC) - created_at
    if age > RECONCILIATION_MAX_AGE:
        return LiveRiskCheck(
            "reconciliation",
            False,
            f"Latest reconciliation is {int(age.total_seconds() // 60)} minutes old; re-run before trading.",
        )
    return LiveRiskCheck("reconciliation", True, "Broker and local state agreed within the freshness window.")


async def _margin_check(
    adapter: BrokerAdapter,
    order: BrokerOrder,
    description: BrokerOrderDescription,
) -> LiveRiskCheck:
    """Ask the broker whether this specific order is affordable.

    The two brokers answer this differently — Firstock in one call that can
    refuse inside a success envelope, Upstox in two — so the quote is obtained
    through the adapter and only compared here. What stays in this module is the
    part that must not vary: unreadable is a refusal, and a quote that was never
    obtained is never treated as one that passed.
    """
    quote = await adapter.order_margin(order, description)
    numbers = {
        "required": str(quote.required) if quote.required is not None else "",
        "available": str(quote.available) if quote.available is not None else "",
    }
    return LiveRiskCheck("broker_margin", quote.affordable, quote.detail, numbers)


async def _symbol_check(description: BrokerOrderDescription) -> LiveRiskCheck:
    """Can this instrument be named at this broker at all.

    Separate from the margin check so a refusal says which of the two failed.
    Folded together, an unmappable symbol would be reported as a margin problem
    and somebody would go and look at the account balance.
    """
    if description.resolved:
        return LiveRiskCheck(
            "instrument", True, f"Instrument resolves to {description.symbol} on {description.exchange}."
        )
    return LiveRiskCheck("instrument", False, description.detail or "Instrument could not be named at this broker.")


async def _daily_limit_check(
    session: AsyncSession,
    adapter: BrokerAdapter,
    controls: Any,
    *,
    record: bool,
) -> LiveRiskCheck:
    """Has the broker account already made or lost what the operator allowed.

    The P&L comes from the broker's own position book, never from the paper
    ledger. They are different numbers about different money, and a live order
    refused because a simulation had a good morning is a refusal nobody could
    act on.

    Unreadable P&L refuses. This is the same rule the margin check follows and
    it matters more here: a position whose P&L cannot be parsed is a day whose
    total cannot be bounded, and the limit exists precisely to bound it. A
    broker that will not tell us is indistinguishable, from here, from a broker
    telling us we have lost too much.

    ``record`` is False for the shadow evaluator, which submits nothing. It
    still reads the latch, so its evidence shows the gate that would have
    refused, but a path that cannot place an order must not be able to close the
    live day either.
    """
    if not (controls.daily_loss_limit or controls.daily_profit_target):
        return LiveRiskCheck("daily_limit", True, "No daily profit target or loss limit is configured.")

    session_date = current_session_date()
    halt = await daily_limits.existing_halt(session, session_date, daily_limits.LIVE)
    if halt is not None:
        # Read before the broker is asked: the day is already over, and a
        # network call cannot change that.
        return LiveRiskCheck(
            "daily_limit",
            False,
            f"{halt.reason} at {halt.session_pnl}; live trading is finished for {session_date}.",
            {"session_pnl": str(halt.session_pnl), "reason": halt.reason},
        )

    try:
        positions = await adapter.normalised_positions()
    except Exception as exc:
        return LiveRiskCheck("daily_limit", False, f"Broker positions could not be read: {exc}")

    # The intraday desk's day only: a portfolio rebalance's day P&L on its own
    # shares is not what the intraday loss limit was set for.
    elsewhere = await other_desk_tokens(session, session_date)
    positions = [item for item in positions if not any(item.identifies(token, None) for token in elsewhere)]

    unreadable = [item.symbol for item in positions if item.day_pnl is None]
    if unreadable:
        return LiveRiskCheck(
            "daily_limit",
            False,
            f"Broker reported unreadable P&L for {', '.join(sorted(unreadable))}; "
            "the day's total cannot be established.",
        )

    session_pnl = sum((item.day_pnl or Decimal("0") for item in positions), start=Decimal("0"))
    verdict = await daily_limits.verdict_for(
        session,
        session_date,
        daily_limits.LIVE,
        session_pnl=session_pnl,
        controls=controls,
    )
    numbers = {"session_pnl": str(session_pnl)}
    if not verdict.halted:
        return LiveRiskCheck("daily_limit", True, f"Broker P&L {session_pnl} is inside the day's limits.", numbers)

    if record:
        await daily_limits.record_halt(session, session_date, daily_limits.LIVE, verdict)
        await session.commit()
    return LiveRiskCheck("daily_limit", False, f"{verdict.reason} at {session_pnl}.", numbers)


def allocation_budget(controls: Any) -> Decimal:
    """What the day's live risk may add up to. Zero means unbounded.

    Exported so the gate and the report cannot disagree about the number: two
    places computing one budget is two places to be wrong, and the one an
    operator reads would be the one that was not enforcing anything.
    """
    return Decimal(str(controls.account_capital)) * Decimal(str(controls.maximum_daily_risk_percent)) / Decimal("100")


def exposure_ceiling(controls: Any) -> Decimal:
    """What the open live book may add up to, leverage included if it is on."""
    leverage = (
        Decimal(str(controls.intraday_leverage_multiplier))
        if getattr(controls, "intraday_leverage_enabled", False)
        else Decimal("1")
    )
    percent = Decimal(str(controls.maximum_open_exposure_percent or 0))
    return Decimal(str(controls.account_capital)) * percent * leverage / Decimal("100")


def live_exposure(positions: Iterable[Any]) -> Decimal:
    """Money in the open live book, from the broker's own rows.

    Absolute quantity, because two opposite positions are twice the money at
    risk rather than none of it. Last traded price where the broker gives one,
    the average entry price otherwise -- and a row it prices at neither counts
    as nothing, which is the honest reading of a row with no price at all.
    """
    return sum(
        (
            abs(item.net_quantity or Decimal("0")) * Decimal(str(item.last_price or item.average_price or 0))
            for item in positions
        ),
        start=Decimal("0"),
    )


def open_positions(positions: Iterable[Any]) -> list[Any]:
    """The rows that are actually a position.

    A squared-off instrument stays in the book all day at net quantity zero,
    and counting those would fill the day's slots with trades that are over.
    """
    return [item for item in positions if item.net_quantity and item.net_quantity != 0]


# How long an entry counts as "in flight" for the position limit.
#
# The window the broker's book is blind through is sub-second -- the gap between
# our order leaving and the fill being reported. Two minutes is far more than
# that on purpose, and the reason it is bounded at all is the other direction:
# an entry limit that is never touched must not hold a position slot for the
# rest of the day. Past this window the book is the whole truth again, because
# either the order filled and the book shows it, or it did not and there is
# nothing to show.
IN_FLIGHT_WINDOW_SECONDS = 120


async def _live_entry_rows(
    session: AsyncSession, session_date: date, *, now: datetime | None = None, desk: str | None = INTRADAY_DESK
) -> list[Any]:
    start, end = session_bounds_utc(session_date)
    moment = now or datetime.now(UTC)
    since = max(start, moment - timedelta(seconds=IN_FLIGHT_WINDOW_SECONDS))
    rows = await session.scalars(
        select(LiveOrderSubmission).where(
            LiveOrderSubmission.created_at >= since,
            LiveOrderSubmission.created_at < end,
            LiveOrderSubmission.status.in_(LIVE_COMMITTED_STATUSES),
            LiveOrderSubmission.planned_risk.is_not(None),
            LiveOrderSubmission.fill_seen_at.is_(None),
            # One desk's entries; the intraday desk by default, so the intraday
            # position limit is not filled by swing entries. None reads both.
            *(() if desk is None else (LiveOrderSubmission.desk == desk,)),
        )
    )
    return list(rows.all())


async def live_entries_in_flight(
    session: AsyncSession, session_date: date, *, now: datetime | None = None, desk: str | None = INTRADAY_DESK
) -> tuple[str, ...]:
    """Instruments the account has committed to opening and the broker has not
    yet reported.

    The position limit reads the broker's position book, which is the right
    source for everything it can see and is blind to exactly one thing: an
    order that has left but whose fill has not come back. On 9 November that
    blindness took four positions on a limit of two -- SBIN, PNB, BANKBARODA
    and VEDL, all entered at 09:37:01, all held together until 12:10, three of
    them banks. Every one of the four was checked against an empty book.

    Three columns do the work, and each is already written for its own reason:

    ``planned_risk``  non-null only on an entry. An exit and a protective stop
                      risk nothing new, so they are null -- which makes this
                      the discriminator that says "this order opens something".
    ``fill_seen_at``  written by ``live_fills`` from the order book. Null means
                      the broker has not told us about this order yet, which is
                      the same moment the position book cannot show it either.
    ``status``        committed rather than placed, for the reason given in
                      ``LIVE_IN_FLIGHT_STATUSES``: a PREPARED row is a real
                      order a moment from the exchange.

    Returns canonical instrument tokens, because ``trading_symbol`` holds what
    the broker was asked for and the brokers disagree about what that is. The
    token is read from each row's request snapshot, so a row that somehow
    carries none is skipped rather than guessed at -- it cannot be matched
    against a position book either way.
    """
    rows = await _live_entry_rows(session, session_date, now=now, desk=desk)
    tokens: list[str] = []
    for row in rows:
        token = row.instrument_token
        if token and token not in tokens:
            tokens.append(token)
    return tuple(tokens)


def _notional_of(price: object, quantity: object) -> Decimal:
    try:
        qty = max(int(str(quantity or 0).strip()), 0)
        px = Decimal(str(price or 0))
    except (TypeError, ValueError, ArithmeticError):
        return Decimal("0")
    if qty <= 0 or px <= 0:
        return Decimal("0")
    return px * qty


async def _cost_and_liquidity_checks(
    session: AsyncSession,
    settings: Settings,
    controls: Any,
    order: BrokerOrder,
    parsed_quantity: int,
    candidate_risk: Decimal | None,
) -> list[LiveRiskCheck]:
    max_cost_pct = float(getattr(controls, "max_cost_to_risk_percent", 0.0) or 0.0)
    max_spread_bps = float(getattr(controls, "max_entry_spread_bps", 0.0) or 0.0)
    min_depth_multiple = float(getattr(controls, "min_orderbook_depth_multiple", 0.0) or 0.0)
    if max_cost_pct <= 0 and max_spread_bps <= 0 and min_depth_multiple <= 0:
        return []

    from app.services.charges import intraday_charges
    from app.services.cost_gate import evaluate_cost_gate
    from app.services.orderbook_liquidity import evaluate_liquidity, load_orderbook

    checks: list[LiveRiskCheck] = []
    try:
        order_price = Decimal(str(getattr(order, "price", 0) or 0))
    except (TypeError, ValueError, ArithmeticError):
        order_price = Decimal("0")

    need_depth = (max_spread_bps > 0 or min_depth_multiple > 0) or (
        max_cost_pct > 0 and order_price <= 0 and parsed_quantity > 0 and candidate_risk is not None and candidate_risk > 0
    )
    depth_snapshot = None
    redis_url = getattr(settings, "redis_url", None)
    token = getattr(order, "instrument_token", None)
    if need_depth and redis_url and token:
        from redis.asyncio import Redis

        try:
            redis = Redis.from_url(str(redis_url), decode_responses=True)
            try:
                depth_snapshot = await load_orderbook(redis, token)
            finally:
                await redis.aclose()
        except Exception:  # noqa: BLE001 - risk engine refuses, never raises
            depth_snapshot = None

    effective_price = order_price if order_price > 0 else (
        Decimal(str(depth_snapshot.ltp)) if depth_snapshot is not None and depth_snapshot.ltp > 0 else Decimal("0")
    )
    if max_cost_pct > 0 and parsed_quantity > 0 and candidate_risk is not None and candidate_risk > 0 and effective_price > 0:
        try:
            execution_controls = await intraday_charges(session)
            cost_verdict = evaluate_cost_gate(
                effective_price,
                parsed_quantity,
                candidate_risk,
                execution_controls,
                max_cost_pct,
            )
            checks.append(
                LiveRiskCheck(
                    "cost_to_risk",
                    cost_verdict.allowed,
                    cost_verdict.reason
                    or f"Estimated cost {cost_verdict.cost_to_risk_percent}% of risk is within {cost_verdict.max_allowed_percent}%.",
                    cost_verdict.as_dict(),
                )
            )
        except Exception as exc:  # noqa: BLE001 - refuse rather than raise
            checks.append(LiveRiskCheck("cost_to_risk", False, f"Cost-to-risk check failed: {exc}"))

    if max_spread_bps > 0 or min_depth_multiple > 0:
        if effective_price <= 0:
            checks.append(
                LiveRiskCheck(
                    "orderbook_liquidity",
                    False,
                    "Order-book liquidity gate: live depth snapshot or reference price unavailable.",
                )
            )
        else:
            liq = evaluate_liquidity(
                depth_snapshot,
                side=str(getattr(order, "side", "") or ""),
                quantity=max(parsed_quantity, 0),
                entry_price=effective_price,
                max_spread_bps=max_spread_bps,
                min_depth_multiple=min_depth_multiple,
            )
            checks.append(
                LiveRiskCheck(
                    "orderbook_liquidity",
                    liq.allowed,
                    liq.reason or "Live order-book spread and depth are within limits.",
                    {
                        "spread_bps": liq.spread_bps,
                        "available_depth_value": liq.available_depth_value,
                        "required_value": liq.required_value,
                        "depth_coverage_ratio": liq.depth_coverage_ratio,
                    },
                )
            )

    return checks


async def live_risk_allocated_today(
    session: AsyncSession, session_date: date, *, desk: str | None = INTRADAY_DESK
) -> tuple[Decimal, int]:
    """Risk committed to the live account today, and how many trades carry it.

    Read from ``live_order_submissions`` and nothing else. No paper position,
    no paper fill, no paper verdict, and -- deliberately -- no join into
    ``paper_signals`` either: the figure is written onto the live row when the
    order is prepared, so the live account's real budget never depends on a
    simulation's table. ``planned_risk`` is what the order was *sized to*
    risk, which is why an exit and a protective stop carry none.

    Counted per trade rather than per row. One trade writes three submissions
    -- the entry, the protective stop behind it, and the exit that closes it --
    and charging a single round trip three times would close the day after a
    third of it. Rows sharing a signal are therefore one trade, at the largest
    risk any of them declared; a row with no signal behind it is its own trade,
    because nothing links it to another.

    One desk's trades, the intraday desk's by default: the daily risk budget is
    the intraday desk's budget, and a swing entry spending it would stop the
    intraday desk for a reason that has nothing to do with it. None reads both.
    """
    start, end = session_bounds_utc(session_date)
    rows = (
        await session.execute(
            select(
                LiveOrderSubmission.id,
                LiveOrderSubmission.paper_signal_id,
                LiveOrderSubmission.planned_risk,
            ).where(
                LiveOrderSubmission.created_at >= start,
                LiveOrderSubmission.created_at < end,
                # Committed, not placed. The risk is committed when the order is
                # prepared -- which is when planned_risk is written onto the row
                # -- not when the broker answers. Counting only answered orders
                # let 500 of planned risk through a 375 budget on 9 November,
                # because all four entries were in flight at the same moment and
                # each read the budget as untouched.
                LiveOrderSubmission.status.in_(LIVE_COMMITTED_STATUSES),
                LiveOrderSubmission.planned_risk.is_not(None),
                *(() if desk is None else (LiveOrderSubmission.desk == desk,)),
            )
        )
    ).all()
    per_trade: dict[Any, Decimal] = {}
    for row_id, signal_id, risk in rows:
        key = signal_id if signal_id is not None else row_id
        declared = Decimal(str(risk))
        per_trade[key] = max(per_trade.get(key, declared), declared)
    return sum(per_trade.values(), start=Decimal("0")), len(per_trade)


async def swing_desk_tokens(session: AsyncSession) -> set[str]:
    """Shares the live swing desk holds, or has on its current plan. Empty when it was never used.

    Read on every intraday entry, so it must not raise: an unreadable book
    refuses nothing here (the swing desk's own reconcile stops that desk).
    """
    from app.services import swing_live

    try:
        tokens = swing_live.held_tokens(await swing_live.book(session))
        plan = await swing_live.current_plan(session)
    except Exception:  # noqa: BLE001
        return set()
    if plan and plan.get("status") in (swing_live.PROPOSED, swing_live.APPROVED):
        tokens |= {line["token"] for line in plan.get("lines", [])}
    return tokens


async def other_desk_tokens(session: AsyncSession, session_date: date, desk: str = INTRADAY_DESK) -> set[str]:
    """Instruments entered today by another desk and not by this one.

    The position book has no desk: a swing entry filled this morning is a row
    beside the intraday trades. Counting it against the intraday position limit
    and exposure ceiling would let the swing desk stop the intraday desk.

    A share entered by both desks is left out of this set, so it stays in this
    desk's count. The broker nets the two into one position, and counting it is
    the side that refuses rather than the side that lets one more order through.
    """
    start, end = session_bounds_utc(session_date)
    rows = await session.scalars(
        select(LiveOrderSubmission).where(
            LiveOrderSubmission.created_at >= start,
            LiveOrderSubmission.created_at < end,
            LiveOrderSubmission.status.in_(LIVE_COMMITTED_STATUSES),
            # Entries, not exits or stops -- and every portfolio-desk order, which
            # carries no planned risk because it has no stop: its sells are
            # the desk's own holdings and belong to it as much as its buys.
            or_(LiveOrderSubmission.planned_risk.is_not(None), LiveOrderSubmission.desk == SWING_DESK),
        )
    )
    mine: set[str] = set()
    theirs: set[str] = set()
    for row in rows.all():
        token = row.instrument_token
        if not token:
            continue
        (mine if normalise_desk(row.desk) == desk else theirs).add(token)
    return theirs - mine


async def _price_band_check(controls: Any, order: BrokerOrder) -> LiveRiskCheck:
    """Whether this share is inside the price band the operator typed.

    The band used to be enforced only in the paper risk engine -- the engine
    every signal had to pass. That stopped being true when the live path was
    allowed to proceed past a paper refusal, and a band enforced only in paper
    would let the live account buy exactly the shares the operator excluded:
    the ₹1,818 BHARTIARTL entry of 7 October again, in real money.

    Read from the order's own price, which is the limit the broker will be
    asked for -- and, on a market entry, the price the signal was found at. A
    price that cannot be read refuses while a band is configured: a cap that
    cannot be checked is not a cap. Zero on both sides means unbounded, and
    then there is nothing to check and nothing to refuse.
    """
    from app.services.price_band import outside_price_band

    high = Decimal(str(getattr(controls, "universe_max_share_price", 0) or 0))
    low = Decimal(str(getattr(controls, "universe_min_share_price", 0) or 0))
    if high <= 0 and low <= 0:
        return LiveRiskCheck("price_band", True, "No share-price band is configured.")

    try:
        price = Decimal(str(order.price))
    except (ArithmeticError, TypeError, ValueError):
        price = Decimal("0")
    if price <= 0:
        return LiveRiskCheck(
            "price_band",
            False,
            f"The order carries no usable price ({order.price!r}), so the {low}-{high} band cannot be checked.",
        )

    outside = outside_price_band(price, controls)
    numbers = {"price": str(price), "floor": str(low), "cap": str(high)}
    if outside:
        return LiveRiskCheck("price_band", False, f"{outside}.", numbers)
    return LiveRiskCheck("price_band", True, f"Share price {price} is inside the operator's band.", numbers)


_CONTROLS_UNREADABLE = (
    "The saved trading controls could not be read, so the day's limits, the operator's share-price "
    "band and the live account's own position, exposure and daily-allocation limits cannot be "
    "established."
)


async def live_controls(session: AsyncSession) -> Any | None:
    """The saved trading controls, or None if they cannot be read.

    Imported inside the function for the same reason the daily-limit check does
    it: the settings route imports this module back.

    A stored value that no longer validates must not make this engine raise --
    it refuses instead, which is the behaviour every other check here has. The
    defaults are used only when nothing has ever been saved; a row that exists
    and fails validation is a refusal rather than a quiet fall back to numbers
    the operator never chose.
    """
    from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls

    try:
        setting = await session.get(ApplicationSetting, TRADING_KEY)
        return TradingControls.model_validate(setting.value if setting else DEFAULT_TRADING_CONTROLS)
    except Exception:  # noqa: BLE001 - this engine refuses, it does not raise
        return None


async def _drawdown_breaker_check(session: AsyncSession, controls: Any) -> LiveRiskCheck:
    """The intraday desk's drawdown breaker (``drawdown_breaker``): halted refuses.

    A record that cannot be read refuses too. The breaker exists for the weeks
    nobody is watching closely, and "could not tell" is not evidence they are
    going well.
    """
    from app.services import drawdown_breaker

    try:
        state = await drawdown_breaker.current_state(session, controls)
    except Exception as exc:  # noqa: BLE001 - this engine refuses, it does not raise
        return LiveRiskCheck("drawdown_breaker", False, f"The live drawdown record could not be read: {exc}")
    return LiveRiskCheck("drawdown_breaker", not state.blocks_entries, state.detail, state.snapshot())


async def _live_allocation_check(session: AsyncSession, controls: Any, candidate_risk: Decimal | None) -> LiveRiskCheck:
    """Whether the day's live risk budget has room for this order.

    maximum_daily_risk_percent was enforced only by the paper risk engine,
    which meant the live account's budget was policed by a simulation: a day
    whose paper ledger and live account had drifted apart was bounded by the
    wrong one of the two. This reads live submissions.
    """
    budget = allocation_budget(controls)
    if budget <= 0:
        return LiveRiskCheck("live_allocation", True, "No daily risk allocation limit is configured.")
    allocated, trades = await live_risk_allocated_today(session, current_session_date())
    wanted = candidate_risk or Decimal("0")
    numbers = {"allocated": str(allocated), "budget": str(budget), "candidate": str(wanted), "trades": trades}
    if allocated + wanted > budget:
        return LiveRiskCheck(
            "live_allocation",
            False,
            f"The day's live risk budget is spent: {allocated} of {budget} allocated across {trades} "
            f"live trade(s), and this order needs {wanted}.",
            numbers,
        )
    return LiveRiskCheck(
        "live_allocation",
        True,
        f"{allocated} of {budget} of the day's live risk is allocated across {trades} live trade(s).",
        numbers,
    )


async def _live_position_check(
    session: AsyncSession,
    adapter: BrokerAdapter,
    controls: Any,
    order: BrokerOrder,
    description: BrokerOrderDescription | None,
) -> LiveRiskCheck:
    """Concurrent live positions and live exposure, read from the account.

    Both limits existed only in the paper risk engine, so the live account was
    capped by how many *simulated* positions were open. Those two agree while
    nothing diverges and are unrelated the moment anything does -- a paper
    position for an order the broker refused held a live slot, and a live fill
    the paper engine never saw held none.

    Fails closed on an unreadable book, like the daily limit above: a position
    count that cannot be established is not a reason to send another order.
    An order that closes or reduces an existing position is exempt, because
    refusing those would trap a position open with no way out.

    The count is the book plus whatever is in flight. The book alone took four
    positions on a limit of two on 9 November, because all four entries left in
    the same second and each was checked before any fill came back. Nothing is
    counted twice: an in-flight instrument that has reached the book is dropped
    from the in-flight set, and once past ``IN_FLIGHT_WINDOW_SECONDS`` the book
    is the whole truth again.

    Only entries reach here. A protective stop and an exit use the write-ahead
    primitives directly and skip this chain on purpose -- see
    ``live_protection`` -- so a stricter count here can never leave a position
    unprotected.
    """
    limit = int(controls.maximum_open_positions or 0)
    exposure_percent = Decimal(str(controls.maximum_open_exposure_percent or 0))
    if limit <= 0 and exposure_percent <= 0:
        return LiveRiskCheck("live_positions", True, "No concurrent position or exposure limit is configured.")

    try:
        positions = await adapter.normalised_positions()
    except Exception as exc:  # noqa: BLE001 - this engine refuses, it does not raise
        return LiveRiskCheck("live_positions", False, f"Broker positions could not be read: {exc}")

    unreadable = [item.symbol for item in positions if item.net_quantity is None]
    if unreadable:
        return LiveRiskCheck(
            "live_positions",
            False,
            f"Broker reported an unreadable quantity for {', '.join(sorted(unreadable))}; "
            "the open position count cannot be established.",
        )

    # The intraday desk's positions only. A position on a share only the swing
    # desk entered today is the swing desk's, and is bounded by its own limits.
    elsewhere = await other_desk_tokens(session, current_session_date())
    open_rows = [
        item for item in open_positions(positions) if not any(item.identifies(token, None) for token in elsewhere)
    ]
    # Entries we have committed to that the book cannot show yet, minus any
    # that have since reached it. Matched on the token through the position
    # row's own identifies(), which is the one comparison that knows how each
    # broker names an instrument.
    raw_in_flight = await _live_entry_rows(session, current_session_date())
    in_flight_rows = [
        row
        for row in raw_in_flight
        if getattr(row, "instrument_token", None)
        and not any(item.identifies(row.instrument_token, None) for item in open_rows)
    ]
    in_flight = tuple(dict.fromkeys(row.instrument_token for row in in_flight_rows))
    # The canonical token from the order, and the broker-facing name from the
    # description -- which is where it lives: a BrokerOrder has no symbol and a
    # BrokerOrderDescription has no token, so taking both from one of them
    # matches on nothing.
    token = getattr(order, "instrument_token", None)
    symbol = getattr(description, "symbol", None)
    # An order against a token we already hold is adding to, reducing or
    # closing that position, not opening another one.
    mine = [item for item in open_rows if item.identifies(token, symbol)]
    # An order against an instrument whose own entry is still in flight is not
    # opening an additional position either, and is exempt for the same reason
    # a book position exempts it. Taking a second trade on one share is the
    # per-share ceiling's question, not this one's.
    mine_in_flight = bool(token) and token in in_flight
    already_held = bool(mine) or mine_in_flight
    # Opposite to the position it names, so it can only make the book smaller.
    # Exempt from the exposure ceiling for the reason exits bypass these gates
    # entirely: a limit that refuses the order which would bring the account
    # back inside it traps the position it was meant to protect against.
    side = str(getattr(order, "side", "") or "").strip().upper()
    reduces = any(
        (item.net_quantity > 0 and side in {"SELL", "S"}) or (item.net_quantity < 0 and side in {"BUY", "B"})
        for item in mine
        if item.net_quantity is not None
    )

    held = len(open_rows) + len(in_flight)
    # Exposure is the book's own figure, plus any priced in-flight or candidate
    # exposure so an oversized order cannot slip past the exposure ceiling on
    # an empty or partially full book.
    exposure = live_exposure(open_rows)
    in_flight_notional = sum(
        (_notional_of(getattr(row, "price", 0), getattr(row, "quantity", 0)) for row in in_flight_rows),
        Decimal("0"),
    )
    candidate_notional = _notional_of(getattr(order, "price", 0), getattr(order, "quantity", 0))
    projected_exposure = exposure + in_flight_notional + candidate_notional
    numbers = {
        "open_positions": held,
        "limit": limit,
        "exposure": str(exposure),
        "in_flight": len(in_flight),
        "in_flight_notional": str(in_flight_notional),
        "candidate_notional": str(candidate_notional),
        "projected_exposure": str(projected_exposure),
    }

    if limit > 0 and not already_held and held >= limit:
        names = sorted(item.symbol for item in open_rows)
        detail = ", ".join(names) if names else "none settled yet"
        pending = f" and {len(in_flight)} entr{'y' if len(in_flight) == 1 else 'ies'} still in flight" if in_flight else ""
        return LiveRiskCheck(
            "live_positions",
            False,
            f"{held} live position(s) are already open and the limit is {limit}: "
            f"{detail}{pending}.",
            numbers,
        )

    if exposure_percent > 0:
        ceiling = exposure_ceiling(controls)
        numbers["exposure_ceiling"] = str(ceiling)
        if ceiling > 0 and not reduces:
            if exposure > ceiling:
                return LiveRiskCheck(
                    "live_positions",
                    False,
                    f"Live exposure {exposure} already exceeds the ceiling of {ceiling}.",
                    numbers,
                )
            if projected_exposure > ceiling:
                return LiveRiskCheck(
                    "live_positions",
                    False,
                    f"Projected live exposure {projected_exposure} (existing {exposure} + "
                    f"in-flight {in_flight_notional} + candidate {candidate_notional}) "
                    f"would exceed the ceiling of {ceiling}.",
                    numbers,
                )

    return LiveRiskCheck(
        "live_positions",
        True,
        f"{held} of {limit} live position(s) open, exposure {exposure}.",
        numbers,
    )


async def authorize_live_order(
    session: AsyncSession,
    settings: Settings,
    adapter: BrokerAdapter,
    *,
    approval_mode: str,
    order: BrokerOrder,
    description: BrokerOrderDescription,
    record_halt: bool = False,
    candidate_risk: Decimal | None = None,
    cost_risk: Decimal | None = None,
    desk: str | None = None,
) -> LiveRiskDecision:
    """Decide whether one specific order may be submitted right now.

    Every check runs even after one fails, so an operator sees the full picture
    rather than fixing objections one at a time. Authorisation requires all of
    them; the result is computed from the collected checks rather than tracked in
    a flag that a later edit could forget to clear.

    ``candidate_risk`` is what this order plans to risk, so the day's live
    allocation can be checked with it included rather than only after it is
    spent. Omitted, the budget is still enforced against what is already
    allocated -- a caller that cannot say what the order risks does not get to
    skip the limit, it only loses the reservation for its own order.

    ``desk`` is the book the order belongs to; missing means intraday. Every
    limit below is the intraday desk's. The swing desk has no live limits of its
    own yet, so a swing order is refused outright rather than judged against
    numbers that were set for a different kind of trading. When the swing desk
    gets its limits, they are checked here in place of that refusal.
    """
    checked_at = datetime.now(UTC)
    checks: list[LiveRiskCheck] = []
    try:
        desk = normalise_desk(desk)
    except ValueError as exc:
        desk = None
        checks.append(LiveRiskCheck("desk", False, str(exc)))
    if desk == SWING_DESK:
        # The swing desk's only live orders are the portfolio desk's, and only
        # a line of today's approved plan, at the moment it is being sent.
        # From 7 Dec 2026 the live swing desk's entries too: a line of today's
        # approved swing plan, at the moment it is being sent (``swing_live``).
        from app.services import swing_live
        from app.services.portfolio_live import plan_line_check

        try:
            admitted, why = await plan_line_check(session, order)
        except Exception as exc:  # noqa: BLE001 - this engine refuses, it does not raise
            admitted, why = False, f"The portfolio plan could not be read: {exc}"
        if not admitted:
            try:
                swing_admitted, swing_why = await swing_live.plan_line_check(session, order)
            except Exception as exc:  # noqa: BLE001
                swing_admitted, swing_why = False, f"The swing plan could not be read: {exc}"
            if swing_admitted:
                admitted, why = True, swing_why
            else:
                why = f"{why} {swing_why}"
        checks.append(LiveRiskCheck("portfolio_plan", admitted, why))

    readiness = await inspect_live_readiness(session, settings)
    checks.append(
        LiveRiskCheck(
            "live_readiness",
            readiness.overall_ready,
            "All live readiness gates passed."
            if readiness.overall_ready
            else "Blocked by: " + ", ".join(gate.key for gate in readiness.gates if not gate.passed),
        )
    )

    normalized_mode = (approval_mode or "").strip().upper()
    checks.append(
        LiveRiskCheck(
            "approval_mode",
            normalized_mode in APPROVAL_MODES_PERMITTING_SUBMISSION,
            f"Execution approval mode is {normalized_mode or 'unset'}.",
        )
    )

    checks.append(await _reconciliation_check(session))

    # Parsed defensively: this engine exists to refuse, so it must not raise.
    try:
        parsed_quantity = int(str(order.quantity).strip())
    except (TypeError, ValueError):
        parsed_quantity = 0
    checks.append(
        LiveRiskCheck("quantity", parsed_quantity > 0, f"Quantity {order.quantity!r} parsed as {parsed_quantity}.")
    )

    checks.append(await _symbol_check(description))
    checks.append(await _margin_check(adapter, order, description))

    # The operator's saved numbers, loaded once so every limit below answers to
    # the same ones. Unreadable refuses all four rather than raising out of an
    # engine whose contract is to say no.
    controls = await live_controls(session)
    if controls is None:
        for key in ("daily_limit", "price_band", "drawdown_breaker", "live_allocation", "live_positions"):
            checks.append(LiveRiskCheck(key, False, _CONTROLS_UNREADABLE))
    else:
        if desk == INTRADAY_DESK:
            # The intraday desk's own day and share-price band. A portfolio
            # order is bounded by its approved plan, its cash and its breaker.
            checks.append(await _daily_limit_check(session, adapter, controls, record=record_halt))
            checks.append(await _price_band_check(controls, order))
        # The live account's own limits, from the live account. These three were
        # enforced only by the paper risk engine, so the real money was bounded
        # by a simulation: the two agree while nothing diverges and are
        # unrelated the moment anything does.
        if desk == INTRADAY_DESK and not desk_enabled(controls, INTRADAY_DESK):
            # The scanner already stops offering intraday entries; this is the
            # second lock, for an approval answered after the switch went off.
            checks.append(
                LiveRiskCheck("desk", False, "Intraday trading is switched off in Settings; no new intraday entries.")
            )
        elif desk == INTRADAY_DESK and not desk_allows_live(controls, INTRADAY_DESK):
            checks.append(
                LiveRiskCheck("desk", False, "The intraday desk is Paper only in Settings; no real order is sent.")
            )
        if desk == INTRADAY_DESK:
            checks.append(await _drawdown_breaker_check(session, controls))
            checks.append(await _live_allocation_check(session, controls, candidate_risk))
            checks.append(await _live_position_check(session, adapter, controls, order, description))
            checks.extend(
                await _cost_and_liquidity_checks(
                    session, settings, controls, order, parsed_quantity, cost_risk or candidate_risk
                )
            )
            # Never one broker position for two desks: the broker nets them, and
            # neither desk's exits could then close its own part safely.
            if order.instrument_token in await other_desk_tokens(session, current_session_date()):
                checks.append(
                    LiveRiskCheck(
                        "desk_overlap",
                        False,
                        "The portfolio desk traded this share today; no intraday entry in it until tomorrow.",
                    )
                )
            # Nor in a share the live swing desk holds or plans to buy today: on
            # the same Upstox account the broker nets them, and an intraday
            # square-off could sell the swing desk's delivery shares.
            if order.instrument_token in await swing_desk_tokens(session):
                checks.append(
                    LiveRiskCheck(
                        "desk_overlap",
                        False,
                        "The live swing desk holds or plans this share; no intraday trade in it.",
                    )
                )

    failures = [check for check in checks if not check.passed]
    return LiveRiskDecision(
        authorized=not failures,
        reason="Authorised" if not failures else "; ".join(check.detail for check in failures),
        checked_at=checked_at,
        checks=checks,
    )
