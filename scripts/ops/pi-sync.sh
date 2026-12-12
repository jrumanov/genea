#!/bin/sh
# Mirror D:\Foto DB to the Raspberry Pi (runs inside the Alpine WSL distro).
# Usage: pi-sync.sh [dry]
# The Pi's current IP is passed in by pi-sync.ps1 (it resolves v0yag3r.local on Windows).
PI="$1"; shift
[ -n "$PI" ] || { echo "ABORT: no Pi address given"; exit 2; }
SRC="/mnt/d/Foto DB/"
DST="jakubr@$PI:photos-sync/"

# Safety: never mirror from a missing or unmounted source (would wipe the Pi copy).
[ -d "${SRC}Jakub" ] && [ -d "${SRC}Deni" ] && [ -d "${SRC}Nada" ] || { echo "SOURCE MISSING: $SRC"; exit 1; }

OPTS=""
[ "$1" = "dry" ] && OPTS="-n"

echo "== $(date) mirror $SRC -> $DST $OPTS"
RSYNC_OUT=/tmp/pi-sync-rsync.out
CHANGED=/mnt/c/Scripts/logs/changed-files.txt
IDS=/mnt/c/Scripts/logs/changed-asset-ids.txt
: > "$CHANGED"; : > "$IDS"
rsync -rt $OPTS --delete --max-delete=500 --partial --modify-window=2 --stats -h --out-format='CHANGED %n' \
  -e "ssh -o BatchMode=yes -o ConnectTimeout=15 -o HostKeyAlias=v0yag3r.local -o StrictHostKeyChecking=accept-new" \
  --exclude=/.genea/index.lock --exclude='/.genea/*.db-journal' --exclude='/.genea/*.db-wal' --exclude='/.genea/*.db-shm' --exclude=/.genea/backups --exclude=/.genea/logs --exclude=/.genea/viewer-cache --exclude=/.dtrash --exclude=/.obsidian --exclude=/_family_trees \
  --include=/digikam4.db --include=/recognition.db --exclude='/*.db' --exclude=Thumbs.db --exclude=desktop.ini \
  --exclude='/*/05 audio video' --exclude='/*/06 research' --exclude='/*/07 dna' \
  --exclude='/*/08 others' --exclude='/*/09 to sort' \
  "$SRC" "$DST" > "$RSYNC_OUT"
rc=$?
grep -v '^CHANGED ' "$RSYNC_OUT"

# For a real run: list the transferred files and find their Immich asset ids, so the
# wrapper can ask Immich to re-read their metadata (a scan alone leaves old dates stale).
if [ $rc -eq 0 ] && [ -z "$OPTS" ]; then
  grep '^CHANGED ' "$RSYNC_OUT" | sed 's/^CHANGED //' | grep -v '/$' > "$CHANGED"
  n=$(wc -l < "$CHANGED")
  if [ "$n" -gt 2000 ]; then
    echo "NOTE: $n files changed, skipping per-file metadata refresh (run Extract Metadata -> All in Immich)"
  elif [ "$n" -gt 0 ]; then
    ssh -o BatchMode=yes -o ConnectTimeout=15 -o HostKeyAlias=v0yag3r.local jakubr@"$PI" '~/immich-lookup-ids.sh' < "$CHANGED" > "$IDS"
    echo "changed files: $n, already in Immich: $(wc -l < "$IDS")"
  else
    echo "changed files: 0"
  fi
fi
echo "== $(date) done, rsync exit $rc"
exit $rc
