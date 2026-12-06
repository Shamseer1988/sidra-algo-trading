"""R1: does the NIFTY regime filter help the live intraday strategies?

Pre-registered in docs/research/regime-filter-prereg-2026-12-06.md; the rules in
``verdict`` are that document's, and are not to be tuned after a run.

Each strategy is replayed as its own account over the research dataset twice,
with ``regime_filter_enabled`` off and on, through the app's own replay -- the
same strategy code and the same ``regime_filtered`` the scanner runs. Everything
else is today's stored configuration.

Read-only: no order, no setting, no write. Research VM only, outside market
hours, in the research-worker container (``replay_calendar`` replaces a module
default and must own its process):

    docker cp regime_filter_study.py sidra-research-research-worker-1:/tmp/ &&
    docker exec sidra-research-research-worker-1 python /tmp/regime_filter_study.py

(A file, not stdin: the replay's worker processes re-import the main module.)
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

DATASET = os.environ.get("REGIME_DATASET", "watchlist33-1m-2022")
DATASETS = ("watchlist33-1m-2022", "nifty200-1m-2022")  # pre-registered (amendment A2)
STRATEGIES = (
    "orb-retest-default",
    "vwap-pullback-default",
    "ema-momentum-default",
    "rs-pullback-default",
    "cpr-breakout-paper",
    "baf2fe8c-9d88-44fc-b232-c76be759fd7f",  # My Stocks-in-Play Momentum
    "2f76d7d3-9625-4f40-814d-e79a62c872d9",  # My Results-day Opening Range Breakout
)
PERIODS = {
    "discovery": (date(2022, 1, 1), date(2025, 6, 30)),
    "confirmation": (date(2025, 7, 1), date(2026, 11, 26)),
}
MIN_TRADES = {"discovery": 100, "confirmation": 30}
MIN_LIFT_R = 0.05
YEAR_MIN_TRADES = 10
MIN_YEARS = 3


# --- the pre-registered rules (pure) ------------------------------------------------


def mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def net_r(gross: float, fees: float, risk: float, multiplier: float) -> float:
    return (gross - fees * multiplier) / risk


def verdict(
    periods: dict[str, dict[str, list[float]]], years: dict[int, dict[str, list[float]]]
) -> tuple[str, list[str]]:
    """The pre-registered verdict and the reason for each rule.

    ``periods[name]`` holds "off" and "on" net R at 1x charges and "on_15" at 1.5x.
    ``years[year]`` holds "off" and "on" net R at 1x.
    """
    notes: list[str] = []
    enough = all(len(periods[name]["on"]) >= MIN_TRADES[name] for name in PERIODS)
    notes.append(
        "1 enough trades: "
        + ", ".join(f"{name} {len(periods[name]['on'])} (need {MIN_TRADES[name]})" for name in PERIODS)
        + (" -> yes" if enough else " -> NO")
    )
    if not enough:
        return "TOO FEW TRADES", notes

    lifts = {}
    for name in PERIODS:
        on, off = mean(periods[name]["on"]), mean(periods[name]["off"])
        lifts[name] = None if on is None or off is None else on - off
    lift = all(value is not None and value >= MIN_LIFT_R for value in lifts.values())
    notes.append(
        "2 lift >= 0.05R: "
        + ", ".join(f"{name} {value:+.3f}R" if value is not None else f"{name} n/a" for name, value in lifts.items())
        + (" -> yes" if lift else " -> NO")
    )

    profits = {name: mean(periods[name]["on_15"]) for name in PERIODS}
    profitable = all(value is not None and value > 0 for value in profits.values())
    notes.append(
        "3 ON > 0 at 1.5x charges: "
        + ", ".join(f"{name} {value:+.3f}R" if value is not None else f"{name} n/a" for name, value in profits.items())
        + (" -> yes" if profitable else " -> NO")
    )

    counted = {
        year: (mean(row["on"]), mean(row["off"]))
        for year, row in sorted(years.items())
        if len(row["on"]) >= YEAR_MIN_TRADES and len(row["off"]) >= YEAR_MIN_TRADES
    }
    better = sum(1 for on, off in counted.values() if on >= off)
    consistent = len(counted) >= MIN_YEARS and better >= len(counted) - 1
    notes.append(
        f"4 consistent: ON >= OFF in {better} of {len(counted)} counted years (need >= {MIN_YEARS} years, at most one miss)"
        + (" -> yes" if consistent else " -> NO")
    )

    if lift and profitable and consistent:
        return "PASS", notes
    if lift and consistent:
        return "LESS LOSS ONLY", notes
    return "FAIL", notes


# --- the run (research VM only) ---------------------------------------------------------


def _bootstrap(values: list[float]) -> list[float] | None:
    from app.services.research_statistics import bootstrap_interval

    return bootstrap_interval(values) if len(values) > 1 else None


def _describe(values: list[float]) -> dict:
    if not values:
        return {"trades": 0}
    wins = sum(1 for value in values if value > 0)
    return {
        "trades": len(values),
        "mean_r": round(mean(values), 4),
        "win_rate": round(wins / len(values), 3),
        "ci95": _bootstrap(values),
    }


async def run() -> int:
    from sqlalchemy import select

    from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls
    from app.core.config import get_settings
    from app.db.models import ApplicationSetting, ResearchDataset, ResearchDatasetFile
    from app.db.session import SessionLocal
    from app.services.indicator_settings import effective as effective_settings
    from app.services.paper_execution import DEFAULT_PAPER_EXECUTION_CONTROLS, PaperExecutionControls
    from app.services.research_data import benchmark_days, replay_calendar
    from app.services.research_experiments import _settings_namespace
    from app.services.research_replay import ReplayGroup, replay_taken, warmup_days
    from app.services.strategy_registry import STRATEGIES_KEY, StrategyConfiguration

    if DATASET not in DATASETS:
        raise SystemExit(f"{DATASET} is not a pre-registered dataset: {DATASETS}")
    start = min(first for first, _ in PERIODS.values())
    end = max(last for _, last in PERIODS.values())

    async with SessionLocal() as session:
        settings = await effective_settings(session, get_settings())
        stored = await session.get(ApplicationSetting, TRADING_KEY)
        controls = TradingControls.model_validate(stored.value if stored else DEFAULT_TRADING_CONTROLS).model_dump()
        stored = await session.get(ApplicationSetting, "paper_execution_controls")
        execution = PaperExecutionControls.model_validate(stored.value if stored else DEFAULT_PAPER_EXECUTION_CONTROLS)
        configured = {
            item["id"]: StrategyConfiguration.model_validate(item)
            for item in (await session.get(ApplicationSetting, STRATEGIES_KEY)).value
        }
        dataset = (await session.scalars(select(ResearchDataset).where(ResearchDataset.name == DATASET))).one()
        instruments = sorted(
            set(
                (
                    await session.scalars(
                        select(ResearchDatasetFile.instrument_key).where(ResearchDatasetFile.dataset_id == dataset.id)
                    )
                ).all()
            )
            - {dataset.benchmark_key}
        )

        namespace = _settings_namespace(settings, {})
        # Two replays, filter off and on, each carrying every strategy: a group's
        # candles are prepared once for all its strategies, and the portfolio pass
        # still gives each strategy its own account (research_replay._portfolio_pass).
        groups: list[ReplayGroup] = []
        labels: dict[int, tuple[str, str]] = {}
        for mode, enabled in (("off", False), ("on", True)):
            variants, index_of = [], {}
            for strategy_id in STRATEGIES:
                index = len(labels)
                variant = configured[strategy_id].model_copy(update={"id": f"{strategy_id}#{mode}"})
                variants.append(variant)
                index_of[variant.id] = index
                labels[index] = (strategy_id, mode)
            groups.append(
                ReplayGroup(
                    strategies=variants,
                    controls={**controls, "regime_filter_enabled": enabled},
                    settings=namespace,
                    index_of=index_of,
                )
            )

        warm = start - timedelta(days=max(warmup_days(group.settings) for group in groups))
        days = await benchmark_days(session, dataset, warm, end)
        print(f"dataset {DATASET}: {len(instruments)} shares, {len(days)} sessions incl. warm-up", flush=True)
        with replay_calendar(list(days)):
            taken, stats = await replay_taken(
                session,
                dataset,
                instruments,
                start,
                end,
                groups,
                execution,
                progress=lambda line: print(line, flush=True),
            )

    report: dict = {"dataset": DATASET, "replay": stats.as_dict(), "strategies": {}}
    for strategy_id in STRATEGIES:
        per_mode = {}
        for index, (sid, mode) in labels.items():
            if sid == strategy_id:
                per_mode[mode] = [t for t in taken.get(index, []) if t.risk_amount and t.risk_amount > 0]

        def r_of(trade, multiplier: float) -> float:
            return net_r(float(trade.gross_pnl), float(trade.fees_total), float(trade.risk_amount), multiplier)

        periods: dict[str, dict[str, list[float]]] = {}
        for name, (first, last) in PERIODS.items():
            inside = {
                mode: [t for t in trades if first <= date.fromisoformat(str(t.session_date)) <= last]
                for mode, trades in per_mode.items()
            }
            periods[name] = {
                "off": [r_of(t, 1.0) for t in inside["off"]],
                "on": [r_of(t, 1.0) for t in inside["on"]],
                "off_15": [r_of(t, 1.5) for t in inside["off"]],
                "on_15": [r_of(t, 1.5) for t in inside["on"]],
            }
        years: dict[int, dict[str, list[float]]] = defaultdict(lambda: {"off": [], "on": []})
        for mode, trades in per_mode.items():
            for trade in trades:
                years[date.fromisoformat(str(trade.session_date)).year][mode].append(r_of(trade, 1.0))

        on_keys = {(t.instrument_token, str(t.session_date), t.side) for t in per_mode["on"]}
        blocked = sum(1 for t in per_mode["off"] if (t.instrument_token, str(t.session_date), t.side) not in on_keys)
        outcome, notes = verdict(periods, dict(years))
        report["strategies"][strategy_id] = {
            "verdict": outcome,
            "rules": notes,
            "periods": {name: {key: _describe(values) for key, values in row.items()} for name, row in periods.items()},
            "years": {
                year: {"off": _describe(row["off"]), "on": _describe(row["on"])} for year, row in sorted(years.items())
            },
            "off_trades_not_taken_with_filter": blocked,
        }

    print("RESULT " + json.dumps(report, default=str))
    for strategy_id, block in report["strategies"].items():
        print(f"\n{strategy_id}: {block['verdict']}")
        for note in block["rules"]:
            print(f"  {note}")
    return 0


if __name__ == "__main__":
    if "/app" not in sys.path and Path("/app/app").is_dir():
        sys.path.insert(0, "/app")
    elif "__file__" in globals():
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.exit(asyncio.run(run()))
