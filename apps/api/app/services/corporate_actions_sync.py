"""Automated corporate-actions detection and idempotent sync into ``public.corporate_events``.

Closes Gap 3: prevents unadjusted split/bonus price drops (such as the ``TECHM`` 1:1 bonus on
2026-11-30) from leaving ``public.corporate_events`` empty or distorting swing/portfolio scores.

Two deterministic, read-safe detection paths feed the same idempotent upsert:

1. **Daily Candle Split Detector** (runs anywhere with PostgreSQL access, including NAS / VM 161):
   Scans stored daily ``market_candles`` for NIFTY 200 members and flags overnight price drops
   matching canonical NSE split/bonus ratios (``>= 1.5x``, which cannot occur under NSE price
   bands on normal sessions), guarded by a market-wide same-day cluster filter so missing-session
   artifacts never create false events.
2. **Exchange Bhavcopy Exact-Prevclose Sync** (backfill & audit):
   Reads official NSE EQ bhavcopy ``(close_{t-1}, prevclose_t, open_t)`` series keyed by ISIN.
   On NSE ex-dates, the exchange publishes an adjusted ``prevclose_t``; canonical split/bonus
   factors (within 4% of standard NSE ratios ``1.2x..10x``) are marked ``confirmed=True``, while
   non-standard major demerger ratios are logged with ``confirmed=False`` for operator review.
   Dates where ``>= 5`` unrelated stocks show a ``prevclose`` discrepancy on the same day (e.g.,
   a missing special trading session like Sunday Budget Day ``2026-02-01``) are rejected as
   calendar-gap artifacts.

Never touches live order submission or manual operator overrides (``source == 'manual'``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog, CorporateEvent
from app.services.code_changes import is_code_change
from app.services.market_calculations import CompletedCandle
from app.services.swing_data import (
    ADJUSTING_EVENTS,
    AUTO_MIN_FACTOR,
    FACTOR_TOLERANCE,
    STANDARD_FACTORS,
    load_daily_many,
    suspected_splits,
)

# If >= this many unrelated instruments exhibit an adjustment jump on the exact same ex_date,
# treat the date as a missing-session / market-wide data gap rather than corporate actions.
MAX_SIMULTANEOUS_SAME_DAY = 4

# Maximum calendar gap between consecutive bars for automatic split confirmation.
MAX_CALENDAR_GAP_DAYS = 10

# Canonical NSE split & bonus price factors (old_close / new_prevclose).
CANONICAL_BHAVCOPY_FACTORS: tuple[tuple[Decimal, str], ...] = (
    (Decimal("10"), "SPLIT"),
    (Decimal("5"), "SPLIT"),
    (Decimal("4"), "SPLIT"),
    (Decimal("3"), "SPLIT"),
    (Decimal("2.5"), "SPLIT"),
    (Decimal("2"), "SPLIT"),
    (Decimal("1.5"), "BONUS"),
    (Decimal("1.333333"), "BONUS"),
    (Decimal("1.25"), "BONUS"),
    (Decimal("1.2"), "BONUS"),
)
BHAVCOPY_FACTOR_TOLERANCE = Decimal("0.025")
BHAVCOPY_PREVCLOSE_DIFF_MIN = 0.005
BHAVCOPY_MIN_EVENT_FACTOR = Decimal("1.20")


@dataclass(frozen=True)
class CorporateActionCandidate:
    instrument_token: str
    symbol: str
    event_type: str  # SPLIT | BONUS
    ex_date: date
    price_factor: Decimal
    confirmed: bool
    source: str
    note: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_token": self.instrument_token,
            "symbol": self.symbol,
            "event_type": self.event_type,
            "ex_date": self.ex_date.isoformat(),
            "price_factor": float(self.price_factor),
            "confirmed": self.confirmed,
            "source": self.source,
            "note": self.note,
        }


@dataclass
class CorporateActionsSyncReport:
    scanned_instruments: int = 0
    detected: int = 0
    inserted: int = 0
    updated: int = 0
    skipped_existing: int = 0
    skipped_market_gap_dates: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "scanned_instruments": self.scanned_instruments,
            "detected": self.detected,
            "inserted": self.inserted,
            "updated": self.updated,
            "skipped_existing": self.skipped_existing,
            "skipped_market_gap_dates": self.skipped_market_gap_dates,
            "events": self.events,
        }


def _match_canonical_factor(raw_factor: Decimal) -> tuple[Decimal, str] | None:
    best: tuple[Decimal, Decimal, str] | None = None
    for canonical, ev_type in CANONICAL_BHAVCOPY_FACTORS:
        rel_err = abs(raw_factor - canonical) / canonical
        if rel_err <= BHAVCOPY_FACTOR_TOLERANCE and (best is None or rel_err < best[0]):
            best = (rel_err, canonical, ev_type)
    if best is None:
        return None
    return best[1], best[2]


def _filter_market_gap_dates(
    candidates: list[CorporateActionCandidate],
    *,
    max_same_day: int = MAX_SIMULTANEOUS_SAME_DAY,
) -> tuple[list[CorporateActionCandidate], list[date]]:
    """Reject dates where ``> max_same_day`` distinct instruments jump simultaneously."""
    tokens_by_date: dict[date, set[str]] = defaultdict(set)
    for item in candidates:
        tokens_by_date[item.ex_date].add(item.instrument_token)
    bad_dates = sorted(d for d, toks in tokens_by_date.items() if len(toks) > max_same_day)
    bad_set = set(bad_dates)
    kept = [item for item in candidates if item.ex_date not in bad_set]
    return kept, bad_dates


def detect_candidates_from_candles(
    bars_by_token: dict[str, list[CompletedCandle]],
    symbols_by_token: dict[str, str],
    *,
    min_factor: Decimal = AUTO_MIN_FACTOR,
    max_same_day: int = MAX_SIMULTANEOUS_SAME_DAY,
) -> tuple[list[CorporateActionCandidate], list[date]]:
    """Detect high-confidence split/bonus events directly from stored daily OHLC candles.

    Only confirms overnight drops matching canonical NSE factors ``>= min_factor`` (default
    ``1.5x``) across consecutive trading sessions (``<= 10`` calendar days), after removing
    any market-wide same-day anomalies.
    """
    raw_candidates: list[CorporateActionCandidate] = []
    for token, bars in sorted(bars_by_token.items()):
        ordered = sorted(bars, key=lambda b: b.session_date)
        if len(ordered) < 2:
            continue
        prev_by_date = {ordered[i].session_date: ordered[i - 1] for i in range(1, len(ordered))}
        sym = symbols_by_token.get(token, token)
        for suspect in suspected_splits(ordered):
            if suspect.nearest_factor < min_factor:
                continue
            prev_bar = prev_by_date.get(suspect.ex_date)
            if prev_bar is None or (suspect.ex_date - prev_bar.session_date).days > MAX_CALENDAR_GAP_DAYS:
                continue
            ev_type = "BONUS" if suspect.nearest_factor == Decimal("1.5") else "SPLIT"
            raw_candidates.append(
                CorporateActionCandidate(
                    instrument_token=token,
                    symbol=sym,
                    event_type=ev_type,
                    ex_date=suspect.ex_date,
                    price_factor=suspect.nearest_factor.quantize(Decimal("0.000001")),
                    confirmed=True,
                    source="auto_candle_split_sync",
                    note=(
                        f"Auto-confirmed from daily candles: prev_close={suspect.previous_close} -> "
                        f"open={suspect.open} (jump={suspect.jump}x, canonical={suspect.nearest_factor}x)"
                    ),
                )
            )
    kept, bad_dates = _filter_market_gap_dates(raw_candidates, max_same_day=max_same_day)
    kept.sort(key=lambda item: (item.ex_date, item.symbol), reverse=True)
    return kept, bad_dates


def detect_candidates_from_bhavcopy_rows(
    rows: Iterable[tuple[Any, ...]],
    members_by_isin: dict[str, tuple[str, str]],
    members_by_symbol: dict[str, tuple[str, str]],
    *,
    max_same_day: int = MAX_SIMULTANEOUS_SAME_DAY,
) -> tuple[list[CorporateActionCandidate], list[date]]:
    """Detect exact exchange-adjusted corporate actions from NSE EQ bhavcopy tuples.

    ``rows`` yield ``(session_date, symbol, isin, open, high, low, close, prevclose, traded_value)``.
    ``members_by_isin`` maps ``ISIN -> (instrument_token, symbol)``.
    """
    by_token: dict[str, list[tuple[date, str, float, float, float]]] = defaultdict(list)
    symbol_for_token: dict[str, str] = {}

    for row in rows:
        day_raw, sym_raw, isin_raw, o_raw, _h, _lo, c_raw, pv_raw, _val = row
        isin = str(isin_raw or "").strip().upper()
        sym = str(sym_raw or "").strip().upper()
        matched = members_by_isin.get(isin) or members_by_symbol.get(sym)
        if matched is None:
            continue
        token, canonical_sym = matched
        d = day_raw if isinstance(day_raw, date) else date.fromisoformat(str(day_raw))
        by_token[token].append((d, canonical_sym, float(o_raw), float(c_raw), float(pv_raw)))
        symbol_for_token[token] = canonical_sym

    raw_candidates: list[CorporateActionCandidate] = []
    # Also track ALL exchange prevclose jumps across the scanned universe so a missing
    # exchange session (e.g. Sunday Budget Day 2026-02-01) is caught even when most stocks
    # had <20% moves!
    all_prevclose_mismatch_tokens: dict[date, set[str]] = defaultdict(set)

    for token, series in sorted(by_token.items()):
        series.sort(key=lambda x: x[0])
        sym = symbol_for_token[token]
        for idx in range(1, len(series)):
            prev_d, _ps, _po, prev_c, _ppv = series[idx - 1]
            curr_d, _cs, curr_o, _curr_c, curr_pv = series[idx]
            if prev_c <= 0 or curr_pv <= 0:
                continue
            if (curr_d - prev_d).days > MAX_CALENDAR_GAP_DAYS:
                continue
            rel_diff = abs(curr_pv / prev_c - 1.0)
            if rel_diff <= BHAVCOPY_PREVCLOSE_DIFF_MIN:
                continue
            all_prevclose_mismatch_tokens[curr_d].add(token)
            raw_factor = Decimal(str(round(prev_c / curr_pv, 6)))
            if raw_factor < BHAVCOPY_MIN_EVENT_FACTOR:
                continue
            matched_canon = _match_canonical_factor(raw_factor)
            if matched_canon is not None:
                canonical_factor, ev_type = matched_canon
                raw_candidates.append(
                    CorporateActionCandidate(
                        instrument_token=token,
                        symbol=sym,
                        event_type=ev_type,
                        ex_date=curr_d,
                        price_factor=canonical_factor.quantize(Decimal("0.000001")),
                        confirmed=True,
                        source="nse_bhavcopy_exact",
                        note=(
                            f"NSE bhavcopy exact prevclose: close({prev_d})={prev_c:.2f} -> "
                            f"prevclose({curr_d})={curr_pv:.2f} (raw={raw_factor:.4f}x, canonical={canonical_factor}x)"
                        ),
                    )
                )
            elif curr_o > 0 and abs(curr_o / curr_pv - 1.0) <= 0.15:
                # Non-standard corporate adjustment (e.g., demerger): log unconfirmed for operator review.
                raw_candidates.append(
                    CorporateActionCandidate(
                        instrument_token=token,
                        symbol=sym,
                        event_type="SPLIT",
                        ex_date=curr_d,
                        price_factor=raw_factor.quantize(Decimal("0.000001")),
                        confirmed=False,
                        source="nse_bhavcopy_review",
                        note=(
                            f"Non-standard NSE adjustment/demerger for review: close({prev_d})={prev_c:.2f} -> "
                            f"prevclose({curr_d})={curr_pv:.2f}, open={curr_o:.2f} (factor={raw_factor:.4f}x)"
                        ),
                    )
                )

    bad_dates = sorted(d for d, toks in all_prevclose_mismatch_tokens.items() if len(toks) > max_same_day)
    bad_set = set(bad_dates)
    kept = [item for item in raw_candidates if item.ex_date not in bad_set]
    kept.sort(key=lambda item: (item.ex_date, item.symbol), reverse=True)
    return kept, bad_dates


async def upsert_corporate_events(
    session: AsyncSession,
    candidates: list[CorporateActionCandidate],
    *,
    dry_run: bool = False,
    record_audit: bool = True,
    scanned_instruments: int = 0,
    skipped_market_gap_dates: list[date] | None = None,
) -> CorporateActionsSyncReport:
    """Idempotently persist ``candidates`` into ``public.corporate_events``.

    Never overwrites manual entries (``source == 'manual'``) or already-confirmed entries.
    """
    report = CorporateActionsSyncReport(
        scanned_instruments=scanned_instruments,
        detected=len(candidates),
        skipped_market_gap_dates=[d.isoformat() for d in (skipped_market_gap_dates or [])],
    )
    # A split that changed the share's code is in ``code_changes.csv``, and the new
    # code's history is already adjusted: an event here would adjust it twice.
    candidates = [c for c in candidates if not is_code_change(c.instrument_token, c.ex_date)]
    if not candidates:
        return report

    tokens = sorted({c.instrument_token for c in candidates})
    existing_rows = list(
        (
            await session.scalars(
                select(CorporateEvent).where(
                    CorporateEvent.instrument_token.in_(tokens),
                    CorporateEvent.event_type.in_(ADJUSTING_EVENTS),
                )
            )
        ).all()
    )
    by_token_date: dict[tuple[str, date], CorporateEvent] = {
        (row.instrument_token, row.ex_date): row for row in existing_rows
    }

    for cand in candidates:
        key = (cand.instrument_token, cand.ex_date)
        existing = by_token_date.get(key)
        if existing is not None:
            if existing.source == "manual" or existing.confirmed:
                report.skipped_existing += 1
                continue
            if cand.confirmed and not existing.confirmed:
                report.updated += 1
                report.events.append({**cand.as_dict(), "action": "would_update" if dry_run else "updated"})
                if not dry_run:
                    existing.price_factor = cand.price_factor
                    existing.confirmed = True
                    existing.source = cand.source
                    existing.note = cand.note[:255]
            else:
                report.skipped_existing += 1
            continue

        report.inserted += 1
        report.events.append({**cand.as_dict(), "action": "would_insert" if dry_run else "inserted"})
        if not dry_run:
            row = CorporateEvent(
                instrument_token=cand.instrument_token,
                symbol=cand.symbol[:40],
                event_type=cand.event_type,
                ex_date=cand.ex_date,
                price_factor=cand.price_factor,
                confirmed=cand.confirmed,
                source=cand.source[:60],
                note=cand.note[:255],
            )
            session.add(row)
            by_token_date[key] = row

    if not dry_run and record_audit and (report.inserted > 0 or report.updated > 0):
        session.add(
            AuditLog(
                user_id=None,
                event_type="corporate_events.auto_synced",
                metadata_json={
                    "scanned_instruments": report.scanned_instruments,
                    "detected": report.detected,
                    "inserted": report.inserted,
                    "updated": report.updated,
                    "skipped_existing": report.skipped_existing,
                    "skipped_market_gap_dates": report.skipped_market_gap_dates,
                },
            )
        )
    return report


async def sync_corporate_actions_from_db_candles(
    session: AsyncSession,
    members: Iterable[Any],
    *,
    from_date: date | None = None,
    to_date: date | None = None,
    dry_run: bool = False,
) -> CorporateActionsSyncReport:
    """Scan stored daily ``market_candles`` for ``members`` and upsert confirmed splits/bonuses."""
    member_list = list(members)
    symbols_by_token = {m.instrument_token: m.symbol for m in member_list}
    loaded = await load_daily_many(session, symbols_by_token, from_date=from_date, to_date=to_date)
    bars_by_token = {token: bars for token, bars in loaded.items() if len(bars) >= 2}

    candidates, bad_dates = detect_candidates_from_candles(bars_by_token, symbols_by_token)
    return await upsert_corporate_events(
        session,
        candidates,
        dry_run=dry_run,
        scanned_instruments=len(member_list),
        skipped_market_gap_dates=bad_dates,
    )


__all__ = [
    "AUTO_MIN_FACTOR",
    "BHAVCOPY_FACTOR_TOLERANCE",
    "CANONICAL_BHAVCOPY_FACTORS",
    "CorporateActionCandidate",
    "CorporateActionsSyncReport",
    "FACTOR_TOLERANCE",
    "MAX_CALENDAR_GAP_DAYS",
    "MAX_SIMULTANEOUS_SAME_DAY",
    "STANDARD_FACTORS",
    "detect_candidates_from_bhavcopy_rows",
    "detect_candidates_from_candles",
    "sync_corporate_actions_from_db_candles",
    "upsert_corporate_events",
]
