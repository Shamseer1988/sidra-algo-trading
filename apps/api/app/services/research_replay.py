"""Replay a long period over many shares a month at a time, in bounded memory.

``run_completed_candle_backtest`` replays each share on its own: a share's
trades depend on its own candles and the benchmark, nothing else. The
portfolio pass (``simulate_portfolio``) decides each session on its own: no
state crosses midnight. So a long replay splits exactly:

* by month -- each month is loaded with enough earlier sessions for the daily
  history and the volume baseline (``warmup_days``) and replayed only from its
  first day (``evaluate_from``), so its signals are the ones a single pass
  over the whole period would emit;
* by share -- one share's month is in memory at a time, with the benchmark's;
* the portfolio pass runs on one month's candidates and keeps only the taken
  trades, which are at most a few a day.

Memory is then one share-month of candles plus one month of candidates,
whatever the length of the period or the size of the universe. The trades are
the same as one pass over everything; ``tests/test_research_replay.py``
holds the two against each other.

Because a share's month depends on nothing but its own candles and the
benchmark's, the shares of a month can also be replayed side by side.
``RESEARCH_REPLAY_WORKERS`` (default 1: this process, exactly as before) sets
how many processes do it. The portfolio pass still runs here, on candidates
gathered in the order the shares are listed, so the trades do not depend on
the number of workers. Each worker locks itself down as the job process does
(``research_worker._lock_down``) and exits if the job process goes away.

Research only. Nothing here reaches a broker, the scanner or a setting.
"""

from __future__ import annotations

import math
import multiprocessing
import os
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResearchDataset
from app.services.backtesting import run_completed_candle_backtest
from app.services.paper_execution import PaperExecutionControls
from app.services.portfolio_simulation import simulate_portfolio
from app.services.research_data import _files, _files_by_key, data_root, month_ranges, window
from app.services.strategy_registry import StrategyConfiguration

# Calendar days a period needs before it, at the least. Weekends and holidays
# make a session about 1.45 calendar days.
MINIMUM_WARMUP_DAYS = 70


def warmup_days(settings: object) -> int:
    """Calendar days of earlier bars a month needs for its first session's indicators.

    The replay looks back ``daily_history_sessions`` sessions for daily
    candles and ``rvol_baseline_sessions`` for the volume baseline; intraday
    indicators use the session alone.
    """
    sessions = max(
        int(getattr(settings, "daily_history_sessions", 40)),
        int(getattr(settings, "rvol_baseline_sessions", 10)),
    )
    return max(MINIMUM_WARMUP_DAYS, math.ceil(sessions * 1.45) + 15)


@dataclass
class ReplayGroup:
    """Strategies that can share one replay: the same controls and indicator settings.

    ``index_of`` maps each strategy's id to the index the caller knows it by.
    """

    strategies: list[StrategyConfiguration]
    controls: dict
    settings: object
    index_of: dict[str, int]


@dataclass
class ReplayStats:
    months: int = 0
    share_months: int = 0
    candidates: int = 0
    candles: int = 0
    largest_share_month: int = 0
    skipped_months: list[str] = field(default_factory=list)
    # Per index: the portfolio pass's tallies, summed over the months.
    portfolio: dict[int, dict] = field(default_factory=dict)

    def add_outcome(self, index: int, outcome) -> None:  # noqa: ANN001 - PortfolioOutcome
        tally = self.portfolio.setdefault(
            index,
            {
                "candidates": 0,
                "taken": 0,
                "refused": 0,
                "superseded": 0,
                "refused_by_reason": Counter(),
                "halted_sessions": 0,
            },
        )
        tally["candidates"] += outcome.candidates
        tally["taken"] += len(outcome.taken)
        tally["refused"] += len(outcome.refused)
        tally["superseded"] += outcome.superseded
        tally["refused_by_reason"].update(outcome.refusal_counts())
        tally["halted_sessions"] += len(outcome.halted_sessions)

    def portfolio_summary(self, index: int) -> dict:
        tally = self.portfolio.get(index)
        if tally is None:
            return {
                "candidates": 0,
                "taken": 0,
                "refused": 0,
                "superseded": 0,
                "refused_by_reason": {},
                "halted_sessions": 0,
            }
        return {**tally, "refused_by_reason": dict(sorted(tally["refused_by_reason"].items()))}

    def as_dict(self) -> dict:
        return {
            "months": self.months,
            "share_months": self.share_months,
            "candles_replayed": self.candles,
            "largest_share_month_candles": self.largest_share_month,
            "skipped_months": self.skipped_months,
        }


async def replay_taken(
    session: AsyncSession,
    dataset: ResearchDataset,
    instruments: list[str],
    start: date,
    end: date,
    groups: list[ReplayGroup],
    execution: PaperExecutionControls,
    *,
    root: Path | None = None,
    sector_of_token: Callable[[str], str] | None = None,
    progress: Callable[[str], None] | None = None,
    workers: int | None = None,
) -> tuple[dict[int, list], ReplayStats]:
    """The trades each strategy would have taken, as its own live account, from ``start`` to ``end``.

    Returns {index: taken trades in exit order} and how the work was split.
    ``workers`` defaults to ``replay_workers()``; the trades are the same for any value.
    """
    root = root or data_root()
    grouped = _files_by_key(await _files(session, dataset.id))
    benchmark_rows = grouped.get(dataset.benchmark_key, [])
    warm = max(warmup_days(group.settings) for group in groups)
    taken: dict[int, list] = defaultdict(list)
    stats = ReplayStats()
    workers = replay_workers() if workers is None else max(1, workers)
    pool = _pool(workers) if workers > 1 else None

    try:
        for month, first, last in month_ranges(start, end):
            load_from = first - timedelta(days=warm)
            benchmark = window(root, dataset, benchmark_rows, load_from, last)
            if not any(candle.session_date >= first for candle in benchmark):
                stats.skipped_months.append(f"{month:%Y-%m}")
                continue
            stats.months += 1
            candidates: list[list] = [[] for _ in groups]
            if pool is None:
                # Lazily, so one share's month is in memory at a time.
                shares: Iterator[tuple[int, list[list]]] = (
                    _replay_share(
                        key,
                        window(root, dataset, grouped.get(key, []), load_from, last),
                        benchmark,
                        groups,
                        execution,
                        first,
                    )
                    for key in instruments
                )
            else:
                shares = _replay_in_pool(
                    pool,
                    root,
                    dataset,
                    grouped,
                    benchmark_rows,
                    instruments,
                    (load_from, last, first),
                    groups,
                    execution,
                )
            for count, per_group in shares:
                if not count:
                    continue
                stats.share_months += 1
                stats.candles += count
                stats.largest_share_month = max(stats.largest_share_month, count)
                for position, trades in enumerate(per_group):
                    candidates[position].extend(trades)
            _portfolio_pass(groups, candidates, sector_of_token, taken, stats)
            if progress is not None:
                progress(f"{month:%Y-%m}: {stats.share_months} share-months, {stats.candidates} candidates so far")
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)

    for trades in taken.values():
        trades.sort(key=lambda trade: (trade.exited_at, trade.trade_key))
    return dict(taken), stats


def _portfolio_pass(
    groups: list[ReplayGroup],
    candidates: list[list],
    sector_of_token: Callable[[str], str] | None,
    taken: dict[int, list],
    stats: ReplayStats,
) -> None:
    """One month's candidates through each strategy's own account."""
    for position, group in enumerate(groups):
        stats.candidates += len(candidates[position])
        for strategy in group.strategies:
            mine = [trade for trade in candidates[position] if trade.strategy_id == strategy.id]
            outcome = simulate_portfolio(mine, group.controls, [strategy], sector_of_token=sector_of_token)
            taken[group.index_of[strategy.id]].extend(outcome.taken)
            stats.add_outcome(group.index_of[strategy.id], outcome)


def _replay_share(
    key: str,
    rows: list,
    benchmark: list,
    groups: list[ReplayGroup],
    execution: PaperExecutionControls,
    first: date,
) -> tuple[int, list[list]]:
    """One share's month through every group: (candles replayed, each group's candidate trades)."""
    if not rows:
        return 0, []
    per_group = []
    for group in groups:
        replay = run_completed_candle_backtest(
            {key: rows},
            benchmark,
            group.strategies,
            group.controls,
            execution,
            group.settings,
            all_signals=True,
            evaluate_from=first,
        )
        per_group.append(replay.trades)
    return len(rows), per_group


# --- side by side -----------------------------------------------------------------------


def replay_workers() -> int:
    """Processes a replay may use: ``RESEARCH_REPLAY_WORKERS``, at least 1, at most the CPUs."""
    try:
        wanted = int(os.environ.get("RESEARCH_REPLAY_WORKERS", "1"))
    except ValueError:
        wanted = 1
    return max(1, min(wanted, os.cpu_count() or 1))


@dataclass(frozen=True)
class _FileRef:
    """What ``window`` reads of a dataset file row. The ORM row itself stays in the job process."""

    instrument_key: str
    month: date
    relative_path: str
    sha256: str


@dataclass(frozen=True)
class _DatasetRef:
    timeframe: str


def _refs(rows: list) -> tuple[_FileRef, ...]:
    return tuple(_FileRef(row.instrument_key, row.month, row.relative_path, row.sha256) for row in rows)


def _pool(workers: int) -> ProcessPoolExecutor:
    """Fresh (spawned) processes, locked down, using this process's replay calendar."""
    from app.services import market_calculations
    from app.services.research_data import DatasetCalendar

    calendar = market_calculations.DEFAULT_TRADING_CALENDAR
    sessions = sorted(calendar._dataset_sessions) if isinstance(calendar, DatasetCalendar) else None
    return ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_worker_start,
        initargs=(sessions, os.getpid()),
    )


def _worker_start(sessions: list[date] | None, parent_pid: int) -> None:
    """A worker's first act: the same lock-down as the job process, then the job's calendar."""
    from app.research_worker import _lock_down

    _lock_down()
    if sessions is not None:
        from app.services import market_calculations
        from app.services.research_data import DatasetCalendar

        market_calculations.DEFAULT_TRADING_CALENDAR = DatasetCalendar(sessions)
    threading.Thread(target=_exit_with, args=(parent_pid,), daemon=True, name="exit-with-parent").start()


def _exit_with(parent_pid: int) -> None:
    """A job process that is stopped (cancel, timeout, the window closing) takes its workers with it."""
    while True:
        time.sleep(2)
        if os.getppid() != parent_pid:
            os._exit(1)


def _locked_down() -> bool:
    """For the tests: does this process's order path refuse?"""
    from app.research_worker import _refuse_async
    from app.services import live_execution_gateway

    return live_execution_gateway.live_order_adapter is _refuse_async


# One worker's benchmark for the month it is on: read once, not once per share.
_BENCHMARK: dict = {}


def _share_task(
    root: Path,
    dataset: _DatasetRef,
    key: str,
    rows: tuple[_FileRef, ...],
    benchmark_rows: tuple[_FileRef, ...],
    span: tuple[date, date, date],
    groups: list[ReplayGroup],
    execution: PaperExecutionControls,
) -> tuple[int, list[list]]:
    """In a worker: read one share's month and replay it."""
    load_from, last, first = span
    cache_key = (benchmark_rows, load_from, last)
    if cache_key not in _BENCHMARK:
        _BENCHMARK.clear()
        _BENCHMARK[cache_key] = window(root, dataset, list(benchmark_rows), load_from, last)
    rows_read = window(root, dataset, list(rows), load_from, last)
    return _replay_share(key, rows_read, _BENCHMARK[cache_key], groups, execution, first)


def _replay_in_pool(
    pool: ProcessPoolExecutor,
    root: Path,
    dataset: ResearchDataset,
    grouped: dict,
    benchmark_rows: list,
    instruments: list[str],
    span: tuple[date, date, date],
    groups: list[ReplayGroup],
    execution: PaperExecutionControls,
) -> Iterator[tuple[int, list[list]]]:
    """One month's shares across the pool, results in ``instruments`` order whatever order they finish in."""
    ref = _DatasetRef(dataset.timeframe)
    bench = _refs(benchmark_rows)
    futures = [
        pool.submit(_share_task, root, ref, key, _refs(grouped.get(key, [])), bench, span, groups, execution)
        for key in instruments
    ]
    for future in futures:
        yield future.result()
