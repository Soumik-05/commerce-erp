#!/usr/bin/env bash
# Logical backup with checksum and retention.
#   PG_URL=postgresql://user:pass@host:5432/erp BACKUP_DIR=/var/backups/erp ./scripts/backup.sh
# Schedule nightly (cron: 30 1 * * * ...) and copy BACKUP_DIR off the machine.
# A backup only counts once scripts/restore_test.sh has verified it.
# Use the server's own client tools: a pg_dump newer than the server is refused before anything is written.
set -euo pipefail
: "${PG_URL:?set PG_URL (plain postgresql:// URL)}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

# Stops if the client tool's major version is newer than the server's. Newer tools write what an older server
# cannot load: pg_dump 17+ writes an archive pg_restore 16 cannot read, and pg_restore 17+ sends
# SET transaction_timeout, which PostgreSQL 16 rejects. An older pg_dump refuses a newer server by itself.
check_client_version() {  # <tool> <server URL> <what goes wrong>
  local client server
  client=$("$1" --version | sed -nE 's/^[^0-9]*([0-9]+).*/\1/p')
  server=$(psql -XAtq -d "$2" -c "SHOW server_version_num" | tr -dc 0-9)
  [[ $client =~ ^[0-9]+$ && $server =~ ^[0-9]+$ ]] || { echo "FAIL: cannot read the version of $1 or of the server" >&2; exit 1; }
  server=$((server / 10000))
  if ((client > server)); then
    echo "FAIL: $1 $client is newer than the PostgreSQL $server server: $3. Put the PostgreSQL $server client tools first on PATH (Debian/Ubuntu: /usr/lib/postgresql/$server/bin)." >&2
    exit 1
  fi
}
check_client_version pg_dump "$PG_URL" "its dump would not restore into that server"

mkdir -p "$BACKUP_DIR"
OUT="$BACKUP_DIR/erp_$(date -u +%Y%m%dT%H%M%SZ).dump"
pg_dump --format=custom --no-owner --file="$OUT" "$PG_URL"
( cd "$BACKUP_DIR" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256" )
find "$BACKUP_DIR" -name 'erp_*.dump*' -mtime +"$RETENTION_DAYS" -delete
echo "$OUT"
