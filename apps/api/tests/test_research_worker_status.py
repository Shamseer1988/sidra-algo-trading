"""The research worker says which commit it runs, so the Research Lab can compare it with the NAS."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.api.routes.research import _same_code
from app.services.research_worker_status import parse_heartbeat

NOW = datetime(2026, 12, 4, 17, 0, tzinfo=UTC)
COMMIT = "3bfba5c013e0aa1234567890abcdef1234567890"


def _beat(*fields: str, ago: timedelta = timedelta(seconds=5)) -> str:
    return "|".join([(NOW - ago).isoformat(), *fields])


def test_a_worker_reports_its_commit():
    seen = parse_heartbeat(_beat("open", "research:vm:7", COMMIT), NOW)
    assert seen.status == "healthy"
    assert seen.commit == COMMIT
    assert seen.detail == "research:vm:7 is running."


def test_a_worker_built_before_the_commit_field_still_reads_as_healthy():
    seen = parse_heartbeat(_beat("closed", "research:vm:7"), NOW)
    assert seen.status == "healthy"
    assert seen.commit is None
    assert "research:vm:7 is running." in seen.detail


@pytest.mark.parametrize("reported", ["unknown", "", "not-a-hash!", "abc", "x" * 41, "<script>"])
def test_anything_but_a_commit_hash_is_not_repeated(reported):
    assert parse_heartbeat(_beat("open", "research:vm:7", reported), NOW).commit is None


def test_a_blocked_or_silent_worker_still_says_which_code_it_had():
    assert parse_heartbeat(_beat("schema", "research:vm:7", COMMIT), NOW).commit == COMMIT
    stale = parse_heartbeat(_beat("open", "research:vm:7", COMMIT, ago=timedelta(minutes=10)), NOW)
    assert (stale.status, stale.commit) == ("stale", COMMIT)


@pytest.mark.parametrize(
    "worker, api, expected",
    [
        (COMMIT, COMMIT, True),
        (COMMIT[:12], COMMIT, True),
        (COMMIT, "e5a1d6d0000", False),
        (None, COMMIT, None),
        (COMMIT, "unknown", None),
    ],
)
def test_same_code_compares_commits_and_admits_when_it_cannot(worker, api, expected):
    assert _same_code(worker, api) is expected
