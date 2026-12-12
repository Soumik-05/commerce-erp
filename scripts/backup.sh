#!/usr/bin/env bash
# Logical backup with checksum and retention.
#   PG_URL=postgresql://user:pass@host:5432/erp BACKUP_DIR=/var/backups/erp ./scripts/backup.sh
# Schedule nightly (cron: 30 1 * * * ...) and copy BACKUP_DIR off the machine.
# A backup only counts once scripts/restore_test.sh has verified it.
set -euo pipefail
: "${PG_URL:?set PG_URL (plain postgresql:// URL)}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
mkdir -p "$BACKUP_DIR"
OUT="$BACKUP_DIR/erp_$(date -u +%Y%m%dT%H%M%SZ).dump"
pg_dump --format=custom --no-owner --file="$OUT" "$PG_URL"
( cd "$BACKUP_DIR" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256" )
find "$BACKUP_DIR" -name 'erp_*.dump*' -mtime +"$RETENTION_DAYS" -delete
echo "$OUT"
