"""MEGA-15 VWAP-stretch fade: the strategy's rules, free of the database and the broker.

Research only (22 Dec 2026). Rules and gates: docs/research/mega15-prereg-2026-12-22.md.
Nothing here is registered with the scanner; ``scripts/mega15_study.py`` replays it over
1-minute files. Wiring it into the strategy registry for PAPER is a separate step, on
Shamseer's word, and only after the study passes.

Minute ``m`` counts 1-minute bars from 09:15 (m = 0). Sides: +1 long, -1 short.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

VERSION = "mega15-vwap-stretch-v1"

UNIVERSE = {
    "RELIANCE": "INE002A01018",
    "HDFCBANK": "INE040A01034",
    "ICICIBANK": "INE090A01021",
    "SBIN": "INE062A01020",
    "AXISBANK": "INE238A01034",
    "KOTAKBANK": "INE237A01036",
    "BAJFINANCE": "INE296A01032",
    "INFY": "INE009A01021",
    "TCS": "INE467B01029",
    "BHARTIARTL": "INE397D01024",
    "LT": "INE018A01030",
    "ITC": "INE154A01025",
    "M&M": "INE101A01026",
    "SUNPHARMA": "INE044A01036",
    "TATASTEEL": "INE081A01020",
}

FIRST_SIGNAL_MIN = 30  # bar opened 09:45
LAST_SIGNAL_MIN = 285  # bar opened 14:00
SQUARE_OFF_MIN = 345  # 15:00
DEFAULT_K = 0.5
ATR_SESSIONS = 14
STOP_BUFFER = 0.0005
MIN_STOP_PERCENT = 0.2
MAX_STOP_PERCENT = 1.5
REWARD_RISK = 2.0
MAX_TRADES_A_DAY = 3
MAX_LOSSES_A_DAY = 2
MAX_OPEN = 3


@dataclass(frozen=True)
class Bar:
    minute: int
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class Signal:
    side: int
    minute: int
    stop: float
    z: float


def range_atr_percent(day_ranges: list[tuple[float, float, float]]) -> float | None:
    """Mean of (high - low) / close over the last ATR_SESSIONS (high, low, close) days, in percent."""
    if len(day_ranges) < ATR_SESSIONS:
        return None
    recent = day_ranges[-ATR_SESSIONS:]
    values = [(h - lo) / c for h, lo, c in recent if c > 0]
    if len(values) < ATR_SESSIONS:
        return None
    return 100.0 * sum(values) / len(values)


class ShareDay:
    """One share's session: VWAP, the market anchor, the stretch and the arm/trigger state."""

    def __init__(self, atr_percent: float, k: float = DEFAULT_K) -> None:
        if atr_percent <= 0:
            raise ValueError("atr_percent must be positive")
        self.atr = atr_percent / 100.0
        self.k = k
        self._pv = 0.0
        self._v = 0.0
        self._isum = 0.0
        self._in = 0
        self.armed = 0  # the side a trigger would trade: -1 short, +1 long, 0 none
        self.extreme = 0.0
        self.done = False
        self._prev: Bar | None = None
        self.z = 0.0

    def mark_traded(self) -> None:
        self.done = True
        self.armed = 0

    def disarm(self) -> None:
        self.armed = 0

    def on_bar(self, bar: Bar, index_close: float) -> Signal | None:
        typical = (bar.high + bar.low + bar.close) / 3.0
        self._pv += typical * bar.volume
        self._v += bar.volume
        vwap = self._pv / self._v if self._v > 0 else bar.close
        self._isum += index_close
        self._in += 1
        anchor = self._isum / self._in
        rel = (bar.close / vwap - 1.0) - (index_close / anchor - 1.0)
        self.z = rel / self.atr

        signal = None
        prev, self._prev = self._prev, bar
        if self.done or not FIRST_SIGNAL_MIN <= bar.minute <= LAST_SIGNAL_MIN:
            return None
        if self.armed == -1:
            self.extreme = max(self.extreme, bar.high)
            if prev is not None and bar.close < prev.low and bar.close < bar.open:
                signal = Signal(-1, bar.minute, self.extreme * (1 + STOP_BUFFER), self.z)
                self.armed = 0
            elif self.z < self.k / 2:
                self.armed = 0
        elif self.armed == 1:
            self.extreme = min(self.extreme, bar.low)
            if prev is not None and bar.close > prev.high and bar.close > bar.open:
                signal = Signal(1, bar.minute, self.extreme * (1 - STOP_BUFFER), self.z)
                self.armed = 0
            elif self.z > -self.k / 2:
                self.armed = 0
        if self.armed == 0 and signal is None:
            if self.z >= self.k:
                self.armed, self.extreme = -1, bar.high
            elif self.z <= -self.k:
                self.armed, self.extreme = 1, bar.low
        return signal


def target_for(side: int, entry: float, stop: float, reward_risk: float = REWARD_RISK) -> float | None:
    """The 2R target, or None when the stop is on the wrong side or outside 0.2% .. 1.5% of the entry."""
    distance = (stop - entry) * -side
    if distance <= 0:
        return None
    percent = 100.0 * distance / entry
    if percent < MIN_STOP_PERCENT or percent > MAX_STOP_PERCENT:
        return None
    return entry + side * reward_risk * distance


def quantity(risk: float, entry: float, stop: float, exposure_left: float) -> int:
    distance = abs(entry - stop)
    if distance <= 0 or entry <= 0:
        return 0
    return max(0, min(math.floor(risk / distance), math.floor(exposure_left / entry)))


def exit_on_bar(side: int, stop: float, target: float, bar: Bar) -> tuple[float, str] | None:
    """Stop first, then target; a bar that opens beyond either fills at its open."""
    if side == -1:
        if bar.high >= stop:
            return max(stop, bar.open), "stop"
        if bar.low <= target:
            return min(target, bar.open), "target"
    else:
        if bar.low <= stop:
            return min(stop, bar.open), "stop"
        if bar.high >= target:
            return max(target, bar.open), "target"
    return None


class DayBook:
    """The account's daily limits: 3 trades, 3 open, no new entry after the 2nd loss has closed."""

    def __init__(self) -> None:
        self.trades = 0
        self.open = 0
        self.losses = 0

    def can_open(self) -> bool:
        return self.trades < MAX_TRADES_A_DAY and self.open < MAX_OPEN and self.losses < MAX_LOSSES_A_DAY

    def opened(self) -> None:
        self.trades += 1
        self.open += 1

    def cancelled(self) -> None:
        self.trades -= 1
        self.open -= 1

    def closed(self, net: float) -> None:
        self.open -= 1
        if net < 0:
            self.losses += 1


def charges(side: int, entry: float, exit_price: float, qty: int) -> float:
    """Upstox intraday equity charges for one round trip (as in the research lab)."""
    buy, sell = (entry, exit_price) if side == 1 else (exit_price, entry)
    bv, sv = buy * qty, sell * qty
    brokerage = min(0.0003 * bv, 20.0) + min(0.0003 * sv, 20.0)
    stt = 0.00025 * sv
    exchange = 0.0000307 * (bv + sv)
    sebi = 0.000001 * (bv + sv)
    gst = 0.18 * (brokerage + exchange + sebi)
    stamp = 0.00003 * bv
    return brokerage + stt + exchange + sebi + gst + stamp
