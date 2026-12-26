#!/bin/sh
# Timestamped, compressed PostgreSQL dump. POSIX-sh counterpart to backup-postgres.ps1,
# written for unattended use from Synology DSM Task Scheduler (run as root).
#
#   scripts/backup-postgres.sh
#
# Named Docker volumes live under /volume1/@docker, which Hyper Backup cannot select as a
# source, so these dumps are the only backup of the trading data and of the strategy and
# trading-control rows in application_settings. Point Hyper Backup at backups/.
#
# Task Scheduler runs with a minimal environment and no working directory, so PATH is set
# explicitly and every path is resolved from the script's own location.

set -e

PATH=/usr/local/bin:/usr/bin:/bin:/sbin:/usr/sbin
export PATH

KEEP_DAYS=${KEEP_DAYS:-30}
MIN_BYTES=${MIN_BYTES:-10000}

PROJECT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$PROJECT"

[ -f .env ] || { echo "Missing .env in $PROJECT" >&2; exit 1; }

mkdir -p backups
LOG=backups/backup.log
STAMP=$(date +%Y%m%d-%H%M%S)
TMP="backups/.dump-$STAMP.sql.gz"
FAILED="backups/.dump-$STAMP.failed"
OUT="backups/intraday-sentinel-$STAMP.sql.gz"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" >> "$LOG"; }

# The log keeps its last thousand lines once it passes 1 MB.
if [ -f "$LOG" ] && [ "$(wc -c < "$LOG")" -gt 1048576 ]; then
    tail -n 1000 "$LOG" > "$LOG.tmp" && cat "$LOG.tmp" > "$LOG"
    rm -f "$LOG.tmp"
fi
# Left by a run that was cut off (a reboot, a full disk).
find backups -name '.dump-*' -mtime +0 -delete

log "starting"

# The dump carries users.password_hash and broker_credentials.encrypted_access_token.
# Both are protected at rest, but the shared folder is world-readable by default.
: > "$TMP"
chmod 600 "$TMP"
# DSM runs this as root. The Z2 pull (deploy/nas-relay/backup-stream.sh) logs in as the
# user who owns the checkout, and could not read a root-owned dump: every pull after
# 7 December 2026 failed with "Permission denied".
if [ "$(id -u)" = 0 ]; then
    chown "$(stat -c %u:%g "$PROJECT/.env")" "$TMP" || log "WARNING: chown failed; the off-site pull cannot read this dump"
fi

# Compressed as it is written, so the uncompressed dump never needs disk space. A pipe's
# exit status is gzip's alone in POSIX sh, so a failed pg_dump leaves a marker file.
if ! {
    docker compose exec -T postgres sh -lc 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB"' 2>> "$LOG" \
        || : > "$FAILED"
} | gzip -c > "$TMP" || [ -e "$FAILED" ]; then
    log "ERROR: pg_dump or gzip failed"
    rm -f "$TMP" "$FAILED"
    exit 1
fi

# Reading it all back proves the file is whole. pg_dump can also exit 0 after writing nothing
# useful; a schema-only dump already exceeds MIN_BYTES, so anything smaller is not worth keeping.
if ! gzip -t "$TMP" 2>> "$LOG"; then
    log "ERROR: the compressed dump cannot be read back"
    rm -f "$TMP"
    exit 1
fi
SIZE=$(gzip -dc "$TMP" | wc -c)
if [ "$SIZE" -lt "$MIN_BYTES" ]; then
    log "ERROR: dump is only $SIZE bytes, refusing to keep it"
    rm -f "$TMP"
    exit 1
fi

# Renamed into place only once it is known good, so a partial file never lands in backups/
# looking like a usable one.
mv "$TMP" "$OUT"
log "OK $OUT ($SIZE bytes uncompressed)"

find backups -name 'intraday-sentinel-*.sql.gz' -mtime "+$KEEP_DAYS" -delete

echo "Backup written to $PROJECT/$OUT"
