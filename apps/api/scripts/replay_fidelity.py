"""Does the backtest engine see the same RS Pullback signals the live scanner saw?

Every research verdict so far ("no edge") came from replaying stored candles
through ``run_completed_candle_backtest``. If that replay does not reproduce
what the live scanner actually signalled on the same days, those verdicts are
about a different system. This replays the most recent sessions and lines the
replay's signals up against the ``paper_signals`` the scanner recorded.

Read-only: it reads candles, settings and signals and writes nothing.

    docker compose exec api python scripts/replay_fidelity.py --from 2026-11-16
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from run_sweep import CANDLE_COLUMNS, _ranked_only, completed  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.api.routes.settings import DEFAULT_TRADING_CONTROLS, TRADING_KEY, TradingControls  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.db.models import ApplicationSetting, MarketCandle, PaperSignal  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.services import watchlist_store  # noqa: E402
from app.services.backtesting import run_completed_candle_backtest  # noqa: E402
from app.services.paper_execution import DEFAULT_PAPER_EXECUTION_CONTROLS, PaperExecutionControls  # noqa: E402
from app.services.strategy_registry import DEFAULT_STRATEGIES, STRATEGIES_KEY, StrategyConfiguration  # noqa: E402
from app.services.trading_calendar import MARKET_TIMEZONE as IST  # noqa: E402
from app.services.trading_symbols import resolve_script_names  # noqa: E402

RULE = "=" * 96


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="from_date", required=True, type=date.fromisoformat)
    parser.add_argument("--to", dest="to_date", type=date.fromisoformat, default=datetime.now(IST).date())
    parser.add_argument("--strategy", default="rs-pullback-default")
    parser.add_argument("--warmup-days", type=int, default=70)
    args = parser.parse_args()

    settings = await watchlist_store.effective(get_settings())
    benchmark_key = settings.upstox_nifty_benchmark_key
    async with SessionLocal() as session:
        row = await session.get(ApplicationSetting, TRADING_KEY)
        controls = TradingControls.model_validate(row.value if row else DEFAULT_TRADING_CONTROLS).model_dump()
        row = await session.get(ApplicationSetting, STRATEGIES_KEY)
        stored = row.value if row else DEFAULT_STRATEGIES
        strategy = next(StrategyConfiguration.model_validate(s) for s in stored if s.get("id") == args.strategy)
        row = await session.get(ApplicationSetting, "paper_execution_controls")
        execution = PaperExecutionControls.model_validate(row.value if row else DEFAULT_PAPER_EXECUTION_CONTROLS)

        live = (
            await session.scalars(
                select(PaperSignal).where(
                    PaperSignal.session_date >= args.from_date,
                    PaperSignal.session_date <= args.to_date,
                    PaperSignal.strategy_version.like(f"{strategy.strategy_type.split('-v')[0]}%"),
                )
            )
        ).all()
        tokens = sorted(
            set(
                (
                    await session.scalars(
                        select(MarketCandle.instrument_token)
                        .where(MarketCandle.timeframe_seconds == 60, MarketCandle.session_date == args.to_date)
                        .distinct()
                    )
                ).all()
            )
            - {benchmark_key, settings.nifty_benchmark_token}
        )
        start = args.from_date - timedelta(days=args.warmup_days)
        rows = (
            await session.execute(
                select(*CANDLE_COLUMNS)
                .where(
                    MarketCandle.timeframe_seconds == 60,
                    MarketCandle.instrument_token.in_([*tokens, benchmark_key]),
                    MarketCandle.session_date >= start,
                    MarketCandle.session_date <= args.to_date,
                )
                .order_by(MarketCandle.opened_at)
            )
        ).all()
        names = await resolve_script_names(session, tokens)

    by_instrument: dict[str, list] = defaultdict(list)
    benchmark = []
    for r in rows:
        (benchmark if r.instrument_token == benchmark_key else by_instrument[r.instrument_token]).append(completed(r))
    ranked = await _ranked_only(dict(by_instrument), settings)
    result = run_completed_candle_backtest(
        ranked,
        benchmark,
        [strategy.model_copy(update={"enabled": True})],
        controls,
        execution,
        settings,
        all_signals=True,
        evaluate_from=args.from_date,
    )

    def key(token: str, side: str, at: datetime) -> tuple:
        return token, side, at.astimezone(IST).replace(second=0, microsecond=0)

    replay = {}
    for t in result.trades:
        replay.setdefault(key(t.instrument_token, t.side, t.signal_at), t)
    # A paper signal is stamped with its candle's open; a replay signal with its close.
    live_keys = {key(s.instrument_token, s.side, s.candle_opened_at + timedelta(minutes=1)): s for s in live}

    def near(k: tuple, pool: dict) -> tuple | None:
        for delta in (0, -1, 1):
            probe = (k[0], k[1], k[2] + timedelta(minutes=delta))
            if probe in pool:
                return probe
        return None

    matched = [(k, near(k, replay)) for k in live_keys if near(k, replay)]
    live_only = [k for k in live_keys if not near(k, replay)]
    replay_only = [k for k in replay if not near(k, live_keys)]

    print(RULE)
    print(f"REPLAY FIDELITY — {strategy.name}   {args.from_date} to {args.to_date}")
    print(f"  {len(tokens)} instruments, ranked-only, all signals, warm-up {args.warmup_days} days")
    print(RULE)
    print(f"  live scanner signals : {len(live_keys)}")
    print(f"  replay signals       : {len(replay)}")
    print(f"  matched              : {len(matched)}")
    print(f"  live only            : {len(live_only)}")
    print(f"  replay only          : {len(replay_only)}")
    if live_keys:
        print(f"  live signals the replay reproduced: {len(matched) / len(live_keys) * 100:.0f}%")
    print()
    if matched:
        diffs = []
        for lk, rk in matched:
            s, t = live_keys[lk], replay[rk]
            diffs.append(abs(float(s.entry_price) - float(t.entry_price)) / float(s.entry_price) * 100)
        print(
            f"  entry price, live signal vs replay fill: mean gap {sum(diffs) / len(diffs):.3f}%  max {max(diffs):.3f}%"
        )
        print()

    def show(title: str, items: list[tuple]) -> None:
        print(title)
        for token, side, at in sorted(items, key=lambda k: k[2])[:40]:
            print(f"    {at:%Y-%m-%d %I:%M %p}  {names.get(token, token):<14} {side}")
        if len(items) > 40:
            print(f"    ... {len(items) - 40} more")
        print()

    print("PER SESSION — live signals against the replay's first signals of the day (time order)")
    sessions = sorted({k[2].date() for k in [*live_keys, *replay]})
    for day in sessions:
        lv = sorted((k for k in live_keys if k[2].date() == day), key=lambda k: k[2])
        rp = sorted((k for k in replay if k[2].date() == day), key=lambda k: k[2])[: max(len(lv), 3)]

        def fmt(items: list[tuple]) -> str:
            return ", ".join(f"{names.get(k[0], k[0])} {k[1][0]} {k[2]:%H:%M}" for k in items) or "-"

        print(f"  {day}  live:   {fmt(lv)}")
        print(f"  {'':10}  replay: {fmt(rp)}")
    print()

    show("LIVE ONLY — the scanner signalled, the replay did not:", live_only)
    show("REPLAY ONLY — the replay signalled, the scanner did not:", replay_only)
    print("  A replay-only signal after a live one on the same share and day is expected: live")
    print("  stops a chain once the signal is taken. Anything else is a difference to explain.")
    print(RULE)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
