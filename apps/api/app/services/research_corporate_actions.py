"""Automated corporate-actions detection & point-in-time constituent validation.

RESEARCH ONLY. Operates on historical NSE daily bhavcopy rows (from Parquet or CSV)
and compares detected corporate actions / point-in-time universes against static
watchlists and ``public.corporate_events`` without mutating live trading state.

Key mechanics:
1. **Exchange-adjusted prevclose detection**: On NSE ex-dates for splits, bonuses,
   and major demergers, the exchange publishes an adjusted ``prevclose`` on day ``t``
   while day ``t-1`` carries the unadjusted ``close``. Whenever
   ``abs(prevclose_t / close_{t-1} - 1) > 0.005``, the exact adjustment ratio is
   ``prevclose_t / close_{t-1}`` (so price factor = ``close_{t-1} / prevclose_t``,
   e.g. ``2.0`` for a 1:2 split or 1:1 bonus).
2. **Unadjusted overnight gap fallback**: If ``prevclose`` is missing or unadjusted
   but ``open_t / close_{t-1}`` falls outside ``[0.72, 1.60]``, flag a
   ``SUSPECTED_GAP_ACTION`` so unadjusted splits (such as the TECHM 2:1 artifact
   observed in swing paper) never silently corrupt backtests or swing history.
3. **ISIN-keyed continuity & symbol rename tracking**: NSE symbols change
   (``ZOMATO -> ETERNAL``, ``LTIM -> LTM``, ``TATAMOTORS -> TMPV``) while ISIN
   remains stable (or changes on demerger/split). Grouping by ISIN tracks renames
   cleanly and prevents silent series breaks.
4. **Point-in-time (PIT) Top-N universe**: Ranks NSE EQ stocks on date ``d`` using
   ONLY rolling median traded value over sessions ``<= d``, preserving stocks that
   were later delisted or dropped from NIFTY 200 to eliminate survivorship bias.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from statistics import median
from typing import Any

EXCHANGE_PREVCLOSE_TOLERANCE = 0.005  # 0.5% diff between prevclose_t and close_{t-1}
GAP_ANOMALY_LOW = 0.72
GAP_ANOMALY_HIGH = 1.60

# Canonical NSE split / bonus rational factors for human-readable classification.
_KNOWN_FACTORS: tuple[tuple[float, str], ...] = (
    (10.0, "SPLIT_10_FOR_1"),
    (5.0, "SPLIT_5_FOR_1"),
    (4.0, "SPLIT_4_FOR_1"),
    (3.0, "SPLIT_OR_BONUS_3_FOR_1"),
    (2.5, "SPLIT_OR_BONUS_5_FOR_2"),
    (2.0, "SPLIT_2_FOR_1_OR_BONUS_1_FOR_1"),
    (1.5, "BONUS_1_FOR_2"),
    (1.3333, "BONUS_1_FOR_3"),
    (1.25, "BONUS_1_FOR_4"),
    (1.2, "BONUS_1_FOR_5"),
)


@dataclass(frozen=True)
class DailyBhavBar:
    session_date: date
    symbol: str
    isin: str
    open: float
    high: float
    low: float
    close: float
    prevclose: float
    traded_value: float


@dataclass(frozen=True)
class DetectedCorporateAction:
    isin: str
    symbol: str
    ex_date: date
    prev_date: date
    prev_close: float
    exchange_prevclose: float
    ex_open: float
    price_factor: float  # > 1 means pre-ex prices are divided by price_factor
    multiplier: float  # pre-ex prices multiplied by multiplier (= 1 / price_factor)
    classification: str
    confidence: str  # EXACT_EXCHANGE_PREVCLOSE | SUSPECTED_GAP_ACTION

    def as_dict(self) -> dict[str, Any]:
        return {
            "isin": self.isin,
            "symbol": self.symbol,
            "ex_date": self.ex_date.isoformat(),
            "prev_date": self.prev_date.isoformat(),
            "prev_close": round(self.prev_close, 4),
            "exchange_prevclose": round(self.exchange_prevclose, 4),
            "ex_open": round(self.ex_open, 4),
            "price_factor": round(self.price_factor, 4),
            "multiplier": round(self.multiplier, 6),
            "classification": self.classification,
            "confidence": self.confidence,
        }


@dataclass(frozen=True)
class SymbolRenameEvent:
    isin: str
    old_symbol: str
    new_symbol: str
    effective_date: date

    def as_dict(self) -> dict[str, Any]:
        return {
            "isin": self.isin,
            "old_symbol": self.old_symbol,
            "new_symbol": self.new_symbol,
            "effective_date": self.effective_date.isoformat(),
        }


def _classify_factor(price_factor: float) -> str:
    if price_factor < 1.0:
        return "REVERSE_SPLIT_OR_CONSOLIDATION"
    for canonical, label in _KNOWN_FACTORS:
        if abs(price_factor - canonical) / canonical <= 0.03:
            return label
    if price_factor >= 1.08:
        return "DEMERGER_OR_SPECIAL_ADJUSTMENT"
    return "MINOR_DIVIDEND_OR_RIGHTS_ADJUSTMENT"


def detect_corporate_actions(
    bars_by_isin: dict[str, list[DailyBhavBar]],
    *,
    min_price_factor_for_event: float = 1.08,
) -> tuple[list[DetectedCorporateAction], list[SymbolRenameEvent], dict[str, list[float]]]:
    """Detect corporate actions, symbol renames, and per-session back-adjustment multipliers.

    Returns ``(actions, renames, multipliers_by_isin)`` where ``multipliers_by_isin[isin][i]``
    multiplies raw prices at index ``i`` into a split/bonus-continuous adjusted series anchored
    to the latest session (multiplier = 1.0 on the final bar).
    """
    actions: list[DetectedCorporateAction] = []
    renames: list[SymbolRenameEvent] = []
    multipliers_by_isin: dict[str, list[float]] = {}

    for isin, raw_bars in sorted(bars_by_isin.items()):
        bars = sorted(raw_bars, key=lambda item: item.session_date)
        n = len(bars)
        if n == 0:
            multipliers_by_isin[isin] = []
            continue

        step_factors = [1.0] * n
        for idx in range(1, n):
            prev_bar = bars[idx - 1]
            curr_bar = bars[idx]

            if curr_bar.symbol != prev_bar.symbol:
                renames.append(
                    SymbolRenameEvent(
                        isin=isin,
                        old_symbol=prev_bar.symbol,
                        new_symbol=curr_bar.symbol,
                        effective_date=curr_bar.session_date,
                    )
                )

            if prev_bar.close <= 0:
                continue

            ratio = 1.0
            confidence: str | None = None
            if curr_bar.prevclose > 0 and abs(curr_bar.prevclose / prev_bar.close - 1.0) > EXCHANGE_PREVCLOSE_TOLERANCE:
                ratio = curr_bar.prevclose / prev_bar.close
                confidence = "EXACT_EXCHANGE_PREVCLOSE"
            else:
                open_gap = curr_bar.open / prev_bar.close
                if open_gap < GAP_ANOMALY_LOW or open_gap > GAP_ANOMALY_HIGH:
                    ratio = open_gap
                    confidence = "SUSPECTED_GAP_ACTION"

            if confidence is not None and ratio > 0:
                step_factors[idx] = ratio
                price_factor = 1.0 / ratio
                if price_factor >= min_price_factor_for_event or price_factor <= (1.0 / min_price_factor_for_event):
                    actions.append(
                        DetectedCorporateAction(
                            isin=isin,
                            symbol=curr_bar.symbol,
                            ex_date=curr_bar.session_date,
                            prev_date=prev_bar.session_date,
                            prev_close=prev_bar.close,
                            exchange_prevclose=curr_bar.prevclose,
                            ex_open=curr_bar.open,
                            price_factor=price_factor,
                            multiplier=ratio,
                            classification=_classify_factor(price_factor),
                            confidence=confidence,
                        )
                    )

        mults = [1.0] * n
        acc = 1.0
        for idx in range(n - 1, -1, -1):
            mults[idx] = acc
            acc *= step_factors[idx]
        multipliers_by_isin[isin] = mults

    actions.sort(key=lambda item: (item.ex_date, item.symbol), reverse=True)
    renames.sort(key=lambda item: (item.effective_date, item.new_symbol), reverse=True)
    return actions, renames, multipliers_by_isin


def group_bhavcopy_by_isin(rows: Iterable[tuple[Any, ...]]) -> dict[str, list[DailyBhavBar]]:
    """Convert ``DuckDBResearchEngine.query_bhavcopy`` tuples into ``DailyBhavBar`` series per ISIN."""
    grouped: dict[str, list[DailyBhavBar]] = defaultdict(list)
    for row in rows:
        day_s, symbol, isin, o, h, lo, c, pv, val = row
        key = isin or symbol
        grouped[key].append(
            DailyBhavBar(
                session_date=day_s if isinstance(day_s, date) else date.fromisoformat(str(day_s)),
                symbol=str(symbol),
                isin=str(isin),
                open=float(o),
                high=float(h),
                low=float(lo),
                close=float(c),
                prevclose=float(pv),
                traded_value=float(val),
            )
        )
    return dict(grouped)


def build_point_in_time_universe(
    bars_by_isin: dict[str, list[DailyBhavBar]],
    *,
    top_n: int = 200,
    lookback_sessions: int = 60,
    min_price: float = 50.0,
    min_history_sessions: int = 60,
) -> dict[date, list[tuple[str, str, float, int]]]:
    """Build strictly point-in-time Top-N NSE EQ universe for every session date.

    For each date ``d``, uses ONLY bars on sessions ``<= d`` (zero look-ahead),
    ranking by median traded value over the stock's trailing ``lookback_sessions``
    own sessions (requiring at least ``min_history_sessions`` prior sessions and
    raw close ``>= min_price``). Includes stocks later delisted or dropped.

    Returns ``{session_date: [(isin, symbol, median_value, rank), ...]}`` (1-indexed rank).
    """
    candidates_by_day: dict[date, list[tuple[float, str, str]]] = defaultdict(list)

    for isin, raw_bars in bars_by_isin.items():
        bars = sorted(raw_bars, key=lambda item: item.session_date)
        n = len(bars)
        if n < min_history_sessions:
            continue
        vals = [b.traded_value for b in bars]
        for idx in range(min_history_sessions - 1, n):
            bar = bars[idx]
            if bar.close < min_price:
                continue
            window_start = max(0, idx - lookback_sessions + 1)
            med_val = float(median(vals[window_start : idx + 1]))
            if med_val > 0:
                candidates_by_day[bar.session_date].append((med_val, isin, bar.symbol))

    universe: dict[date, list[tuple[str, str, float, int]]] = {}
    for day in sorted(candidates_by_day):
        ranked = sorted(candidates_by_day[day], key=lambda item: (-item[0], item[2], item[1]))
        universe[day] = [
            (isin, sym, round(med_val, 2), rank)
            for rank, (med_val, isin, sym) in enumerate(ranked[:top_n], start=1)
        ]
    return universe


def validate_pit_and_corporate_actions(
    pit_universe: dict[date, list[tuple[str, str, float, int]]],
    static_symbols: set[str],
    detected_actions: list[DetectedCorporateAction],
    renames: list[SymbolRenameEvent],
    *,
    recorded_corporate_events: Iterable[tuple[str, date]] = (),
) -> dict[str, Any]:
    """Quantify survivorship bias (PIT vs static list) and audit missing corporate events."""
    recorded_keys = {(sym.upper(), ex_d) for sym, ex_d in recorded_corporate_events}
    sorted_days = sorted(pit_universe)
    if not sorted_days:
        return {
            "sessions_evaluated": 0,
            "survivorship_audit": None,
            "corporate_actions_audit": {
                "detected_total": len(detected_actions),
                "recorded_in_db": len(recorded_keys),
                "missing_from_db": len(detected_actions),
                "symbol_renames_detected": len(renames),
            },
        }

    # Evaluate quarterly snapshots + overall union of PIT members
    all_pit_symbols: set[str] = set()
    all_pit_isins: set[str] = set()
    quarterly_checks: list[dict[str, Any]] = []
    seen_quarters: set[tuple[int, int]] = set()
    overlap_pcts: list[float] = []

    for day in sorted_days:
        members = pit_universe[day]
        syms = {sym for _isin, sym, _val, _r in members}
        isins = {isin for isin, _sym, _val, _r in members}
        all_pit_symbols |= syms
        all_pit_isins |= isins
        overlap = len(syms & static_symbols) / max(1, len(syms)) * 100.0
        overlap_pcts.append(overlap)
        q = (day.year, (day.month - 1) // 3 + 1)
        if q not in seen_quarters:
            seen_quarters.add(q)
            dropped_or_rotated = sorted(syms - static_symbols)
            quarterly_checks.append(
                {
                    "quarter": f"{q[0]}-Q{q[1]}",
                    "sample_date": day.isoformat(),
                    "pit_count": len(syms),
                    "overlap_with_static_pct": round(overlap, 2),
                    "non_static_count": len(dropped_or_rotated),
                    "sample_non_static": dropped_or_rotated[:8],
                }
            )

    pit_symbols_upper = {s.upper() for s in all_pit_symbols}
    pit_actions = [a for a in detected_actions if a.symbol.upper() in pit_symbols_upper or a.isin in all_pit_isins]
    exact_actions = [a for a in pit_actions if a.confidence == "EXACT_EXCHANGE_PREVCLOSE"]
    suspected_actions = [a for a in pit_actions if a.confidence == "SUSPECTED_GAP_ACTION"]
    missing_from_db = [a for a in exact_actions if (a.symbol.upper(), a.ex_date) not in recorded_keys]
    pit_renames = [r for r in renames if r.isin in all_pit_isins]

    return {
        "sessions_evaluated": len(sorted_days),
        "start_date": sorted_days[0].isoformat(),
        "end_date": sorted_days[-1].isoformat(),
        "survivorship_audit": {
            "static_universe_size": len(static_symbols),
            "unique_pit_symbols_total": len(all_pit_symbols),
            "unique_pit_isins_total": len(all_pit_isins),
            "pit_only_symbols_count": len(all_pit_symbols - static_symbols),
            "mean_daily_overlap_pct": round(sum(overlap_pcts) / len(overlap_pcts), 2),
            "min_daily_overlap_pct": round(min(overlap_pcts), 2),
            "quarterly_snapshots": quarterly_checks,
        },
        "corporate_actions_audit": {
            "detected_all_nse": len(detected_actions),
            "detected_in_pit_universe": len(pit_actions),
            "exact_exchange_actions_in_pit": len(exact_actions),
            "suspected_gap_actions_in_pit": len(suspected_actions),
            "recorded_in_db": len(recorded_keys),
            "missing_exact_actions_from_db": len(missing_from_db),
            "symbol_renames_in_pit": len(pit_renames),
            "recent_missing_actions": [a.as_dict() for a in missing_from_db[:25]],
            "sample_symbol_renames": [r.as_dict() for r in pit_renames[:15]],
        },
    }
