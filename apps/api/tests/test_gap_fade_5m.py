"""gap-fade-5m-v1: the first 5-minute candle arms it, a 1-minute close below its low shorts."""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.routes import settings as settings_routes
from app.api.routes.strategy_builder import TEMPLATE_OVERRIDES
from app.core.config import get_settings
from app.services import extra_strategies as extra
from app.services import strategy_registry as registry
from app.services.market_calculations import MARKET_TIMEZONE, CompletedCandle, opening_5m_candle
from app.services.paper_strategy import AWAITING, SIGNALLED
from app.services.scanner_orchestration import PaperScannerOrchestrator
from app.services.strategy_registry import StrategyConfiguration

CONTROLS = {
    "account_capital": 100_000,
    "risk_per_trade_percent": 0.75,
    "minimum_rr": 2.0,
    "maximum_open_exposure_percent": 100,
    "stop_atr_multiple": 2.1,
    "min_stop_distance_percent": 0.8,
    "exit_rules": {"target_rr": 2.0, "min_stop_distance_percent": 0.0, "stop_atr_multiple": 0.1},
}


def candle(minute: int, o: float, h: float, low: float, c: float, v: int = 1000) -> CompletedCandle:
    opened = datetime(2026, 12, 16, 9, 15, tzinfo=MARKET_TIMEZONE) + timedelta(minutes=minute)
    return CompletedCandle(
        instrument_token="NSE_EQ|TEST",
        timeframe_seconds=60,
        opened_at=opened,
        closed_at=opened + timedelta(minutes=1),
        open=Decimal(str(o)),
        high=Decimal(str(h)),
        low=Decimal(str(low)),
        close=Decimal(str(c)),
        volume=v,
        tick_count=1,
    )


def indicators(**first):
    values = {"open": 393.6, "high": 395.0, "low": 386.25, "close": 388.85, "rvol": 6.0, "complete": True}
    return {"opening_5m": {**values, **first}, "prior_day": {"close": 380.6}, "atr": None}


def run(candle_, ind, state):
    return extra.evaluate_gap_fade_5m(candle_, ind, {}, CONTROLS, state)


def test_it_arms_at_920_and_shorts_on_the_close_below_the_low():
    armed = run(candle(4, 389, 390, 388, 388.85), indicators(), AWAITING)
    assert armed.next_state == extra.GF5_ARMED
    waiting = run(candle(5, 388.8, 389, 386.0, 386.5), indicators(), armed.next_state)
    assert waiting.next_state == extra.GF5_ARMED and waiting.side is None
    signal = run(candle(6, 386.5, 386.6, 385.0, 385.5), indicators(), waiting.next_state)
    assert signal.next_state == SIGNALLED and signal.side == "SHORT"
    assert signal.stop_price == Decimal("395.0")
    assert signal.target_price == Decimal("385.5") - 2 * (Decimal("395.0") - Decimal("385.5"))
    assert signal.quantity == 78


def test_the_template_targets_one_and_a_half_r_and_never_moves_the_stop():
    template = TEMPLATE_OVERRIDES[extra.GAP_FADE_5M_VERSION]
    assert template["minimum_rr"] == 1.5
    assert template["exit_rules"]["trailing_rule"] == "NONE"
    assert (template["max_position_value"], template["top_by_opening_volume"]) == (100_000, 3)
    controls = {**CONTROLS, "minimum_rr": template["minimum_rr"], "exit_rules": template["exit_rules"]}
    signal = extra.evaluate_gap_fade_5m(candle(6, 386.5, 386.6, 385.0, 385.5), indicators(), {}, controls, extra.GF5_ARMED)
    risk = Decimal("395.0") - Decimal("385.5")
    assert signal.target_price == Decimal("385.5") - Decimal("1.5") * risk
    assert signal.quantity * risk <= 750  # 0.75% of 1 lakh


@pytest.mark.parametrize(
    "first",
    [
        {"open": 382.0, "close": 381.0, "high": 383.0, "low": 380.5},
        {"close": 395.0},
        {"rvol": 4.9},
        {"rvol": None},
        {"high": 399.9},
        {"complete": False},
    ],
)
def test_what_it_refuses(first):
    decision = run(candle(4, 389, 390, 388, 388.85), indicators(**first), AWAITING)
    assert decision.next_state == extra.GF5_DONE


def test_a_restart_after_920_and_a_late_break_stand_aside():
    assert run(candle(30, 385, 385, 384, 384), indicators(), AWAITING).next_state == extra.GF5_DONE
    assert run(candle(181, 385, 385, 384, 384), indicators(), extra.GF5_ARMED).next_state == extra.GF5_DONE


def test_the_first_five_minutes_are_built_from_one_minute_candles():
    candles = [candle(i, 100 + i, 102 + i, 99 + i, 101 + i, 500) for i in range(6)]
    baseline = {f"09:{15 + i}": 100.0 for i in range(6)}
    assert opening_5m_candle(candles[:4], baseline)["complete"] is False
    first = opening_5m_candle(candles, baseline)
    assert (first["open"], first["high"], first["low"], first["close"], first["rvol"]) == (100, 106, 99, 105, 5.0)


# --- one position at most Rs 1 lakh ---------------------------------------------


def configured(**extra_fields) -> StrategyConfiguration:
    return StrategyConfiguration(
        id="gf5-test", name="GF5 test", strategy_type=extra.GAP_FADE_5M_VERSION, live_orders=False, **extra_fields
    )


def tight():
    """A first candle 0.5% above the break: Rs 750 of risk would buy about Rs 1.5 lakh."""
    return indicators(open=388.0, high=387.4, low=386.0, close=386.5)


def signal_with(controls):
    return extra.evaluate_gap_fade_5m(candle(6, 386, 386.2, 385.3, 385.5), tight(), {}, controls, extra.GF5_ARMED)


def test_a_position_is_capped_at_the_strategys_rupee_limit():
    leveraged = {**CONTROLS, "intraday_leverage_enabled": True, "intraday_leverage_multiplier": 5}
    free = signal_with(leveraged)
    assert free.quantity == 394 and free.quantity * free.entry_price > 100_000
    capped = signal_with({**leveraged, "max_position_value": 100_000})
    assert capped.quantity == 259 and capped.quantity * capped.entry_price <= 100_000
    assert (capped.stop_price, capped.target_price) == (free.stop_price, free.target_price)


def test_the_limit_never_makes_a_trade_larger():
    assert signal_with({**CONTROLS, "max_position_value": 50_000_000}).quantity == signal_with(CONTROLS).quantity


def test_the_two_limits_reach_the_controls_only_when_set():
    base = {"account_capital": 100_000}
    blank = configured().effective_controls(base)
    assert "max_position_value" not in blank and "top_by_opening_volume" not in blank
    chosen = configured(max_position_value=100_000, top_by_opening_volume=3).effective_controls(base)
    assert chosen["max_position_value"] == 100_000 and chosen["top_by_opening_volume"] == 3


# --- only the strongest first 5-minute volumes ----------------------------------


class FakeRedis:
    def __init__(self) -> None:
        self.sets: dict[str, dict[str, float]] = {}
        self.values: dict[str, str] = {}

    async def zadd(self, key, mapping):
        self.sets.setdefault(key, {}).update(mapping)

    async def zrevrange(self, key, start, end):
        return [k for k, _ in sorted(self.sets.get(key, {}).items(), key=lambda kv: (-kv[1], kv[0]))]

    async def expire(self, key, seconds):
        return True

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value


def share(minute: int, token: str, close: float) -> CompletedCandle:
    return replace(candle(minute, 389, 390, min(close, 388), close), instrument_token=token)


@pytest.mark.parametrize(("top", "expected"), [(2, {"C", "D"}), (None, {"A", "B", "C", "D"})])
async def test_only_the_strongest_volumes_may_trade_whatever_order_they_break_in(top, expected, monkeypatch):
    scanner = PaperScannerOrchestrator(get_settings(), FakeRedis())
    strategy = configured(top_by_opening_volume=top)
    volumes = {"A": 5.5, "B": 6.0, "C": 12.0, "D": 9.0}
    reached = []

    async def refuse(candle_, strategy_, decision, controls):
        reached.append(candle_.instrument_token)
        return "test stops here"

    monkeypatch.setattr(scanner, "_signal_block_reason", refuse)
    monkeypatch.setattr("app.services.scanner_orchestration.entry_gate", open_gate)
    rows: list[dict] = []
    for token, rvol in volumes.items():
        await scanner._evaluate_strategy(
            share(4, token, 388.85), {**indicators(rvol=rvol), "vwap": 389.0}, {}, CONTROLS, strategy, deferred_evaluations=rows
        )
    # The two weakest break first: first-come would have taken them.
    for token in volumes:
        await scanner._evaluate_strategy(
            share(5, token, 385.5),
            {**indicators(rvol=volumes[token]), "vwap": 389.0},
            {},
            CONTROLS,
            strategy,
            deferred_evaluations=rows,
        )
    assert set(reached) == expected
    turned_away = [row["reason"] for row in rows if "Not in today's top" in row["reason"]]
    assert len(turned_away) == 4 - len(expected)
    if top:
        assert "(#4 of 4)" in turned_away[0]


@asynccontextmanager
async def open_gate(redis, session_date):
    yield SimpleNamespace(held=True, block_reason=None)


async def test_a_share_with_no_standing_is_not_selected():
    scanner = PaperScannerOrchestrator(get_settings(), FakeRedis())
    chosen = await scanner._gf5_selection(share(5, "A", 385.5), configured(top_by_opening_volume=3))
    assert chosen["gf5_selected"] is False
    decision = extra.evaluate_gap_fade_5m(
        share(5, "A", 385.5), indicators(), {}, {**CONTROLS, **chosen}, extra.GF5_ARMED
    )
    assert decision.next_state == extra.GF5_DONE and "unranked" in decision.reason


# --- the published rule: sell the moment the low breaks, price bands ignored -----


def published(**extra_fields) -> dict:
    """The effective controls of a strategy set to the Trade Talks rules."""
    base = {k: v for k, v in CONTROLS.items() if k != "exit_rules"}
    return configured(
        entry_trigger="LOW_BREAK",
        skip_near_price_band=False,
        minimum_rr=1.5,
        max_position_value=100_000,
        exit_rules={
            "target_rr": 1.5,
            "min_stop_distance_percent": 0.0,
            "stop_atr_multiple": 0.1,
            "trailing_rule": "NONE",
            "square_off_time": "15:15",
        },
        **extra_fields,
    ).effective_controls(base)


def jbma() -> dict:
    """JBMA on 24 December 2026, from the exchange's own candles."""
    first = {"open": 507.0, "high": 513.0, "low": 495.1, "close": 497.7, "rvol": 117.6, "complete": True}
    return {"opening_5m": first, "prior_day": {"close": 492.45}, "atr": None, "vwap": 502.0}


def test_it_takes_the_published_jbma_trade_at_the_published_prices():
    armed = extra.evaluate_gap_fade_5m(candle(4, 498, 499, 497, 497.7), jbma(), {}, published(), AWAITING)
    assert armed.next_state == extra.GF5_ARMED
    signal = extra.evaluate_gap_fade_5m(candle(5, 497.65, 497.8, 488.0, 490.4), jbma(), {}, published(), armed.next_state)
    assert (signal.entry_price, signal.stop_price, signal.target_price) == (
        Decimal("495.1"),
        Decimal("513.0"),
        Decimal("468.25"),
    )
    assert signal.quantity == 41  # Rs 750 over a Rs 17.90 stop


def test_the_saved_strategy_still_skips_jbma_for_its_price_band():
    decision = run(candle(4, 498, 499, 497, 497.7), jbma(), AWAITING)
    assert decision.next_state == extra.GF5_DONE and "price band" in decision.reason


def test_a_minute_that_opens_below_the_low_sells_at_its_open_not_at_the_low():
    signal = extra.evaluate_gap_fade_5m(candle(5, 385, 385.5, 384, 385.2), {**indicators(), "vwap": 389.0}, {}, published(), extra.GF5_ARMED)
    assert signal.entry_price == Decimal("385")


def test_touching_the_low_is_not_breaking_it():
    waiting = extra.evaluate_gap_fade_5m(
        candle(5, 388, 389, 386.25, 387), {**indicators(), "vwap": 389.0}, {}, published(), extra.GF5_ARMED
    )
    assert waiting.next_state == extra.GF5_ARMED and waiting.side is None


def test_the_defaults_are_the_rules_already_running():
    controls = configured().effective_controls({"account_capital": 100_000})
    assert controls["entry_trigger"] == "CANDLE_CLOSE" and controls["skip_near_price_band"] is True
    other = StrategyConfiguration(name="Another", strategy_type=extra.GAP_FADE_VWAP_VERSION)
    assert "entry_trigger" not in other.effective_controls({"account_capital": 100_000})


async def test_the_low_break_entry_runs_live_when_switched_live(monkeypatch):
    stored = [
        configured(entry_trigger="LOW_BREAK").model_copy(update={"live_orders": True}).model_dump(),
        configured().model_copy(update={"live_orders": True, "id": "close"}).model_dump(),
    ]

    class Session:
        async def get(self, _model, key):
            return SimpleNamespace(value=stored) if key == registry.STRATEGIES_KEY else None

    async def both(cls, session):
        return "BOTH"

    monkeypatch.setattr(registry.StrategyRegistry, "_desk_mode", classmethod(both))
    running = {item.id: item.live_orders for item in await registry.StrategyRegistry.enabled(Session())}
    assert running == {"gf5-test": True, "close": True}


async def test_it_can_be_switched_live_from_the_screen(monkeypatch):
    from app.services import demotion_rule

    saved = []

    async def stored(session):
        return {"gf5-test": configured(entry_trigger="LOW_BREAK")}

    async def persist(session, strategies, *_args):
        saved.extend(strategies)
        return strategies

    async def restart(*_args):
        return None

    monkeypatch.setattr(settings_routes, "_stored_strategies", stored)
    monkeypatch.setattr(settings_routes, "_persist_strategies", persist)
    monkeypatch.setattr(demotion_rule, "restart_count", restart)
    unconfirmed = settings_routes.StrategyModeRequest(mode="LIVE")
    with pytest.raises(HTTPException):
        await settings_routes.set_strategy_mode("gf5-test", unconfirmed, None, None)
    assert saved == []
    await settings_routes.set_strategy_mode(
        "gf5-test", settings_routes.StrategyModeRequest(mode="LIVE", confirm_live=True), None, None
    )
    assert [(item.live_orders, item.entry_trigger) for item in saved] == [(True, "LOW_BREAK")]

