#!/usr/bin/env bash
# pg_backup.sh <kube-context> [backup-dir]
# Dump EVERY database of the in-cluster Postgres (discovered at run time, so a database added later is picked up
# automatically) and load each into a SEPARATE host database named <db>_k8s, swapping atomically only after a clean
# restore. Never writes the live host DBs. Also drops the dumps into the given backup dir if one is passed.
# One database failing does not stop the others; the script exits 1 at the end if any failed (the unit shows failed).
set -euo pipefail

CTX="${1:-kind-karaoke-green}"
OUTDIR="${2:-}"
SUFFIX=_k8s

# Host Postgres has no role for the desktop user: wrap the host-side psql tools.
# The systemd --user timer runs as tina, so use passwordless sudo to postgres.
if [ "$(id -un)" = postgres ]; then
  PSQL=(/usr/bin/psql); CREATEDB=(/usr/bin/createdb); DROPDB=(/usr/bin/dropdb); PGRESTORE=(/usr/bin/pg_restore)
else
  PSQL=(sudo -n -u postgres /usr/bin/psql)
  CREATEDB=(sudo -n -u postgres /usr/bin/createdb)
  DROPDB=(sudo -n -u postgres /usr/bin/dropdb)
  PGRESTORE=(sudo -n -u postgres /usr/bin/pg_restore)
fi

# Host-side tools run as postgres (sudo). postgres cannot traverse /home/tina (mode 750), so it must NOT be handed a
# file path under it: pg_restore reads the dump from STDIN (tina opens the file, postgres only receives the stream).
# Passing the path made every nightly run fail with "could not open input file: Permission denied" from 2026-12-06.
BACKUP_ROOT="${BACKUP_ROOT:-/home/tina/karaoke-backups}"
work="$(mktemp -d "$BACKUP_ROOT/.pgdump.XXXXXX")"; trap 'rm -rf "$work"' EXIT
chmod 755 "$work"

K() { kubectl --context "$CTX" -n karaoke "$@"; }

if ! K get deploy/postgres >/dev/null 2>&1; then
  echo "[pg] no in-cluster postgres in $CTX; nothing to back up"; exit 0
fi

mapfile -t DBS < <(K exec deploy/postgres -- psql -U karaoke -d postgres -Atc \
  "select datname from pg_database where not datistemplate order by 1")
[ "${#DBS[@]}" -gt 0 ] || { echo "[pg] could not list in-cluster databases, abort"; exit 1; }
echo "[pg] in-cluster databases ($CTX): ${DBS[*]}"

backup_one() {
  local src="$1" dst="$1$SUFFIX" tmp="$1${SUFFIX}_restore_tmp" prev="$1${SUFFIX}_prev"
  local dump="$work/$src.dump"
  # The target must be our own copy: a name ending in _k8s, never a live host database.
  case "$dst" in *"$SUFFIX") ;; *) echo "[pg] refusing target '$dst'"; return 2;; esac
  case "$dst" in karaoke|karaoke_test|obot|postgres) echo "[pg] refusing protected target '$dst'"; return 2;; esac

  echo "[pg] $src: dumping"
  K exec deploy/postgres -- pg_dump -Fc -U karaoke "$src" > "$dump"
  [ -s "$dump" ] || { echo "[pg] $src: empty dump"; return 1; }
  chmod 644 "$dump"

  echo "[pg] $src: restore into $tmp on host"
  "${DROPDB[@]}" --if-exists "$tmp"
  "${CREATEDB[@]}" "$tmp"
  "${PGRESTORE[@]}" --no-owner -d "$tmp" < "$dump"

  echo "[pg] $src: atomic swap -> $dst"
  "${PSQL[@]}" -d postgres -c "ALTER DATABASE $dst RENAME TO $prev" 2>/dev/null || true
  "${PSQL[@]}" -d postgres -c "ALTER DATABASE $tmp RENAME TO $dst"
  "${DROPDB[@]}" --if-exists "$prev"

  local tables
  tables="$("${PSQL[@]}" -d "$dst" -Atc "select count(*) from information_schema.tables where table_schema not in ('pg_catalog','information_schema')" 2>/dev/null || echo '?')"
  echo "[pg] host $dst ready (tables=$tables)"

  if [ -n "$OUTDIR" ]; then
    mkdir -p "$OUTDIR/postgres"; cp "$dump" "$OUTDIR/postgres/$src-k8s.dump"
    echo "[pg] $src: dump copied into $OUTDIR/postgres/"
  fi
  rm -f "$dump"
}

failed=()
for db in "${DBS[@]}"; do
  backup_one "$db" || { echo "[pg] $db: FAILED"; failed+=("$db"); }
done

if [ "${#failed[@]}" -gt 0 ]; then
  echo "[pg] FAILED databases: ${failed[*]}"; exit 1
fi
echo "[pg] all ${#DBS[@]} in-cluster database(s) backed up to the host"
