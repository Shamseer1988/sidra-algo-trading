"""Check that every application container runs the code that is checked out.

Read-only. It builds nothing, restarts nothing, and reads no secret. Run it on
the NAS host from the repository root, after a deploy and whenever in doubt:

    python3 apps/api/scripts/verify_deployment.py
    python3 apps/api/scripts/verify_deployment.py --json

or through ``scripts/verify-deployment.sh``, which does the same.

What it compares, per service:

* api, scanner-worker, swing-worker, research-worker: the source fingerprint of the ``app``
  package inside the running container against the same fingerprint of the
  checkout on disk, and the build commit baked into the image against
  ``git rev-parse HEAD``.
* web: the build commit only. Its code is a compiled Next.js bundle, so there
  is no source to fingerprint inside it.

Exit code 0 when everything matches, 1 when anything does not or a service is
not running, 2 when the check itself could not run. A build commit of
"unknown" -- an image built before the commit was stamped in -- is a warning,
not a failure, provided the source fingerprint still matches.

Why it exists: on 27 November 2026 the swing worker had been running code 45
hours older than the API, because the documented deploy rebuilt only
``api scanner-worker``. Start times did not show it; only hashing the source in
each container did.

**Standard library only, and Python 3.8.** The NAS host has a plain python3
(3.8.15 on 27 November 2026) and nothing else,
so this must not import the application. It loads ``app/services/build_info.py``
by path, which is itself standard-library only.

**Pinned workers.** A change that touches no code a VM worker runs may be
deployed without rebuilding the VMs. ``~/sidra-deploy/expected.json`` on the
NAS then names, per worker, the exact commit it is expected to run and every
path that may differ between that commit and the checkout:

    {"scanner-worker": {"commit": "<40 hex>", "allow_changed": ["apps/web/features/manual/"]}}

Such a worker shows PINNED, never OK. It must still report that commit and a
fresh heartbeat. api and web cannot be pinned. A pin file that is malformed,
unreadable, writable by others or owned by someone else fails the check, and
with no file every worker must run the checkout. See CLAUDE.md for removing one.

**It prints no secret.** It never reads ``.env`` and never runs ``env`` or
``printenv`` in a container. Each container is asked to run one fixed command
that prints a commit hash and a fingerprint; anything else it returns is
dropped before printing, and a commit that is not a hex string is shown as
"unknown".
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional  # noqa: UP035 - the NAS host runs Python 3.8

PYTHON_SERVICES = ("api", "scanner-worker", "swing-worker", "research-worker")
# Expected to be stopped on the NAS: research runs on the research VM (28 Nov
# 2026). Not running is OK; running here is a warning, and running other code
# than the checkout is still a failure.
OPTIONAL_SERVICES = ("research-worker",)
WEB_SERVICE = "web"
# Workers that run on a Proxmox VM rather than on the NAS (since 7 Dec 2026:
# scanner and swing on VM 161 sidra-compute, research on VM 160). The NAS cannot
# exec into them, so each is checked through the host snapshot it publishes to
# the shared Redis every 30-60 s (app/services/infra_telemetry.py): the commit
# its image was built from, and when it last reported. Its source is not hashed.
REMOTE_SNAPSHOT_KEYS = {
    "scanner-worker": "infra:host:compute-scanner",
    "swing-worker": "infra:host:compute-swing",
    "research-worker": "infra:host:research-vm",
}
REMOTE_STALE_AFTER_SECONDS = 300
# The topology as deployed. SIDRA_REMOTE_WORKERS or --remote-workers overrides it;
# "none" checks every worker on the NAS again.
DEFAULT_REMOTE_WORKERS = "scanner-worker,swing-worker,research-worker"
APPLICATION_SERVICES = (*PYTHON_SERVICES, WEB_SERVICE)

PINNABLE = tuple(REMOTE_SNAPSHOT_KEYS)  # never api or web
DEFAULT_PINS = "~/sidra-deploy/expected.json"
PIN_BYTES = 20_000
# A directory may be allowed only this deep, e.g. apps/web/features/manual/.
PIN_DIRECTORY_DEPTH = 4

PYTHON_PROBE = ["python", "-m", "app.services.build_info"]
# For containers built before app/services/build_info.py existed. The same
# algorithm as build_info.source_fingerprint, inline, run from /app; a test
# holds the two to the same answer. Reads one environment variable and prints
# it only if it is a hex commit.
PYTHON_FALLBACK_PROBE = [
    "python",
    "-c",
    "import hashlib,json,os,pathlib\n"
    "r=pathlib.Path('app');h=hashlib.sha256()\n"
    "for p in sorted(x for x in r.rglob('*.py') if '__pycache__' not in x.parts and x.is_file()):\n"
    " h.update(p.relative_to(r).as_posix().encode());h.update(b'\\0');h.update(p.read_bytes());h.update(b'\\0')\n"
    "c=os.environ.get('SIDRA_BUILD_COMMIT','').strip().lower()\n"
    "ok=7<=len(c)<=40 and set(c)<=set('0123456789abcdef')\n"
    "print(json.dumps({'commit':c if ok else 'unknown','source_fingerprint':h.hexdigest()}))",
]
# Prints only the one variable, and only after the same hex check build_info applies.
WEB_PROBE = [
    "node",
    "-e",
    "const c=(process.env.SIDRA_BUILD_COMMIT||'').trim().toLowerCase();"
    "console.log(JSON.stringify({commit:/^[0-9a-f]{7,40}$/.test(c)?c:'unknown'}))",
]

OK, WARN, FAIL, PINNED = "OK", "WARN", "FAIL", "PINNED"

# (service, command) -> stdout, or None when the service is not running or the
# command failed. Injected so the comparison can be tested without Docker.
#
# Spelled with typing's List and Optional because this line is evaluated at
# import, and the NAS host's python3 is 3.8, where ``list[str]`` and
# ``collections.abc.Callable[...]`` raise TypeError. Every other annotation in
# this file is a string under ``from __future__ import annotations``.
Runner = Callable[[str, List[str]], Optional[str]]  # noqa: UP006, UP007, UP045


def _load_build_info(repo_root: Path):  # noqa: ANN202 - a module object
    path = repo_root / "apps" / "api" / "app" / "services" / "build_info.py"
    spec = importlib.util.spec_from_file_location("sidra_build_info", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass
class ServiceCheck:
    service: str
    state: str
    commit: str | None = None
    source_fingerprint: str | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class Verdict:
    expected_commit: str
    expected_source_fingerprint: str
    services: list[ServiceCheck]

    @property
    def state(self) -> str:
        states = {item.state for item in self.services}
        return next((state for state in (FAIL, WARN, PINNED) if state in states), OK)


def _clean_commit(value: object, build_info) -> str:  # noqa: ANN001
    return build_info.build_commit({build_info.BUILD_COMMIT_ENV: str(value or "")})


def _clean_fingerprint(value: object) -> str | None:
    text = str(value or "").strip().lower()
    return text if len(text) == 64 and all(ch in "0123456789abcdef" for ch in text) else None


def _parse(stdout: str | None) -> dict | None:
    if not stdout:
        return None
    for line in reversed(stdout.strip().splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _age_seconds(observed_at: object, now: datetime) -> int | None:
    try:
        parsed = datetime.fromisoformat(str(observed_at))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)  # noqa: UP017 - the NAS host runs Python 3.8
    return max(0, int((now - parsed).total_seconds()))


def _commit40(value: object) -> bool:
    return isinstance(value, str) and len(value) == 40 and all(ch in "0123456789abcdef" for ch in value)


def _pin_path_problem(path: object) -> str | None:
    if not isinstance(path, str) or not path or path != path.strip():
        return "an empty or padded path"
    if any(ch in path for ch in "*?[]\\"):
        return "a wildcard or backslash"
    parts = path.rstrip("/").split("/")
    if path.startswith(("/", "~")) or any(part in ("", ".", "..") for part in parts):
        return "not a plain path inside the repository"
    if path.endswith("/") and len(parts) < PIN_DIRECTORY_DEPTH:
        return "a directory that is too broad"
    return None


def parse_pins(text: str) -> dict:
    """The pins in a file's text. Raises ValueError, naming what is wrong, for anything unexpected."""
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("it is not a JSON object")
    for service, pin in value.items():
        if service not in PINNABLE:
            raise ValueError(f"{str(service)[:40]!r} cannot be pinned")
        if not isinstance(pin, dict) or set(pin) != {"commit", "allow_changed"}:
            raise ValueError(f"{service} needs exactly commit and allow_changed")
        if not _commit40(pin["commit"]):
            raise ValueError(f"{service}: commit must be the full 40 characters")
        paths = pin["allow_changed"]
        if not isinstance(paths, list) or not paths:
            raise ValueError(f"{service}: allow_changed must list at least one path")
        for path in paths:
            problem = _pin_path_problem(path)
            if problem:
                raise ValueError(f"{service}: allow_changed has {problem}")
    return value


def load_pins(path: Path) -> tuple[dict, str | None]:
    """(pins, why the file is refused). No file at all is (none, no problem)."""
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        return {}, None
    except OSError as exc:
        return {}, f"cannot be read ({type(exc).__name__})"
    if not stat.S_ISREG(found.st_mode):
        return {}, "is not a plain file"
    mine = getattr(os, "getuid", lambda: found.st_uid)()
    try:
        folder = os.stat(path.parent)
        for item, what in ((found, "the file"), (folder, "its folder")):
            if item.st_uid not in (mine, 0):
                return {}, f"{what} is owned by another user"
            if item.st_mode & 0o022:
                return {}, f"{what} can be written by others (chmod go-w)"
        if found.st_size > PIN_BYTES:
            return {}, "is too large"
        return parse_pins(path.read_text(encoding="utf-8")), None
    except ValueError as exc:
        return {}, f"is malformed: {str(exc)[:200]}"
    except OSError as exc:
        return {}, f"cannot be read ({type(exc).__name__})"


def _allowed(changed: str, paths: list) -> bool:
    return any(changed.startswith(path) if path.endswith("/") else changed == path for path in paths)


def judge_pin(check: ServiceCheck, pin: dict, expected_commit: str, changed: Callable[[str], Optional[list]]) -> None:  # noqa: UP045
    """Turn "other commit" into PINNED when it is exactly the pinned one and nothing else changed."""
    if check.commit != pin["commit"]:
        check.state = FAIL
        check.notes.append("is not the pinned commit either")
        return
    files = changed(pin["commit"]) if _commit40(expected_commit) else None
    if files is None:
        check.state = FAIL
        check.notes.append("cannot list what changed since the pinned commit")
        return
    outside = [name for name in files if not _allowed(name, pin["allow_changed"])]
    if outside:
        check.state = FAIL
        check.notes.append(f"{len(outside)} changed file(s) not allowed by the pin, first: {outside[0][:120]}")
        return
    check.state = PINNED
    check.notes.append(f"pinned: {len(files)} changed file(s), all allowed")


def remote_check(
    service: str,
    snapshot: str | None,
    expected_commit: str,
    build_info,  # noqa: ANN001
    now: datetime,
    pin: Optional[dict] = None,  # noqa: UP045
    changed: Optional[Callable[[str], Optional[list]]] = None,  # noqa: UP045
) -> ServiceCheck:
    """A worker on a remote VM, judged by the host snapshot it last published to Redis."""
    reported = _parse(snapshot)
    if reported is None:
        return ServiceCheck(
            service, FAIL, notes=["remote VM: no snapshot in Redis (worker down, or silent for 3 minutes)"]
        )
    check = ServiceCheck(service, OK, commit=_clean_commit(reported.get("commit"), build_info))
    age = _age_seconds(reported.get("observed_at"), now)
    if age is None or age > REMOTE_STALE_AFTER_SECONDS:
        check.state = FAIL
        check.notes.append("remote VM: last report is stale or undated")
    else:
        check.notes.append(f"remote VM, reported {age}s ago (commit only; source not hashed)")
    if check.commit == build_info.UNKNOWN:
        if check.state == OK:
            check.state = WARN
        check.notes.append("image carries no build commit")
    elif expected_commit != build_info.UNKNOWN and check.commit != expected_commit:
        if pin and changed and check.state == OK:  # a stale worker is never pinned
            judge_pin(check, pin, expected_commit, changed)
        else:
            check.state = FAIL
            check.notes.append("built from a different commit than the checkout")
    elif pin:
        check.notes.append("runs the checkout: remove its pin")
    return check


def evaluate(
    expected_commit: str,
    expected_source: str,
    runner: Runner,
    build_info,  # noqa: ANN001 - the module loaded by path
    services: tuple[str, ...] = APPLICATION_SERVICES,
    optional_services: tuple[str, ...] = OPTIONAL_SERVICES,
    remote_services: tuple[str, ...] = (),
    remote_reader: Callable[[str], Optional[str]] | None = None,  # noqa: UP045 - Python 3.8 host
    now: datetime | None = None,
    pins: Optional[dict] = None,  # noqa: UP045
    changed: Optional[Callable[[str], Optional[list]]] = None,  # noqa: UP045
    pin_problem: str | None = None,
) -> Verdict:
    """Ask each service what it runs and compare it with the checkout. Pure apart from the two readers.

    A service in ``remote_services`` runs on a VM: it is checked through its Redis
    snapshot (``remote_reader(key)``), never by ``docker compose exec`` here.
    """
    checks: list[ServiceCheck] = []
    moment = now or datetime.now(timezone.utc)  # noqa: UP017 - Python 3.8 host
    for service in services:
        if service in remote_services and service in REMOTE_SNAPSHOT_KEYS and remote_reader is not None:
            check = remote_check(
                service,
                remote_reader(REMOTE_SNAPSHOT_KEYS[service]),
                expected_commit,
                build_info,
                moment,
                (pins or {}).get(service),
                changed,
            )
            # The same worker also up on the NAS means two scanners (or two swing
            # desks) acting on one account. That is the failure this check exists for.
            if _parse(runner(service, PYTHON_PROBE)) is not None:
                check.state = FAIL
                check.notes.append("ALSO running on the NAS: stop it there, it belongs on the VM")
            checks.append(check)
            continue
        if service == WEB_SERVICE:
            reported = _parse(runner(service, WEB_PROBE))
        else:
            # An image built before build_info existed cannot run the module;
            # the fallback computes the same fingerprint inline.
            reported = _parse(runner(service, PYTHON_PROBE)) or _parse(runner(service, PYTHON_FALLBACK_PROBE))
        if reported is None:
            if service in optional_services:
                checks.append(ServiceCheck(service, OK, notes=["not running on this host (runs on a remote VM)"]))
                continue
            checks.append(ServiceCheck(service, FAIL, notes=["not running, or did not answer the version probe"]))
            continue
        check = ServiceCheck(service, OK, commit=_clean_commit(reported.get("commit"), build_info))
        if service != WEB_SERVICE:
            check.source_fingerprint = _clean_fingerprint(reported.get("source_fingerprint"))
            if check.source_fingerprint is None:
                check.state = FAIL
                check.notes.append("no readable source fingerprint")
            elif check.source_fingerprint != expected_source:
                check.state = FAIL
                check.notes.append("source differs from the checkout: this container runs other code")
        if check.commit == build_info.UNKNOWN:
            if check.state == OK:
                check.state = WARN
            check.notes.append("image carries no build commit (built before SIDRA_BUILD_COMMIT was passed)")
        elif expected_commit != build_info.UNKNOWN and check.commit != expected_commit:
            check.state = FAIL
            check.notes.append("built from a different commit than the checkout")
        if service in optional_services:
            if check.state == OK:
                check.state = WARN
            check.notes.append("running on the NAS; expected to run on a remote VM")
        checks.append(check)

    # When the checkout could not be fingerprinted, every container "differs from
    # the checkout" and the comparison above says nothing useful. The containers
    # can still be compared with each other, and a disagreement is a failure.
    # With a readable checkout fingerprint the per-service check above already
    # names exactly the stale ones, and the matching ones stay OK.
    fingerprints = {item.source_fingerprint for item in checks if item.source_fingerprint}
    if _clean_fingerprint(expected_source) is None and len(fingerprints) > 1:
        for item in checks:
            if item.source_fingerprint and item.state != FAIL:
                item.state = FAIL
                item.notes.append("python services run different code from each other")
    if pin_problem:
        checks.append(ServiceCheck("pin file", FAIL, notes=[f"expected.json {pin_problem}; no pin is applied"]))
    return Verdict(expected_commit, expected_source, checks)


def _short(value: str | None, length: int = 12) -> str:
    return (value or "-")[:length]


def render(verdict: Verdict) -> str:
    lines = [
        "Deployment consistency (read-only)",
        f"  checkout commit       : {_short(verdict.expected_commit)}",
        f"  checkout source hash  : {_short(verdict.expected_source_fingerprint, 16)}",
        "",
        f"  {'service':<16}{'state':<7}{'commit':<14}{'source hash':<18}notes",
    ]
    for item in verdict.services:
        lines.append(
            f"  {item.service:<16}{item.state:<7}{_short(item.commit):<14}"
            f"{_short(item.source_fingerprint, 16):<18}{'; '.join(item.notes)}"
        )
    lines.append("")
    lines.append(f"  RESULT: {verdict.state}")
    if verdict.state == FAIL:
        remote = [item.service for item in verdict.services if any(n.startswith("remote VM") for n in item.notes)]
        local = [name for name in APPLICATION_SERVICES if name not in remote and name not in OPTIONAL_SERVICES]
        lines.append(
            "  Rebuild from this checkout, after the deploy checklist (CLAUDE.md, Deploying a code change):\n"
            "    NAS: SIDRA_BUILD_COMMIT=$(git rev-parse HEAD) /usr/local/bin/docker compose up -d --build --no-deps "
            + " ".join(local)
        )
        if remote:
            lines.append(
                "    Remote VMs ("
                + ", ".join(remote)
                + "): git archive this commit into each VM's src/ and rebuild there."
            )
    return "\n".join(lines)


def docker_runner(docker: str, cwd: Path) -> Runner:
    def run(service: str, command: list[str]) -> str | None:
        try:
            completed = subprocess.run(
                [docker, "compose", "exec", "-T", service, *command],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        # stderr is never printed: a failing exec can echo the command line or
        # the environment it was given, and neither belongs in this output.
        return completed.stdout if completed.returncode == 0 else None

    return run


def redis_reader(docker: str, cwd: Path) -> Callable[[str], Optional[str]]:  # noqa: UP045 - Python 3.8 host
    """GET one fixed infra:host:* key through the NAS redis container. Nothing else is read."""

    def read(key: str) -> str | None:
        if key not in REMOTE_SNAPSHOT_KEYS.values():
            return None
        try:
            completed = subprocess.run(
                [docker, "compose", "exec", "-T", "redis", "redis-cli", "--raw", "GET", key],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return completed.stdout if completed.returncode == 0 else None

    return read


def git_changed(repo_root: Path) -> Callable[[str], Optional[list]]:  # noqa: UP045
    """The files that differ between a commit and the checkout, or None when git cannot say."""

    def changed(commit: str) -> list | None:
        try:
            completed = subprocess.run(
                ["git", "diff", "--no-renames", "--name-only", "-z", commit, "HEAD", "--"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return [name for name in completed.stdout.split("\0") if name]

    return changed


def _git_head(repo_root: Path) -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo_root, capture_output=True, text=True, timeout=20, check=True
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return completed.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only check that all application containers run this checkout.")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[3], help="Repository root.")
    parser.add_argument("--docker", default=None, help="Docker binary (default: /usr/local/bin/docker, else docker).")
    parser.add_argument("--json", action="store_true", help="Print the verdict as JSON.")
    parser.add_argument(
        "--remote-workers",
        default=os.environ.get("SIDRA_REMOTE_WORKERS", DEFAULT_REMOTE_WORKERS),
        help=(
            "Comma-separated workers that run on Proxmox VMs; each is checked through its Redis host snapshot "
            f"(default: {DEFAULT_REMOTE_WORKERS}; 'none' checks them all on this host)."
        ),
    )
    parser.add_argument(
        "--pins",
        default=os.environ.get("SIDRA_PINS", DEFAULT_PINS),
        help=f"Pin file for VM workers (default: {DEFAULT_PINS}).",
    )
    args = parser.parse_args(argv)

    raw_remote = "" if args.remote_workers.strip().lower() == "none" else args.remote_workers
    remote = tuple(item.strip() for item in raw_remote.split(",") if item.strip())

    repo_root = args.repo.resolve()
    try:
        build_info = _load_build_info(repo_root)
        expected_source = build_info.source_fingerprint(repo_root / "apps" / "api" / "app")
    except Exception as exc:  # noqa: BLE001 - reported, never raised at an operator
        print(f"Cannot fingerprint the checkout: {type(exc).__name__}", file=sys.stderr)
        return 2
    expected_commit = _clean_commit(_git_head(repo_root), build_info)
    docker = args.docker or (
        "/usr/local/bin/docker" if Path("/usr/local/bin/docker").exists() else shutil.which("docker")
    )
    if not docker:
        print("Docker was not found.", file=sys.stderr)
        return 2

    pins, pin_problem = load_pins(Path(os.path.expanduser(args.pins)))
    verdict = evaluate(
        expected_commit,
        expected_source,
        docker_runner(docker, repo_root),
        build_info,
        remote_services=remote,
        remote_reader=redis_reader(docker, repo_root),
        pins=pins,
        changed=git_changed(repo_root),
        pin_problem=pin_problem,
    )
    if args.json:
        print(json.dumps({"state": verdict.state, **asdict(verdict)}, indent=2))
    else:
        print(render(verdict))
    return 0 if verdict.state != FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
