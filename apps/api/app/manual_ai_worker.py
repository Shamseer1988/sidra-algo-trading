"""The Manual Desk's AI worker: takes a prompt from Redis, asks Claude, returns the answer.

    python3 manual_ai_worker.py

One file, needing only Python and ``redis``, so its container holds nothing else
of the app: no database login, no broker key, no order code. It runs the ordinary
``claude`` command, signed in with the owner's own Claude plan through
CLAUDE_CODE_OAUTH_TOKEN. That token is read from the environment, handed to
``claude`` and never logged, stored or sent anywhere else.

Claude is given no tool except web search, no project files and no settings, so a
hostile web page or filing can change words in an answer but cannot run anything.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone

JOBS_KEY = "manual:ai:jobs"
RESULTS_KEY = "manual:ai:results"
HEARTBEAT_KEY = "manual:ai:worker"
TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"
HEARTBEAT_SECONDS = 30
RUN_SECONDS = 20 * 60
# The app gives up on an unanswered brief after 40 minutes, so an older job is not worth running.
OLDEST_JOB_SECONDS = 15 * 60
MAX_TURNS = 60
MODELS = ("claude-sonnet-5-6", "claude-opus-5-6", "claude-haiku-5-5")


def command(job: dict) -> list[str]:
    if job["model"] not in MODELS:
        raise ValueError("unknown model")
    tools = "WebSearch" if job.get("web_search") is True else ""
    line = ["claude", "-p", "--model", job["model"], "--tools", tools]
    if tools:
        line += ["--allowedTools", tools]
    return [
        *line,
        "--system-prompt",
        str(job["system"]),
        "--json-schema",
        json.dumps(job["schema"]),
        "--output-format",
        "json",
        "--max-turns",
        str(MAX_TURNS),
        "--strict-mcp-config",
        "--setting-sources",
        "",
        "--disable-slash-commands",
        "--no-session-persistence",
    ]


def child_environment(environ: dict[str, str]) -> dict[str, str]:
    """Only what ``claude`` needs. Not the Redis address, and no API key that would be billed instead of the plan."""
    return {name: environ[name] for name in ("PATH", "HOME", "LANG", "TZ", TOKEN) if environ.get(name)}


def read_answer(stdout: str) -> dict:
    """What ``claude --output-format json`` printed, as a result message."""
    try:
        body = json.loads(stdout)
    except ValueError:
        return {"ok": False, "error": "OTHER", "detail": "claude printed no readable answer"}
    if isinstance(body, list):
        body = next((row for row in reversed(body) if isinstance(row, dict) and row.get("type") == "result"), {})
    output = body.get("structured_output")
    if not body.get("is_error") and isinstance(output, dict):
        usage = body.get("usage") or {}
        return {
            "ok": True,
            "output": output,
            "usage": {
                "input_tokens": sum(
                    usage.get(name) or 0
                    for name in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
                ),
                "output_tokens": usage.get("output_tokens"),
                # A smaller model does the searching, so the main usage block counts none.
                "web_searches": sum(
                    row.get("webSearchRequests") or 0 for row in (body.get("modelUsage") or {}).values()
                ),
                "turns": body.get("num_turns"),
                "seconds": round((body.get("duration_ms") or 0) / 1000),
            },
        }
    said = str(body.get("result") or body.get("subtype") or "no answer")
    status, lowered = body.get("api_error_status"), said.lower()
    if status == 429 or ("limit" in lowered and ("usage" in lowered or "reached" in lowered or "hit your" in lowered)):
        kind = "LIMIT"
    elif status in (401, 403) or "/login" in lowered or "authenticat" in lowered:
        kind = "AUTH"
    else:
        kind = "OTHER"
    return {"ok": False, "error": kind, "detail": said[:300]}


def run(job: dict, environ: dict[str, str]) -> dict:
    try:
        line = command(job)
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(job["queued_at"])).total_seconds()  # noqa: UP017
        prompt = str(job["prompt"])
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "error": "OTHER", "detail": "the worker could not read the job"}
    if age > OLDEST_JOB_SECONDS:
        return {"ok": False, "error": "OTHER", "detail": "the job waited too long for the worker"}
    if not environ.get(TOKEN):
        return {"ok": False, "error": "AUTH", "detail": "no login"}
    with tempfile.TemporaryDirectory() as empty:
        try:
            done = subprocess.run(  # noqa: S603 - a fixed program; the job supplies argument values only
                line,
                input=prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=RUN_SECONDS,
                cwd=empty,
                env=child_environment(environ),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "OTHER", "detail": "claude took longer than 20 minutes"}
        except OSError as exc:
            return {"ok": False, "error": "OTHER", "detail": f"claude could not start ({type(exc).__name__})"}
    return read_answer(done.stdout)


def beat(client, environ: dict[str, str]) -> None:  # noqa: ANN001
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")  # noqa: UP017
    client.set(HEARTBEAT_KEY, json.dumps({"at": now, "login": bool(environ.get(TOKEN))}), ex=HEARTBEAT_SECONDS * 3)


def _log(message: str) -> None:
    print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {message}", flush=True)  # noqa: T201, UP017


def main() -> None:
    import redis

    environ = dict(os.environ)
    client = redis.Redis.from_url(environ["REDIS_URL"], decode_responses=True, socket_timeout=60)

    def keep_beating() -> None:
        while True:
            try:
                beat(client, environ)
            except redis.RedisError as exc:
                _log(f"heartbeat failed: {type(exc).__name__}")
            time.sleep(HEARTBEAT_SECONDS)

    threading.Thread(target=keep_beating, daemon=True).start()
    _log(f"ready, login {'set' if environ.get(TOKEN) else 'MISSING'}")
    while True:
        try:
            taken = client.blpop([JOBS_KEY], timeout=30)
            if not taken:
                continue
            job = json.loads(taken[1])
            result = run(job, environ)
            _log(f"{job.get('model')}: {'ok' if result['ok'] else result['error']} {result.get('usage', '')}")
            client.rpush(RESULTS_KEY, json.dumps({"brief_id": job.get("brief_id"), **result}))
            client.expire(RESULTS_KEY, 24 * 3600)
        except redis.RedisError as exc:
            _log(f"redis: {type(exc).__name__}")
            time.sleep(10)
        except (ValueError, AttributeError):
            _log("skipped an unreadable job")


if __name__ == "__main__":
    sys.exit(main())
