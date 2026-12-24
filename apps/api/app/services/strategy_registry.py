"""Versioned, deterministic strategy definitions and persisted configurations."""

from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApplicationSetting
from app.services.desks import INTRADAY_DESK, MODE_LIVE, MODE_PAPER, desk_mode
from app.services.exit_rules import ExitRules
from app.services.extra_strategies import (
    CPR_BREAKOUT_VERSION,
    EMA_MOMENTUM_VERSION,
    GAP_FADE_5M_VERSION,
    GAP_FADE_VWAP_VERSION,
    RESULTS_ORB_VERSION,
    RS_PULLBACK_VERSION,
    SIP_MOMENTUM_VERSION,
    VWAP_PULLBACK_VERSION,
    evaluate_cpr_breakout,
    evaluate_ema_momentum,
    evaluate_gap_fade_5m,
    evaluate_gap_fade_vwap,
    evaluate_results_orb,
    evaluate_rs_pullback,
    evaluate_sip_momentum,
    evaluate_vwap_pullback,
)
from app.services.market_calculations import CompletedCandle
from app.services.paper_strategy import (
    AWAITING,
    SIGNALLED,
    STRATEGY_VERSION,
    StrategyDecision,
    evaluate_orb_retest,
)
from app.services.signal_inputs import DEFAULT_REQUIRED_INPUTS, normalise_required

STRATEGIES_KEY = "paper_strategies"


@dataclass(frozen=True)
class StrategyMetadata:
    identifier: str
    name: str
    implementation_version: str
    prerequisites: tuple[str, ...]


class StrategyDefinition(Protocol):
    metadata: StrategyMetadata

    def evaluate(
        self,
        candle: CompletedCandle,
        indicators: dict,
        benchmark: dict,
        controls: dict,
        configuration: "StrategyConfiguration",
        prior_state: str,
    ) -> StrategyDecision: ...


class StrategyConfiguration(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    name: str = Field(min_length=3, max_length=80)
    enabled: bool = True
    # False makes an enabled strategy paper-only: its signals are recorded,
    # paper traded and alerted, but never offered to the broker, and its paper
    # fills are kept out of the daily ceilings the live strategies are held to.
    # Defaults to True so every configuration stored before this field existed
    # keeps trading exactly as it did.
    live_orders: bool = True
    strategy_type: str = STRATEGY_VERSION
    version: int = Field(default=1, ge=1)
    universe: list[str] = Field(default_factory=list, max_length=200)
    allowed_sides: list[str] = Field(default_factory=lambda: ["LONG", "SHORT"])
    allowed_sessions: list[str] = Field(default_factory=lambda: ["REGULAR"])
    max_trades_per_day: int = Field(default=2, ge=1, le=20)
    max_trades_per_side: int | None = Field(default=None, ge=1, le=20)
    cooldown_minutes: int = Field(default=0, ge=0, le=240)
    risk_per_trade_percent: float | None = Field(default=None, gt=0, le=5)
    # Keep this aligned with settings.DEFAULT_TRADING_CONTROLS["minimum_score"]; a strategy
    # may still override it upward/downward through effective_controls().
    minimum_score: int = Field(default=80, ge=0, le=100)
    minimum_rr: float = Field(default=1.5, ge=1, le=10)
    volume_multiplier: float = Field(default=1.3, ge=0.5, le=10)
    retest_tolerance_percent: float = Field(default=0.15, ge=0.05, le=1)
    minimum_ema_spread_percent: float = Field(default=0.05, ge=0, le=5)
    # Minimum |relative strength vs NIFTY| for the RS Pullback strategy; blank uses its built-in default.
    rs_threshold_percent: float | None = Field(default=None, ge=0, le=10)
    # Stocks-in-Play momentum only; blank uses its built-in defaults (2.5x the
    # usual volume for the morning so far, a 1% move from yesterday's close, a
    # stop half a daily ATR from entry).
    sip_min_session_rvol: float | None = Field(default=None, ge=1, le=20)
    sip_min_move_percent: float | None = Field(default=None, ge=0.1, le=10)
    sip_stop_daily_atr: float | None = Field(default=None, ge=0.1, le=3)
    # Optional strategy-specific share-price band (e.g., Rs 50 floor for paper
    # strategies decoupled from the live account's Rs 2,000 capital cap).
    min_share_price: float | None = Field(default=None, ge=0, le=1_000_000)
    max_share_price: float | None = Field(default=None, ge=0, le=1_000_000)
    # Rupee ceiling on one position (entry price x quantity). It only ever
    # lowers the quantity; blank leaves the account's exposure ceiling alone.
    max_position_value: float | None = Field(default=None, ge=1_000, le=100_000_000)
    # Gap-Up Fade 5-minute only: trade just the N qualifying shares with the
    # strongest first 5-minute relative volume. Blank takes signals as they come.
    top_by_opening_volume: int | None = Field(default=None, ge=1, le=50)
    # Gap-Up Fade 5-minute only. CANDLE_CLOSE waits for a 1-minute close below
    # the first 5-minute low. LOW_BREAK sells the moment that low trades, as a
    # resting sell-stop would: PAPER ONLY, because the live path places no
    # stop-entry order (``paper_only_entry``).
    entry_trigger: Literal["CANDLE_CLOSE", "LOW_BREAK"] = "CANDLE_CLOSE"
    # Gap-Up Fade 5-minute only: leave alone a share whose first candle came
    # within 1% of a 5%, 10% or 20% price band.
    skip_near_price_band: bool = True
    # Indicator inputs this strategy depends on. A required input that is
    # missing blocks the signal outright rather than scoring it lower: a
    # breakout-retest without volume confirmation is not a weaker version of
    # that strategy, it is a different one nobody tested. Empty means "use the
    # built-in default for this strategy type", which is how an existing stored
    # configuration keeps working without being rewritten.
    required_inputs: list[str] = Field(default_factory=list, max_length=10)
    # How a trade is left: stop placement, target placement, whether the stop
    # follows price, and whether the position is closed on the clock. Every
    # default reproduces the behaviour that was hard-coded before this field
    # existed, so a stored strategy keeps trading the way it was measured.
    exit_rules: ExitRules = Field(default_factory=ExitRules)

    @field_validator("required_inputs")
    @classmethod
    def validate_required_inputs(cls, values: list[str]) -> list[str]:
        return normalise_required(values)

    @field_validator("universe")
    @classmethod
    def normalize_universe(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(value.strip() for value in values if value.strip()))

    @field_validator("allowed_sides")
    @classmethod
    def validate_sides(cls, values: list[str]) -> list[str]:
        normalized = list(dict.fromkeys(value.strip().upper() for value in values if value.strip()))
        unsupported = set(normalized) - {"LONG", "SHORT"}
        if unsupported:
            raise ValueError(f"Unsupported sides: {', '.join(sorted(unsupported))}")
        return normalized

    @field_validator("allowed_sessions")
    @classmethod
    def validate_sessions(cls, values: list[str]) -> list[str]:
        normalized = list(dict.fromkeys(value.strip().upper() for value in values if value.strip()))
        unsupported = set(normalized) - {"REGULAR"}
        if unsupported:
            raise ValueError("Only REGULAR market session is supported")
        return normalized

    def effective_required_inputs(self) -> list[str]:
        """What this strategy insists on, chosen or inherited.

        Falling back to the built-in default rather than to "nothing required"
        matters: an empty list would mean every stored configuration written
        before this field existed silently reverts to scoring absent data,
        which is the behaviour being fixed.
        """
        if self.required_inputs:
            return list(self.required_inputs)
        return list(DEFAULT_REQUIRED_INPUTS.get(self.strategy_type, []))

    def effective_controls(self, base: dict) -> dict:
        values = {
            **base,
            "required_inputs": self.effective_required_inputs(),
            # Carried in the controls so that the strategy functions keep taking
            # one dict, and so the rules land in the signal's snapshot and travel
            # with the trade rather than being looked up again at exit time.
            "exit_rules": self.exit_rules.model_dump(),
            "minimum_score": self.minimum_score,
            "minimum_rr": self.minimum_rr,
            "volume_multiplier": self.volume_multiplier,
            "retest_tolerance_percent": self.retest_tolerance_percent,
            "minimum_ema_spread_percent": self.minimum_ema_spread_percent,
        }
        if self.risk_per_trade_percent is not None:
            values["risk_per_trade_percent"] = self.risk_per_trade_percent
        if self.rs_threshold_percent is not None:
            values["rs_threshold_percent"] = self.rs_threshold_percent
        for key in (
            "sip_min_session_rvol",
            "sip_min_move_percent",
            "sip_stop_daily_atr",
            "max_position_value",
            "top_by_opening_volume",
        ):
            if getattr(self, key) is not None:
                values[key] = getattr(self, key)
        if self.strategy_type == GAP_FADE_5M_VERSION:
            values["entry_trigger"] = self.entry_trigger
            values["skip_near_price_band"] = self.skip_near_price_band
        # A per-strategy stop override replaces the account control for this
        # strategy only; left blank, the account control still reaches it.
        if self.exit_rules.stop_atr_multiple is not None:
            values["stop_atr_multiple"] = self.exit_rules.stop_atr_multiple
        if self.exit_rules.min_stop_distance_percent is not None:
            values["min_stop_distance_percent"] = self.exit_rules.min_stop_distance_percent
        return values

    def snapshot(self, base_controls: dict) -> dict:
        return {"configuration": self.model_dump(), "effective_controls": self.effective_controls(base_controls)}

    @property
    def paper_only_entry(self) -> bool:
        """Whether this configuration enters in a way only the paper engine can."""
        return self.strategy_type == GAP_FADE_5M_VERSION and self.entry_trigger == "LOW_BREAK"

    def allows_instrument(self, instrument_token: str) -> bool:
        return not self.universe or instrument_token in self.universe

    def allows_regular_session(self) -> bool:
        return "REGULAR" in self.allowed_sessions


class OrbRetestDefinition:
    metadata = StrategyMetadata(
        identifier=STRATEGY_VERSION,
        name="Opening Range Breakout Retest",
        implementation_version=STRATEGY_VERSION,
        prerequisites=("completed candle", "opening range", "VWAP", "EMA", "volume", "market regime"),
    )

    def evaluate(self, candle, indicators, benchmark, controls, configuration, prior_state) -> StrategyDecision:
        return _direction_gated(
            evaluate_orb_retest(candle, indicators, benchmark, controls, prior_state), configuration
        )


class VwapPullbackDefinition:
    metadata = StrategyMetadata(
        identifier=VWAP_PULLBACK_VERSION,
        name="VWAP Pullback",
        implementation_version=VWAP_PULLBACK_VERSION,
        prerequisites=("completed candle", "VWAP", "EMA", "ATR", "volume", "market regime"),
    )

    def evaluate(self, candle, indicators, benchmark, controls, configuration, prior_state) -> StrategyDecision:
        return _direction_gated(
            evaluate_vwap_pullback(candle, indicators, benchmark, controls, prior_state), configuration
        )


class EmaMomentumDefinition:
    metadata = StrategyMetadata(
        identifier=EMA_MOMENTUM_VERSION,
        name="EMA Momentum",
        implementation_version=EMA_MOMENTUM_VERSION,
        prerequisites=("completed candle", "opening range", "VWAP", "EMA", "ATR", "volume"),
    )

    def evaluate(self, candle, indicators, benchmark, controls, configuration, prior_state) -> StrategyDecision:
        return _direction_gated(
            evaluate_ema_momentum(candle, indicators, benchmark, controls, prior_state), configuration
        )


class RsPullbackDefinition:
    metadata = StrategyMetadata(
        identifier=RS_PULLBACK_VERSION,
        name="Relative-Strength Pullback",
        implementation_version=RS_PULLBACK_VERSION,
        prerequisites=("completed candle", "EMA", "ATR", "relative strength", "market regime"),
    )

    def evaluate(self, candle, indicators, benchmark, controls, configuration, prior_state) -> StrategyDecision:
        return _direction_gated(
            evaluate_rs_pullback(candle, indicators, benchmark, controls, prior_state), configuration
        )


class CprBreakoutDefinition:
    metadata = StrategyMetadata(
        identifier=CPR_BREAKOUT_VERSION,
        name="CPR First-Hour Breakout",
        implementation_version=CPR_BREAKOUT_VERSION,
        prerequisites=("completed candle", "two prior daily candles", "first hour range"),
    )

    def evaluate(self, candle, indicators, benchmark, controls, configuration, prior_state) -> StrategyDecision:
        return _direction_gated(
            evaluate_cpr_breakout(candle, indicators, benchmark, controls, prior_state), configuration
        )


class SipMomentumDefinition:
    metadata = StrategyMetadata(
        identifier=SIP_MOMENTUM_VERSION,
        name="Stocks-in-Play Momentum",
        implementation_version=SIP_MOMENTUM_VERSION,
        prerequisites=("completed candle", "time-of-day volume baseline", "daily candles", "VWAP"),
    )

    def evaluate(self, candle, indicators, benchmark, controls, configuration, prior_state) -> StrategyDecision:
        return _direction_gated(
            evaluate_sip_momentum(candle, indicators, benchmark, controls, prior_state), configuration
        )


class ResultsOrbDefinition:
    metadata = StrategyMetadata(
        identifier=RESULTS_ORB_VERSION,
        name="Results-day Opening Range Breakout",
        implementation_version=RESULTS_ORB_VERSION,
        prerequisites=("completed candle", "results calendar", "9:15-9:30 range"),
    )

    def evaluate(self, candle, indicators, benchmark, controls, configuration, prior_state) -> StrategyDecision:
        return _direction_gated(
            evaluate_results_orb(candle, indicators, benchmark, controls, prior_state), configuration
        )


class GapFadeVwapDefinition:
    metadata = StrategyMetadata(
        identifier=GAP_FADE_VWAP_VERSION,
        name="Gap-Up Fade VWAP",
        implementation_version=GAP_FADE_VWAP_VERSION,
        prerequisites=("completed candle", "prior daily close", "15m opening RVOL", "VWAP", "session high"),
    )

    def evaluate(self, candle, indicators, benchmark, controls, configuration, prior_state) -> StrategyDecision:
        return _direction_gated(
            evaluate_gap_fade_vwap(candle, indicators, benchmark, controls, prior_state), configuration
        )


class GapFadeFiveMinuteDefinition:
    metadata = StrategyMetadata(
        identifier=GAP_FADE_5M_VERSION,
        name="Gap-Up Fade 5-minute low",
        implementation_version=GAP_FADE_5M_VERSION,
        prerequisites=("completed candle", "prior daily close", "first 5-minute candle and its relative volume"),
    )

    def evaluate(self, candle, indicators, benchmark, controls, configuration, prior_state) -> StrategyDecision:
        return _direction_gated(
            evaluate_gap_fade_5m(candle, indicators, benchmark, controls, prior_state), configuration
        )


def _direction_gated(decision: StrategyDecision, configuration: "StrategyConfiguration") -> StrategyDecision:
    if decision.side and decision.side not in configuration.allowed_sides:
        return StrategyDecision(next_state=AWAITING, reason=f"{decision.side.title()} signals are disabled")
    return decision


DEFAULT_STRATEGIES = [StrategyConfiguration(id="orb-retest-default", name="ORB Retest — Default").model_dump()]


class StrategyRegistry:
    """Maps persisted strategy types to deterministic implementations."""

    _definitions: dict[str, StrategyDefinition] = {
        STRATEGY_VERSION: OrbRetestDefinition(),
        VWAP_PULLBACK_VERSION: VwapPullbackDefinition(),
        EMA_MOMENTUM_VERSION: EmaMomentumDefinition(),
        RS_PULLBACK_VERSION: RsPullbackDefinition(),
        CPR_BREAKOUT_VERSION: CprBreakoutDefinition(),
        SIP_MOMENTUM_VERSION: SipMomentumDefinition(),
        RESULTS_ORB_VERSION: ResultsOrbDefinition(),
        GAP_FADE_VWAP_VERSION: GapFadeVwapDefinition(),
        GAP_FADE_5M_VERSION: GapFadeFiveMinuteDefinition(),
    }

    @classmethod
    def definition(cls, strategy_type: str) -> StrategyDefinition:
        try:
            return cls._definitions[strategy_type]
        except KeyError as exc:
            raise ValueError(f"Unsupported strategy type: {strategy_type}") from exc

    @classmethod
    def metadata(cls) -> list[StrategyMetadata]:
        return [definition.metadata for definition in cls._definitions.values()]

    @classmethod
    async def enabled(cls, session: AsyncSession) -> list[StrategyConfiguration]:
        setting = await session.get(ApplicationSetting, STRATEGIES_KEY)
        strategies = [
            StrategyConfiguration.model_validate(item) for item in (setting.value if setting else DEFAULT_STRATEGIES)
        ]
        running = [
            # An entry the broker path cannot place never reaches it, whatever
            # the stored live flag says.
            item.model_copy(update={"live_orders": False}) if item.paper_only_entry else item
            for item in strategies
            if item.enabled and item.strategy_type in cls._definitions
        ]
        mode = await cls._desk_mode(session)
        if mode == MODE_PAPER:
            # The desk is Paper only: a strategy set to Live runs exactly as a
            # paper one does, so nothing it finds is offered to the broker.
            return [item.model_copy(update={"live_orders": False}) for item in running]
        if mode == MODE_LIVE:
            return [item for item in running if item.live_orders]
        return running

    @staticmethod
    async def _desk_mode(session: AsyncSession) -> str:
        row = await session.get(ApplicationSetting, "trading_controls")
        value = getattr(row, "value", None)
        return desk_mode(value if isinstance(value, dict) else {}, INTRADAY_DESK)

    @classmethod
    async def withdrawn_from_live(cls, session: AsyncSession, configuration_id: str | None) -> str | None:
        """Why this configuration may no longer send a live order, or None.

        Read when an operator approves, not when the question was asked: a
        strategy switched to paper or off in the minutes between must not reach
        the broker through an answer already in flight. Only positive evidence
        refuses -- a configuration this store does not hold (a swing desk line,
        a signal with no snapshot) is left to the gates that do own it.
        """
        if not configuration_id:
            return None
        setting = await session.get(ApplicationSetting, STRATEGIES_KEY)
        for item in setting.value if setting else DEFAULT_STRATEGIES:
            configuration = StrategyConfiguration.model_validate(item)
            if configuration.id != configuration_id:
                continue
            if not configuration.enabled:
                return f"Strategy {configuration.name} has been disabled since this approval was asked."
            if not configuration.live_orders:
                return f"Strategy {configuration.name} has been switched to paper since this approval was asked."
            return None
        return None

    @classmethod
    async def paper_only_types(cls, session: AsyncSession) -> tuple[str, ...]:
        """Strategy types stored with live_orders=false, enabled or not.

        Read from every stored configuration rather than only the enabled ones,
        so a paper-only strategy switched off mid-session still has its
        morning's paper fills kept out of the live ceilings.
        """
        setting = await session.get(ApplicationSetting, STRATEGIES_KEY)
        strategies = [
            StrategyConfiguration.model_validate(item) for item in (setting.value if setting else DEFAULT_STRATEGIES)
        ]
        if await cls._desk_mode(session) == MODE_PAPER:
            # Nothing is live while the desk is Paper only, so every type keeps its own paper book.
            return tuple(sorted({item.strategy_type for item in strategies}))
        paper = {item.strategy_type for item in strategies if not item.live_orders}
        # A type that also has a live configuration is never excluded: its
        # fills may be real trades, and a ceiling must not stop seeing those.
        live = {item.strategy_type for item in strategies if item.live_orders}
        return tuple(sorted(paper - live))

    @classmethod
    def evaluate(cls, configuration, candle, indicators, benchmark, controls, prior_state) -> StrategyDecision:
        if not configuration.allows_instrument(candle.instrument_token):
            return StrategyDecision(next_state=AWAITING, reason="Instrument is outside this strategy universe")
        if not configuration.allows_regular_session():
            return StrategyDecision(next_state=AWAITING, reason="Regular-session signals are disabled")
        decision = cls.definition(configuration.strategy_type).evaluate(
            candle, indicators, benchmark, controls, configuration, prior_state
        )
        return regime_filtered(decision, benchmark, controls)


def regime_filtered(decision: StrategyDecision, benchmark: dict, controls: dict) -> StrategyDecision:
    """With the regime filter on, only trade with the index: long on a rising day, short on a falling one.

    Every strategy scores market agreement, but as points among others, so a
    setup strong enough elsewhere signals against the market. On 13 November
    three longs were taken in the same minute on a falling day and all three
    were stopped. A filter is the rule a trader states, and it is the only way
    the account takes the short side of a down day rather than fighting it.

    Applied here, after the strategy has decided, so it holds for every
    strategy alike and for the backtest, which evaluates through this same
    method. NEUTRAL and INSUFFICIENT_DATA refuse as well: an index that has
    not chosen a direction has not agreed with one. The setup goes back to
    AWAITING rather than SIGNALLED, so it may form again later in the session
    once the index agrees. Off by default, so deploying this changes nothing
    until the operator turns it on.
    """
    if not controls.get("regime_filter_enabled") or decision.next_state != SIGNALLED or decision.side is None:
        return decision
    raw = benchmark.get("nifty_regime") if isinstance(benchmark, dict) else None
    regime = raw.get("regime") if isinstance(raw, dict) else None
    wanted = "BULLISH" if decision.side == "LONG" else "BEARISH"
    if regime == wanted:
        return decision
    return StrategyDecision(
        next_state=AWAITING,
        score=decision.score,
        score_breakdown=decision.score_breakdown,
        reason=f"Market regime filter: NIFTY is {regime or 'unknown'}, a {decision.side.lower()} needs {wanted}",
    )
