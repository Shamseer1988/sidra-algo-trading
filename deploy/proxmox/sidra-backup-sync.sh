#!/bin/bash
set -euo pipefail
NAS_HOST="Shamseer_Admin@192.168.150.50"
KEY="/root/.ssh/nas_backup_pull"
AGE_KEY="/root/.config/sidra-backup-age.key"
RECIPIENT="$(age-keygen -y "$AGE_KEY")"
DEST="/mnt/pve/hdd/sidra-backups"
KEEP_DAYS=30

mkdir -p "$DEST"
LATEST=$(ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 "$NAS_HOST" list | tail -n 1)
if [ -z "$LATEST" ]; then
  echo "No backups listed on NAS" >&2
  exit 1
fi

OUT="$DEST/${LATEST}.age"
if [ ! -f "$OUT" ]; then
  TMP="$OUT.tmp"
  ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=accept-new "$NAS_HOST" "get $LATEST" | age -r "$RECIPIENT" -o "$TMP"
  # Verify decrypt + gzip integrity before moving into place
  age -d -i "$AGE_KEY" "$TMP" | gzip -t
  chmod 600 "$TMP"
  mv "$TMP" "$OUT"
  echo "SYNCED_AND_VERIFIED: $OUT ($(du -h "$OUT" | cut -f1))"
else
  echo "ALREADY_SYNCED: $OUT"
fi

find "$DEST" -name 'intraday-sentinel-*.sql.gz.age' -mtime "+$KEEP_DAYS" -delete
