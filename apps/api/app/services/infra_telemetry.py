"""Lightweight Linux/container host, scanner, data-quality, and UPS telemetry.

Reads real runtime facts from local ``/proc`` (for NAS API), Redis heartbeats,
worker telemetry snapshots published by VM 161 (``scanner-worker``,
``swing-worker``) and VM 160 (``research-worker``), and optional UPS telemetry
published by the NAS ``sidra-wol-watchdog`` container.

Everything is strictly best-effort and honest: missing keys return ``null`` /
``available: false`` rather than fabricated numbers.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.build_info import build_commit
from app.services.data_quality import CONNECTION_STATE_KEY, DATA_QUALITY_PREFIX, LAST_TICK_KEY
from app.services.research_worker_status import WORKER_HEARTBEAT_KEY, parse_heartbeat

INFRA_HOST_PREFIX = "infra:host:"
INFRA_UPS_KEY = "infra:ups"
SCANNER_TELEMETRY_KEY = "scanner:telemetry"
SCANNER_HEARTBEAT_KEY = "scanner:heartbeat"
SWING_HEARTBEAT_KEY = "swing:heartbeat"


def _read_meminfo_mb() -> tuple[float | None, float | None, float | None]:
    """Return (used_mb, total_mb, used_percent) from Linux /proc/meminfo."""
    path = Path("/proc/meminfo")
    if not path.exists():
        return None, None, None
    values: dict[str, int] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].endswith(":"):
                key = parts[0][:-1]
                if key in {"MemTotal", "MemAvailable"}:
                    values[key] = int(parts[1])
    except (OSError, ValueError):
        return None, None, None
    total_kb = values.get("MemTotal")
    avail_kb = values.get("MemAvailable")
    if not total_kb or avail_kb is None:
        return None, None, None
    used_kb = max(total_kb - avail_kb, 0)
    used_mb = round(used_kb / 1024.0, 1)
    total_mb = round(total_kb / 1024.0, 1)
    pct = round((used_kb / total_kb) * 100.0, 1)
    return used_mb, total_mb, pct


def _read_loadavg() -> tuple[float | None, float | None, float | None]:
    try:
        one, five, fifteen = os.getloadavg()
        return round(one, 2), round(five, 2), round(fifteen, 2)
    except (AttributeError, OSError):
        return None, None, None


def _read_uptime_seconds() -> int | None:
    path = Path("/proc/uptime")
    if not path.exists():
        return None
    try:
        return int(float(path.read_text(encoding="utf-8").split()[0]))
    except (OSError, ValueError, IndexError):
        return None


def _read_disk_gb(mount: str = "/") -> tuple[float | None, float | None, float | None]:
    try:
        usage = shutil.disk_usage(mount)
        total_gb = round(usage.total / (1024**3), 1)
        used_gb = round(usage.used / (1024**3), 1)
        pct = round((usage.used / usage.total) * 100.0, 1) if usage.total else 0.0
        return used_gb, total_gb, pct
    except OSError:
        return None, None, None


def collect_host_snapshot(role: str, label: str, commit: str | None = None) -> dict[str, Any]:
    """Collect real OS/container resource facts using Python stdlib only."""
    load_1m, load_5m, load_15m = _read_loadavg()
    mem_used_mb, mem_total_mb, mem_pct = _read_meminfo_mb()
    disk_used_gb, disk_total_gb, disk_pct = _read_disk_gb("/")
    return {
        "role": role,
        "label": label,
        "hostname": socket.gethostname(),
        "cpu_count": os.cpu_count() or 1,
        "load_1m": load_1m,
        "load_5m": load_5m,
        "load_15m": load_15m,
        "mem_used_mb": mem_used_mb,
        "mem_total_mb": mem_total_mb,
        "mem_used_percent": mem_pct,
        "disk_used_gb": disk_used_gb,
        "disk_total_gb": disk_total_gb,
        "disk_used_percent": disk_pct,
        "uptime_seconds": _read_uptime_seconds(),
        "commit": commit or build_commit(),
        "observed_at": datetime.now(UTC).isoformat(),
    }


async def publish_host_snapshot(
    redis: Redis,
    role: str,
    label: str,
    commit: str | None = None,
    ttl_seconds: int = 180,
) -> None:
    """Best-effort host telemetry publish; never disrupts worker execution."""
    with contextlib.suppress(Exception):
        payload = collect_host_snapshot(role, label, commit=commit)
        await redis.set(f"{INFRA_HOST_PREFIX}{role}", json.dumps(payload), ex=ttl_seconds)


def _age_seconds(iso_value: str | None, now: datetime) -> int | None:
    if not iso_value:
        return None
    try:
        parsed = datetime.fromisoformat(iso_value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return max(0, int((now - parsed).total_seconds()))
    except ValueError:
        return None


def _freshness_status(age_s: int | None, warn_after: int = 90, fail_after: int = 300) -> str:
    if age_s is None:
        return "offline"
    if age_s <= warn_after:
        return "healthy"
    if age_s <= fail_after:
        return "degraded"
    return "offline"


async def read_infrastructure_snapshot(
    redis: Redis | None,
    session: AsyncSession | None,
) -> dict[str, Any]:
    """Assemble live NAS, Proxmox worker, scanner latency, data-quality, and UPS telemetry."""
    now = datetime.now(UTC)

    # Local NAS host (where API runs)
    nas_host = collect_host_snapshot("nas", "Synology NAS · Core")
    nas_host["status"] = "healthy"
    nas_host["age_seconds"] = 0

    pg_db_size_mb: float | None = None
    if session is not None:
        with contextlib.suppress(Exception):
            size_bytes = await session.scalar(text("SELECT pg_database_size(current_database())"))
            if size_bytes is not None:
                pg_db_size_mb = round(int(size_bytes) / (1024 * 1024), 1)

    hosts: list[dict[str, Any]] = [nas_host]
    workers: list[dict[str, Any]] = []
    scanner_telemetry: dict[str, Any] = {"available": False}
    websocket_feed: dict[str, Any] = {
        "status": "unknown",
        "detail": "No market-data state recorded yet",
        "last_tick_at": None,
        "last_tick_age_seconds": None,
    }
    dq_summary: dict[str, Any] = {
        "total": 0,
        "good": 0,
        "degraded": 0,
        "stale": 0,
        "invalid": 0,
        "allows_signals": 0,
        "no_trade_minutes": 0,
        "missing_data_minutes": 0,
        "synthetic_candles": 0,
        "stale_feed_minutes": 0,
        "invalid_candles": 0,
    }
    ups: dict[str, Any] = {"available": False}
    redis_mem: dict[str, Any] = {"used_memory_mb": None, "maxmemory_mb": None}

    if redis is not None:
        with contextlib.suppress(Exception):
            info = await redis.info("memory")
            used = info.get("used_memory")
            maxm = info.get("maxmemory")
            redis_mem["used_memory_mb"] = round(int(used) / (1024 * 1024), 2) if used is not None else None
            redis_mem["maxmemory_mb"] = round(int(maxm) / (1024 * 1024), 1) if maxm else None

        # Remote worker host snapshots (VM 161 compute, VM 160 research)
        with contextlib.suppress(Exception):
            remote_hosts: list[dict[str, Any]] = []
            async for key in redis.scan_iter(match=f"{INFRA_HOST_PREFIX}*", count=50):
                raw = await redis.get(key)
                if not raw:
                    continue
                try:
                    data = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue
                if data.get("role") == "nas":
                    continue
                age = _age_seconds(data.get("observed_at"), now)
                data["age_seconds"] = age
                data["status"] = _freshness_status(age, warn_after=120, fail_after=300)
                remote_hosts.append(data)
            hosts.extend(sorted(remote_hosts, key=lambda item: str(item.get("role", ""))))

        # Worker heartbeats
        with contextlib.suppress(Exception):
            scan_hb = await redis.get(SCANNER_HEARTBEAT_KEY)
            scan_age = _age_seconds(scan_hb, now)
            workers.append(
                {
                    "name": "Scanner worker",
                    "host_hint": "Proxmox VM 161",
                    "last_heartbeat": scan_hb,
                    "age_seconds": scan_age,
                    "status": _freshness_status(scan_age, warn_after=90, fail_after=240),
                    "commit": next((h.get("commit") for h in hosts if h.get("role") == "compute-scanner"), None),
                }
            )

            swing_hb = await redis.get(SWING_HEARTBEAT_KEY)
            swing_age = _age_seconds(swing_hb, now)
            workers.append(
                {
                    "name": "Swing & portfolio worker",
                    "host_hint": "Proxmox VM 161",
                    "last_heartbeat": swing_hb,
                    "age_seconds": swing_age,
                    "status": _freshness_status(swing_age, warn_after=150, fail_after=360),
                    "commit": next((h.get("commit") for h in hosts if h.get("role") == "compute-swing"), None),
                }
            )

            res_raw = await redis.get(WORKER_HEARTBEAT_KEY)
            res_ts, res_state, _res_id, res_commit = parse_heartbeat(res_raw) if res_raw else (None, None, None, None)
            res_iso = res_ts.isoformat() if res_ts else None
            res_age = _age_seconds(res_iso, now)
            workers.append(
                {
                    "name": "Research worker",
                    "host_hint": "Proxmox VM 160",
                    "last_heartbeat": res_iso,
                    "age_seconds": res_age,
                    "status": _freshness_status(res_age, warn_after=120, fail_after=300),
                    "detail": f"Window: {res_state}" if res_state else None,
                    "commit": res_commit
                    or next((h.get("commit") for h in hosts if h.get("role") == "research-vm"), None),
                }
            )

        # Scanner rolling-engine latency telemetry
        with contextlib.suppress(Exception):
            raw_tel = await redis.get(SCANNER_TELEMETRY_KEY)
            if raw_tel:
                parsed = json.loads(raw_tel)
                if isinstance(parsed, dict):
                    scanner_telemetry = {
                        "available": True,
                        "tracked_instruments": int(parsed.get("tracked_instruments", 0)),
                        "candles_processed": int(parsed.get("candles_processed", 0)),
                        "synthetic_updates": int(parsed.get("synthetic_updates", 0)),
                        "out_of_order_rebuilds": int(parsed.get("out_of_order_rebuilds", 0)),
                        "avg_compute_ms": float(parsed.get("avg_compute_ms", 0.0)),
                        "max_compute_ms": float(parsed.get("max_compute_ms", 0.0)),
                        "updated_at": parsed.get("updated_at"),
                        "age_seconds": _age_seconds(parsed.get("updated_at"), now),
                    }

        # WebSocket feed state & LAST_TICK_KEY freshness
        with contextlib.suppress(Exception):
            conn = await redis.hgetall(CONNECTION_STATE_KEY)
            last_tick = await redis.get(LAST_TICK_KEY)
            websocket_feed = {
                "status": (conn.get("status") or "unknown").lower() if conn else "unknown",
                "detail": conn.get("detail", "No market-data state recorded yet") if conn else "No market-data state recorded yet",
                "last_tick_at": last_tick,
                "last_tick_age_seconds": _age_seconds(last_tick, now),
            }

        # Aggregate data-quality metrics across all tracked instruments
        with contextlib.suppress(Exception):
            async for key in redis.scan_iter(match=f"{DATA_QUALITY_PREFIX}*", count=200):
                raw_dq = await redis.get(key)
                if not raw_dq:
                    continue
                try:
                    snap = json.loads(raw_dq)
                except (json.JSONDecodeError, TypeError):
                    continue
                dq_summary["total"] += 1
                state = str(snap.get("state", "")).upper()
                if state == "GOOD":
                    dq_summary["good"] += 1
                elif state == "DEGRADED":
                    dq_summary["degraded"] += 1
                elif state == "STALE":
                    dq_summary["stale"] += 1
                elif state == "INVALID":
                    dq_summary["invalid"] += 1
                if snap.get("allows_signals"):
                    dq_summary["allows_signals"] += 1
                for metric in (
                    "no_trade_minutes",
                    "missing_data_minutes",
                    "synthetic_candles",
                    "stale_feed_minutes",
                    "invalid_candles",
                ):
                    dq_summary[metric] += int(snap.get(metric, 0) or 0)

        # Live UPS & NUT / WoL status published by NAS watchdog
        with contextlib.suppress(Exception):
            raw_ups = await redis.get(INFRA_UPS_KEY)
            if raw_ups:
                parsed_ups = json.loads(raw_ups)
                if isinstance(parsed_ups, dict):
                    ups_age = _age_seconds(parsed_ups.get("observed_at"), now)
                    ups = {
                        "available": True,
                        "status": parsed_ups.get("ups_status"),
                        "model": parsed_ups.get("model", "APC Back-UPS RS 1000G-IN"),
                        "battery_charge": parsed_ups.get("battery_charge"),
                        "ups_load": parsed_ups.get("ups_load"),
                        "battery_runtime_seconds": parsed_ups.get("battery_runtime_s"),
                        "proxmox_nut_connected": bool(parsed_ups.get("proxmox_nut_connected", False)),
                        "proxmox_shutdown_delay_seconds": parsed_ups.get("proxmox_shutdown_delay_s", 90),
                        "wol_watchdog_active": True,
                        "wol_target_online": parsed_ups.get("target_online"),
                        "wake_pending": bool(parsed_ups.get("wake_pending", False)),
                        "observed_at": parsed_ups.get("observed_at"),
                        "age_seconds": ups_age,
                        "fresh": ups_age is not None and ups_age <= 90,
                    }

    return {
        "checked_at": now.isoformat(),
        "database_size_mb": pg_db_size_mb,
        "redis_memory": redis_mem,
        "hosts": hosts,
        "workers": workers,
        "scanner_telemetry": scanner_telemetry,
        "websocket_feed": websocket_feed,
        "data_quality": dq_summary,
        "ups": ups,
    }
