#!/bin/sh
# Restore a dump made by backup-postgres.sh. POSIX sh, for the NAS; run as root if the
# dump is root-only.
#
#   scripts/restore-postgres.sh --drill [dump.sql.gz]
#       Loads the dump (the newest in backups/ by default) into a throwaway Postgres
#       container with no network, prints row counts and removes it. The live database
#       is not touched.
#
#   scripts/restore-postgres.sh --replace dump.sql.gz
#       Loads the dump into a new database beside the live one and, only if all of it
#       loads, swaps the names. The old database is kept as <name>_before_<time>.
#       Refuses while anything else is connected, so stop api and the VM workers first.
#
# The database is about 14 GB (Dec 2026); both modes need that much free disk.

set -eu

PATH=/usr/local/bin:/usr/bin:/bin:/sbin:/usr/sbin
export PATH

die() {
    echo "STOPPED: $*" >&2
    exit 1
}

usage() {
    echo "usage: $0 --drill [dump.sql.gz] | --replace dump.sql.gz" >&2
    exit 2
}

MODE="${1:-}"
case "$MODE" in --drill | --replace) ;; *) usage ;; esac
DUMP="${2:-}"
case "$DUMP" in "" | /*) ;; *) DUMP="$(pwd)/$DUMP" ;; esac

PROJECT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$PROJECT"

if [ -z "$DUMP" ] && [ "$MODE" = --drill ]; then
    DUMP=$(ls -1 "$PROJECT"/backups/intraday-sentinel-*.sql.gz 2>/dev/null | tail -n 1)
fi
[ -n "$DUMP" ] || usage
[ -r "$DUMP" ] || die "cannot read $DUMP"

# Reading 14 GB competes with the live path for disk and memory.
if [ -z "${RESTORE_ANY_TIME:-}" ]; then
    dow=$(TZ=Asia/Kolkata date +%u)
    hm=$(TZ=Asia/Kolkata date +%H%M | sed 's/^0*//')
    if [ "$dow" -le 5 ] && [ "${hm:-0}" -ge 815 ] && [ "${hm:-0}" -lt 1540 ]; then
        die "it is a weekday between 08:15 and 15:40 IST"
    fi
fi

echo "checking that $DUMP can be read to the end..."
gzip -t "$DUMP" || die "the dump is damaged"

FAILED=$(mktemp)
rm -f "$FAILED"

# $1 = database, the rest = the command that reaches psql. Stops at the first SQL error.
# A pipe's status is psql's alone in POSIX sh, so a failed gzip leaves a marker file.
load() {
    db=$1
    shift
    {
        gzip -dc "$DUMP" || : > "$FAILED"
    } | "$@" psql -q -v ON_ERROR_STOP=1 -U "$PG_USER" -d "$db" > /dev/null || return 1
    [ ! -e "$FAILED" ]
}

COUNTS="select 'alembic ' || version_num from alembic_version;
select 'users ' || count(*) from users;
select 'application_settings ' || count(*) from application_settings;
select 'paper_positions ' || count(*) from paper_positions;
select 'live_order_submissions ' || count(*) from live_order_submissions;
select 'market_candles ' || count(*) from market_candles;"

PG_USER=$(grep -E '^POSTGRES_USER=' .env 2>/dev/null | head -1 | cut -d= -f2-)
PG_USER=${PG_USER:-postgres}

# ---------------------------------------------------------------- drill
if [ "$MODE" = --drill ]; then
    NAME="sidra-restore-drill-$$"
    trap 'docker rm -f -v "$NAME" > /dev/null 2>&1 || true; rm -f "$FAILED"' EXIT INT TERM
    docker run -d --name "$NAME" --network none --memory 1g \
        -e POSTGRES_USER="$PG_USER" -e POSTGRES_DB=drill -e POSTGRES_HOST_AUTH_METHOD=trust \
        postgres:16-alpine > /dev/null
    # Over TCP: the temporary server that initialises the cluster listens on the socket only.
    n=0
    until docker exec "$NAME" pg_isready -q -h 127.0.0.1 -U "$PG_USER"; do
        n=$((n + 1))
        [ "$n" -lt 60 ] || die "the throwaway Postgres did not start"
        sleep 2
    done
    # The dump grants rights to this role (infra/sql/research_role.sql).
    docker exec "$NAME" psql -q -U "$PG_USER" -d drill -c 'CREATE ROLE sidra_research'
    echo "loading (this takes a long time)..."
    load drill docker exec -i "$NAME" || die "the dump did not load"
    echo "$COUNTS" | docker exec -i "$NAME" psql -At -v ON_ERROR_STOP=1 -U "$PG_USER" -d drill
    echo "DRILL OK: $DUMP"
    exit 0
fi

# ---------------------------------------------------------------- replace
trap 'rm -f "$FAILED"' EXIT
[ -f .env ] || die "no .env in $PROJECT"
DB=$(grep -E '^POSTGRES_DB=' .env | head -1 | cut -d= -f2-)
[ -n "$DB" ] || die "POSTGRES_DB missing from .env"
[ ! -f "${SIDRA_DEPLOY_DIR:-$HOME/sidra-deploy}/LOCK" ] || die "a deploy is in progress (sidra-deploy/LOCK)"

# exec -T forwards stdin, which would swallow the typed confirmation.
pg() { docker compose exec -T postgres "$@" < /dev/null; }
sql() { pg psql -At -v ON_ERROR_STOP=1 -U "$PG_USER" -d postgres -c "$1"; }

others() {
    sql "select coalesce(client_addr::text, 'local') || ' ' || application_name from pg_stat_activity where datname = '$DB'"
}

refuse_if_connected() {
    connected=$(others) || die "cannot ask Postgres who is connected"
    [ -z "$connected" ] || die "still connected to $DB (stop api and the workers on both VMs):
$connected"
}
refuse_if_connected

printf 'This replaces the live database "%s" with %s.\nType the database name to go on: ' "$DB" "$DUMP"
read -r answer
[ "$answer" = "$DB" ] || die "not confirmed"

STAMP=$(TZ=Asia/Kolkata date +%Y%m%d_%H%M%S)
NEW="${DB}_restore_$STAMP"
OLD="${DB}_before_$STAMP"

sql "CREATE DATABASE \"$NEW\""
echo "loading into $NEW (this takes a long time)..."
load "$NEW" docker compose exec -T postgres ||
    die "the dump did not load. $DB is untouched; remove the half-loaded copy with DROP DATABASE \"$NEW\""
pg psql -At -v ON_ERROR_STOP=1 -U "$PG_USER" -d "$NEW" -c "$COUNTS" ||
    die "$NEW lacks a table that should be there. $DB is untouched"

refuse_if_connected
sql "ALTER DATABASE \"$DB\" RENAME TO \"$OLD\""
if ! sql "ALTER DATABASE \"$NEW\" RENAME TO \"$DB\""; then
    sql "ALTER DATABASE \"$OLD\" RENAME TO \"$DB\""
    die "could not rename $NEW; the old database is back under its own name"
fi
# A database-level grant is not part of a dump of that database.
if [ "$(sql "select 1 from pg_roles where rolname = 'sidra_research'")" = 1 ]; then
    sql "GRANT CONNECT ON DATABASE \"$DB\" TO sidra_research"
fi

echo "RESTORED. The previous database is kept as $OLD."
echo "Next: start api and the workers, check the app, then drop $OLD yourself to free the space."
