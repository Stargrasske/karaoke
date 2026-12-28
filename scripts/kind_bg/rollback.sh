#!/usr/bin/env bash
# rollback.sh [--fast] [--to blue]
# Roll the active colour back to the previous one. --fast skips the data sync
# (drops writes made to the new colour since the switch); without it, a normal
# reverse switch syncs data back first.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
STATE="$HOME/.config/karaoke/active-cluster"
FAST=0; TO=""
while [ $# -gt 0 ]; do case "$1" in
  --fast) FAST=1; shift;;
  --to) TO="$2"; shift 2;;
  *) echo "unknown arg: $1"; exit 2;;
esac; done

CUR="$(sed -n 's/^color=//p' "$STATE" 2>/dev/null || echo green)"
[ -n "$TO" ] || TO="$([ "$CUR" = green ] && echo blue || echo green)"
echo "[rollback] $CUR -> $TO (fast=$FAST)"
args=(--to "$TO"); [ "$FAST" = 1 ] && args+=(--no-sync)
exec bash "$HERE/switch.sh" "${args[@]}"
