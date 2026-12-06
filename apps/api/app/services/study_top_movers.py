"""Top movers study: can the day's big movers be picked at 9:30, and does trading them pay?

Pre-registered in ``docs/research/top-movers-prereg-2026-12-07.md``; every constant below is
fixed there. Pure functions first (tested), then the file-reading passes the research job runs.

Pass 1 reads each share's one-minute files once and keeps one row per session: the opening
15 minutes, the close, and the previous close. Pass 2 ranks the eligible shares each day at
9:30, takes the top five, and simulates the five variants on those days' bars only. Nothing here
writes to the database; the job stores the summary on its own row.
"""

from __future__ import annotations

import csv
import gzip
import math
import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

# --- the registered constants --------------------------------------------------------------

SELECTION = (date(2023, 1, 2), date(2025, 12, 31))
HOLDOUT = (date(2026, 1, 1), date(2026, 11, 30))
TOP_K = 5
MIN_RELVOL = 2.0
MIN_R15 = 0.015
MAX_GAP = 0.15
CIRCUIT_GAP = 0.095
MIN_PRICE = 50.0
RELVOL_CAP = 10.0
RELVOL_LOOKBACK = 20
RELVOL_MIN_HISTORY = 10
MIN_OPENING_BARS = 10
MIN_RISK, MAX_RISK = 0.003, 0.05
TARGET_R = 2.0
COST = 0.0014
ELIGIBLE_RANK = 500
ELIGIBLE_VALUE = 2e8  # Rs 20 crore
ORB_LAST = "10:59"
EXIT_AT = "15:15"
VARIANTS = ("CONT_MKT", "CONT_HOLD", "CONT_ORB", "FADE_MKT", "FADE_BREAK")
QUALIFY_T, QUALIFY_TRADES = 2.58, 300
PASS_T, PASS_TRADES = 1.96, 100


# --- rows ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Day:
    """One share's session, as known at 9:30 (the opening fields) and at the close."""

    day: date
    key: str
    prev_close: float
    open: float
    hi15: float
    lo15: float
    close15: float
    vol15: float
    bars15: int
    close: float
    relvol: float | None = None

    @property
    def gap(self) -> float:
        return self.open / self.prev_close - 1

    @property
    def r15(self) -> float:
        return self.close15 / self.prev_close - 1

    @property
    def day_return(self) -> float:
        return self.close / self.prev_close - 1

    @property
    def score(self) -> float:
        return abs(self.r15) * min(self.relvol or 0.0, RELVOL_CAP)


Bar = tuple[str, float, float, float, float, float]  # hh:mm, open, high, low, close, volume


def parse_month(lines: Iterable[str]) -> dict[date, list[Bar]]:
    """A month file's bars by session, in time order. Fast: no Decimal, no datetime per row."""
    days: dict[date, list[Bar]] = defaultdict(list)
    for line in lines:
        if not line or line[0] != "2":
            continue
        at, o, h, lo, c, v = line.rstrip("\n").split(",")
        days[date(int(at[:4]), int(at[5:7]), int(at[8:10]))].append(
            (at[11:16], float(o), float(h), float(lo), float(c), float(v))
        )
    for bars in days.values():
        bars.sort()
    return days


def session_row(day: date, key: str, bars: list[Bar], prev_close: float) -> Day | None:
    opening = [bar for bar in bars if bar[0] < "09:30"]
    rest = [bar for bar in bars if bar[0] <= "15:29"]
    if not opening or not rest or opening[0][0] != "09:15":
        return None
    return Day(
        day=day,
        key=key,
        prev_close=prev_close,
        open=opening[0][1],
        hi15=max(bar[2] for bar in opening),
        lo15=min(bar[3] for bar in opening),
        close15=opening[-1][4],
        vol15=sum(bar[5] for bar in opening),
        bars15=len(opening),
        close=rest[-1][4],
    )


def with_relvol(rows: list[Day]) -> list[Day]:
    """Each row's opening volume against the median of the share's previous 20 sessions."""
    out: list[Day] = []
    history: list[float] = []
    for row in sorted(rows, key=lambda item: item.day):
        past = history[-RELVOL_LOOKBACK:]
        relvol = None
        if len(past) >= RELVOL_MIN_HISTORY:
            base = statistics.median(past)
            relvol = row.vol15 / base if base > 0 else None
        out.append(replace(row, relvol=relvol))
        history.append(row.vol15)
    return out


def candidates(rows: Iterable[Day], eligible: set[str]) -> list[Day]:
    """One day's top five by score, among eligible shares that pass the filters."""
    passing = [
        row
        for row in rows
        if row.key in eligible
        and row.prev_close >= MIN_PRICE
        and row.relvol is not None
        and row.relvol >= MIN_RELVOL
        and abs(row.r15) >= MIN_R15
        and abs(row.gap) < MAX_GAP
        and row.bars15 >= MIN_OPENING_BARS
    ]
    return sorted(passing, key=lambda row: (-row.score, row.key))[:TOP_K]


# --- one trade -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Trade:
    day: date
    key: str
    variant: str
    side: int
    entry_time: str
    entry: float
    stop: float
    exit: float
    reason: str
    gross_r: float
    cost_r: float

    @property
    def net_r(self) -> float:
        return self.gross_r - self.cost_r

    def net_at(self, multiple: float) -> float:
        return self.gross_r - self.cost_r * multiple


def _walk(bars: list[Bar], start: int, side: int, entry: float, stop: float, target: float | None) -> tuple[float, str]:
    """Exit price and reason from bar index ``start`` on. Stop first when a bar touches both."""
    for hhmm, o, h, lo, _c, _v in bars[start:]:
        if hhmm >= EXIT_AT:
            return o, "time"
        if side > 0:
            if lo <= stop:
                return min(stop, o), "stop"
            if target is not None and h >= target:
                return max(target, o), "target"
        else:
            if h >= stop:
                return max(stop, o), "stop"
            if target is not None and lo <= target:
                return min(target, o), "target"
    return bars[-1][4], "last_bar"


def simulate(row: Day, bars: list[Bar], variant: str) -> Trade | None:
    """One variant on one candidate day. None when the rule gives no trade."""
    direction = 1 if row.r15 > 0 else -1
    after = [i for i, bar in enumerate(bars) if bar[0] >= "09:30"]
    if not after:
        return None
    first = after[0]
    entry_bar = bars[first]
    if abs(row.gap) >= CIRCUIT_GAP and entry_bar[2] == entry_bar[3]:
        return None
    if variant in ("CONT_MKT", "CONT_HOLD", "FADE_MKT"):
        side = direction if variant != "FADE_MKT" else -direction
        entry = entry_bar[1]
        stop = row.lo15 if side > 0 else row.hi15
        start, entry_time = first, entry_bar[0]
    else:
        side = direction if variant == "CONT_ORB" else -direction
        trigger = row.hi15 if side > 0 else row.lo15
        stop = row.lo15 if side > 0 else row.hi15
        hit = None
        for i in after:
            hhmm, o, h, lo, _c, _v = bars[i]
            if hhmm > ORB_LAST:
                break
            if (side > 0 and h > trigger) or (side < 0 and lo < trigger):
                hit = i
                entry = max(trigger, o) if side > 0 else min(trigger, o)
                break
        if hit is None:
            return None
        start, entry_time = hit, bars[hit][0]
    risk = (entry - stop) * side
    if risk <= 0 or not MIN_RISK <= risk / entry <= MAX_RISK:
        return None
    target = None if variant == "CONT_HOLD" else entry + side * TARGET_R * risk
    exit_price, reason = _walk(bars, start, side, entry, stop, target)
    return Trade(
        day=row.day,
        key=row.key,
        variant=variant,
        side=side,
        entry_time=entry_time,
        entry=entry,
        stop=stop,
        exit=exit_price,
        reason=reason,
        gross_r=(exit_price - entry) * side / risk,
        cost_r=COST * entry / risk,
    )


# --- statistics ----------------------------------------------------------------------------


def stats(values: list[float]) -> dict:
    n = len(values)
    if n == 0:
        return {"trades": 0, "mean": None, "se": None, "t": None, "win": None}
    mean = sum(values) / n
    se = math.sqrt(sum((x - mean) ** 2 for x in values) / (n - 1) / n) if n > 1 else None
    return {
        "trades": n,
        "mean": mean,
        "se": se,
        "t": mean / se if se else None,
        "win": sum(1 for x in values if x > 0) / n,
    }


def summarise(trades: list[Trade]) -> dict:
    """Per variant: net R overall, at 1.5x and 2x costs, long/short, by year and by exit reason."""
    out: dict[str, dict] = {}
    for variant in VARIANTS:
        mine = [t for t in trades if t.variant == variant]
        years = sorted({t.day.year for t in mine})
        out[variant] = {
            **stats([t.net_r for t in mine]),
            "gross": stats([t.gross_r for t in mine])["mean"],
            "mean_cost_r": (sum(t.cost_r for t in mine) / len(mine)) if mine else None,
            "at_1_5x": stats([t.net_at(1.5) for t in mine])["mean"],
            "at_2x": stats([t.net_at(2.0) for t in mine])["mean"],
            "long": stats([t.net_r for t in mine if t.side > 0]),
            "short": stats([t.net_r for t in mine if t.side < 0]),
            "by_year": {str(y): stats([t.net_r for t in mine if t.day.year == y]) for y in years},
            "exits": {r: sum(1 for t in mine if t.reason == r) for r in sorted({t.reason for t in mine})},
        }
    return out


def choose(summary: dict) -> dict:
    """The registered selection rule: best mean net R, and whether it qualifies for the holdout."""
    ranked = sorted(
        (v for v in VARIANTS if summary[v]["mean"] is not None), key=lambda v: summary[v]["mean"], reverse=True
    )
    if not ranked:
        return {"variant": None, "qualifies": False, "reasons": ["no trades"]}
    best = ranked[0]
    s = summary[best]
    years_positive = sum(1 for y in s["by_year"].values() if (y["mean"] or 0) > 0)
    reasons = []
    if s["trades"] < QUALIFY_TRADES:
        reasons.append(f"{s['trades']} trades < {QUALIFY_TRADES}")
    if (s["t"] or 0) < QUALIFY_T:
        reasons.append(f"t {s['t'] if s['t'] is None else round(s['t'], 2)} < {QUALIFY_T}")
    if (s["at_1_5x"] or 0) <= 0:
        reasons.append("not positive at 1.5x costs")
    if years_positive < 2:
        reasons.append(f"positive in {years_positive} of {len(s['by_year'])} years")
    return {"variant": best, "qualifies": not reasons, "reasons": reasons, "years_positive": years_positive}


def verdict(stat: dict) -> dict:
    """The registered holdout rule."""
    reasons = []
    if stat["trades"] < PASS_TRADES:
        reasons.append(f"{stat['trades']} trades < {PASS_TRADES}")
    if (stat["t"] or 0) < PASS_T or (stat["mean"] or 0) <= 0:
        reasons.append("mean net R not above zero at t >= 1.96")
    if (stat["at_1_5x"] or 0) <= 0:
        reasons.append("not positive at 1.5x costs")
    return {"verdict": "PASS" if not reasons else "FAIL", "reasons": reasons}


def prediction(days: dict[date, list[Day]], picks: dict[date, list[Day]]) -> dict:
    """How often the 9:30 top five were among the day's actual top ten movers, against chance."""
    hits = picked = 0
    chance = 0.0
    direction_right = direction_n = 0
    for day, rows in days.items():
        chosen = picks.get(day) or []
        if not chosen or len(rows) < 20:
            continue
        top = {row.key for row in sorted(rows, key=lambda row: -abs(row.day_return))[:10]}
        hits += sum(1 for row in chosen if row.key in top)
        picked += len(chosen)
        chance += len(chosen) * 10 / len(rows)
        for row in chosen:
            direction_n += 1
            direction_right += (row.r15 > 0) == (row.day_return > 0)
    return {
        "picks": picked,
        "in_top10": hits,
        "hit_rate": hits / picked if picked else None,
        "chance_rate": chance / picked if picked else None,
        "direction_right": direction_right / direction_n if direction_n else None,
    }


# --- eligibility from the bhavcopy ---------------------------------------------------------------


def eligibility(files: list[tuple[date, Path]]) -> dict[date, set[str]]:
    """For each session: the ISINs whose median value over the 20 sessions before it is >= Rs 20 cr
    and ranks in the top 500 (EQ, no ETFs)."""
    values: dict[str, dict[date, float]] = defaultdict(dict)
    sessions: list[date] = []
    for day, path in sorted(files):
        sessions.append(day)
        with gzip.open(path, "rt") as handle:
            for row in csv.DictReader(handle):
                if row["series"] != "EQ" or row["isin"].startswith("INF"):
                    continue
                try:
                    values[row["isin"]][day] = float(row["value"])
                except ValueError:
                    continue
    out: dict[date, set[str]] = {}
    for i in range(RELVOL_LOOKBACK, len(sessions)):
        window = sessions[i - RELVOL_LOOKBACK : i]
        ranked = []
        for isin, series in values.items():
            med = statistics.median(series.get(d, 0.0) for d in window)
            if med >= ELIGIBLE_VALUE:
                ranked.append((med, isin))
        ranked.sort(reverse=True)
        out[sessions[i]] = {isin for _m, isin in ranked[:ELIGIBLE_RANK]}
    return out


def bhav_files(folder: Path) -> list[tuple[date, Path]]:
    return [(date.fromisoformat(p.name[:10]), p) for p in sorted(folder.glob("*.csv.gz"))]


# --- the passes over the dataset ----------------------------------------------------------------


def isin_of(key: str) -> str:
    return key.split("|", 1)[1] if "|" in key else key


def share_dir(dataset_root: Path, key: str) -> Path:
    return dataset_root / key.replace("|", "_").replace("/", "_").replace(" ", "_")


def read_month(path: Path) -> dict[date, list[Bar]]:
    with gzip.open(path, "rt") as handle:
        return parse_month(handle)


def extract_share(dataset_root: str, key: str) -> list[Day]:
    """Pass 1 for one share: a row per session, with relative volume. Runs in a pool worker."""
    rows: list[Day] = []
    prev_close: float | None = None
    for path in sorted(share_dir(Path(dataset_root), key).glob("*.csv.gz")):
        for day, bars in sorted(read_month(path).items()):
            if prev_close is not None:
                row = session_row(day, key, bars, prev_close)
                if row is not None:
                    rows.append(row)
            closes = [bar for bar in bars if bar[0] <= "15:29"]
            if closes:
                prev_close = closes[-1][4]
    return with_relvol(rows)


def run_selection(
    dataset_root: Path,
    keys: list[str],
    eligible: dict[date, set[str]],
    period: tuple[date, date],
    map_shares: Callable[[Callable[[str, str], list[Day]], list[str]], Iterable[list[Day]]],
    on_progress: Callable[[str, int, int], None] = lambda *_: None,
    keep_going: Callable[[], bool] = lambda: True,
    variants: tuple[str, ...] = VARIANTS,
) -> dict:
    """Both passes over ``period``. ``map_shares`` runs ``extract_share`` over the keys (a process pool).

    Only sessions inside ``period`` are ranked or simulated, so the selection run never computes a
    holdout outcome; the holdout run is given the one chosen variant.
    """
    by_day: dict[date, list[Day]] = defaultdict(list)
    done = 0
    for rows in map_shares(extract_share, keys):
        for row in rows:
            if period[0] <= row.day <= period[1]:
                by_day[row.day].append(row)
        done += 1
        if done % 25 == 0 or done == len(keys):
            on_progress("reading one-minute files", done, len(keys))
        if not keep_going():
            return {"stopped_early": "The research window closed; queue the study again to continue."}
    picks = {day: candidates(rows, {f"NSE_EQ|{i}" for i in eligible.get(day, set())}) for day, rows in by_day.items()}
    eligible_rows = {
        day: [row for row in rows if isin_of(row.key) in eligible.get(day, set())] for day, rows in by_day.items()
    }
    wanted: dict[tuple[str, str], list[Day]] = defaultdict(list)
    for day, rows in picks.items():
        for row in rows:
            wanted[(row.key, f"{day:%Y-%m}")].append(row)
    trades: list[Trade] = []
    for n, ((key, month), rows) in enumerate(sorted(wanted.items()), start=1):
        bars_by_day = read_month(share_dir(dataset_root, key) / f"{month}.csv.gz")
        for row in rows:
            for variant in variants:
                trade = simulate(row, bars_by_day.get(row.day, []), variant)
                if trade is not None:
                    trades.append(trade)
        if n % 200 == 0 or n == len(wanted):
            on_progress("simulating the five variants", n, len(wanted))
    summary = {v: s for v, s in summarise(trades).items() if v in variants}
    return {
        "period": [period[0].isoformat(), period[1].isoformat()],
        "sessions": len(by_day),
        "candidate_days": sum(1 for rows in picks.values() if rows),
        "candidates": sum(len(rows) for rows in picks.values()),
        "prediction": prediction(eligible_rows, picks),
        "summary": summary,
        "trades": trades,
    }
