"""What the advisory day type would have called each past session, and how the record did under it.

The day type on the Market page (``app/services/day_type.py``) acts on nothing.
Before anything is allowed to act on it, two questions need an answer from the
record rather than from an argument:

  * how often does it call each kind of day, and does it settle early enough
    to be useful (09:45) or only once the day is over?
  * did trades taken WITH the day type do better than trades taken against it?

It replays the stored NIFTY 50 one-minute candles through the same
``indicator_snapshot`` and ``classify_day`` the live screen uses, so a past
day reads exactly as the screen would have shown it, except for breadth and
India VIX, which are not stored per minute and are left out here. Say so when
quoting it.

Read-only. It opens the database and nothing else; it asks the broker nothing
and cannot place, cancel or modify an order.

    docker compose exec api python scripts/day_type_history.py
    docker compose exec api python scripts/day_type_history.py --from 2026-10-01
    docker compose exec api python scripts/day_type_history.py --ledger paper
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.models import MarketCandle  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.services import watchlist_store  # noqa: E402
from app.services.candle_aggregation import DAILY_TIMEFRAME_SECONDS, _as_completed  # noqa: E402
from app.services.day_type import RANGE, TREND_DOWN, TREND_UP, classify_day  # noqa: E402
from app.services.market_calculations import CompletedCandle, indicator_snapshot  # noqa: E402
from app.services.trade_history import LIVE, PAPER, load_trades  # noqa: E402
from app.services.trading_calendar import MARKET_TIMEZONE as MARKET_TZ  # noqa: E402

RULE = "=" * 96
CHECKPOINTS = (time(9, 45), time(10, 30), time(11, 30), time(15, 25))
# The periods the live database uses today (check_settings.py, section 5).
OPENING_RANGE_MINUTES = 15
EMA_FAST, EMA_SLOW, VOLUME_LOOKBACK, ATR_PERIOD = 9, 21, 20, 14
SHORT = {TREND_UP: "UP", TREND_DOWN: "DOWN", RANGE: "RANGE", "VOLATILE": "VOLAT", "UNDECIDED": "-"}


def parse_day(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def classify_at(intraday: list[CompletedCandle], daily: list[CompletedCandle], moment: datetime) -> dict:
    upto = [c for c in intraday if c.closed_at <= moment]
    if not upto:
        return {"day_type": "UNDECIDED", "metrics": {}}
    values = indicator_snapshot(
        upto,
        upto,
        opening_range_minutes=OPENING_RANGE_MINUTES,
        fast_ema_period=EMA_FAST,
        slow_ema_period=EMA_SLOW,
        volume_lookback=VOLUME_LOOKBACK,
        is_nifty=True,
        atr_period=ATR_PERIOD,
        daily_candles=daily,
    )
    return classify_day(values)


async def load_session(session, token: str, day: date) -> tuple[list[CompletedCandle], list[CompletedCandle]]:  # noqa: ANN001
    start = datetime.combine(day, time(9, 15), tzinfo=MARKET_TZ).astimezone(UTC)
    end = datetime.combine(day, time(15, 30), tzinfo=MARKET_TZ).astimezone(UTC)
    rows = await session.scalars(
        select(MarketCandle)
        .where(
            MarketCandle.instrument_token == token,
            MarketCandle.timeframe_seconds == 60,
            MarketCandle.opened_at >= start,
            MarketCandle.opened_at < end,
        )
        .order_by(MarketCandle.opened_at)
    )
    intraday = [_as_completed(row) for row in rows]
    daily_rows = await session.scalars(
        select(MarketCandle)
        .where(
            MarketCandle.instrument_token == token,
            MarketCandle.timeframe_seconds == DAILY_TIMEFRAME_SECONDS,
            MarketCandle.opened_at < start,
        )
        .order_by(MarketCandle.opened_at.desc())
        .limit(40)
    )
    daily = sorted((_as_completed(row) for row in daily_rows), key=lambda c: c.opened_at)
    return intraday, daily


def alignment(day_type: str, side: str) -> str:
    if day_type == TREND_UP:
        return "WITH" if side == "LONG" else "AGAINST"
    if day_type == TREND_DOWN:
        return "WITH" if side == "SHORT" else "AGAINST"
    return day_type


def summarise(title: str, groups: dict[str, list]) -> None:  # noqa: ANN001 - TradeRecord lists
    print(title)
    print(f"  {'group':<22}{'trades':>7}{'won':>6}{'win%':>7}{'gross':>12}{'net':>12}{'avg R':>8}")
    for name in sorted(groups):
        records = groups[name]
        won = sum(1 for r in records if r.gross_pnl > 0)
        gross = sum((r.gross_pnl for r in records), Decimal("0"))
        net = sum((r.net_pnl for r in records), Decimal("0"))
        rs = [float(r.gross_pnl / r.risk_amount) for r in records if r.risk_amount and r.risk_amount > 0]
        avg_r = sum(rs) / len(rs) if rs else 0.0
        print(
            f"  {name:<22}{len(records):>7}{won:>6}{won / len(records) * 100:>6.0f}%"
            f"{float(gross):>12,.2f}{float(net):>12,.2f}{avg_r:>8.2f}"
        )
    print()


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=int, default=60, help="How far back. Ignored if --from is given.")
    parser.add_argument("--from", dest="from_date", type=parse_day, help="First session (YYYY-MM-DD).")
    parser.add_argument("--to", dest="to_date", type=parse_day, help="Last session. Default: today in IST.")
    parser.add_argument("--ledger", choices=("live", "paper"), default="live", help="Which trades. Default live.")
    parser.add_argument("--benchmark", help="Index instrument key. Default: the configured NIFTY benchmark.")
    args = parser.parse_args()

    # The Upstox benchmark as the scanner resolves it: Settings > Subscriptions
    # first, .env underneath. nifty_benchmark_token is the Firstock key.
    token = args.benchmark or (await watchlist_store.effective(get_settings())).upstox_nifty_benchmark_key
    to_date = args.to_date or datetime.now(MARKET_TZ).date()
    from_date = args.from_date or (to_date - timedelta(days=max(args.days, 1)))

    async with SessionLocal() as session:
        trades = await load_trades(session, from_date, to_date, execution_mode=LIVE if args.ledger == "live" else PAPER)
        days: list[date] = []
        cursor = from_date
        while cursor <= to_date:
            if cursor.weekday() < 5:
                days.append(cursor)
            cursor += timedelta(days=1)
        sessions: dict[date, tuple[list[CompletedCandle], list[CompletedCandle]]] = {}
        for day in days:
            intraday, daily = await load_session(session, token, day)
            if len(intraday) >= 30:
                sessions[day] = (intraday, daily)

    print(RULE)
    print(f"DAY TYPE HISTORY — {from_date} to {to_date}   benchmark {token}   trades: {args.ledger}")
    print("  Breadth and India VIX are not stored per minute, so this replay leaves them out.")
    print(RULE)
    if not sessions:
        print("  No stored NIFTY one-minute candles in this range.")
        return 0

    print("A. EACH SESSION — the day type at each checkpoint (IST)")
    print(f"  {'session':<12}" + "".join(f"{c.strftime('%I:%M %p'):>11}" for c in CHECKPOINTS) + f"{'NIFTY day':>11}")
    at_945: Counter[str] = Counter()
    at_close: Counter[str] = Counter()
    settled_same = 0
    for day, (intraday, daily) in sorted(sessions.items()):
        names = []
        for checkpoint in CHECKPOINTS:
            moment = datetime.combine(day, checkpoint, tzinfo=MARKET_TZ).astimezone(UTC)
            names.append(classify_at(intraday, daily, moment)["day_type"])
        move = (intraday[-1].close - intraday[0].open) / intraday[0].open * 100
        at_945[names[0]] += 1
        at_close[names[-1]] += 1
        settled_same += names[0] == names[-1]
        print(f"  {day.isoformat():<12}" + "".join(f"{SHORT.get(n, n):>11}" for n in names) + f"{float(move):>10.2f}%")
    print()
    total = len(sessions)
    print(f"  {total} session(s). At 09:45: " + ", ".join(f"{k} {v}" for k, v in at_945.most_common()))
    print("  At the close: " + ", ".join(f"{k} {v}" for k, v in at_close.most_common()))
    print(f"  The 09:45 call matched the close's on {settled_same} of {total} ({settled_same / total * 100:.0f}%).")
    print()

    with_type: dict[str, list] = defaultdict(list)
    by_alignment: dict[str, list] = defaultdict(list)
    unplaced = 0
    for record in trades:
        if record.opened_at is None or record.session_date not in sessions:
            unplaced += 1
            continue
        intraday, daily = sessions[record.session_date]
        verdict = classify_at(intraday, daily, record.opened_at)["day_type"]
        with_type[f"{verdict} {record.side}"].append(record)
        by_alignment[alignment(verdict, record.side)].append(record)

    if not with_type:
        print("  No trade in this range has stored NIFTY candles to classify it against.")
        return 0
    summarise("B. TRADES BY THE DAY TYPE AT THE MINUTE THEY WERE ENTERED", with_type)
    summarise("C. WITH THE DAY, AGAINST IT, OR ON A RANGE / UNDECIDED DAY", by_alignment)
    if unplaced:
        print(f"  {unplaced} trade(s) had no entry time or no stored NIFTY candles and are left out.")
    print("  Counts, not advice. A few dozen trades split four ways is a hint, not a finding.")
    print(RULE)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
