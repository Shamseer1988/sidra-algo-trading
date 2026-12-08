#!/bin/sh
set -eu
BACKUP_DIR="/volume1/docker/sidra-algo-trading/backups"
CMD="${SSH_ORIGINAL_COMMAND:-}"
case "$CMD" in
  list)
    ls -1 "$BACKUP_DIR" | grep -E '^intraday-sentinel-[0-9]{8}-[0-9]{6}\.sql\.gz$' | sort
    ;;
  "get "*)
    FILE="${CMD#get }"
    case "$FILE" in
      *[!A-Za-z0-9._-]*|*/*|*..*)
        echo "refused" >&2; exit 1 ;;
      intraday-sentinel-*.sql.gz)
        exec cat "$BACKUP_DIR/$FILE" ;;
      *)
        echo "refused" >&2; exit 1 ;;
    esac
    ;;
  *)
    echo "refused" >&2; exit 1 ;;
esac
