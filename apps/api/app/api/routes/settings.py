from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator
from sqlalchemy import func, select

from app.api.deps import AppSettings, CurrentUser, DbSession, require_roles
from app.db.models import ApplicationSetting, AuditLog, ScannerEvaluation, User, UserRole
from app.services import strategy_detail
from app.services.desks import DESK_TRADES
from app.services.indicator_settings import (
    INDICATOR_KEY,
    IndicatorSettings,
    from_environment,
)
from app.services.indicator_settings import load as load_indicators
from app.services.notification_settings import (
    ALWAYS_SENT,
    DEFAULTS,
    NOTIFICATION_KEY,
    NotificationSettings,
)
from app.services.notification_settings import DESCRIPTIONS as NOTIFICATION_DESCRIPTIONS
from app.services.notification_settings import load as load_notifications
from app.services.risk_profile import RISK_PRESETS, effective_limits
from app.services.settings_catalog import (
    GROUP_LABELS,
    GROUP_ORDER,
    INDICATOR_SPECS,
    TRADING_CONTROL_SPECS,
)
from app.services.settings_history import (
    last_changed_per_key,
    record_revision,
    revision_history,
    summarise,
    summarise_strategies,
)
from app.services.strategy_registry import (
    DEFAULT_STRATEGIES,
    STRATEGIES_KEY,
    StrategyConfiguration,
    StrategyRegistry,
)

router = APIRouter(prefix="/settings", tags=["Settings"])
TRADING_KEY = "trading_controls"

# Who authorises a live submission. DISABLED means no live path is offered at all.
EXECUTION_APPROVAL_MODES = frozenset({"DISABLED", "TELEGRAM_APPROVAL", "AUTOMATIC"})

# Which broker a live order would reach. NONE is the default and means no
# broker is selected, which is a refusal rather than a fallback: a system that
# picked one for you is a system that could pick the wrong one.
LIVE_BROKERS = frozenset({"NONE", "UPSTOX", "FIRSTOCK", "FYERS"})
# SAME: the portfolio desk follows live_broker.
PORTFOLIO_BROKERS = LIVE_BROKERS | {"SAME"}
# Kept literal: upstox_accounts imports this module.
DESK_UPSTOX_ACCOUNTS = frozenset({"SAME", "1", "2"})

# How a live entry is priced. MARKET fills, and pays the spread plus whatever
# moved while the approval was pending; LIMIT caps the price at the signal's
# entry and may therefore never fill after an approval delay. Neither is safer
# in general -- one risks a worse price, the other risks no position on a signal
# the operator approved -- so it is a setting rather than a constant.
LIVE_ENTRY_ORDER_TYPES = frozenset({"MARKET", "LIMIT"})
# The CAUTIOUS PAPER START profile, and the reason each number is what it is.
#
# The previous defaults contradicted themselves: 1% of 10,000 is 100 of planned
# risk per trade against a 2% daily budget of 200, so the third and fourth
# trades were refused however high maximum_daily_trades was set. An operator
# reading "maximum 4 trades" got 2 and no explanation. The daily budget is now
# 4 x the per-trade risk, so the two controls say the same thing.
#
# maximum_open_exposure_percent is a percent of capital that is then multiplied
# by the leverage multiplier: 100 with 5x leverage is 50,000 of exposure on
# 10,000 of cash. That is the ceiling Shamseer specified, and it is exposure,
# never cash.
DEFAULT_TRADING_CONTROLS = {
    # Which desks may open new trades (app.services.desks). Intraday on and swing
    # off is exactly what every deployment did before the desks existed.
    "intraday_desk_enabled": True,
    "swing_desk_enabled": False,
    # What a desk that is on may do: PAPER, LIVE or BOTH. BOTH leaves it to each
    # strategy's own mode, as before this existed.
    "intraday_desk_trades": "BOTH",
    "swing_desk_trades": "BOTH",
    "account_capital": 10000.0,
    "risk_per_trade_percent": 1.0,
    "maximum_daily_risk_percent": 4.0,
    "maximum_open_positions": 1,
    "maximum_open_exposure_percent": 100.0,
    "maximum_daily_trades": 4,
    "maximum_daily_trades_per_instrument": 1,
    "maximum_daily_trades_per_sector": 1,
    "minimum_score": 80,
    "regime_filter_enabled": False,
    "minimum_rr": 1.5,
    "volume_multiplier": 1.3,
    "retest_tolerance_percent": 0.15,
    "minimum_ema_spread_percent": 0.05,
    "stop_atr_multiple": 1.1,
    "min_stop_distance_percent": 0.35,
    "max_cost_to_risk_percent": 0.0,
    "max_entry_spread_bps": 0.0,
    "min_orderbook_depth_multiple": 0.0,
    "trade_start_time": "09:24",
    "trade_cutoff_time": "14:45",
    "session_square_off_time": "15:00",
    "intraday_leverage_enabled": True,
    "intraday_leverage_multiplier": 5.0,
    "execution_approval_mode": "DISABLED",
    "live_broker": "NONE",
    "portfolio_live_broker": "SAME",
    "intraday_upstox_account": "SAME",
    "swing_upstox_account": "SAME",
    "live_entry_order_type": "LIMIT",
    "entry_slippage_cap_percent": 0.25,
    "entry_slippage_cap_r": 0.10,
    "daily_profit_target": 2000.0,
    "daily_loss_limit": 400.0,
    # Zero means "no cap", which is the behaviour every deployment had before
    # these became settings rather than environment variables.
    "universe_max_share_price": 0.0,
    "universe_min_share_price": 0.0,
    # The rest of the dynamic universe, moved here for the same reason the
    # price band was: which shares are worth scanning today is an ordinary
    # trading decision, not a deployment constant. Every default below repeats
    # the environment default it replaces, so a deployment that never opens
    # the screen keeps exactly the behaviour it had.
    "universe_enabled": False,
    "universe_size": 30,
    "universe_refresh_time": "09:16",
    "universe_min_avg_turnover": 250_000_000.0,
    "universe_min_atr_percent": 0.8,
    "universe_max_atr_percent": 8.0,
}


class TradingControls(BaseModel):
    # Whether each desk may open new trades. Off stops new entries on that desk
    # and nothing else: its open positions keep their stops, targets and
    # square-off until they are flat, because a switch that abandoned a live
    # position would be the most dangerous control on the page. Defaults are
    # what every deployment did before the desks existed, so a deploy changes
    # nothing; rows saved before these fields exist read as these defaults.
    intraday_desk_enabled: bool = Field(default=True)
    swing_desk_enabled: bool = Field(default=False)
    # Changed only on Settings > Desks & Trading (app.api.routes.desks), which
    # asks before a desk may send real orders.
    intraday_desk_trades: str = Field(default="BOTH")
    swing_desk_trades: str = Field(default="BOTH")
    account_capital: float = Field(gt=0, le=100_000_000)
    risk_per_trade_percent: float = Field(gt=0, le=5)
    maximum_daily_risk_percent: float = Field(gt=0, le=10)
    maximum_open_positions: int = Field(default=3, ge=1, le=20)
    maximum_open_exposure_percent: float = Field(default=100, gt=0, le=1_000)
    # Account-wide filled entries per trading day, across every strategy and
    # both brokers. Counted from fills rather than signals: a signal whose entry
    # never filled did not use up a trade. See services/trade_counter.py.
    maximum_daily_trades: int = Field(ge=1, le=20)
    # Filled entries on ONE share per trading day, across every strategy. The
    # per-strategy caps above it cannot see each other: on 6 November two
    # strategies entered JSWSTEEL short in the same minute, each inside its own
    # cap, and the day held two trades' worth of risk on one company's news.
    # Defaults to one, which also refuses a same-day reversal on that share --
    # set it to 2 to allow one. Rows written before this control keep working:
    # the default applies to them.
    maximum_daily_trades_per_instrument: int = Field(default=1, ge=1, le=5)
    # Filled entries across one group of instruments that move together, per day.
    # Three PSU banks entered in the same second on 9 November is not three
    # trades, it is one trade at three times the size: those stops do not fail
    # independently. See services/sectors.py for the groups and why they are
    # drawn by co-movement rather than by industry.
    maximum_daily_trades_per_sector: int = Field(default=1, ge=1, le=5)
    minimum_score: int = Field(ge=0, le=100)
    # Only trade with the index: a long needs NIFTY BULLISH, a short needs it
    # BEARISH, and a NEUTRAL index takes nothing. Applied after every strategy
    # decides (strategy_registry.regime_filtered). Off by default so a deploy
    # changes nothing until the operator turns it on.
    regime_filter_enabled: bool = Field(default=False)
    minimum_rr: float = Field(ge=1, le=10)
    volume_multiplier: float = Field(ge=0.5, le=10)
    retest_tolerance_percent: float = Field(ge=0.05, le=1)
    minimum_ema_spread_percent: float = Field(default=0.05, ge=0, le=5)
    # Volatility-aware stop floors. 0 disables that floor; the widest of the structural,
    # ATR, and percent distances is used as the stop.
    stop_atr_multiple: float = Field(default=1.1, ge=0, le=10)
    min_stop_distance_percent: float = Field(default=0.35, ge=0, le=5)
    # Cost-aware minimum risk-to-cost gate: rejects paper entries whose estimated
    # round-trip statutory charges + modeled slippage exceed this % of planned
    # 1R risk. Zero disables the gate (default for backwards compatibility).
    max_cost_to_risk_percent: float = Field(default=0.0, ge=0, le=50)
    # Live order-book microstructure ceilings (Part 6.2). 0 disables either check.
    max_entry_spread_bps: float = Field(default=0.0, ge=0, le=200)
    min_orderbook_depth_multiple: float = Field(default=0.0, ge=0, le=50)
    trade_start_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    trade_cutoff_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    # The account's own deadline for being flat, and a ceiling over every
    # strategy's square-off rather than a default for it. A strategy may close
    # earlier; none may sit past this.
    #
    # It is read live rather than from the signal's snapshot, which is the one
    # place this system deliberately breaks "a trade runs on the rules it was
    # taken under". Those rules are the trade's thesis -- where the stop goes,
    # where the target is -- and freezing them is what makes a result mean
    # something. This is not a thesis. It is when the broker stops accepting
    # intraday orders, and an operator who moves it because the broker moved it
    # needs every open position to hear about it, not only the ones taken
    # afterwards.
    session_square_off_time: str = Field(default="15:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    intraday_leverage_enabled: bool = Field(default=True)
    intraday_leverage_multiplier: float = Field(default=5.0, ge=1.0, le=10.0)
    # How a live order reaches the broker, once a live path exists at all.
    # DISABLED is the default and the only value that is safe by construction:
    # the other two describe who authorises submission, not whether submission is
    # permitted, which remains governed by the live readiness gates.
    execution_approval_mode: str = Field(default="DISABLED")
    # The broker a live order would be sent to. Separate from the approval
    # mode because they answer different questions — who authorises a
    # submission, and where it goes — and a system where one implies the
    # other is one where changing your mind about a broker silently changes
    # who has to approve.
    live_broker: str = Field(default="NONE")
    # The portfolio (swing) desk's broker. SAME follows live_broker, which is
    # what every deployment did before desks could be routed apart.
    portfolio_live_broker: str = Field(default="SAME")
    # Which Upstox account the swing desk trades on, when its broker is Upstox.
    # SAME follows the intraday desk's account; "1" or "2" names one.
    swing_upstox_account: str = Field(default="SAME")
    # And the intraday desk's. SAME follows the account the market data comes from.
    intraday_upstox_account: str = Field(default="SAME")
    # Read only when a live entry is actually built. Changing it never turns
    # live submission on or off; that is the approval mode and the gates.
    live_entry_order_type: str = Field(default="LIMIT")
    entry_slippage_cap_percent: float = Field(default=0.25, ge=0, le=5)
    # The same ceiling expressed the way a trader states it: a fraction of the
    # trade's own stop distance. Normally the binding one, because a percent of
    # price means different things on different stops -- 0.25% of ₹450 is 31%
    # of a ₹3.61 stop and 3% of a ₹36 one. The tighter of the two applies.
    entry_slippage_cap_r: float = Field(default=0.10, ge=0, le=1)

    # The price band the scanner will watch at all. Here rather than in the
    # environment because it is an ordinary trading decision and belongs with
    # the others: a share price is the thing that decides whether a risk budget
    # can be spent in whole shares, and that is a judgement an operator changes,
    # not a deployment constant. Zero on either side means no bound, which is
    # what every deployment did before this existed.
    universe_max_share_price: float = Field(default=0.0, ge=0, le=1_000_000)
    universe_min_share_price: float = Field(default=0.0, ge=0, le=1_000_000)

    # The dynamic universe. These governed scanning from the environment and
    # needed a container restart to change, which is the wrong shape for a
    # decision an operator makes between sessions: on 9 October an AXISBANK
    # target needed a 1.6% move from a share that travelled 1.13% all day, and
    # the ATR floor that would have excluded it sat in .env at 0.8.
    #
    # A saved value now governs; the environment value is the default here
    # rather than a fallback consulted at read time, so there is one answer to
    # "what is the floor" instead of two that can disagree.
    universe_enabled: bool = Field(default=False)
    universe_size: int = Field(default=30, ge=1, le=200)
    # When the ranking is built, IST. It has to be after the first candle of
    # the day has closed, because the gap component scores the open against
    # the previous close, and before trade_start_time, because a ranking built
    # after entries begin cannot filter them -- which is exactly how six
    # rejected instruments were scanned on 12 October.
    universe_refresh_time: str = Field(default="09:16", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    universe_min_avg_turnover: float = Field(default=250_000_000.0, ge=0)
    # Zero on either side means that end is unbounded, as elsewhere here.
    universe_min_atr_percent: float = Field(default=0.8, ge=0, le=50)
    universe_max_atr_percent: float = Field(default=8.0, ge=0, le=50)

    # Realised-plus-open session P&L at which the day stops, in rupees. Zero
    # disables the limit. Deliberately rupees rather than a percentage: a daily
    # stop is an amount somebody is willing to lose today, not a ratio that
    # should quietly rescale when account_capital is edited.
    #
    # These are not maximum_daily_risk_percent, which caps how much *risk* may be
    # allocated in a session regardless of how it turns out. A day that allocates
    # its whole risk budget and wins every trade has hit that limit while making
    # money. These two are the other thing: stop when the money says stop.
    daily_profit_target: float = Field(default=0.0, ge=0, le=10_000_000)
    daily_loss_limit: float = Field(default=0.0, ge=0, le=10_000_000)

    @model_validator(mode="before")
    @classmethod
    def accept_the_old_name(cls, values: object) -> object:
        """Read a stored ``maximum_signals`` as ``maximum_daily_trades``.

        The control was renamed because it no longer counts signals, and an
        operator reading "maximum signals" would reasonably expect it to. Rows
        written before the rename keep working without a migration; a row that
        somehow carries both keeps the new one, because that is the one the UI
        will have just written.
        """
        if isinstance(values, dict) and "maximum_daily_trades" not in values and "maximum_signals" in values:
            values = {**values, "maximum_daily_trades": values["maximum_signals"]}
        return values

    @field_validator("execution_approval_mode")
    @classmethod
    def validate_approval_mode(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in EXECUTION_APPROVAL_MODES:
            raise ValueError(f"execution_approval_mode must be one of {sorted(EXECUTION_APPROVAL_MODES)}")
        return normalized

    @field_validator("live_broker")
    @classmethod
    def validate_live_broker(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in LIVE_BROKERS:
            raise ValueError(f"live_broker must be one of {sorted(LIVE_BROKERS)}")
        return normalized

    @field_validator("portfolio_live_broker")
    @classmethod
    def validate_portfolio_live_broker(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in PORTFOLIO_BROKERS:
            raise ValueError(f"portfolio_live_broker must be one of {sorted(PORTFOLIO_BROKERS)}")
        return normalized

    @field_validator("swing_upstox_account", "intraday_upstox_account")
    @classmethod
    def validate_upstox_account(cls, value: str, info: ValidationInfo) -> str:
        normalized = str(value).strip().upper()
        if normalized not in DESK_UPSTOX_ACCOUNTS:
            raise ValueError(f"{info.field_name} must be one of {sorted(DESK_UPSTOX_ACCOUNTS)}")
        return normalized

    @field_validator("intraday_desk_trades", "swing_desk_trades")
    @classmethod
    def validate_desk_trades(cls, value: str, info: ValidationInfo) -> str:
        normalized = str(value).strip().upper()
        if normalized not in DESK_TRADES:
            raise ValueError(f"{info.field_name} must be one of {sorted(DESK_TRADES)}")
        return normalized

    @field_validator("live_entry_order_type")
    @classmethod
    def validate_live_entry_order_type(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in LIVE_ENTRY_ORDER_TYPES:
            raise ValueError(f"live_entry_order_type must be one of {sorted(LIVE_ENTRY_ORDER_TYPES)}")
        return normalized

    @model_validator(mode="after")
    def validate_share_price_band(self) -> "TradingControls":
        """A band with nothing in it would empty the universe silently.

        Zero on either side means that side is unbounded, so only two real
        numbers can contradict each other.
        """
        low, high = self.universe_min_share_price, self.universe_max_share_price
        if low > 0 and high > 0 and low >= high:
            raise ValueError(
                f"universe_min_share_price ({low}) must be below universe_max_share_price ({high}); "
                "as written no share could qualify and the scanner would watch nothing."
            )
        return self

    @model_validator(mode="after")
    def validate_atr_band(self) -> "TradingControls":
        """The same trap, one band over. Zero on either side is unbounded."""
        low, high = self.universe_min_atr_percent, self.universe_max_atr_percent
        if low > 0 and high > 0 and low >= high:
            raise ValueError(
                f"universe_min_atr_percent ({low}) must be below universe_max_atr_percent ({high}); "
                "as written no share could qualify and the universe would be empty every morning."
            )
        return self


class StrategyMetric(BaseModel):
    strategy_id: str
    strategy_name: str
    strategy_version: int
    evaluations: int
    accepted: int
    rejected: int
    watching: int
    acceptance_rate: float
    # What the counts above actually cover. A card that shows a bare percentage
    # without saying over what cannot be read: the same "0%" means a healthy
    # scanner at three in the morning and a broken one at eleven.
    sessions: int
    first_session: date | None = None
    last_session: date | None = None


def ranking_built_too_late(controls: TradingControls) -> str | None:
    """Why this pair of times cannot work, or None.

    This is the 12 October failure as a rule. The ranking ran at 09:25 and the
    first candle closed at 09:15, so the scanner's first look found an empty
    table; the gate fails open, as it must, and BANKBARODA, BHARTIARTL,
    ICICIBANK, LT, RELIANCE and SBIN were scanned although the ATR band had
    rejected them. Keeping both times on one screen is no use if they can
    still be set to contradict each other.

    Checked when the controls are **saved**, not when they are validated. A
    model validator would have been shorter, and would also have refused to
    *read back* a configuration already stored -- so a deployment whose trade
    start sits at or before the new refresh default would have come up to a
    settings screen that 500s, with no way in to fix the value. The invariant
    belongs on the write path; the read path reports it instead, which is what
    ``scripts/check_settings.py`` does.

    Only while the ranking is on: refusing an unrelated change because of a
    time that governs nothing would be a worse screen. Strictly before, not
    at -- two things scheduled in the same minute have no order between them.
    """
    if not controls.universe_enabled:
        return None
    if controls.universe_refresh_time < controls.trade_start_time:
        return None
    return (
        f"The watchlist ranking is built at {controls.universe_refresh_time} but entries may start at "
        f"{controls.trade_start_time}. A ranking built after the first entry cannot filter it: the scanner "
        "fails open and watches every subscribed instrument instead of the ranked few. Build the ranking "
        "earlier, or start trading later."
    )


async def _get_controls(session: DbSession) -> TradingControls:
    setting = await session.get(ApplicationSetting, TRADING_KEY)
    return TradingControls.model_validate(setting.value if setting else DEFAULT_TRADING_CONTROLS)


@router.get("/trading", response_model=TradingControls)
async def get_trading_controls(_: CurrentUser, session: DbSession) -> TradingControls:
    return await _get_controls(session)


class EffectiveLimitsResponse(BaseModel):
    """What the saved controls actually permit, once read together.

    Separate from the controls themselves because these are derived, not set. A
    UI that let an operator edit "effective trade ceiling" would be letting them
    edit a conclusion.
    """

    capital: str
    planned_risk_per_trade: str
    daily_risk_budget: str
    trades_the_budget_allows: int
    configured_trade_ceiling: int
    effective_trade_ceiling: int
    binding_control: str
    maximum_open_positions: int
    exposure_ceiling: str
    leverage_multiplier: str
    daily_loss_limit: str
    daily_loss_percent: str | None
    daily_profit_target: str
    daily_profit_percent: str | None
    warnings: list[str]


class RiskPresetResponse(BaseModel):
    key: str
    label: str
    description: str
    controls: dict
    effective: EffectiveLimitsResponse


@router.get("/trading/effective", response_model=EffectiveLimitsResponse)
async def trading_effective_limits(_: CurrentUser, session: DbSession) -> EffectiveLimitsResponse:
    """The numbers to show beside the inputs, so a contradiction is visible.

    Not a validation endpoint: nothing here refuses a combination. A deliberately
    tight daily budget under a generous trade ceiling is a reasonable thing to
    want, and no validator can tell it apart from a mistake — so it is reported
    rather than rejected.
    """
    return EffectiveLimitsResponse(**effective_limits(await _get_controls(session)).snapshot())


@router.get("/trading/presets", response_model=list[RiskPresetResponse])
async def trading_presets(_: CurrentUser) -> list[RiskPresetResponse]:
    return [
        RiskPresetResponse(
            key=key,
            label=preset["label"],
            description=preset["description"],
            controls=preset["controls"],
            effective=EffectiveLimitsResponse(
                **effective_limits({**DEFAULT_TRADING_CONTROLS, **preset["controls"]}).snapshot()
            ),
        )
        for key, preset in RISK_PRESETS.items()
    ]


@router.put("/trading", response_model=TradingControls)
async def update_trading_controls(
    controls: TradingControls,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> TradingControls:
    """Save every control except the desks' own, which are changed on Settings > Desks & Trading.

    This form sends the whole row back, so a page left open from before a desk
    was set to Paper only would quietly undo it. A control it does not mention
    keeps its stored value; one it changes is refused.
    """
    row = await session.get(ApplicationSetting, TRADING_KEY)
    stored = _as_saved(dict(row.value)) if row else dict(DEFAULT_TRADING_CONTROLS)
    sent = controls.model_dump()
    changed = [key for key in DESK_OWNED if key in controls.model_fields_set and sent[key] != stored[key]]
    if changed:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Desk mode, broker, account and approval are changed on Settings > Desks & Trading. "
            "This page is older than the last change there; reload it and save again.",
        )
    controls = controls.model_copy(update={key: stored[key] for key in DESK_OWNED})
    return await _persist_controls(session, controls, user)


def _as_saved(stored: dict) -> dict:
    """The stored controls, with every field they predate filled in as its default.

    A row saved before a control existed does not mention it, and the value in
    force was that control's default. Comparing the bare row against a full new
    payload reported every such control as changed on the next save -- two or
    three "changes" for one edit, which is exactly what section D of the daily
    review is there to flag. Filling the default in records what was true.
    """
    filled = dict(stored)
    for name, field in TradingControls.model_fields.items():
        if name not in filled and not field.is_required():
            filled[name] = field.get_default(call_default_factory=True)
    return filled


# Controls a desk's card owns (app.api.routes.desks).
DESK_OWNED = (
    "intraday_desk_enabled",
    "swing_desk_enabled",
    "intraday_desk_trades",
    "swing_desk_trades",
    "live_broker",
    "portfolio_live_broker",
    "intraday_upstox_account",
    "swing_upstox_account",
    "execution_approval_mode",
)


async def _desk_books(values: dict) -> tuple[tuple[str, str | None], tuple[str, str | None]]:
    """(broker, Upstox account) of the intraday desk and of the swing desk."""
    from app.services import upstox_accounts

    pinned = upstox_accounts.pinned_routes(values, await upstox_accounts.active_account())
    return tuple(
        (pinned[broker], pinned[account] if pinned[broker] == "UPSTOX" else None)
        for broker, account in (
            ("live_broker", "intraday_upstox_account"),
            ("portfolio_live_broker", "swing_upstox_account"),
        )
    )


def desk_routes(values: dict) -> tuple[str, str]:
    """(intraday broker, portfolio broker) that these controls send orders to."""
    live = str(values.get("live_broker") or "NONE").upper()
    portfolio = str(values.get("portfolio_live_broker") or "SAME").upper()
    return live, live if portfolio == "SAME" else portfolio


async def broker_change_refusal(session, previous: dict, payload: dict, now=None) -> str | None:  # noqa: ANN001
    """Why a change of where a desk's orders go must wait, or None.

    A desk's exits and protective stops go to that desk's broker, so moving it
    while a position is open, an order is unresolved or live submission is armed
    would send the exit to an account that does not hold the position. The same
    rule as switching Upstox accounts: closed 8:15 AM to 3:40 PM on a trading
    day. Moving a desk to NONE is always allowed: it is the stop lever.
    """
    keys = ("live_broker", "portfolio_live_broker", "intraday_upstox_account", "swing_upstox_account")
    if all(str(previous.get(key) or "") == str(payload.get(key) or "") for key in keys):
        return None
    from app.services.upstox_accounts import UpstoxAccountError

    try:
        before, after = await _desk_books(previous), await _desk_books(payload)
    except UpstoxAccountError as exc:
        return f"Broker routing cannot change now. {exc}"
    moved = [new[0] for old, new in zip(before, after, strict=True) if old != new]
    if not moved or all(broker == "NONE" for broker in moved):
        return None
    from app.core.config import get_settings
    from app.services.upstox_accounts import switch_refusal

    reason = await switch_refusal(session, get_settings(), now)
    return f"Broker routing cannot change now. {reason}" if reason else None


async def _persist_controls(session: DbSession, controls: TradingControls, user: User) -> TradingControls:
    """Save, version and audit one settings change. The one write path.

    Applying a preset goes through here too, so a preset is validated, recorded
    and audited exactly as a hand edit is. A second path that skipped any of
    that would be a way to change risk limits without leaving a trace.
    """
    contradiction = ranking_built_too_late(controls)
    if contradiction:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, contradiction)

    setting = await session.get(ApplicationSetting, TRADING_KEY)
    previous = _as_saved(dict(setting.value)) if setting else dict(DEFAULT_TRADING_CONTROLS)
    payload = controls.model_dump()
    refusal = await broker_change_refusal(session, previous, payload)
    if refusal:
        raise HTTPException(status.HTTP_409_CONFLICT, refusal)
    summary = summarise(previous, payload)

    if setting is None:
        setting = ApplicationSetting(key=TRADING_KEY, value=payload, updated_by_user_id=user.id)
        session.add(setting)
    else:
        setting.value = payload
        setting.updated_by_user_id = user.id

    await record_revision(session, TRADING_KEY, payload, summary, changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.trading_updated",
            metadata_json={
                "changed_keys": summary.changed_keys,
                # Recorded whether or not the UI asked for confirmation: the
                # audit record is what somebody reads afterwards, and it should
                # not depend on a client having behaved.
                "risk_increased": summary.risk_increased,
                "effective": effective_limits(controls).snapshot(),
            },
        )
    )
    await session.commit()
    return controls


class SettingSpecResponse(BaseModel):
    """One control, described well enough for a form to be generated from it."""

    key: str
    group: str
    group_label: str
    label: str
    help: str
    unit: str
    kind: str
    choices: list[str]
    is_ceiling: bool
    effect: str
    effect_label: str
    value: object
    minimum: float | None
    maximum: float | None
    exclusive_minimum: float | None
    exclusive_maximum: float | None
    last_changed_at: str | None


class SettingsCatalogResponse(BaseModel):
    group_order: list[str]
    group_labels: dict[str, str]
    settings: list[SettingSpecResponse]
    effective: EffectiveLimitsResponse


@router.get("/trading/catalog", response_model=SettingsCatalogResponse)
async def trading_catalog(_: CurrentUser, session: DbSession) -> SettingsCatalogResponse:
    """Everything a settings form needs, so none of it is hard-coded in the UI.

    Bounds come from the schema rather than from the catalogue, so a form can
    never offer a range the server will then refuse.
    """
    controls = await _get_controls(session)
    values = controls.model_dump()
    stamps = await last_changed_per_key(session, TRADING_KEY)
    return SettingsCatalogResponse(
        group_order=list(GROUP_ORDER),
        group_labels=dict(GROUP_LABELS),
        settings=[
            SettingSpecResponse(
                **spec.describe(TradingControls.model_fields, values.get(spec.key), stamps.get(spec.key))
            )
            for spec in TRADING_CONTROL_SPECS
        ],
        effective=EffectiveLimitsResponse(**effective_limits(controls).snapshot()),
    )


class SettingRevisionResponse(BaseModel):
    created_at: datetime
    changed_keys: list[str]
    risk_increased: list[str]
    changed_by_user_id: str | None


@router.get("/trading/history", response_model=list[SettingRevisionResponse])
async def trading_history(_: CurrentUser, session: DbSession) -> list[SettingRevisionResponse]:
    return [
        SettingRevisionResponse(
            created_at=revision.created_at,
            changed_keys=list(revision.changed_keys or []),
            risk_increased=list(revision.risk_increased or []),
            changed_by_user_id=str(revision.changed_by_user_id) if revision.changed_by_user_id else None,
        )
        for revision in await revision_history(session, TRADING_KEY)
    ]


class ApplyPresetRequest(BaseModel):
    preset: str
    # The operator's acknowledgement, required when the preset loosens a limit.
    # Checked server-side because a confirmation a client can skip is not one.
    confirm_risk_increase: bool = False


@router.post("/trading/presets/{preset}", response_model=TradingControls)
async def apply_preset(
    preset: str,
    request: ApplyPresetRequest,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> TradingControls:
    """Apply a named risk profile, through the same path as any other edit.

    A preset that loosens a limit needs the same acknowledgement a hand edit
    does. Enforced here rather than in the UI: a confirmation that lives only in
    a client is a confirmation that can be skipped by calling the API.
    """
    if preset not in RISK_PRESETS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown preset {preset!r}; expected one of {sorted(RISK_PRESETS)}",
        )
    current = await _get_controls(session)
    candidate = TradingControls.model_validate({**current.model_dump(), **RISK_PRESETS[preset]["controls"]})
    summary = summarise(current.model_dump(), candidate.model_dump())
    if summary.risk_increased and not request.confirm_risk_increase:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This preset raises a risk limit: "
                + "; ".join(summary.risk_increased)
                + ". Re-send with confirm_risk_increase to apply it."
            ),
        )
    return await _persist_controls(session, candidate, user)


# --- indicator periods ----------------------------------------------------


class IndicatorCatalogResponse(BaseModel):
    settings: list[SettingSpecResponse]
    source: str


@router.get("/indicators", response_model=IndicatorSettings)
async def get_indicator_settings(_: CurrentUser, session: DbSession, settings: AppSettings) -> IndicatorSettings:
    return await load_indicators(session, settings)


@router.get("/indicators/catalog", response_model=IndicatorCatalogResponse)
async def indicator_catalog(_: CurrentUser, session: DbSession, settings: AppSettings) -> IndicatorCatalogResponse:
    """The periods, described, plus where the current values came from.

    ``source`` is worth showing: until somebody saves these through the UI the
    deployment is still running on its ``.env``, and an operator who does not
    know that will wonder why editing the file used to work and now does not.
    """
    stored = await session.get(ApplicationSetting, INDICATOR_KEY)
    values = (await load_indicators(session, settings)).model_dump()
    stamps = await last_changed_per_key(session, INDICATOR_KEY)
    return IndicatorCatalogResponse(
        settings=[
            SettingSpecResponse(
                **spec.describe(IndicatorSettings.model_fields, values.get(spec.key), stamps.get(spec.key))
            )
            for spec in INDICATOR_SPECS
        ],
        source="DATABASE" if stored is not None else "ENVIRONMENT",
    )


@router.put("/indicators", response_model=IndicatorSettings)
async def update_indicator_settings(
    indicators: IndicatorSettings,
    session: DbSession,
    settings: AppSettings,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> IndicatorSettings:
    """Save the periods, versioned and audited like any other setting.

    The first save is the moment this deployment stops reading ``.env`` for
    these values, which the audit entry records so the change of source is not
    something somebody has to infer later.
    """
    stored = await session.get(ApplicationSetting, INDICATOR_KEY)
    # Captured before the row is created, because after that the object exists
    # either way and the distinction this records is gone.
    was_stored = stored is not None
    previous = (
        dict(stored.value)
        if stored is not None and isinstance(stored.value, dict)
        else from_environment(settings).model_dump()
    )
    payload = indicators.model_dump()
    summary = summarise(previous, payload)

    if stored is None:
        stored = ApplicationSetting(key=INDICATOR_KEY, value=payload, updated_by_user_id=user.id)
        session.add(stored)
    else:
        stored.value = payload
        stored.updated_by_user_id = user.id

    await record_revision(session, INDICATOR_KEY, payload, summary, changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.indicators_updated",
            metadata_json={
                "changed_keys": summary.changed_keys,
                "previous_source": "DATABASE" if was_stored else "ENVIRONMENT",
            },
        )
    )
    await session.commit()
    return indicators


# --- telegram notifications -----------------------------------------------


class NotificationToggle(BaseModel):
    key: str
    label: str
    help: str
    value: bool


class NotificationCatalogResponse(BaseModel):
    """The switches, plus what cannot be switched.

    The always-sent list travels with the catalogue so the screen states it
    rather than leaving an operator to discover by muting something and waiting
    for a failure notice that was never optional.
    """

    toggles: list[NotificationToggle]
    always_sent: list[str]


@router.get("/notifications", response_model=NotificationCatalogResponse)
async def notification_catalog(_: CurrentUser, session: DbSession) -> NotificationCatalogResponse:
    current = (await load_notifications(session)).model_dump()
    return NotificationCatalogResponse(
        toggles=[
            NotificationToggle(key=key, label=label, help=help_text, value=bool(current.get(key, True)))
            for key, (label, help_text) in NOTIFICATION_DESCRIPTIONS.items()
        ],
        always_sent=list(ALWAYS_SENT),
    )


@router.put("/notifications", response_model=NotificationSettings)
async def update_notifications(
    preferences: NotificationSettings,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> NotificationSettings:
    """Save which optional messages to send, versioned and audited.

    Audited like any other setting because "why did I stop being told about
    that" is a question worth being able to answer from the record.
    """
    stored = await session.get(ApplicationSetting, NOTIFICATION_KEY)
    previous = dict(stored.value) if stored is not None and isinstance(stored.value, dict) else DEFAULTS.model_dump()
    payload = preferences.model_dump()
    summary = summarise(previous, payload)

    if stored is None:
        stored = ApplicationSetting(key=NOTIFICATION_KEY, value=payload, updated_by_user_id=user.id)
        session.add(stored)
    else:
        stored.value = payload
        stored.updated_by_user_id = user.id

    await record_revision(session, NOTIFICATION_KEY, payload, summary, changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type="settings.notifications_updated",
            metadata_json={"changed_keys": summary.changed_keys},
        )
    )
    await session.commit()
    return preferences


class StrategyDefinitionResponse(BaseModel):
    identifier: str
    name: str
    prerequisites: list[str]


@router.get("/strategies/definitions", response_model=list[StrategyDefinitionResponse])
async def strategy_definitions(_: CurrentUser) -> list[StrategyDefinitionResponse]:
    return [
        StrategyDefinitionResponse(identifier=item.identifier, name=item.name, prerequisites=list(item.prerequisites))
        for item in StrategyRegistry.metadata()
    ]


@router.get("/strategies", response_model=list[StrategyConfiguration])
async def get_strategies(_: CurrentUser, session: DbSession) -> list[StrategyConfiguration]:
    setting = await session.get(ApplicationSetting, STRATEGIES_KEY)
    return [StrategyConfiguration.model_validate(item) for item in (setting.value if setting else DEFAULT_STRATEGIES)]


@router.put("/strategies", response_model=list[StrategyConfiguration])
async def update_strategies(
    strategies: list[StrategyConfiguration], session: DbSession, user: User = Depends(require_roles(UserRole.ADMIN))
) -> list[StrategyConfiguration]:
    if not strategies or len({item.id for item in strategies}) != len(strategies):
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Keep one or more uniquely identified strategies"
        )
    supported = {definition.identifier for definition in StrategyRegistry.metadata()}
    unsupported = sorted({item.strategy_type for item in strategies} - supported)
    if unsupported:
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported strategy type: {', '.join(unsupported)}",
        )
    previous = await _stored_strategies(session)
    # Whether a strategy runs, and whether it sends real orders, is changed by
    # one path only: PUT /strategies/{id}/mode, which asks before going live.
    # This save keeps both as they were for every strategy that exists, so an
    # edit to a score or an exit rule can never turn a strategy live as a side
    # effect. A new strategy always starts switched off and on paper -- the
    # screen's Add button used to copy the first strategy, live flag and all.
    guarded: list[StrategyConfiguration] = []
    for item in strategies:
        old = previous.get(item.id)
        if old is None:
            guarded.append(item.model_copy(update={"enabled": False, "live_orders": False}))
        else:
            guarded.append(item.model_copy(update={"enabled": old.enabled, "live_orders": old.live_orders}))
    return await _persist_strategies(session, guarded, previous, user, "settings.strategies_updated", {})


async def _stored_strategies(session: DbSession) -> dict[str, StrategyConfiguration]:
    setting = await session.get(ApplicationSetting, STRATEGIES_KEY)
    return {
        item.id: item
        for item in [
            StrategyConfiguration.model_validate(value) for value in (setting.value if setting else DEFAULT_STRATEGIES)
        ]
    }


async def _persist_strategies(
    session: DbSession,
    strategies: list[StrategyConfiguration],
    previous: dict[str, StrategyConfiguration],
    user: User,
    event_type: str,
    extra: dict,
) -> list[StrategyConfiguration]:
    """Version, save, revision and audit a strategy list. The one write path for strategies."""
    normalized: list[StrategyConfiguration] = []
    for item in strategies:
        old = previous.get(item.id)
        new_payload = item.model_dump(exclude={"version"})
        old_payload = old.model_dump(exclude={"version"}) if old else None
        version = old.version + 1 if old and new_payload != old_payload else old.version if old else 1
        normalized.append(item.model_copy(update={"version": version}))
    value = [item.model_dump() for item in normalized]
    # Versioned the same way the trading controls are. Without this the only
    # record of a strategy change was the version counter going up, which says
    # that something moved and never what.
    summary = summarise_strategies([item.model_dump() for item in previous.values()], value)
    setting = await session.get(ApplicationSetting, STRATEGIES_KEY)
    if setting is None:
        session.add(ApplicationSetting(key=STRATEGIES_KEY, value=value, updated_by_user_id=user.id))
    else:
        setting.value, setting.updated_by_user_id = value, user.id
    await record_revision(session, STRATEGIES_KEY, value, summary, changed_by_user_id=user.id)
    session.add(
        AuditLog(
            user_id=user.id,
            event_type=event_type,
            metadata_json={
                "count": len(strategies),
                "changed_keys": summary.changed_keys,
                "risk_increased": summary.risk_increased,
                **extra,
            },
        )
    )
    await session.commit()
    return normalized


STRATEGY_MODES = ("OFF", "PAPER", "LIVE")


class StrategyModeRequest(BaseModel):
    mode: str
    # Required, and true, to make a strategy live. The screen sets it only after
    # its own confirmation step; a request without it is refused, so a stray
    # call cannot start sending real orders.
    confirm_live: bool = False
    reason: str | None = Field(default=None, max_length=300)


def strategy_mode(item: StrategyConfiguration) -> str:
    """OFF, PAPER or LIVE, from the two stored flags."""
    if not item.enabled:
        return "OFF"
    return "LIVE" if item.live_orders else "PAPER"


@router.put("/strategies/{strategy_id}/mode", response_model=list[StrategyConfiguration])
async def set_strategy_mode(
    strategy_id: str,
    request: StrategyModeRequest,
    session: DbSession,
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> list[StrategyConfiguration]:
    """Switch one intraday strategy Off, to Paper, or Live -- and nothing else.

    Off: evaluates nothing. Paper: signals and paper fills only; its fills are
    kept out of the live daily ceilings. Live: real orders, through every live
    gate as before. Going live needs ``confirm_live``. One strategy, one change,
    recorded with the reason given.
    """
    from fastapi import HTTPException, status

    mode = (request.mode or "").strip().upper()
    if mode not in STRATEGY_MODES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Mode must be one of {', '.join(STRATEGY_MODES)}.")
    if mode == "LIVE" and not request.confirm_live:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Going live sends real orders with real money. Confirm to continue.",
        )
    previous = await _stored_strategies(session)
    current = previous.get(strategy_id)
    if current is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No strategy with that id.")
    if mode == "LIVE" and current.paper_only_entry:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "This strategy sells the moment the first 5-minute low breaks, which only the paper engine can do. "
            "Change its entry to the 1-minute close before going live.",
        )
    before = strategy_mode(current)
    updated = current.model_copy(update={"enabled": mode != "OFF", "live_orders": mode == "LIVE"})
    if mode == "LIVE" and before != "LIVE":
        # Made live by hand: the demotion rule judges it from today.
        from app.services import demotion_rule
        from app.services.trade_counter import current_session_date

        await demotion_rule.restart_count(session, current.strategy_type, current_session_date())
    strategies = [updated if item.id == strategy_id else item for item in previous.values()]
    return await _persist_strategies(
        session,
        strategies,
        previous,
        user,
        "settings.strategy_mode_changed",
        {"strategy_id": strategy_id, "from": before, "to": mode, "reason": request.reason},
    )


@router.get("/strategies/demotion")
async def strategy_demotion_status(_: CurrentUser, session: DbSession) -> dict:
    """The demotion rule's last verdict on each live strategy, and the rule itself."""
    from app.services import demotion_rule as dr

    value = await dr.state(session)
    return {
        "rule": {
            "fuse_trades": dr.FUSE_TRADES,
            "fuse_r": dr.FUSE_R,
            "test_from": dr.TEST_FROM,
            "expected_r": dr.EXPECTED_R,
            "rule_start": dr.RULE_START.isoformat(),
        },
        "since": value.get("since", {}),
        "last": value.get("last", {}),
    }


# The feed-quality block writes its own evaluation row so that a candle nobody
# scored still leaves a record of why. It is not a strategy: its status is the
# literal "REJECTED" at the one place it is constructed, so it can only ever
# report 0% and it is not something an operator can tune. Shown beside the
# strategies it looked like a fifth one that never fired.
QUALITY_GATE_ID = "data-quality"

# Sessions of scanning behind each card. Trading days, not calendar days, since
# the rows are keyed by session_date: a Monday morning shows Friday beside it
# rather than an empty weekend.
METRIC_SESSIONS = 5


@router.get("/strategies/metrics", response_model=list[StrategyMetric])
async def strategy_metrics(_: CurrentUser, session: DbSession) -> list[StrategyMetric]:
    """Acceptance per strategy over the last few sessions of scanning.

    This used to read the most recent 1000 evaluation rows and group them. The
    window was therefore 1000 rows **in total**, shared by every writer: with
    four strategies and the quality gate each card saw about 200 rows, which is
    a few minutes of scanning rather than a day.

    Two consequences, and the screen showed both at once. Opened outside market
    hours the newest rows are the last ones written -- after the entry cutoff,
    where the trade window refuses everything -- so every card read 0% with
    certainty rather than as a measurement. And an accepted signal is rare on
    purpose, a handful a day against thousands of evaluations, so even a
    correctly scoped window reports a fraction of a percent.

    So the counts are aggregated in the database over whole sessions, and each
    card carries the window it covers. A card that cannot say what it measured
    cannot be read: the same "0%" meant a healthy scanner at three in the
    morning and a broken one at eleven.
    """
    recent = (
        await session.scalars(
            select(ScannerEvaluation.session_date)
            .distinct()
            .order_by(ScannerEvaluation.session_date.desc())
            .limit(METRIC_SESSIONS)
        )
    ).all()
    if not recent:
        return []
    days = sorted(recent)

    # Grouped by session as well as status, so each card can report the
    # sessions **it** has rows for. Counting distinct dates across every
    # strategy would let a card claim a session it never evaluated in -- a
    # strategy added on Thursday would say "5 sessions" beside one that had
    # been running all week.
    rows = (
        await session.execute(
            select(
                ScannerEvaluation.strategy_id,
                ScannerEvaluation.strategy_name,
                ScannerEvaluation.strategy_version,
                ScannerEvaluation.session_date,
                ScannerEvaluation.status,
                func.count().label("total"),
            )
            .where(
                ScannerEvaluation.session_date >= days[0],
                ScannerEvaluation.strategy_id != QUALITY_GATE_ID,
            )
            .group_by(
                ScannerEvaluation.strategy_id,
                ScannerEvaluation.strategy_name,
                ScannerEvaluation.strategy_version,
                ScannerEvaluation.session_date,
                ScannerEvaluation.status,
            )
        )
    ).all()

    metrics: dict[tuple[str, str, int], dict[str, int]] = {}
    seen: dict[tuple[str, str, int], set[date]] = {}
    for strategy_id, strategy_name, strategy_version, day, state, total in rows:
        key = (strategy_id, strategy_name, strategy_version)
        values = metrics.setdefault(key, {"evaluations": 0, "accepted": 0, "rejected": 0, "watching": 0})
        seen.setdefault(key, set()).add(day)
        values["evaluations"] += total
        if state == "ACCEPTED":
            values["accepted"] += total
        elif state == "REJECTED":
            values["rejected"] += total
        else:
            values["watching"] += total

    return [
        StrategyMetric(
            strategy_id=strategy_id,
            strategy_name=strategy_name,
            strategy_version=strategy_version,
            **values,
            # Guarded because a strategy can appear with no rows at all if its
            # only evaluations were quality blocks, and dividing by zero to
            # render a card is a 500 on a settings screen.
            acceptance_rate=(
                round(values["accepted"] * 100 / values["evaluations"], 2) if values["evaluations"] else 0.0
            ),
            sessions=len(seen[(strategy_id, strategy_name, strategy_version)]),
            first_session=min(seen[(strategy_id, strategy_name, strategy_version)]),
            last_session=max(seen[(strategy_id, strategy_name, strategy_version)]),
        )
        for (strategy_id, strategy_name, strategy_version), values in metrics.items()
    ]


# --- one strategy, in full ------------------------------------------------


class EvidenceResponse(BaseModel):
    source: str
    trades: int
    wins: int
    losses: int
    win_rate_percent: Decimal | None
    net_pnl: Decimal
    gross_pnl: Decimal
    charges: Decimal
    average_r: Decimal | None
    from_date: str | None
    to_date: str | None
    out_of_sample: bool
    sufficient: bool
    shortfall: int


class VersionChangeResponse(BaseModel):
    at: str
    version: int
    changed_keys: list[str]
    risk_increased: list[str]


class RecentSignalResponse(BaseModel):
    id: UUID
    session_date: str
    instrument_token: str
    side: str
    status: str
    score: int
    entry_price: Decimal
    stop_price: Decimal
    target_price: Decimal
    created_at: str


class StrategyDetailResponse(BaseModel):
    configuration: StrategyConfiguration
    strategy_name: str
    prerequisites: list[str]
    purpose: str
    regime: str
    entry: str
    does_not: str
    required_inputs: list[str]
    exit_plan: list[str]
    limits: dict
    signals_last_30_days: int
    last_signal_on: str | None
    backtest: EvidenceResponse
    forward: EvidenceResponse
    verdict: str
    verdict_label: str
    verdict_headline: str
    verdict_caveats: list[str]
    version_history: list[VersionChangeResponse]
    recent_signals: list[RecentSignalResponse]


def _evidence(value: strategy_detail.Evidence) -> EvidenceResponse:
    return EvidenceResponse(
        source=value.source,
        trades=value.trades,
        wins=value.wins,
        losses=value.losses,
        win_rate_percent=value.win_rate_percent,
        net_pnl=value.net_pnl,
        gross_pnl=value.gross_pnl,
        charges=value.charges,
        average_r=value.average_r,
        from_date=value.from_date.isoformat() if value.from_date else None,
        to_date=value.to_date.isoformat() if value.to_date else None,
        out_of_sample=value.out_of_sample,
        sufficient=value.sufficient,
        shortfall=value.shortfall,
    )


@router.get("/strategies/{strategy_id}/detail", response_model=StrategyDetailResponse)
async def strategy_detail_page(strategy_id: str, _: CurrentUser, session: DbSession) -> StrategyDetailResponse:
    """One strategy: what it is for, how it trades, what it changed, and whether it works.

    The last part is the one that has to stay honest. It reports what the
    evidence supports and names what is missing, and its strongest available
    verdict is "promising, not proven" — there is no code path here that calls
    a strategy profitable.
    """
    setting = await session.get(ApplicationSetting, STRATEGIES_KEY)
    stored = [StrategyConfiguration.model_validate(item) for item in (setting.value if setting else DEFAULT_STRATEGIES)]
    configuration = next((item for item in stored if item.id == strategy_id), None)
    if configuration is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such strategy.")

    metadata = next(
        (item for item in StrategyRegistry.metadata() if item.identifier == configuration.strategy_type), None
    )
    controls_row = await session.get(ApplicationSetting, TRADING_KEY)
    controls = TradingControls.model_validate(controls_row.value if controls_row else DEFAULT_TRADING_CONTROLS)
    profile = strategy_detail.profile_for(configuration.strategy_type)
    version_tag = f"{configuration.strategy_type}@{configuration.version}"

    backtest = await strategy_detail.backtest_evidence(session, configuration.strategy_type)
    forward = await strategy_detail.forward_evidence(session, version_tag)
    assessment = strategy_detail.assess(backtest, forward)
    signals_30, last_signal = await strategy_detail.signal_activity(session, version_tag)

    return StrategyDetailResponse(
        configuration=configuration,
        strategy_name=metadata.name if metadata else configuration.strategy_type,
        prerequisites=list(metadata.prerequisites) if metadata else [],
        purpose=profile.purpose,
        regime=profile.regime,
        entry=profile.entry,
        does_not=profile.does_not,
        required_inputs=configuration.effective_required_inputs(),
        exit_plan=strategy_detail.describe_exit(
            configuration.exit_rules,
            minimum_rr=configuration.minimum_rr,
            account_atr=controls.stop_atr_multiple,
            account_percent=controls.min_stop_distance_percent,
        ),
        limits=strategy_detail.configured_limits(configuration),
        signals_last_30_days=signals_30,
        last_signal_on=last_signal.isoformat() if last_signal else None,
        backtest=_evidence(backtest),
        forward=_evidence(forward),
        verdict=assessment.verdict,
        verdict_label=strategy_detail.VERDICT_LABELS[assessment.verdict],
        verdict_headline=assessment.headline,
        verdict_caveats=assessment.caveats,
        version_history=[
            VersionChangeResponse(
                at=change.at.isoformat(),
                version=change.version,
                changed_keys=change.changed_keys,
                risk_increased=change.risk_increased,
            )
            for change in await strategy_detail.version_history(session, STRATEGIES_KEY, strategy_id)
        ],
        recent_signals=[
            RecentSignalResponse(
                id=row.id,
                session_date=row.session_date.isoformat(),
                instrument_token=row.instrument_token,
                side=row.side,
                status=row.status,
                score=row.score,
                entry_price=row.entry_price,
                stop_price=row.stop_price,
                target_price=row.target_price,
                created_at=row.created_at.isoformat(),
            )
            for row in await strategy_detail.recent_signals(session, version_tag)
        ],
    )
