"""Paper scanner orchestration: state, duplicate prevention, persistence and alerts."""

import asyncio
import json
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.api.routes.events import SCANNER_EVENTS_CHANNEL
from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls
from app.core.config import Settings
from app.db.models import ApplicationSetting, PaperSignal, ScannerEvaluation, ScanUniverseEntry, TelegramAlert
from app.db.session import SessionLocal
from app.services import results_calendar, watchlist_store
from app.services.desks import INTRADAY_DESK, desk_enabled
from app.services.entry_gate import entry_gate
from app.services.extra_strategies import (
    GAP_FADE_5M_VERSION,
    GF5_ARMED,
    RESULTS_ORB_VERSION,
    SIP_CANDIDATE_STATES,
    SIP_MOMENTUM_VERSION,
)
from app.services.market_calculations import CompletedCandle
from app.services.paper_execution import PaperOrderManager
from app.services.paper_strategy import AWAITING, SIGNALLED
from app.services.risk_engine import PaperRiskEngine
from app.services.safety import emergency_stop_state, paper_tracking_enabled
from app.services.sectors import sector_of
from app.services.strategy_registry import StrategyConfiguration, StrategyRegistry
from app.services.telegram import TelegramError, TelegramNotificationService
from app.services.telegram_config import configured_settings
from app.services.trade_counter import count_filled_entries, filled_entry_instruments
from app.services.trading_symbols import resolve_script_names, resolve_symbol

STATE_TTL_SECONDS = 60 * 60 * 18


# Held here so a running entry is not garbage-collected once its caller is cancelled.
_ENTRIES_IN_FLIGHT: set[asyncio.Task] = set()


@dataclass(frozen=True)
class PaperOutcome:
    """What the paper side of a signal did, and whether live may proceed.

    ``queued`` is the paper journal's own answer: the risk was reserved and the
    paper entry order is in the queue. ``blocks_live`` is deliberately not its
    opposite. A paper engine that *refused* has decided something about the
    paper ledger, which the live engine answers for itself from live data; a
    paper engine that *raised* has established nothing, and nothing is not a
    reason to send real money.
    """

    queued: bool
    blocks_live: bool
    reason: str


class PaperScannerOrchestrator:
    """Converts qualified completed candles into auditable paper signals only."""

    def __init__(
        self,
        settings: Settings,
        redis: Redis,
        benchmark_token: str | None = None,
        *,
        settings_cache_ttl_seconds: float = 0.0,
    ) -> None:
        self._settings = settings
        self._redis = redis
        self._logger = structlog.get_logger("scanner.paper")
        self._benchmark_token = benchmark_token or settings.nifty_benchmark_token
        self._benchmark_warned = False
        self._universe: dict[str, object] = {"date": None, "tokens": frozenset()}
        self._live: dict[str, object] = {"date": None, "tokens": None}
        self._results: dict[str, object] = {"date": None, "tokens": frozenset(), "checked": None}
        self._settings_cache_ttl = max(settings_cache_ttl_seconds, 0.0)
        self._cached_controls: tuple[float, dict] | None = None
        self._cached_strategies: tuple[float, list[StrategyConfiguration]] | None = None

    def _state_key(self, candle: CompletedCandle, strategy: StrategyConfiguration) -> str:
        return (
            f"scanner:strategy_state:{candle.session_date.isoformat()}:"
            f"{candle.instrument_token}:{strategy.id}:v{strategy.version}"
        )

    async def _controls(self) -> dict:
        if self._settings_cache_ttl > 0 and self._cached_controls is not None:
            ts, cached = self._cached_controls
            if time.monotonic() - ts < self._settings_cache_ttl:
                return dict(cached)
        async with SessionLocal() as session:
            setting = await session.get(ApplicationSetting, TRADING_KEY)
            resolved = TradingControls.model_validate(setting.value if setting else DEFAULT_TRADING_CONTROLS).model_dump()
        if self._settings_cache_ttl > 0:
            self._cached_controls = (time.monotonic(), resolved)
        return dict(resolved)

    async def _enabled_strategies(self) -> list[StrategyConfiguration]:
        if self._settings_cache_ttl > 0 and self._cached_strategies is not None:
            ts, cached = self._cached_strategies
            if time.monotonic() - ts < self._settings_cache_ttl:
                return list(cached)
        async with SessionLocal() as session:
            strategies = await StrategyRegistry.enabled(session)
        if self._settings_cache_ttl > 0:
            self._cached_strategies = (time.monotonic(), strategies)
        return list(strategies)

    async def _nifty_snapshot(self) -> dict:
        raw = await self._redis.get(f"market:indicator:{self._benchmark_token}")
        try:
            return json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return {}

    async def _market_regime(self) -> dict:
        if not self._settings.market_regime_enabled:
            return {}
        raw = await self._redis.get("market:regime")
        try:
            return json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return {}

    @staticmethod
    def _regime_block_reason(regime: dict, side: str) -> str | None:
        if not regime:
            return None
        if side == "LONG" and regime.get("allow_long") is False:
            return f"Market regime blocks long entries ({regime.get('reason', 'risk-off')})"
        if side == "SHORT" and regime.get("allow_short") is False:
            return f"Market regime blocks short entries ({regime.get('reason', 'risk-on')})"
        return None

    async def _live_scope(self, session_date) -> frozenset[str] | None:  # noqa: ANN001
        """The live-eligible shares for this session, read once a day (``watchlist_store.live_eligible``).

        None means every scanned share, which is the behaviour of a watchlist
        saved before the live-eligible list existed. A failed read is not
        cached and answers the empty set: for one candle no live strategy is
        offered any share, which can cost a live signal but can never widen
        what live strategies see.
        """
        if self._live.get("date") == session_date:
            return self._live.get("tokens")  # type: ignore[return-value]
        try:
            async with SessionLocal() as session:
                tokens = watchlist_store.live_eligible(await watchlist_store.load(session))
        except Exception:
            self._logger.exception("scanner.live_scope_read_failed")
            return frozenset()
        self._live = {"date": session_date, "tokens": tokens}
        return tokens

    async def _results_today(self, candle: CompletedCandle) -> frozenset[str]:
        """Instrument keys with results to react to this session (``results_calendar``).

        Cached for the day once found. An empty answer is re-read once a minute,
        not cached, because the morning NSE read or an upload may land after the
        first candle -- the same reason the universe gate re-reads.
        """
        minute = candle.opened_at
        cached = self._results
        if cached.get("date") == candle.session_date and cached.get("tokens"):
            return cached["tokens"]  # type: ignore[return-value]
        if cached.get("date") == candle.session_date and cached.get("checked") == minute:
            return frozenset()
        try:
            async with SessionLocal() as session:
                symbols = await results_calendar.symbols_on(session, candle.session_date)
        except Exception:
            self._logger.exception("scanner.results_calendar_read_failed")
            symbols = None
        tokens = results_calendar.tokens_for(symbols)
        self._results = {"date": candle.session_date, "tokens": tokens, "checked": minute}
        return tokens

    async def _in_active_universe(self, candle: CompletedCandle, controls: dict) -> bool:
        """When the dynamic universe is enabled, only score its selected instruments.

        Fails open: an empty universe (not built yet today) scans everything, matching
        the behaviour before the pre-open refresh runs.

        **An empty answer is not cached.** The ranking is built at
        ``universe_refresh_time``, which defaulted to 09:25 while the first
        candle of the session arrives at 09:15. Caching by date alone meant the
        scanner read an empty table ten minutes before the ranking existed,
        failed open -- correctly -- and then kept that empty set for the rest
        of the day, so the ranking was never applied at all. Measured on
        12 October: 21 instruments selected, 27 scanned, the six the ranking
        had rejected among them. That setting now lives on the settings screen,
        defaults to 09:16, and is refused if it is not before the trade start
        time -- but the refresh time and the first candle can still be in
        either order, and this must behave the same way regardless.

        The re-read costs one indexed query per minute while the ranking is
        missing, not one per instrument: the minute already checked is
        remembered even though the result is not.

        The switch is read from the saved controls rather than from the
        environment, so turning the ranking on is a setting an operator changes
        between sessions instead of an .env edit and a restart. A deployment
        with nothing saved gets the default, which repeats the environment's.
        """
        if not controls.get("universe_enabled", False):
            return True
        minute = candle.opened_at
        known = self._universe.get("date") == candle.session_date and self._universe.get("tokens")
        looked_this_minute = self._universe.get("checked") == minute
        if not known and not looked_this_minute:
            async with SessionLocal() as session:
                rows = await session.scalars(
                    select(ScanUniverseEntry.instrument_token).where(
                        ScanUniverseEntry.session_date == candle.session_date,
                        ScanUniverseEntry.selected.is_(True),
                    )
                )
                self._universe = {
                    "date": candle.session_date,
                    "tokens": frozenset(rows.all()),
                    "checked": minute,
                }
        tokens = self._universe.get("tokens") or frozenset()
        return not tokens or candle.instrument_token in tokens

    async def _tracking_active(self) -> bool:
        """Function-level gates: paper tracking is on and no emergency stop is active.

        These stop the scanner entirely. Per-signal quota limits live in
        ``_signal_block_reason`` so evaluations are still recorded for the audit tape.
        """
        if not await paper_tracking_enabled(self._redis):
            return False
        return (await emergency_stop_state(self._redis)).get("active") != "true"

    async def _signal_block_reason(
        self,
        candle: CompletedCandle,
        strategy: StrategyConfiguration,
        decision,
        controls: dict,
    ) -> str | None:
        """Quota limits that block a *new signal* while still recording the evaluation.

        Ordering: an account-wide daily ceiling, then the per-share daily ceiling, then the
        per-sector daily ceiling, then the per-strategy daily cap, then the optional
        per-strategy per-side cap, then the per-strategy cooldown.

        The per-share ceiling sits second on purpose. The per-strategy caps below it are
        each blind to the others, so two strategies that agree about one share both pass
        their own cap and the account holds two trades' worth of risk on one company --
        which is what happened to JSWSTEEL on 6 November, twice short in the same minute,
        both stopped out for about a full R each.
        """
        latest = None
        async with SessionLocal() as session:
            # Paper-only strategies live in their own day. A live strategy's
            # ceilings leave their paper fills out, so a simulation can never
            # spend a real trade; a paper-only strategy's ceilings count only
            # its own fills, so it is measured as if it traded the account alone.
            if strategy.live_orders:
                excluded = await StrategyRegistry.paper_only_types(session)
                own_only = None
            else:
                excluded = ()
                own_only = strategy.strategy_type
            # Counted from fills, not signals. A signal whose entry order never
            # filled did not use up one of the day's trades, and the previous
            # counter spent the budget on it anyway. The reason string carries
            # the numbers because "ceiling reached" without them sends an
            # operator to the database to find out which trades those were.
            ceiling = int(controls["maximum_daily_trades"])
            taken = await count_filled_entries(
                session, candle.session_date, strategy_type=own_only, exclude_strategy_types=excluded
            )
            if taken.total >= ceiling:
                return f"Daily trade ceiling reached: {taken.explain(ceiling)}"
            # Across strategies, from fills, for the same reasons as above. The
            # control is read with a default rather than indexed, because a
            # settings row saved before this control existed has no key for it
            # and an operator's stored row must not start raising KeyError.
            per_share_default = DEFAULT_TRADING_CONTROLS["maximum_daily_trades_per_instrument"]
            per_instrument = int(controls.get("maximum_daily_trades_per_instrument", per_share_default))
            on_this_share = await count_filled_entries(
                session,
                candle.session_date,
                instrument_token=candle.instrument_token,
                strategy_type=own_only,
                exclude_strategy_types=excluded,
            )
            if on_this_share.total >= per_instrument:
                return (
                    f"Daily ceiling for this share reached: {on_this_share.explain(per_instrument)} "
                    "Another strategy may already hold it; the per-strategy caps cannot see each other."
                )
            # The share is bounded; the company's neighbours are not. Three PSU
            # banks entered in the same second on 9 November was one trade at
            # three times the size, because those stops do not fail
            # independently and no ceiling above this one can tell.
            per_sector_default = DEFAULT_TRADING_CONTROLS["maximum_daily_trades_per_sector"]
            per_sector = int(controls.get("maximum_daily_trades_per_sector", per_sector_default))
            taken_today = await filled_entry_instruments(
                session, candle.session_date, exclude_strategy_types=excluded, only_strategy_type=own_only
            )
            if taken_today:
                group, held = await self._sector_usage(session, candle.instrument_token, taken_today)
                if len(held) >= per_sector:
                    return (
                        f"Daily ceiling for the {group} group reached: "
                        f"{len(held)} of {per_sector} used by {', '.join(held)}. "
                        "Those move together, so a second trade here is the same bet twice."
                    )
            # From fills, for the same reason the ceiling above is. These two
            # counted accepted evaluations, and an evaluation is written before
            # the risk engine is asked: a signal refused for "Maximum
            # concurrent paper positions reached" spent one of the strategy's
            # trades without becoming one. At one open position that refusal
            # was rare; at two it is what happens whenever both slots are full,
            # so the strategy's budget drained fastest on the days it traded
            # least.
            mine = await count_filled_entries(session, candle.session_date, strategy_type=strategy.strategy_type)
            if mine.total >= strategy.max_trades_per_day:
                return f"Strategy maximum trades reached: {mine.explain(strategy.max_trades_per_day)}"
            if strategy.max_trades_per_side and decision.side:
                per_side = await count_filled_entries(
                    session, candle.session_date, strategy_type=strategy.strategy_type, side=decision.side
                )
                if per_side.total >= strategy.max_trades_per_side:
                    return (
                        f"Strategy maximum {decision.side.lower()} trades reached: "
                        f"{per_side.explain(strategy.max_trades_per_side)}"
                    )
            # The cooldown still reads accepted signals rather than fills, on
            # purpose: it paces how often the strategy may *fire*, and a signal
            # that was accepted and then refused downstream is still a firing.
            if strategy.cooldown_minutes:
                latest = await session.scalar(
                    select(func.max(ScannerEvaluation.candle_opened_at)).where(
                        ScannerEvaluation.session_date == candle.session_date,
                        ScannerEvaluation.strategy_id == strategy.id,
                        ScannerEvaluation.status == "ACCEPTED",
                    )
                )
        if latest and (candle.opened_at - latest).total_seconds() < strategy.cooldown_minutes * 60:
            return "Strategy paper-signal cooldown is active"
        return None

    async def _sector_usage(self, session, token: str, taken_today: tuple[str, ...]):  # noqa: ANN001
        """This candidate's group, and today's filled entries already in it.

        Names are resolved rather than compared as tokens because the map is
        keyed by trading symbol, which is the spelling an operator maintains it
        in. One batch lookup, and only when a signal has actually fired -- not
        on every candle.

        A lookup that fails leaves every instrument in a group of its own, so
        the ceiling stops protecting and never starts refusing. Blocking a real
        signal because a name could not be read would be the worse failure of
        the two, and this gate is the only one here whose input can go stale.
        """
        try:
            names = await resolve_script_names(session, [token, *taken_today])
        except Exception as exc:  # noqa: BLE001 - a name lookup must not refuse a trade
            self._logger.warning(
                "scanner.sector_lookup_failed",
                error=f"{type(exc).__name__}: {exc}",
                detail="the per-sector ceiling is not being applied for this signal",
            )
            return sector_of(token), []
        group = sector_of(names.get(token, token))
        held = [
            names.get(other, other)
            for other in taken_today
            if other != token and sector_of(names.get(other, other)) == group
        ]
        return group, sorted(held)

    async def _record(
        self,
        candle: CompletedCandle,
        decision,
        indicators: dict,
        strategy: StrategyConfiguration,
        strategy_snapshot: dict,
    ) -> PaperSignal | None:
        assert decision.side and decision.entry_price and decision.stop_price and decision.target_price
        assert decision.risk_amount is not None and decision.score_breakdown is not None
        signal_key = (
            f"{strategy.id}:v{strategy.version}:{candle.session_date.isoformat()}:"
            f"{candle.instrument_token}:{decision.side}"
        )
        signal = PaperSignal(
            signal_key=signal_key,
            instrument_token=candle.instrument_token,
            session_date=candle.session_date,
            candle_opened_at=candle.opened_at,
            strategy_version=f"{strategy.strategy_type}@{strategy.version}",
            side=decision.side,
            entry_price=decision.entry_price,
            stop_price=decision.stop_price,
            target_price=decision.target_price,
            quantity=decision.quantity,
            risk_amount=decision.risk_amount,
            score=decision.score,
            score_breakdown=decision.score_breakdown,
            strategy_snapshot=strategy_snapshot,
            indicator_snapshot=indicators,
        )
        async with SessionLocal() as session:
            session.add(signal)
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                return None
            await session.refresh(signal)
        return signal

    async def _mark_signal_risk_block(self, signal: PaperSignal, reason: str) -> None:
        async with SessionLocal() as session:
            stored = await session.get(PaperSignal, signal.id)
            if stored:
                stored.status = "PAPER_RISK_REJECTED"
                stored.alert_detail = reason
                await session.commit()

    @staticmethod
    def _evaluation_status(decision) -> str:
        if decision.next_state == SIGNALLED and decision.side:
            return "ACCEPTED"
        if decision.reason and decision.reason.lower().startswith("awaiting"):
            return "WATCHING"
        return "REJECTED"

    @staticmethod
    def _failed_conditions(decision) -> list[str]:
        failed = [] if decision.next_state == SIGNALLED else [decision.reason or "Strategy conditions were not met"]
        failed.extend(
            key.replace("_", " ").title() for key, value in (decision.score_breakdown or {}).items() if value == 0
        )
        return list(dict.fromkeys(failed))

    def _build_evaluation_row(
        self,
        candle: CompletedCandle,
        indicators: dict,
        strategy: StrategyConfiguration,
        decision,
        strategy_snapshot: dict,
    ) -> dict[str, object]:
        quality = indicators.get("data_quality") if isinstance(indicators.get("data_quality"), dict) else {}
        return {
            "evaluation_key": (
                f"{strategy.id}:v{strategy.version}:{candle.session_date.isoformat()}:"
                f"{candle.instrument_token}:{candle.opened_at.isoformat()}"
            ),
            "instrument_token": candle.instrument_token,
            "session_date": candle.session_date,
            "candle_opened_at": candle.opened_at,
            "strategy_id": strategy.id,
            "strategy_name": strategy.name,
            "strategy_version": strategy.version,
            "status": self._evaluation_status(decision),
            "decision_state": decision.next_state,
            "side": decision.side,
            "reason": decision.reason or "Strategy evaluation completed",
            "failed_conditions": self._failed_conditions(decision),
            "data_quality_state": str(quality.get("state", "MISSING")),
            "candle_close": candle.close,
            "candle_volume": candle.volume,
            "score": decision.score,
            "score_breakdown": decision.score_breakdown or {},
            "strategy_snapshot": strategy_snapshot,
            "indicator_snapshot": indicators,
            "entry_price": decision.entry_price,
            "stop_price": decision.stop_price,
            "target_price": decision.target_price,
            "quantity": decision.quantity or None,
            "risk_amount": decision.risk_amount,
        }

    async def _flush_evaluation_batch(self, rows: list[dict[str, object]]) -> list[tuple[str, str, str, int | None]]:
        """Persist a candle's non-signalling evaluations in a single DB round-trip."""
        if not rows:
            return []
        stmt = (
            pg_insert(ScannerEvaluation)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["evaluation_key"])
            .returning(
                ScannerEvaluation.id,
                ScannerEvaluation.instrument_token,
                ScannerEvaluation.status,
                ScannerEvaluation.score,
            )
        )
        async with SessionLocal() as session:
            result = await session.execute(stmt)
            inserted = [(str(r[0]), str(r[1]), str(r[2]), r[3]) for r in result.all()]
            await session.commit()
        return inserted

    async def _record_evaluation(
        self,
        candle: CompletedCandle,
        indicators: dict,
        strategy: StrategyConfiguration,
        decision,
        strategy_snapshot: dict,
    ):
        quality = indicators.get("data_quality") if isinstance(indicators.get("data_quality"), dict) else {}
        evaluation = ScannerEvaluation(
            evaluation_key=(
                f"{strategy.id}:v{strategy.version}:{candle.session_date.isoformat()}:"
                f"{candle.instrument_token}:{candle.opened_at.isoformat()}"
            ),
            instrument_token=candle.instrument_token,
            session_date=candle.session_date,
            candle_opened_at=candle.opened_at,
            strategy_id=strategy.id,
            strategy_name=strategy.name,
            strategy_version=strategy.version,
            status=self._evaluation_status(decision),
            decision_state=decision.next_state,
            side=decision.side,
            reason=decision.reason or "Strategy evaluation completed",
            failed_conditions=self._failed_conditions(decision),
            data_quality_state=str(quality.get("state", "MISSING")),
            candle_close=candle.close,
            candle_volume=candle.volume,
            score=decision.score,
            score_breakdown=decision.score_breakdown or {},
            strategy_snapshot=strategy_snapshot,
            indicator_snapshot=indicators,
            entry_price=decision.entry_price,
            stop_price=decision.stop_price,
            target_price=decision.target_price,
            quantity=decision.quantity or None,
            risk_amount=decision.risk_amount,
        )
        async with SessionLocal() as session:
            session.add(evaluation)
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                return None
            await session.refresh(evaluation)
        return evaluation

    async def _record_quality_block(self, candle: CompletedCandle, indicators: dict):
        quality = indicators.get("data_quality") if isinstance(indicators.get("data_quality"), dict) else {}
        reason = str(quality.get("reason", "Quality snapshot unavailable"))
        evaluation = ScannerEvaluation(
            evaluation_key=f"data-quality:{candle.session_date.isoformat()}:{candle.instrument_token}:{candle.opened_at.isoformat()}",
            instrument_token=candle.instrument_token,
            session_date=candle.session_date,
            candle_opened_at=candle.opened_at,
            strategy_id="data-quality",
            strategy_name="Data quality gate",
            strategy_version=1,
            status="REJECTED",
            decision_state="BLOCKED",
            reason=reason,
            failed_conditions=[reason],
            data_quality_state=str(quality.get("state", "MISSING")),
            candle_close=candle.close,
            candle_volume=candle.volume,
            strategy_snapshot={},
            indicator_snapshot=indicators,
        )
        async with SessionLocal() as session:
            session.add(evaluation)
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                return None
            await session.refresh(evaluation)
        return evaluation

    async def _publish_evaluation(self, evaluation: ScannerEvaluation) -> None:
        await self._redis.publish(
            SCANNER_EVENTS_CHANNEL,
            json.dumps(
                {
                    "type": "scanner_evaluation",
                    "evaluation_id": str(evaluation.id),
                    "instrument_token": evaluation.instrument_token,
                    "status": evaluation.status,
                    "score": evaluation.score,
                }
            ),
        )

    async def _reserve_paper(
        self, signal: PaperSignal, *, trigger_candle: CompletedCandle | None = None
    ) -> PaperOutcome:
        """Reserve the paper risk and queue the paper entry. Refusals are paper's.

        Separated from the live offer because the two are no longer the same
        decision. Everything the paper engine *decides* is a fact about the
        paper ledger -- its allocation, its open positions, its exposure, its
        own halted day -- or about the share, and the live engine now answers
        each of those from live data. So a decision withholds the paper order
        and nothing else.

        An exception is different and still withholds the live order. A refusal
        is the engine working; a raise is the engine not working, and a signal
        whose paper side failed for a reason nobody has established is not a
        signal to put real money behind on the strength of the gates that did
        answer.
        """
        try:
            risk = await PaperRiskEngine().reserve_signal(signal)
        except Exception:
            await self._mark_signal_risk_block(signal, "Paper risk reservation unavailable")
            self._logger.exception("scanner.paper_risk_reservation_failed", signal_id=str(signal.id))
            return PaperOutcome(False, True, "Paper risk reservation unavailable")
        if not risk.allowed:
            await self._mark_signal_risk_block(signal, risk.reason)
            self._logger.info("scanner.paper_signal_risk_rejected", signal_id=str(signal.id), reason=risk.reason)
            return PaperOutcome(False, False, risk.reason)
        try:
            if trigger_candle is None:
                await PaperOrderManager().queue_signal(signal)
            else:
                await PaperOrderManager().queue_signal(signal, trigger_candle=trigger_candle)
        except Exception:
            # The reservation is ACTIVE and the paper order is not queued, so
            # the signal is marked for the operator exactly as before. The live
            # order is withheld for the same reason as a raised reservation:
            # the paper side broke rather than decided.
            await self._mark_signal_risk_block(signal, "Paper order could not be queued")
            self._logger.exception("scanner.paper_order_queue_failed", signal_id=str(signal.id))
            return PaperOutcome(False, True, "Paper order could not be queued")
        return PaperOutcome(True, False, risk.reason)

    async def _offer_live_entry(self, signal: PaperSignal) -> None:
        """Hand the signal to the live path, if this deployment has one.

        A separate session from the paper write: submit_live_order owns its own
        transaction so the order intent is durable before the request leaves,
        and sharing the scanner's session would undo that guarantee.
        """
        if self._settings.application_mode != "LIVE" or not self._settings.live_trading_enabled:
            return
        # Shielded: a dropped feed cancels the consumer that got here, and an entry
        # cancelled between the send and its stop has nobody to protect it.
        sending = asyncio.ensure_future(self._send_live_entry(signal))
        _ENTRIES_IN_FLIGHT.add(sending)
        sending.add_done_callback(_ENTRIES_IN_FLIGHT.discard)
        try:
            await asyncio.shield(sending)
        except asyncio.CancelledError:
            # Stay inside the entry gate until the entry is done, then stop.
            await asyncio.wait([sending])
            raise

    async def _send_live_entry(self, signal: PaperSignal) -> None:
        from app.services.live_entry_bridge import offer_live_entry

        async with SessionLocal() as session:
            outcome = await offer_live_entry(session, self._settings, self._redis, signal)
        if outcome.acted:
            self._logger.info(
                "scanner.live_entry_offered", signal_id=str(signal.id), step=outcome.step, detail=outcome.detail
            )
        else:
            # Logged at warning even for an ordinary refusal: on a deployment
            # configured for live, a signal that produced no live order is the
            # thing an operator most needs to be able to find afterwards.
            self._logger.warning(
                "scanner.live_entry_refused", signal_id=str(signal.id), step=outcome.step, detail=outcome.detail
            )

    async def _send_alerts(self, signals: list[PaperSignal]) -> None:
        for signal in signals:
            await self._alert(signal)

    async def _alert(self, signal: PaperSignal) -> None:
        telegram_settings = await configured_settings(self._settings)
        if not telegram_settings.telegram_is_configured:
            return
        # Optional, because under TELEGRAM_APPROVAL this and the approval
        # request describe the same trade and arrive together. Two messages for
        # one decision teaches skimming, and the one with the buttons is the one
        # that must be read. Checked here rather than at the call site so the
        # paper journal itself is untouched: the signal is still recorded, still
        # counted and still available on the screens -- only the message stops.
        from app.services.notification_settings import wants

        async with SessionLocal() as session:
            if not await wants(session, "paper_signal_alerts"):
                self._logger.info("scanner.paper_alert_muted", signal_id=str(signal.id))
                return
        cooldown_key = f"telegram:paper_alert:{signal.signal_key}"
        if not await self._redis.set(cooldown_key, "1", ex=telegram_settings.telegram_alert_cooldown_seconds, nx=True):
            self._logger.info("scanner.telegram_alert_suppressed", signal_id=str(signal.id))
            return

        from zoneinfo import ZoneInfo

        ist = ZoneInfo("Asia/Kolkata")
        now_ist = datetime.now(UTC).astimezone(ist).strftime("%d-%b-%Y %I:%M:%S %p")
        controls = await self._controls()
        async with SessionLocal() as session:
            script_name = await resolve_symbol(session, signal.instrument_token)

        entry = float(signal.entry_price)
        stop = float(signal.stop_price)
        target = float(signal.target_price)
        qty = int(signal.quantity)

        risk_pts = abs(entry - stop)
        reward_pts = abs(target - entry)
        risk_pct = (risk_pts / entry * 100) if entry > 0 else 0.0
        target_pct = (reward_pts / entry * 100) if entry > 0 else 0.0
        rr_ratio = (reward_pts / risk_pts) if risk_pts > 0 else 0.0
        total_val = entry * qty
        leverage = (
            float(controls.get("intraday_leverage_multiplier", 5.0))
            if controls.get("intraday_leverage_enabled", True)
            else 1.0
        )
        margin_required = total_val / leverage if leverage > 0 else total_val
        risk_amount = float(signal.risk_amount or 0.0)

        side_icon = "🟢" if signal.side == "LONG" else "🔴"
        side_text = "BUY / LONG" if signal.side == "LONG" else "SELL / SHORT"

        # A paper-only strategy's signal never becomes an order, and its alert
        # must say so before anything else, so it is never read as a live trade.
        configuration = (signal.strategy_snapshot or {}).get("configuration") or {}
        paper_only = configuration.get("live_orders") is False
        message = (
            ("📝 <b>PAPER ONLY — NO REAL ORDER</b>\n" if paper_only else "")
            + "🎯 <b>TRADING SIGNAL MATCHED</b>\n\n"
            f"📊 <b>Stock:</b> <b>{script_name}</b> (<code>{signal.instrument_token}</code>)\n"
            f"📈 <b>Direction:</b> {side_icon} <b>{side_text}</b>\n"
            f"🧠 <b>Strategy:</b> {signal.strategy_version}\n"
            f"⭐ <b>Score:</b> {signal.score} / 100\n\n"
            f"💵 <b>Entry Price:</b> ₹{entry:,.2f}\n"
            f"🛑 <b>Stop Loss:</b> ₹{stop:,.2f} ({'-' if signal.side == 'LONG' else '+'}{risk_pts:.2f} pts | {risk_pct:.2f}%)\n"
            f"🎯 <b>Target:</b> ₹{target:,.2f} ({'+' if signal.side == 'LONG' else '-'}{reward_pts:.2f} pts | {target_pct:.2f}%)\n"
            f"⚖️ <b>Risk : Reward:</b> 1 : {rr_ratio:.2f}\n\n"
            f"📦 <b>Quantity:</b> {qty:,} shares\n"
            f"💰 <b>Total Exposure:</b> ₹{total_val:,.2f} (<i>{leverage:g}x intraday margin ≈ ₹{margin_required:,.2f}</i>)\n"
            f"🛡️ <b>Risk Allocated:</b> ₹{risk_amount:,.2f}\n\n"
            f"⏰ <b>Time:</b> {now_ist} IST\n"
            "⚠️ <i>Paper tracking simulation — ready for confirmation.</i>"
        )
        try:
            tg = TelegramNotificationService(telegram_settings)
            result = await tg.send_trade_approval_request(str(signal.id), message)
            detail = "Telegram paper alert sent"
            status = "PAPER_ALERTED"
            message_id = str(result.get("result", {}).get("message_id", ""))
        except TelegramError:
            detail = "Telegram paper alert failed"
            status = "PAPER_RECORDED"
            message_id = None
            self._logger.warning("scanner.paper_alert_failed", signal_id=str(signal.id))
        async with SessionLocal() as session:
            stored = await session.get(PaperSignal, signal.id)
            if stored:
                stored.status = status
                stored.alert_detail = detail
            session.add(
                TelegramAlert(
                    correlation_id=signal.signal_key,
                    alert_type="PAPER_SIGNAL",
                    chat_id=telegram_settings.telegram_chat_id or "",
                    status="SENT" if status == "PAPER_ALERTED" else "FAILED",
                    telegram_message_id=message_id,
                    payload={"signal_id": str(signal.id), "side": signal.side, "instrument": signal.instrument_token},
                    failure_detail=None if status == "PAPER_ALERTED" else detail,
                )
            )
            await session.commit()

    async def on_completed_candle(self, candle: CompletedCandle, indicators: dict) -> None:
        if candle.instrument_token == self._benchmark_token:
            return
        if candle.is_synthetic:
            return
        quality = indicators.get("data_quality")
        if not isinstance(quality, dict) or quality.get("state") in {"INVALID", "STALE", None}:
            evaluation = await self._record_quality_block(candle, indicators)
            if evaluation:
                await self._publish_evaluation(evaluation)
            self._logger.warning(
                "scanner.signal_blocked_data_quality",
                instrument_token=candle.instrument_token,
                state=quality.get("state") if isinstance(quality, dict) else "MISSING",
                reason=quality.get("reason") if isinstance(quality, dict) else "Quality snapshot unavailable",
            )
            return
        # Loaded before the universe gate, which now reads its switch from it.
        controls = await self._controls()
        # Every strategy this scanner evaluates trades on the intraday desk. With
        # that desk switched off nothing new is opened; positions already open
        # are closed by the exit sweep, which does not run through here.
        if not desk_enabled(controls, INTRADAY_DESK):
            return
        # Live dynamic universe (e.g. top-33 live subset) gates live strategies;
        # paper-only strategies scan the full paper watchlist (up to 200 shares).
        in_live_universe = await self._in_active_universe(candle, controls)
        strategies = await self._enabled_strategies()
        if not in_live_universe and all(strategy.live_orders for strategy in strategies):
            return
        if not await self._tracking_active():
            return
        nifty = await self._nifty_snapshot()
        if not nifty and not self._benchmark_warned:
            self._benchmark_warned = True
            self._logger.warning(
                "scanner.benchmark_snapshot_missing",
                benchmark_token=self._benchmark_token,
                detail=(
                    "No NIFTY benchmark indicator snapshot is available; market-confirmation "
                    "and relative-strength scoring will be degraded until the benchmark feeds."
                ),
            )
        regime = await self._market_regime()
        live_scope = await self._live_scope(candle.session_date)
        deferred_evaluations: list[dict[str, object]] = []
        for strategy in strategies:
            # A strategy with live orders is offered only the live-eligible
            # shares and the dynamic live universe; paper-only strategies scan
            # the full watchlist so research/paper desks are not starved.
            if strategy.live_orders and not in_live_universe:
                continue
            if not watchlist_store.may_evaluate(strategy.live_orders, candle.instrument_token, live_scope):
                continue
            # The results-day breakout sees only the day's results shares; with
            # no calendar entry for the day it sees none and stands aside.
            if (
                strategy.strategy_type == RESULTS_ORB_VERSION
                and candle.instrument_token not in await self._results_today(candle)
            ):
                continue
            try:
                await self._evaluate_strategy(
                    candle,
                    indicators,
                    nifty,
                    controls,
                    strategy,
                    regime,
                    deferred_evaluations=deferred_evaluations,
                )
            except Exception:
                self._logger.exception(
                    "scanner.strategy_evaluation_failed",
                    strategy_id=strategy.id,
                    strategy_version=strategy.version,
                    instrument_token=candle.instrument_token,
                )
        if deferred_evaluations:
            try:
                inserted = await self._flush_evaluation_batch(deferred_evaluations)
                if inserted:
                    pipe = self._redis.pipeline()
                    for eval_id, token, status, score in inserted:
                        pipe.publish(
                            SCANNER_EVENTS_CHANNEL,
                            json.dumps(
                                {
                                    "type": "scanner_evaluation",
                                    "evaluation_id": eval_id,
                                    "instrument_token": token,
                                    "status": status,
                                    "score": score,
                                }
                            ),
                        )
                    await pipe.execute()
            except Exception:
                self._logger.exception(
                    "scanner.evaluation_batch_flush_failed",
                    instrument_token=candle.instrument_token,
                    count=len(deferred_evaluations),
                )

    def _sip_keys(self, candle: CompletedCandle, strategy: StrategyConfiguration) -> tuple[str, str]:
        base = f"scanner:sip:{strategy.id}:v{strategy.version}:{candle.session_date.isoformat()}"
        return f"{base}:rank", f"{base}:facts"

    async def _sip_register(self, candle: CompletedCandle, strategy: StrategyConfiguration, details: dict) -> None:
        """Enter a 10:10 candidate in the day's ranking for this strategy."""
        rank_key, facts_key = self._sip_keys(candle, strategy)
        await self._redis.zadd(rank_key, {candle.instrument_token: float(details["rank"])})
        await self._redis.hset(facts_key, candle.instrument_token, json.dumps(details))
        await self._redis.expire(rank_key, STATE_TTL_SECONDS)
        await self._redis.expire(facts_key, STATE_TTL_SECONDS)

    async def _sip_selection(self, candle: CompletedCandle, strategy: StrategyConfiguration) -> dict:
        """Whether this candidate made the day's top ``max_trades_per_day`` by rank.

        Read on the candidate's first candle after 10:10. Every share's 10:09
        candle has completed by then -- a quiet share's is flushed seconds after
        the minute -- so the ranking it reads is the whole of the day's field.
        Equal ranks are ordered by Redis on the token: arbitrary, but repeatable.
        """
        rank_key, facts_key = self._sip_keys(candle, strategy)
        ranked = await self._redis.zrevrange(rank_key, 0, -1)
        raw = await self._redis.hget(facts_key, candle.instrument_token)
        facts = json.loads(raw) if raw else {}
        top = strategy.max_trades_per_day
        position = ranked.index(candle.instrument_token) + 1 if candle.instrument_token in ranked else None
        return {
            "sip_selected": position is not None and position <= top,
            "sip_position": position,
            "sip_candidates": len(ranked),
            "sip_top": top,
            "sip_candidate": facts,
        }

    def _gf5_rank_key(self, candle: CompletedCandle, strategy: StrategyConfiguration) -> str:
        return f"scanner:gf5:{strategy.id}:v{strategy.version}:{candle.session_date.isoformat()}:rank"

    async def _gf5_register(self, candle: CompletedCandle, strategy: StrategyConfiguration, details: dict) -> None:
        """Enter a share armed at 9:20 in the day's first 5-minute volume ranking."""
        key = self._gf5_rank_key(candle, strategy)
        await self._redis.zadd(key, {candle.instrument_token: float(details["rank"])})
        await self._redis.expire(key, STATE_TTL_SECONDS)

    async def _gf5_selection(self, candle: CompletedCandle, strategy: StrategyConfiguration) -> dict:
        """Whether this armed share is among the day's strongest by first 5-minute volume.

        Shares arm only on the candle closing at 9:20 and the ranking is read
        from the next one on, so the field is complete. A share missing from the
        ranking is not selected: with no standing it must not take a place.
        """
        ranked = await self._redis.zrevrange(self._gf5_rank_key(candle, strategy), 0, -1)
        position = ranked.index(candle.instrument_token) + 1 if candle.instrument_token in ranked else None
        top = strategy.top_by_opening_volume
        return {
            "gf5_selected": position is not None and position <= top,
            "gf5_position": position,
            "gf5_candidates": len(ranked),
            "gf5_top": top,
        }

    async def _evaluate_strategy(
        self,
        candle: CompletedCandle,
        indicators: dict,
        nifty: dict,
        controls: dict,
        strategy: StrategyConfiguration,
        regime: dict | None = None,
        *,
        deferred_evaluations: list[dict[str, object]] | None = None,
    ) -> None:
        regime = regime or {}
        effective_controls = strategy.effective_controls(controls)
        multiplier = float(regime.get("size_multiplier", 1.0)) if regime else 1.0
        if 0.0 < multiplier < 1.0:
            effective_controls = {
                **effective_controls,
                "risk_per_trade_percent": effective_controls["risk_per_trade_percent"] * multiplier,
            }
        strategy_snapshot = strategy.snapshot(controls)
        state_key = self._state_key(candle, strategy)
        prior_state = await self._redis.get(state_key) or AWAITING
        is_sip = strategy.strategy_type == SIP_MOMENTUM_VERSION
        if is_sip and prior_state in SIP_CANDIDATE_STATES:
            effective_controls = {**effective_controls, **await self._sip_selection(candle, strategy)}
        ranks_volume = strategy.strategy_type == GAP_FADE_5M_VERSION and strategy.top_by_opening_volume is not None
        if ranks_volume and prior_state == GF5_ARMED:
            effective_controls = {**effective_controls, **await self._gf5_selection(candle, strategy)}
        decision = StrategyRegistry.evaluate(strategy, candle, indicators, nifty, effective_controls, prior_state)
        details = getattr(decision, "details", None)
        if is_sip and decision.next_state in SIP_CANDIDATE_STATES and details:
            await self._sip_register(candle, strategy, details)
        if ranks_volume and prior_state == AWAITING and decision.next_state == GF5_ARMED and details:
            await self._gf5_register(candle, strategy, details)
        if details:
            # Structured, so the rank and the facts behind it can be queried
            # from the evaluation and the signal, not parsed out of a sentence.
            indicators = {**indicators, "strategy_details": details}
        # The lock, the limit checks, the signal row and the live order all sit
        # inside one block, because the defect was the distance between them.
        # Every `return` below still releases it, and a signal that did not get
        # it is recorded with its reason like any other blocked signal rather
        # than checked against limits that cannot yet see the entry in flight.
        #
        # Registered before the lock, so it runs after the lock is released: a
        # slow Telegram must not make the next share's entry wait for it.
        alerts: list[PaperSignal] = []
        async with AsyncExitStack() as stack:
            stack.push_async_callback(self._send_alerts, alerts)
            if decision.next_state == SIGNALLED:
                gate = await stack.enter_async_context(entry_gate(self._redis, candle.session_date))
                block_reason = (
                    gate.block_reason
                    or self._regime_block_reason(regime, decision.side or "")
                    or await self._signal_block_reason(candle, strategy, decision, controls)
                )
                if block_reason:
                    # A busy lock says nothing about the setup, so the share keeps
                    # its place and is judged again on its next candle. Sending it
                    # back to the start would lose the day for a strategy that arms
                    # once: the 5-minute gap fade arms only at 9:20.
                    next_state = AWAITING if gate.held else prior_state
                    decision = decision.__class__(next_state=next_state, reason=block_reason)
            await self._redis.set(state_key, decision.next_state, ex=STATE_TTL_SECONDS)
            if decision.next_state != SIGNALLED or decision.side is None:
                if deferred_evaluations is not None:
                    deferred_evaluations.append(
                        self._build_evaluation_row(candle, indicators, strategy, decision, strategy_snapshot)
                    )
                    return
                evaluation = await self._record_evaluation(candle, indicators, strategy, decision, strategy_snapshot)
                if evaluation:
                    await self._publish_evaluation(evaluation)
                return
            evaluation = await self._record_evaluation(candle, indicators, strategy, decision, strategy_snapshot)
            if evaluation:
                await self._publish_evaluation(evaluation)
            signal = await self._record(candle, decision, indicators, strategy, strategy_snapshot)
            if signal is None:
                return
            if strategy.enters_on_break:
                paper = await self._reserve_paper(signal, trigger_candle=candle)
            else:
                paper = await self._reserve_paper(signal)
            if paper.queued:
                await self._redis.set(
                    f"scanner:last_signal:{candle.instrument_token}",
                    json.dumps({"signal_id": str(signal.id), "at": datetime.now(UTC).isoformat()}),
                    ex=STATE_TTL_SECONDS,
                )
                alerts.append(signal)
            # After the paper record, never before. The operator's record is the
            # system of record and completes regardless; this call cannot raise,
            # so a live-path failure costs the live order and nothing else.
            #
            # Offered even when the paper engine refused. Until this change a paper
            # refusal returned here, which meant the live account's position,
            # exposure and daily-allocation limits were in practice the paper
            # ledger's: on 14 October the operator's live day ended after one trade
            # because paper had reached its own ceiling. The live engine now
            # enforces each of those from the live account, and the one refusal
            # that was a fact about the share rather than about the paper ledger --
            # the operator's price band -- it enforces too. What a paper refusal
            # still withholds is a paper order, which is the only thing it was ever
            # about.
            if not strategy.live_orders:
                # Paper-only strategy: nothing reaches the broker, whatever the
                # deployment's live settings. Checked before anything else on
                # the live side so no later condition can route around it.
                self._logger.info(
                    "scanner.live_entry_skipped_paper_only",
                    signal_id=str(signal.id),
                    strategy_id=strategy.id,
                    strategy_type=strategy.strategy_type,
                )
            elif paper.blocks_live:
                self._logger.warning("scanner.live_entry_withheld", signal_id=str(signal.id), reason=paper.reason)
            else:
                await self._offer_live_entry(signal)
            if not paper.queued:
                return
            await self._redis.publish(
                SCANNER_EVENTS_CHANNEL,
                json.dumps(
                    {
                        "type": "paper_signal",
                        "signal_id": str(signal.id),
                        "instrument_token": signal.instrument_token,
                        "side": signal.side,
                        "status": signal.status,
                        "score": signal.score,
                    }
                ),
            )
            self._logger.info(
                "scanner.paper_signal_recorded",
                strategy_id=strategy.id,
                strategy_version=strategy.version,
                instrument_token=candle.instrument_token,
                side=signal.side,
                score=signal.score,
                live_trading_enabled=self._settings.live_trading_enabled,
            )
