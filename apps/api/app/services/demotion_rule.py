"""Take a live intraday strategy back to paper when its live record says it should not be live.

Approved by Shamseer on 3 December 2026. Two tests on each live strategy's
closed live trades, in R (net, after charges), counted from the day it was
last made live:

* **Early fuse:** the first 10 live trades add up to -6R or worse.
* **From 20 trades:** mean + 2 standard errors is below the expected R. The
  expected R is 0 for every strategy, because none has a validated edge; a
  strategy that cannot show its upper bound above breakeven is not one the
  evidence supports trading with money.

**It only ever demotes.** The strategy stays switched on, on paper, so its
record keeps growing; ``live_orders`` goes false. Making it live again is the
operator's decision, on the Strategies screen, and starts the count afresh.
Every demotion is written to the audit log and sent to Telegram.

Runs once a day after the close (``scheduler``). A record that cannot be read
changes nothing and says so in the log: this rule removes risk, so failing to
run leaves the previous state, which the other live gates still bound.
"""

from __future__ import annotations

import copy
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.db.models import ApplicationSetting, AuditLog

logger = structlog.get_logger("demotion_rule")

STATE_KEY = "demotion_rule"
# Trades before the rule existed are not counted: the live strategies of the
# day were chosen by the operator knowing their record, and the rule judges
# what happens from here.
RULE_START = date(2026, 12, 4)
FUSE_TRADES = 10
FUSE_R = -6.0
TEST_FROM = 20
EXPECTED_R = 0.0


@dataclass(frozen=True)
class Verdict:
    demote: bool
    trades: int
    total_r: float
    mean_r: float | None
    upper_r: float | None  # mean + 2 SE
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "demote": self.demote,
            "trades": self.trades,
            "total_r": round(self.total_r, 3),
            "mean_r": None if self.mean_r is None else round(self.mean_r, 3),
            "upper_r": None if self.upper_r is None else round(self.upper_r, 3),
            "reason": self.reason,
        }


def judge(r_multiples: list[float], expected: float = EXPECTED_R) -> Verdict:
    """The rule on one strategy's live trades, oldest first. Pure."""
    n = len(r_multiples)
    total = float(sum(r_multiples))
    first = float(sum(r_multiples[:FUSE_TRADES]))
    mean = total / n if n else None
    upper = None
    if n >= 2:
        var = sum((r - mean) ** 2 for r in r_multiples) / (n - 1)
        upper = mean + 2 * math.sqrt(var / n)
    if first <= FUSE_R:
        return Verdict(
            True, n, total, mean, upper, f"Early fuse: the first {min(n, FUSE_TRADES)} live trades lost {first:+.2f}R."
        )
    if n >= TEST_FROM and upper is not None and upper < expected:
        return Verdict(
            True,
            n,
            total,
            mean,
            upper,
            f"After {n} live trades the mean is {mean:+.3f}R and even mean + 2SE ({upper:+.3f}R) is below "
            f"{expected:+.2f}R.",
        )
    if n < TEST_FROM:
        reason = f"{n} live trade(s), {total:+.2f}R; the full test starts at {TEST_FROM}."
    else:
        reason = f"{n} live trades, mean {mean:+.3f}R, mean + 2SE {upper:+.3f}R: inside the rule."
    return Verdict(False, n, total, mean, upper, reason)


# ---------------------------------------------------------------- state


async def state(session: AsyncSession) -> dict:
    row = await session.get(ApplicationSetting, STATE_KEY)
    return copy.deepcopy(row.value) if row and isinstance(row.value, dict) else {"since": {}, "last": {}}


async def _save_state(session: AsyncSession, value: dict) -> None:
    row = await session.get(ApplicationSetting, STATE_KEY)
    if row is None:
        session.add(ApplicationSetting(key=STATE_KEY, value=value))
    else:
        row.value = value
        flag_modified(row, "value")


async def restart_count(session: AsyncSession, strategy_type: str, today: date) -> None:
    """A strategy made live again is judged from today. The caller commits."""
    value = await state(session)
    value.setdefault("since", {})[strategy_type] = today.isoformat()
    await _save_state(session, value)


def since_for(value: dict, strategy_type: str) -> date:
    raw = value.get("since", {}).get(strategy_type)
    return max(date.fromisoformat(raw), RULE_START) if raw else RULE_START


# ---------------------------------------------------------------- the daily run


async def live_r_by_family(
    session: AsyncSession, since: date, today: date
) -> dict[str, list[tuple[date, datetime, float]]]:
    from app.services.trade_history import load_trades, strategy_family

    out: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    for record in await load_trades(session, since, today, execution_mode="LIVE"):
        if record.is_open or record.r_multiple is None:
            continue
        stamp = record.closed_at or datetime.combine(record.session_date, datetime.min.time(), tzinfo=UTC)
        out[strategy_family(record.strategy_version)].append((record.session_date, stamp, float(record.r_multiple)))
    return out


async def run(session: AsyncSession, today: date) -> list[dict]:
    """Judge every live strategy and demote the ones the rule says to. Commits."""
    from app.services.settings_history import record_revision, summarise_strategies
    from app.services.strategy_registry import STRATEGIES_KEY, StrategyConfiguration

    row = await session.get(ApplicationSetting, STRATEGIES_KEY)
    if row is None or not isinstance(row.value, list):
        return []
    configs = [StrategyConfiguration.model_validate(item) for item in row.value]
    live = [c for c in configs if c.enabled and c.live_orders]
    value = await state(session)
    if not live:
        return []
    earliest = min(since_for(value, c.strategy_type) for c in live)
    trades = await live_r_by_family(session, earliest, today)

    results: list[dict] = []
    demoted_types: set[str] = set()
    for config in live:
        start = since_for(value, config.strategy_type)
        rs = [r for day, _stamp, r in sorted(trades.get(config.strategy_type, [])) if day >= start]
        verdict = judge(rs)
        value.setdefault("last", {})[config.strategy_type] = {
            **verdict.as_dict(),
            "since": start.isoformat(),
            "checked_on": today.isoformat(),
            "name": config.name,
        }
        results.append(
            {"id": config.id, "name": config.name, "strategy_type": config.strategy_type, **verdict.as_dict()}
        )
        if verdict.demote:
            demoted_types.add(config.strategy_type)

    if demoted_types:
        before = [c.model_dump() for c in configs]
        updated = [
            c.model_copy(update={"live_orders": False})
            if c.enabled and c.live_orders and c.strategy_type in demoted_types
            else c
            for c in configs
        ]
        after = [c.model_dump() for c in updated]
        row.value = after
        flag_modified(row, "value")
        await record_revision(session, STRATEGIES_KEY, after, summarise_strategies(before, after))
        for item in results:
            if item["demote"]:
                session.add(
                    AuditLog(
                        user_id=None,
                        event_type="strategy.auto_demoted",
                        metadata_json=item,
                        message=f"{item['name']} moved from live to paper: {item['reason']}",
                    )
                )
    await _save_state(session, value)
    await session.commit()
    return results


async def announce(settings, results: list[dict]) -> None:  # noqa: ANN001
    """Telegram, demotions only. Never raises."""
    demoted = [item for item in results if item["demote"]]
    if not demoted:
        return
    try:
        from app.services.telegram import TelegramNotificationService
        from app.services.telegram_config import configured_settings

        effective = await configured_settings(settings)
        if not effective.telegram_is_configured:
            return
        for item in demoted:
            await TelegramNotificationService(effective).send_message(
                f"\U0001f4c9 <b>STRATEGY MOVED TO PAPER</b>\n\n<b>{item['name']}</b>\n{item['reason']}\n\n"
                "It keeps trading on paper. Making it live again is your decision on the Strategies screen, "
                "and the count starts afresh.",
                parse_mode="HTML",
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("demotion_rule.announce_failed", error=str(exc))
