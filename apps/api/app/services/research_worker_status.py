"""Reading the research worker's heartbeat, apart from the worker so the API need not import it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

WORKER_HEARTBEAT_KEY = "research:worker:heartbeat"
# The worker writes every 5-30 seconds; three missed minutes means it is gone.
WORKER_SILENT_AFTER = timedelta(minutes=3)


@dataclass(frozen=True)
class WorkerSeen:
    status: str
    detail: str
    last_seen: datetime | None
    # The commit the worker image was built from; None from a worker built
    # before it reported one.
    commit: str | None = None


def parse_heartbeat(raw: str | None, now: datetime) -> WorkerSeen:
    """``"<iso time>|open|<worker id>[|<commit>]"`` -> healthy / stale / offline, with a sentence.

    The commit was added later; a worker built before then sends three fields.
    """
    if not raw:
        return WorkerSeen(
            "offline", "No research worker has reported. Backtests and sweeps will wait in the queue.", None
        )
    try:
        stamp, window, rest = raw.split("|", 2)
        seen = datetime.fromisoformat(stamp)
        worker, _, reported = rest.partition("|")
        # Read back from Redis, so checked like build_commit(): a hash or nothing.
        commit = reported.strip().lower()
        if not (7 <= len(commit) <= 40 and set(commit) <= set("0123456789abcdef")):
            commit = ""
    except ValueError:
        return WorkerSeen("unknown", "The research worker's heartbeat could not be read.", None)
    if now - seen > WORKER_SILENT_AFTER:
        return WorkerSeen("stale", f"Last heard from {worker} at {seen.isoformat()}.", seen, commit or None)
    if window == "schema":
        return WorkerSeen(
            "blocked",
            f"{worker} is running older or newer code than the database's migrations and claims no jobs. "
            "Rebuild the research worker from the commit the NAS runs.",
            seen,
            commit or None,
        )
    waiting = " It is waiting for the research window." if window == "closed" else ""
    return WorkerSeen("healthy", f"{worker} is running.{waiting}", seen, commit or None)
