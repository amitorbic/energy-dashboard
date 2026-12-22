#!/bin/bash
# The ONLY thing the home server's key may run on the VPS (forced command in
# root's authorized_keys, with `restrict`). It can read the newest nightly dump,
# its checksum and the last run's status. Nothing else: no shell, no writes.
set -euo pipefail
DIR=/root/deploy-backups/nightly
OUT="$DIR/@@DB@@-nightly.sql.zst"
case "${SSH_ORIGINAL_COMMAND:-}" in
  status) cat "$DIR/last-run.txt" 2>/dev/null || echo "no run yet" ;;
  sha)    cat "$OUT.sha256" ;;
  dump)   cat "$OUT" ;;
  *)      echo "allowed: status | sha | dump" >&2; exit 2 ;;
esac
