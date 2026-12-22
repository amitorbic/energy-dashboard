#!/bin/bash
# Nightly dump of the live database, for the home server to fetch.
# Installed by `deploy/backup.py install-vps` as /usr/local/sbin/orbic-nightly-dump, run by root's cron.
# Keeps ONE compressed dump (the home server keeps the history) and refuses to start
# when the disk is low, so it can never fill the VPS.
set -euo pipefail
DIR=/root/deploy-backups/nightly
DB=@@DB@@
OUT="$DIR/$DB-nightly.sql.zst"
LOG="$DIR/last-run.txt"
MIN_FREE=$((3 * 1024 * 1024 * 1024))
mkdir -p "$DIR"; chmod 700 "$DIR"
exec 9>"$DIR/.lock"; flock -n 9 || { echo "$(date -u +%FT%TZ) skipped: another dump is running" > "$LOG"; exit 0; }
fail() { echo "$(date -u +%FT%TZ) FAILED: $1" > "$LOG"; rm -f "$OUT.part"; exit 1; }
last=$(stat -c %s "$OUT" 2>/dev/null || echo 1073741824)
free=$(df -B1 --output=avail "$DIR" | tail -1)
[ "$free" -gt $((MIN_FREE + last * 2)) ] || fail "only $((free / 1048576)) MB free; need $(((MIN_FREE + last * 2) / 1048576)) MB"
@@MYSQL_PREFIX@@
nice -n 19 ionice -c3 $MYSQLDUMP --single-transaction --quick --routines --triggers "$DB" \
  | nice -n 19 zstd -3 -q -c > "$OUT.part" || fail "mysqldump or zstd failed"
zstd -t -q "$OUT.part" || fail "compressed file is damaged"
zstd -dc "$OUT.part" | tail -c 300 | grep "Dump completed" >/dev/null || fail "dump did not finish"
sha256sum "$OUT.part" | cut -c1-64 > "$OUT.sha256.part"
mv "$OUT.part" "$OUT"; mv "$OUT.sha256.part" "$OUT.sha256"; chmod 600 "$OUT" "$OUT.sha256"
echo "$(date -u +%FT%TZ) ok $(stat -c %s "$OUT") bytes" > "$LOG"
