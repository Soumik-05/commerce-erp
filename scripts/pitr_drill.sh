#!/usr/bin/env bash
# Proves point-in-time recovery works on THIS Postgres build: archive WAL, take a base backup, make changes,
# "accidentally" delete data, then restore to the moment BEFORE the mistake and verify the data is back.
#   PG_BIN=/usr/lib/postgresql/16/bin ./scripts/pitr_drill.sh      (run as a non-root user; uses /tmp, port 5455)
# Exit code is non-zero if any step fails. Run it against your real version before trusting a backup plan.
set -euo pipefail
PG_BIN="${PG_BIN:-$(dirname "$(command -v pg_ctl)")}"
W="$(mktemp -d)"; PORT="${PORT:-5455}"
SRC="$W/src"; ARCH="$W/archive"; BASE="$W/base"; RST="$W/restored"; mkdir -p "$ARCH"
cleanup() { "$PG_BIN/pg_ctl" -D "$SRC" -m immediate stop >/dev/null 2>&1 || true
            "$PG_BIN/pg_ctl" -D "$RST" -m immediate stop >/dev/null 2>&1 || true; rm -rf "$W"; }
trap cleanup EXIT
q() { "$PG_BIN/psql" -h "$W" -p "$PORT" -U drill -qAt "$@"; }

"$PG_BIN/initdb" -D "$SRC" -U drill -A trust >/dev/null
cat >> "$SRC/postgresql.conf" <<CONF
port = $PORT
unix_socket_directories = '$W'
listen_addresses = ''
wal_level = replica
archive_mode = on
archive_command = 'test ! -f $ARCH/%f && cp %p $ARCH/%f'
CONF
"$PG_BIN/pg_ctl" -D "$SRC" -l "$W/src.log" -w start >/dev/null
q postgres -c "CREATE TABLE ledger(id int primary key, note text)"
q postgres -c "INSERT INTO ledger SELECT g, 'before-backup' FROM generate_series(1,100) g"
"$PG_BIN/pg_basebackup" -h "$W" -p "$PORT" -U drill -D "$BASE" -Ft -z -X none >/dev/null   # base backup
q postgres -c "INSERT INTO ledger SELECT g, 'after-backup' FROM generate_series(101,200) g"
sleep 1; # UTC on purpose: TZH drops the minutes of offsets like India's +05:30 and silently shifts the target by 30 min
TARGET="$(q postgres -c "SELECT to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS.US') || '+00'")"; sleep 1
q postgres -c "DELETE FROM ledger"                                                      # the mistake
q postgres -c "SELECT pg_switch_wal()" >/dev/null; sleep 2
[ "$(q postgres -c 'SELECT count(*) FROM ledger')" = "0" ] || { echo "FAIL: setup"; exit 1; }

mkdir -p "$RST"; chmod 700 "$RST"; tar -xzf "$BASE/base.tar.gz" -C "$RST"
cat >> "$RST/postgresql.conf" <<CONF
port = $PORT
unix_socket_directories = '$W'
listen_addresses = ''
archive_mode = off
restore_command = 'cp $ARCH/%f %p'
recovery_target_time = '$TARGET'
recovery_target_action = 'promote'
CONF
touch "$RST/recovery.signal"
"$PG_BIN/pg_ctl" -D "$SRC" -m immediate stop >/dev/null
"$PG_BIN/pg_ctl" -D "$RST" -l "$W/rst.log" -w start >/dev/null
n="$(q postgres -c 'SELECT count(*) FROM ledger')"
if [ "$n" = "200" ]; then echo "PITR OK: restored to just before the delete, $n/200 rows recovered"
else echo "PITR FAIL: expected 200 rows, got $n"; tail -20 "$W/rst.log"; exit 1; fi
