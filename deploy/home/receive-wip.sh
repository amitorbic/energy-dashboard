#!/bin/bash
# The ONLY thing the PC's backup key may run on the home server (forced command
# with `restrict` in ~/.ssh/authorized_keys). It can add a new zip of unsaved
# work under a name it cannot choose, and read the backup status. It cannot
# list, change or delete anything, so a virus on the PC cannot reach the backups.
set -euo pipefail
ROOT=/mnt/backup/orbic
case "${SSH_ORIGINAL_COMMAND:-}" in
  put-wip)
    mountpoint -q /mnt/backup || { echo "backup drive not mounted" >&2; exit 3; }
    mkdir -p "$ROOT/wip"
    f="$ROOT/wip/orbic-wip-$(date +%Y%m%d-%H%M%S).zip"
    head -c 2147483649 > "$f.part"
    [ "$(stat -c %s "$f.part")" -le 2147483648 ] || { rm -f "$f.part"; echo "over 2 GB, refused" >&2; exit 4; }
    python3 -c 'import sys, zipfile; sys.exit(zipfile.ZipFile(sys.argv[1]).testzip() is not None)' "$f.part" \
      || { rm -f "$f.part"; echo "not a valid zip, refused" >&2; exit 5; }
    mv "$f.part" "$f"; chmod 400 "$f"; echo "stored $(basename "$f") $(stat -c %s "$f") bytes" ;;
  status) cat "$ROOT/status.txt" 2>/dev/null || echo "no nightly run yet" ;;
  *) echo "allowed: put-wip | status" >&2; exit 2 ;;
esac
