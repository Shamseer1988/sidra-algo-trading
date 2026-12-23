"""Strategies > Builder: make a new intraday strategy, measure it, save it -- never live.

A strategy here is one of the tested strategy types (the code that decides a
signal) with its rules set: sides, score, reward:risk, volume, universe, risk,
trade caps and exit rules. Nothing here writes new signal logic; that would be
untested code deciding trades.

What this screen can and cannot do, enforced here rather than by the screen:

* **Backtest a draft without saving it.** The draft is replayed over stored
  candles by the same code Backtesting uses; the run is kept as research.
* **Save** a new strategy. It is always stored switched off and on paper. It
  starts trading on paper only when someone sets it to Paper in the control
  center, and goes live only through the control center's own confirmation.
* **Edit** a strategy's rules, one strategy at a time, never its mode. A
  strategy that is live is changed only with ``confirm_live`` and a reason,
  which the screen asks for in its own "real money" step; the change is
  versioned, revisioned and audited as a live edit.
* **Delete** a strategy that is Off. Its history stays; only the configuration
  goes.
"""

from datetime import date
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, model_validator

from app.api.deps import AppSettings, CurrentUser, DbSession, require_roles
from app.api.routes.backtesting import BacktestRunDetail, BacktestRunRequest, execute_backtest
from app.api.routes.settings import (
    DEFAULT_TRADING_CONTROLS,
    TRADING_KEY,
    TradingControls,
    _persist_strategies,
    _stored_strategies,
    strategy_mode,
)
from app.db.models import ApplicationSetting, User, UserRole
from app.services import watchlist_store
from app.services.paper_execution import DEFAULT_PAPER_EXECUTION_CONTROLS, PAPER_EXECUTION_KEY, PaperExecutionControls
from app.services.strategy_registry import StrategyConfiguration, StrategyRegistry
from app.services.trading_symbols import resolve_script_names
from app.services.upstox_market_data import configured_subscriptions

router = APIRouter(prefix="/strategy-builder", tags=["Strategy builder"])
Admin = Depends(require_roles(UserRole.ADMIN))

# One paragraph per strategy type, in plain operator terms.
ABOUT: dict[str, str] = {
    "gap-fade-vwap-v1": (
        "Fades overextended morning gap-ups (+2% to +9.5%, 15m RVOL >= 1.5) on the first 1-minute close below "
        "VWAP (09:30-11:00), stop at day high floored at 1.5% (max 5%), target 1.5R, flat at 3 PM. Paper only."
    ),
    "gap-fade-5m-v1": (
        "Shorts a gap-up (+1% or more) whose first 5-minute candle is red on 5x its usual volume, on the first "
        "1-minute close below that candle's low (till 12:15). Stop at its high, target 1.5R, flat at 3 PM. "
        "Only the 3 strongest first 5-minute volumes, at most Rs 1 lakh a position. Paper only."
    ),
    "results-orb-v1": (
        "Only on shares whose quarterly results came out overnight: enters on the first 5-minute close beyond the "
        "9:15-9:30 range, stop at its other side (0.8% to 4%), held to 3 PM. Paper only."
    ),
    "orb-retest-v1": (
        "Archived research template (failed OOS backtests). Waits for the first 15 minutes' range to break, "
        "then enters on a retest with volume, VWAP and EMA agreeing."
    ),
    "vwap-pullback-v1": (
        "Archived research template (failed OOS backtests). In a trending stock, buys a pullback to VWAP "
        "(or sells a rally to it) when EMAs and volume confirm."
    ),
    "ema-momentum-v1": (
        "Archived research template (failed OOS backtests). Follows a move when the fast EMA crosses the slow "
        "EMA with expanding volume."
    ),
    "rs-pullback-v1": (
        "Archived research template (failed OOS backtests after charges). Picks shares stronger or weaker "
        "than NIFTY and enters on a pullback."
    ),
    "cpr-breakout-v1": (
        "Archived research template (failed OOS backtests; tight 0.5% stop pushes cost drag above 0.25R). "
        "Enters on a breakout above prior CPR and first-hour range."
    ),
    "sip-momentum-v1": (
        "Unproven research template. At 10:10 AM, picks high-relative-volume movers >= 1% from yesterday's "
        "close on the same side of VWAP; holds to 3 PM. Paper only."
    ),
}

# Paper-vetted intraday templates shown prominently in the Builder; older backtest-FAIL
# templates remain accessible under an archived disclosure for historical reference.
VETTED_TEMPLATE_TYPES: tuple[str, ...] = ("gap-fade-vwap-v1", "results-orb-v1", "gap-fade-5m-v1")

TEMPLATE_VERDICT: dict[str, str] = {
    "gap-fade-vwap-v1": "CONSISTENT · PAPER ONLY",
    "gap-fade-5m-v1": "SELECTION PASS · PAPER ONLY",
    "results-orb-v1": "CONSISTENT · PAPER ONLY",
    "sip-momentum-v1": "UNPROVEN · RESEARCH ONLY",
    "orb-retest-v1": "FAILED BACKTEST · RETIRED",
    "vwap-pullback-v1": "FAILED BACKTEST · RETIRED",
    "ema-momentum-v1": "FAILED BACKTEST · RETIRED",
    "rs-pullback-v1": "FAILED BACKTEST · RETIRED",
    "cpr-breakout-v1": "FAILED BACKTEST · RETIRED",
}

# Starting values that differ from the generic defaults, per type. The SIP
# research held to 3 PM with no target and no percent floor on the stop, so the
# template says so rather than leaving the account's 1:2 target and 0.8% floor
# to change the strategy that was tested.
TEMPLATE_OVERRIDES: dict[str, dict] = {
    "sip-momentum-v1": {
        "max_trades_per_day": 3,
        "minimum_score": 0,
        # stop_atr_multiple pinned rather than inherited: the account control's
        # default is 1.1, and the research was run against 2.1.
        "exit_rules": {
            "target_rr": 10,
            "square_off_time": "15:00",
            "min_stop_distance_percent": 0.3,
            "stop_atr_multiple": 2.1,
        },
    },
    # E1 as backtested: stop at the range's other side floored at 0.8%, no
    # target (10R is never reached in a day), flat at 3 PM; results days only.
    # The ATR multiple must be above zero; 0.1 of a 1-minute ATR is far inside
    # the 0.8% floor, so it never widens the stop the backtest used.
    "results-orb-v1": {
        "max_trades_per_day": 10,
        "minimum_score": 0,
        "exit_rules": {
            "target_rr": 10,
            "square_off_time": "15:00",
            "min_stop_distance_percent": 0.8,
            "stop_atr_multiple": 0.1,
        },
    },
    # Stop at the first candle's high with no floor and never moved. Target 1.5R
    # since 23 December (2R before): the published rule it follows uses 1.5R.
    "gap-fade-5m-v1": {
        "allowed_sides": ["SHORT"],
        "max_trades_per_day": 3,
        "minimum_score": 0,
        "minimum_rr": 1.5,
        "min_share_price": 50.0,
        "max_position_value": 100_000.0,
        "top_by_opening_volume": 3,
        "exit_rules": {
            "target_rr": 1.5,
            "trailing_rule": "NONE",
            "square_off_time": "15:00",
            "min_stop_distance_percent": 0.0,
            "stop_atr_multiple": 0.1,
        },
    },
    # V1_GAP_FADE_VWAP as backtested: short-only, 1.5% stop floor to keep
    # round-trip cost <= ~0.09R, 1.5R target, 0.1x 1m ATR so the structural
    # day-high or 1.5% floor governs, max 3 trades/day.
    "gap-fade-vwap-v1": {
        "allowed_sides": ["SHORT"],
        "max_trades_per_day": 3,
        "minimum_score": 0,
        "minimum_rr": 1.5,
        "min_share_price": 50.0,
        "exit_rules": {
            "target_rr": 1.5,
            "square_off_time": "15:00",
            "min_stop_distance_percent": 1.5,
            "stop_atr_multiple": 0.1,
        },
    },
}


class TemplateView(BaseModel):
    strategy_type: str
    name: str
    about: str
    prerequisites: list[str]
    defaults: StrategyConfiguration
    status: str = "VETTED"
    verdict: str = ""


class ExistingView(BaseModel):
    id: str
    name: str
    strategy_type: str
    mode: str
    version: int
    configuration: StrategyConfiguration


class BuilderCatalog(BaseModel):
    templates: list[TemplateView]
    strategies: list[ExistingView]


class Instrument(BaseModel):
    instrument_token: str
    symbol: str


class DraftBacktest(BaseModel):
    draft: StrategyConfiguration
    start_date: date
    end_date: date
    instrument_tokens: list[str] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def check_range(self) -> "DraftBacktest":
        if self.end_date < self.start_date:
            raise ValueError("The end date is before the start date.")
        if (self.end_date - self.start_date).days > 31:
            raise ValueError("A backtest covers at most 32 days at a time.")
        return self


class SaveRequest(BaseModel):
    draft: StrategyConfiguration
    reason: str | None = Field(default=None, max_length=300)
    # Required, with a reason, to change the rules of a strategy that is live.
    # The screen sets it only after its own "this trades real money" step.
    confirm_live: bool = False


def _refuse(code: int, detail: str) -> HTTPException:
    return HTTPException(code, detail)


def _check_type(draft: StrategyConfiguration) -> None:
    try:
        StrategyRegistry.definition(draft.strategy_type)
    except ValueError as exc:
        raise _refuse(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc


def _check_name(draft: StrategyConfiguration, existing: dict[str, StrategyConfiguration], own_id: str | None) -> None:
    wanted = draft.name.strip().lower()
    for item in existing.values():
        if item.id != own_id and item.name.strip().lower() == wanted:
            raise _refuse(status.HTTP_409_CONFLICT, f"There is already a strategy called '{item.name}'.")


@router.get("/catalog", response_model=BuilderCatalog)
async def catalog(session: DbSession, _: CurrentUser) -> BuilderCatalog:
    ordered_meta = sorted(
        StrategyRegistry.metadata(),
        key=lambda m: (
            0 if m.identifier in VETTED_TEMPLATE_TYPES else 1,
            VETTED_TEMPLATE_TYPES.index(m.identifier) if m.identifier in VETTED_TEMPLATE_TYPES else 99,
            m.name,
        ),
    )
    templates = [
        TemplateView(
            strategy_type=meta.identifier,
            name=meta.name,
            about=ABOUT.get(meta.identifier, ""),
            prerequisites=list(meta.prerequisites),
            defaults=StrategyConfiguration(
                id="new",
                name=f"My {meta.name}"[:80],
                strategy_type=meta.identifier,
                enabled=False,
                live_orders=False,
                **TEMPLATE_OVERRIDES.get(meta.identifier, {}),
            ),
            status="VETTED" if meta.identifier in VETTED_TEMPLATE_TYPES else "ARCHIVED",
            verdict=TEMPLATE_VERDICT.get(meta.identifier, ""),
        )
        for meta in ordered_meta
    ]
    stored = await _stored_strategies(session)
    return BuilderCatalog(
        templates=templates,
        strategies=[
            ExistingView(
                id=item.id,
                name=item.name,
                strategy_type=item.strategy_type,
                mode=strategy_mode(item),
                version=item.version,
                configuration=item,
            )
            for item in stored.values()
        ],
    )


@router.get("/instruments", response_model=list[Instrument])
async def instruments(session: DbSession, settings: AppSettings, _: CurrentUser) -> list[Instrument]:
    """The shares the scanner watches, by name, for picking a backtest's instruments."""
    settings = watchlist_store.apply(settings, await watchlist_store.load(session))
    keys = [
        key
        for key in configured_subscriptions(settings)
        if not key.startswith(("NSE_INDEX|", "BSE_INDEX|"))
        and key not in {settings.upstox_nifty_benchmark_key, settings.upstox_india_vix_key}
    ]
    names = await resolve_script_names(session, keys)
    rows = [Instrument(instrument_token=key, symbol=names.get(key, key)) for key in keys]
    return sorted(rows, key=lambda row: row.symbol)


@router.post("/backtest", response_model=BacktestRunDetail, status_code=status.HTTP_201_CREATED)
async def backtest_draft(
    request: DraftBacktest, app_settings: AppSettings, session: DbSession, user: User = Admin
) -> BacktestRunDetail:
    """Replay an unsaved draft. Nothing is saved but the research run itself."""
    _check_type(request.draft)
    # On for the replay (a backtest only replays enabled strategies), and
    # never anything but paper: a backtest places nothing either way.
    draft = request.draft.model_copy(
        update={"enabled": True, "live_orders": False, "id": request.draft.id or f"draft-{uuid4().hex[:8]}"}
    )
    row = await session.get(ApplicationSetting, TRADING_KEY)
    controls = TradingControls.model_validate(row.value if row else DEFAULT_TRADING_CONTROLS).model_dump()
    row = await session.get(ApplicationSetting, PAPER_EXECUTION_KEY)
    execution = PaperExecutionControls.model_validate(row.value if row else DEFAULT_PAPER_EXECUTION_CONTROLS)
    run_request = BacktestRunRequest(
        start_date=request.start_date,
        end_date=request.end_date,
        instrument_tokens=request.instrument_tokens,
        strategy_ids=[draft.id],
        timeframe_seconds=60,
    )
    return await execute_backtest(run_request, app_settings, session, user, [draft], controls, execution)


@router.post("/strategies", response_model=list[StrategyConfiguration], status_code=status.HTTP_201_CREATED)
async def save_new(request: SaveRequest, session: DbSession, user: User = Admin) -> list[StrategyConfiguration]:
    """Save a new strategy: always Off and paper-only, whatever the draft says."""
    _check_type(request.draft)
    previous = await _stored_strategies(session)
    _check_name(request.draft, previous, None)
    created = request.draft.model_copy(
        update={"id": str(uuid4()), "enabled": False, "live_orders": False, "version": 1}
    )
    return await _persist_strategies(
        session,
        [*previous.values(), created],
        previous,
        user,
        "strategy_builder.created",
        {"strategy_id": created.id, "strategy_type": created.strategy_type, "reason": request.reason},
    )


@router.put("/strategies/{strategy_id}", response_model=list[StrategyConfiguration])
async def save_existing(
    strategy_id: str, request: SaveRequest, session: DbSession, user: User = Admin
) -> list[StrategyConfiguration]:
    """Change one strategy's rules. Refused while it is live; its mode is never changed here."""
    _check_type(request.draft)
    previous = await _stored_strategies(session)
    current = previous.get(strategy_id)
    if current is None:
        raise _refuse(status.HTTP_404_NOT_FOUND, "No strategy with that id.")
    is_live = strategy_mode(current) == "LIVE"
    if is_live and not (request.confirm_live and (request.reason or "").strip()):
        raise _refuse(
            status.HTTP_409_CONFLICT,
            "This strategy is live and trades real money. Confirm the change and say why it is being made.",
        )
    _check_name(request.draft, previous, strategy_id)
    updated = request.draft.model_copy(
        update={"id": strategy_id, "enabled": current.enabled, "live_orders": current.live_orders}
    )
    return await _persist_strategies(
        session,
        [updated if item.id == strategy_id else item for item in previous.values()],
        previous,
        user,
        "strategy_builder.updated",
        {"strategy_id": strategy_id, "reason": request.reason, "live": is_live},
    )


@router.delete("/strategies/{strategy_id}", response_model=list[StrategyConfiguration])
async def delete(strategy_id: str, session: DbSession, user: User = Admin) -> list[StrategyConfiguration]:
    """Remove a strategy that is Off. Signals, trades and backtests it made are kept."""
    previous = await _stored_strategies(session)
    current = previous.get(strategy_id)
    if current is None:
        raise _refuse(status.HTTP_404_NOT_FOUND, "No strategy with that id.")
    if strategy_mode(current) != "OFF":
        raise _refuse(status.HTTP_409_CONFLICT, "Only a strategy that is Off can be deleted. Switch it off first.")
    remaining = [item for item in previous.values() if item.id != strategy_id]
    if not remaining:
        raise _refuse(status.HTTP_409_CONFLICT, "The last strategy cannot be deleted.")
    return await _persist_strategies(
        session,
        remaining,
        previous,
        user,
        "strategy_builder.deleted",
        {"strategy_id": strategy_id, "name": current.name},
    )
