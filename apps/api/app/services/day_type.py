"""What kind of day the index is having: trend up, trend down, range, or stand aside.

A professional intraday trader decides this before taking a setup, and lets it
choose which setups are allowed: a breakout with the trend on a trend day, a
fade back into the range on a range day, nothing at all on a day the opening
range has already spent a whole day's movement.

**Advisory only.** Nothing in the scanner, the strategies, the paper engine or
the live path reads this. It is computed beside them, stored in Redis and shown
on the Market page, so that its verdicts can be judged against the record
(``scripts/day_type_history.py``) before anything is allowed to act on them.
It is deliberately independent of ``MARKET_REGIME_ENABLED``, which does gate
entries when it is on.

The classification uses only the NIFTY 50 benchmark's completed candles, the
prior sessions' daily candles, breadth across the scanned shares, and India
VIX when it is streamed. It is a pure function of those, so the history script
reproduces exactly what the live screen showed on any past day.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

from redis.asyncio import Redis

from app.core.config import Settings
from app.services.market_calculations import india_vix_state, market_breadth
from app.services.market_regime import REGIME_TTL_SECONDS, _breadth_key, _vix_level
from app.services.trading_calendar import MARKET_TIMEZONE

DAY_TYPE_VERSION = "day-type-v1"
DAY_TYPE_KEY = "market:day_type"
DAY_TYPE_LOG_PREFIX = "market:day_type:log:"

TREND_UP = "TREND_UP"
TREND_DOWN = "TREND_DOWN"
RANGE = "RANGE"
VOLATILE = "VOLATILE"
UNDECIDED = "UNDECIDED"

# Measured, not fitted to profit: on 861 sessions (Jan 2022 - Jun 2025, the
# holdout untouched) no threshold made the 10:00 AM call predict the rest of
# the day -- the best trend-up continuation was +0.06 ATR at t 1.1, trend-down
# none, range days no reversion. These are the middle of that grid. The type
# describes the morning; it does not forecast the afternoon, which is why it
# stays advisory until a setup-level test says otherwise.
TREND_MIN_EFFICIENCY = 0.3
TREND_MIN_BREADTH = 0.55
VOLATILE_OPENING_RANGE_ATR = 0.9


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def classify_day(
    benchmark_values: dict,
    *,
    vix_state: dict | None = None,
    breadth: dict | None = None,
) -> dict[str, object]:
    """Classify the session so far from the benchmark's indicator snapshot.

    Returns the day type, the sides a setup may take on it, and every reason
    that decided it, so the screen can say why and not only what.
    """
    opening = benchmark_values.get("opening_range") or {}
    trend = benchmark_values.get("session_trend") or {}
    last_close = _number(benchmark_values.get("last_close"))
    or_high = _number(opening.get("high"))
    or_low = _number(opening.get("low"))
    daily_atr = _number(benchmark_values.get("daily_atr"))
    efficiency = _number(trend.get("efficiency"))
    move = _number(trend.get("move_percent"))
    breadth_ratio = _number((breadth or {}).get("ratio"))
    vix_name = (vix_state or {}).get("state")

    or_width_atr = (
        round((or_high - or_low) / daily_atr, 4)
        if or_high is not None and or_low is not None and daily_atr and daily_atr > 0
        else None
    )
    metrics = {
        "last_close": last_close,
        "opening_range_high": or_high,
        "opening_range_low": or_low,
        "opening_range_atr": or_width_atr,
        "gap_percent": _number(benchmark_values.get("gap_percent")),
        "move_percent": move,
        "efficiency": efficiency,
        "breadth_ratio": breadth_ratio,
        "vix_level": _number((vix_state or {}).get("level")),
        "vix_state": vix_name,
    }
    reasons: list[str] = []

    def verdict(day_type: str, sides: list[str]) -> dict[str, object]:
        return {"day_type": day_type, "allowed_sides": sides, "reasons": reasons, "metrics": metrics}

    if vix_name == "EXTREME":
        reasons.append("India VIX is extreme")
        return verdict(VOLATILE, [])
    if not opening.get("complete") or or_high is None or or_low is None or last_close is None:
        reasons.append("Opening range not complete yet")
        return verdict(UNDECIDED, [])
    if or_width_atr is not None and or_width_atr >= VOLATILE_OPENING_RANGE_ATR:
        reasons.append(f"Opening range is {or_width_atr:.2f}x the daily ATR: most of a day's movement is already spent")
        return verdict(VOLATILE, [])

    above = last_close > or_high
    below = last_close < or_low
    straight = efficiency is not None and efficiency >= TREND_MIN_EFFICIENCY
    if above:
        reasons.append("NIFTY is above its opening range")
    elif below:
        reasons.append("NIFTY is below its opening range")
    else:
        reasons.append("NIFTY is inside its opening range")
    if efficiency is not None:
        reasons.append(
            f"Move efficiency {efficiency:.2f} ({'directional' if straight else 'choppy'}, "
            f"trend needs {TREND_MIN_EFFICIENCY:.2f})"
        )

    breadth_up = breadth_ratio is None or breadth_ratio >= TREND_MIN_BREADTH
    breadth_down = breadth_ratio is None or breadth_ratio <= 1 - TREND_MIN_BREADTH
    if breadth_ratio is not None:
        reasons.append(f"{breadth_ratio * 100:.0f}% of scanned shares are above their VWAP")

    if above and straight and (move or 0) > 0:
        if breadth_up:
            return verdict(TREND_UP, ["LONG"])
        reasons.append("Breadth does not confirm the move up")
    elif below and straight and (move or 0) < 0:
        if breadth_down:
            return verdict(TREND_DOWN, ["SHORT"])
        reasons.append("Breadth does not confirm the move down")
    return verdict(RANGE, ["LONG", "SHORT"])


def _today() -> date:
    return datetime.now(MARKET_TIMEZONE).date()


async def compute_and_store_day_type(
    redis: Redis,
    settings: Settings,
    session_date: date,
    benchmark_values: dict,
) -> dict | None:
    """Classify today from the latest benchmark snapshot and keep it in Redis.

    A backfill replaying an earlier session goes through the same candle path;
    it is skipped here so a past day never overwrites today's verdict.
    """
    if session_date != _today():
        return None
    raw_breadth = await redis.hgetall(_breadth_key(session_date))
    above = sum(1 for value in raw_breadth.values() if value == "1")
    breadth = market_breadth(above, len(raw_breadth))
    vix = india_vix_state(
        await _vix_level(redis, settings),
        None,
        calm_below=settings.india_vix_calm_below,
        stressed_above=settings.india_vix_stressed_above,
        extreme_above=settings.india_vix_extreme_above,
    )
    result = classify_day(benchmark_values, vix_state=vix, breadth=breadth)
    now = datetime.now(UTC).isoformat()
    result.update({"version": DAY_TYPE_VERSION, "session_date": session_date.isoformat(), "computed_at": now})

    previous_raw = await redis.get(DAY_TYPE_KEY)
    previous = None
    if previous_raw:
        try:
            stored = json.loads(previous_raw)
            if stored.get("session_date") == session_date.isoformat():
                previous = stored.get("day_type")
        except (json.JSONDecodeError, AttributeError):
            previous = None
    if previous != result["day_type"]:
        log_key = f"{DAY_TYPE_LOG_PREFIX}{session_date.isoformat()}"
        await redis.rpush(log_key, json.dumps({"at": now, "from": previous, "to": result["day_type"]}))
        await redis.expire(log_key, REGIME_TTL_SECONDS)
    await redis.set(DAY_TYPE_KEY, json.dumps(result), ex=REGIME_TTL_SECONDS)
    return result


async def read_day_type(redis: Redis) -> tuple[dict | None, list[dict]]:
    """The stored verdict for today, and the order it changed in."""
    raw = await redis.get(DAY_TYPE_KEY)
    if not raw:
        return None, []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None, []
    if data.get("session_date") != _today().isoformat():
        return None, []
    changes: list[dict] = []
    for item in await redis.lrange(f"{DAY_TYPE_LOG_PREFIX}{data['session_date']}", 0, -1):
        try:
            changes.append(json.loads(item))
        except (json.JSONDecodeError, TypeError):
            continue
    return data, changes
