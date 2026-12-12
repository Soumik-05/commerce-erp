#!/usr/bin/env bash
# Restores a dump into a throwaway database and proves the data is internally consistent.
#   PG_ADMIN_URL=postgresql://user:pass@host:5432/postgres ./scripts/restore_test.sh backups/erp_X.dump
# Exit code is non-zero if the restore fails or ANY check fails.
# Use the server's own client tools: a pg_restore newer than the server is refused before anything is created.
set -euo pipefail
: "${PG_ADMIN_URL:?set PG_ADMIN_URL (plain postgresql:// URL to the 'postgres' database)}"
DUMP="${1:?usage: restore_test.sh <dump file>}"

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
check_client_version pg_restore "$PG_ADMIN_URL" "it sends settings that server rejects (SET transaction_timeout)"

if [ -f "$DUMP.sha256" ]; then ( cd "$(dirname "$DUMP")" && sha256sum -c "$(basename "$DUMP").sha256" >/dev/null ) || { echo "FAIL: checksum mismatch"; exit 1; }; fi
SCRATCH="erp_restore_$$"
SCRATCH_URL="${PG_ADMIN_URL%/*}/$SCRATCH"
cleanup() { psql -qAt -d "$PG_ADMIN_URL" -c "DROP DATABASE IF EXISTS $SCRATCH" >/dev/null 2>&1 || true; }
trap cleanup EXIT
psql -qAt -d "$PG_ADMIN_URL" -c "CREATE DATABASE $SCRATCH" >/dev/null
pg_restore --no-owner --exit-on-error --dbname="$SCRATCH_URL" "$DUMP"

fail=0
check() {  # name, SQL returning the number of violations
  local n; n=$(psql -qAt -d "$SCRATCH_URL" -c "$2")
  if [ "$n" = "0" ]; then echo "ok    $1"; else echo "FAIL  $1 ($n violations)"; fail=1; fi
}
check "every journal entry balances" \
  "SELECT count(*) FROM (SELECT entry_id FROM journal_lines GROUP BY entry_id HAVING sum(debit) <> sum(credit)) x"
check "stock balances equal the stock ledger" \
  "SELECT count(*) FROM stock_balances b LEFT JOIN (SELECT tenant_id,item_id,warehouse_id,sum(qty_delta) q,sum(value_delta) v FROM stock_ledger GROUP BY 1,2,3) l USING (tenant_id,item_id,warehouse_id) WHERE b.qty <> coalesce(l.q,0) OR b.value <> coalesce(l.v,0)"
check "no negative stock" "SELECT count(*) FROM stock_balances WHERE qty < 0"
check "GL inventory account equals stock valuation (per tenant)" \
  "SELECT count(*) FROM (SELECT t.id, coalesce((SELECT sum(l.debit-l.credit) FROM journal_lines l JOIN accounts a ON a.id=l.account_id WHERE a.tenant_id=t.id AND a.code='1200'),0) gl, coalesce((SELECT sum(value) FROM stock_balances WHERE tenant_id=t.id),0) sv FROM tenants t) x WHERE gl <> sv"
echo "rows: $(psql -qAt -d "$SCRATCH_URL" -c "SELECT (SELECT count(*) FROM stock_ledger)||' ledger, '||(SELECT count(*) FROM journal_entries)||' journal entries, '||(SELECT count(*) FROM purchase_orders)||' POs'")"
[ "$fail" = "0" ] && echo "RESTORE VERIFIED" || { echo "RESTORE FAILED CHECKS"; exit 1; }
