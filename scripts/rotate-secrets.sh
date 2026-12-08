#!/usr/bin/env bash
# Rotate the Postgres admin password (POSTGRES_PASSWORD and the one inside
# DATABASE_URL) and/or JWT_SECRET in the NAS checkout's .env. Prints no secret.
#
#   scripts/rotate-secrets.sh postgres|jwt|both
#
# What it does, in order, stopping at the first failure:
#   1. refuses on a weekday between 08:15 and 15:40 IST, while another session
#      holds ~/sidra-deploy/LOCK, or while a job runs in the api container;
#   2. takes the deploy LOCK and copies .env to .env.bak-<time> (mode 600);
#   3. postgres: makes a new password on this machine, sets it in Postgres
#      (ALTER ROLE over stdin, never on a command line), proves it over the
#      network path the app uses (scram), then writes it into .env;
#   4. jwt: writes a new JWT_SECRET into .env (everyone is logged out once);
#   5. recreates api web (no rebuild; the scanner and swing workers run on
#      VM 161 and read the password from /opt/sidra-compute/compute.env there,
#      so update and restart them on the VM after a postgres rotation) and waits
#      for the api to be healthy; if it is not, puts the old password and the
#      old .env back and recreates again;
#   6. runs verify-deployment.sh, appends one line to the deploy log, drops
#      the LOCK.
#
# The daily backup (pg_dump over the container's local socket) does not use
# the password and is unaffected. The research VM uses its own sidra_research
# role and is unaffected.
set -euo pipefail

WHAT="${1:-}"
case "$WHAT" in postgres | jwt | both) ;; *)
  echo "usage: $0 postgres|jwt|both" >&2
  exit 2
  ;;
esac

cd "$(dirname "$0")/.."
DC="${DOCKER:-/usr/local/bin/docker}"
SERVICES="${ROTATE_SERVICES:-api web}"
LOCKDIR="${SIDRA_DEPLOY_DIR:-$HOME/sidra-deploy}"
STAMP="$(TZ=Asia/Kolkata date +%Y%m%d-%H%M%S)"
SESSION="rotate-secrets"

say() { echo "[$(TZ=Asia/Kolkata date +%H:%M:%S)] $*"; }
die() {
  say "STOPPED: $*" >&2
  exit 1
}

# ---------------------------------------------------------------- 1. refuse when it is not safe
if [ -z "${ROTATE_ANY_TIME:-}" ]; then
  dow="$(TZ=Asia/Kolkata date +%u)"
  hm="$(TZ=Asia/Kolkata date +%H%M)"
  if [ "$dow" -le 5 ] && [ "$((10#$hm))" -ge 815 ] && [ "$((10#$hm))" -lt 1540 ]; then
    die "it is a weekday between 08:15 and 15:40 IST; run it after 15:40"
  fi
fi
[ -f .env ] || die "no .env here ($(pwd))"
if [ -f "$LOCKDIR/LOCK" ]; then
  die "another session holds $LOCKDIR/LOCK: $(cat "$LOCKDIR/LOCK")"
fi
if "$DC" compose exec -T api sh -c 'ps aux 2>/dev/null || ps' 2>/dev/null | grep -E "run_sweep|backfill_history|python scripts/" | grep -v grep >/dev/null; then
  die "a script is running in the api container; wait for it"
fi

mkdir -p "$LOCKDIR"
echo "$SESSION claude/epic-knuth-g8brv1 $(TZ=Asia/Kolkata date '+%Y-%m-%d %H:%M') IST rotating $WHAT" >"$LOCKDIR/LOCK"
trap 'rm -f "$LOCKDIR/LOCK"' EXIT

# ---------------------------------------------------------------- 2. keep the old .env
BACKUP=".env.bak-$STAMP"
(umask 077 && cp -p .env "$BACKUP")
chmod 600 "$BACKUP" .env
say "old .env kept as $BACKUP (mode 600)"

env_get() { grep -E "^$1=" .env | head -1 | cut -d= -f2-; }

# Rewrites .env in place. NEW_PG / NEW_JWT come in through the environment,
# never through argv, so they do not show in the process list.
env_write() {
  python3 - <<'PY'
import os, urllib.parse
path = ".env"
lines = open(path).read().split("\n")
new_pg, new_jwt = os.environ.get("NEW_PG"), os.environ.get("NEW_JWT")
seen = set()
for i, line in enumerate(lines):
    key, sep, value = line.partition("=")
    if not sep:
        continue
    if new_pg and key == "POSTGRES_PASSWORD":
        lines[i] = key + "=" + new_pg
        seen.add(key)
    elif new_pg and key == "DATABASE_URL":
        u = urllib.parse.urlsplit(value)
        if u.password is None:
            raise SystemExit("DATABASE_URL has no password to replace")
        host = u.hostname + (":%d" % u.port if u.port else "")
        netloc = "%s:%s@%s" % (u.username, urllib.parse.quote(new_pg, safe=""), host)
        lines[i] = key + "=" + urllib.parse.urlunsplit((u.scheme, netloc, u.path, u.query, u.fragment))
        seen.add(key)
    elif new_jwt and key == "JWT_SECRET":
        lines[i] = key + "=" + new_jwt
        seen.add(key)
want = ({"POSTGRES_PASSWORD", "DATABASE_URL"} if new_pg else set()) | ({"JWT_SECRET"} if new_jwt else set())
if seen != want:
    raise SystemExit("did not find: " + ", ".join(sorted(want - seen)))
tmp = path + ".tmp"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    f.write("\n".join(lines))
os.replace(tmp, path)
PY
}

PG_USER="$(env_get POSTGRES_USER)"
PG_DB="$(env_get POSTGRES_DB)"
PG_DB="${PG_DB:-$PG_USER}"
OLD_PG="$(env_get POSTGRES_PASSWORD)"

set_pg_password() { # $1 = the password, passed on stdin to psql
  printf "ALTER ROLE \"%s\" PASSWORD '%s';\n" "$PG_USER" "$1" |
    "$DC" compose exec -T postgres psql -q -v ON_ERROR_STOP=1 -U "$PG_USER" -d postgres >/dev/null
}

prove_pg_password() { # over the container's network address: scram, as the app connects
  PGPASSWORD="$1" "$DC" compose exec -T -e PGPASSWORD postgres sh -c \
    'psql -h "$(hostname -i | cut -d" " -f1)" -U "$0" -d "$1" -tAc "select 1"' "$PG_USER" "$PG_DB" 2>/dev/null | grep -qx 1
}

rollback() {
  say "ROLLING BACK"
  if [ "$WHAT" != jwt ]; then
    set_pg_password "$OLD_PG" && say "old Postgres password restored in the database"
  fi
  cp -p "$BACKUP" .env && chmod 600 .env && say "old .env restored"
  # shellcheck disable=SC2086
  "$DC" compose up -d $SERVICES >/dev/null 2>&1 || true
}

# ---------------------------------------------------------------- 3. postgres
if [ "$WHAT" != jwt ]; then
  [ -n "$PG_USER" ] && [ -n "$OLD_PG" ] || die "POSTGRES_USER or POSTGRES_PASSWORD missing from .env"
  prove_pg_password "$OLD_PG" || die "the current password in .env does not log in over the network; not touching it"
  NEW_PG="$(openssl rand -hex 24)"
  export NEW_PG
  set_pg_password "$NEW_PG" || die "ALTER ROLE failed; nothing changed"
  if ! prove_pg_password "$NEW_PG"; then
    set_pg_password "$OLD_PG"
    die "the new password did not log in; the old one is back"
  fi
  say "new Postgres password set and proven over the network"
fi

# ---------------------------------------------------------------- 4. jwt
if [ "$WHAT" != postgres ]; then
  NEW_JWT="$(openssl rand -hex 32)"
  export NEW_JWT
fi

if ! env_write; then
  rollback
  die ".env could not be rewritten"
fi
# A file created on a Synology share takes the folder ACL (rwxrwxrwx), whatever
# mode it was opened with: set 600 again after the swap.
chmod 600 .env
unset NEW_PG NEW_JWT
say ".env updated ($WHAT)"

# ---------------------------------------------------------------- 5. recreate and wait
# shellcheck disable=SC2086
SIDRA_BUILD_COMMIT="$(git rev-parse HEAD)" "$DC" compose up -d $SERVICES >/dev/null 2>&1 || {
  rollback
  die "docker compose up failed"
}
API="$("$DC" compose ps -q api)"
healthy=""
for _ in $(seq 1 60); do
  if [ "$("$DC" inspect -f '{{.State.Health.Status}}' "$API" 2>/dev/null)" = healthy ]; then
    healthy=1
    break
  fi
  sleep 3
done
if [ -z "$healthy" ]; then
  rollback
  die "the api did not become healthy within 3 minutes"
fi
say "services recreated; api healthy"

# ---------------------------------------------------------------- 6. verify and log
VERIFY="skipped"
if [ -x scripts/verify-deployment.sh ]; then
  if scripts/verify-deployment.sh >/dev/null 2>&1; then VERIFY="OK"; else VERIFY="MISMATCH (run scripts/verify-deployment.sh)"; fi
fi
echo "$(TZ=Asia/Kolkata date '+%Y-%m-%d %H:%M') IST  $SESSION  $(git rev-parse --short HEAD)  ROTATED $WHAT (no rebuild; $SERVICES recreated; api healthy; verify $VERIFY; old .env at $BACKUP)" >>"$LOCKDIR/log.txt"
say "done. verify: $VERIFY. Old values remain only in $BACKUP on this machine."
