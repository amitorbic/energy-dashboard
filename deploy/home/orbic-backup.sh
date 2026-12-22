#!/bin/bash
# Nightly collector on the home server (cron, user amit). Installed by
# `deploy/backup.py install-home` as ~/orbic-backup/orbic-backup.sh.
#  - code: mirror of GitHub (read-only deploy key) + one dated bundle a day
#  - db:   newest VPS dump (dump-only key), checked against its sha256
#  - keeps daily copies 30 days, Sunday copies 365 days; never overwrites one
#  - writes the result to /mnt/backup/orbic/status.txt
set -uo pipefail
ROOT=/mnt/backup/orbic
HERE="$HOME/orbic-backup"
VPS=@@VPS@@
REPO=@@REPO@@
DB=@@DB@@
today=$(date +%Y%m%d)
STATUS="$ROOT/status.txt"; NEW="$STATUS.new"
log() { echo "$(date '+%F %T') $*" | tee -a "$HERE/log.txt" >> "$NEW"; }

if ! mountpoint -q /mnt/backup; then
  echo "$(date '+%F %T') FAILED: /mnt/backup is not mounted; nothing written" >> "$HERE/log.txt"; exit 1
fi
mkdir -p "$ROOT"/code/daily "$ROOT"/db/daily "$ROOT"/wip; : > "$NEW"; bad=0

# ── code ──
export GIT_SSH_COMMAND="ssh -i $HERE/keys/github_ro -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
M="$ROOT/code/mirror.git"
if [ -d "$M" ]; then git -C "$M" remote update --prune >/dev/null 2>&1; rc=$?
else git clone --quiet --mirror "$REPO" "$M" 2>/dev/null; rc=$?; fi
B="$ROOT/code/daily/orbic-$today.bundle"
if [ $rc -eq 0 ] && { [ -e "$B" ] || { git -C "$M" bundle create "$B.part" --all >/dev/null 2>&1 && git -C "$M" bundle verify "$B.part" >/dev/null 2>&1 && mv "$B.part" "$B" && chmod 400 "$B"; }; }; then
  # restore test: a clone of the bundle must have the same master as the mirror
  T=$(mktemp -d); git clone --quiet "$B" "$T/r" 2>/dev/null
  want=$(git -C "$M" rev-parse master 2>/dev/null); got=$(git -C "$T/r" rev-parse origin/master 2>/dev/null); rm -rf "$T"
  if [ -n "$want" ] && [ "$want" = "$got" ]; then log "OK   code  $(basename "$B") $(du -h "$B" | cut -f1) master ${want:0:8}, restore test passed"
  else log "FAIL code  restore test: bundle master ${got:-none} != mirror ${want:-none}"; bad=1; fi
else
  rm -f "$B.part"; log "FAIL code  could not fetch from GitHub or write the bundle (rc $rc)"; bad=1
fi

# ── database ──
VS="ssh -i $HERE/keys/vps_dump -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=30 $VPS"
D="$ROOT/db/daily/$DB-$today.sql.zst"
vstat=$($VS status 2>/dev/null)
if [ -e "$D" ]; then log "OK   db    $(basename "$D") already fetched today"
elif want=$($VS sha 2>/dev/null) && [ ${#want} -eq 64 ]; then
  if grep -q "^$want " "$ROOT/db/SHA256SUMS" 2>/dev/null; then
    log "FAIL db    VPS dump is the same as one already kept: the VPS dump job did not run (VPS says: $vstat)"; bad=1
  elif $VS dump > "$D.part" 2>/dev/null && got=$(sha256sum "$D.part" | cut -c1-64) && [ "$got" = "$want" ] && zstd -t -q "$D.part"; then
    mv "$D.part" "$D"; chmod 400 "$D"; echo "$want  $(basename "$D")" >> "$ROOT/db/SHA256SUMS"
    log "OK   db    $(basename "$D") $(du -h "$D" | cut -f1), checksum matches, archive intact (VPS: $vstat)"
  else rm -f "$D.part"; log "FAIL db    download failed or checksum mismatch (VPS: $vstat)"; bad=1; fi
else log "FAIL db    cannot reach the VPS dump (VPS: ${vstat:-no answer})"; bad=1; fi

# ── unsaved work sent by the PC ──
w=$(ls -t "$ROOT"/wip/*.zip 2>/dev/null | head -1)
if [ -n "$w" ]; then age=$(( ($(date +%s) - $(stat -c %Y "$w")) / 86400 )); log "INFO wip   newest $(basename "$w"), $age day(s) old"
else log "INFO wip   nothing received from the PC yet"; fi

# ── keep: 30 days, Sundays for a year ──
now=$(date +%s); removed=0
for f in "$ROOT"/code/daily/orbic-*.bundle "$ROOT"/db/daily/$DB-*.sql.zst "$ROOT"/wip/orbic-wip-*.zip; do
  [ -e "$f" ] || continue
  d=$(basename "$f" | grep -oE '20[0-9]{6}' | head -1); [ -n "$d" ] || continue
  age=$(( (now - $(date -d "$d" +%s)) / 86400 ))
  if [ $age -gt 365 ] || { [ $age -gt 30 ] && [ "$(date -d "$d" +%u)" != 7 ]; }; then rm -f "$f"; removed=$((removed + 1)); fi
done
log "INFO keep  removed $removed copy(ies) past the keep rule; drive $(df -h /mnt/backup | awk 'NR==2 {print $4" free"}')"
[ $bad -eq 0 ] && log "RESULT OK" || log "RESULT FAILED"
mv "$NEW" "$STATUS"
