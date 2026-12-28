#!/usr/bin/env bash
# switch.sh --to <green|blue> [--dry-run] [--rehearse] [--no-sync] [--purge-queues]
# --rehearse: sync and verify into the standby while the app keeps running; no freeze, no DNS flip.
# Blue/green cut-over: freeze writers, final data sync (while frozen), parity
# verify, flip dnsmasq names, restart host clients, post-check, restart writers.
# Idempotent; --dry-run prints the ordered steps only.
set -euo pipefail

TO=""; DRY=0; NOSYNC=0; PURGE=0; REHEARSE=0
while [ $# -gt 0 ]; do case "$1" in
  --to) TO="$2"; shift 2;;
  --dry-run) DRY=1; shift;;
  --rehearse) REHEARSE=1; shift;;
  --no-sync) NOSYNC=1; shift;;
  --purge-queues) PURGE=1; shift;;
  *) echo "unknown arg: $1"; exit 2;;
esac; done
[ "$TO" = green ] || [ "$TO" = blue ] || { echo "usage: switch.sh --to <green|blue>"; exit 2; }

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO=/home/tina/karaoke
STATE="$HOME/.config/karaoke/active-cluster"
HOSTS=/etc/dnsmasq.karaoke-hosts
FROM="$(sed -n 's/^color=//p' "$STATE" 2>/dev/null || echo blue)"
ctx() { echo "kind-karaoke-$1"; }
TO_CTX="$(ctx "$TO")"; FROM_CTX="$(ctx "$FROM")"
[ "$TO" != "$FROM" ] || { echo "ABORT: $TO is already the active colour" >&2; exit 2; }   # the sync overwrites the target
# per-colour fixed IP: names may still point at FROM when we verify/sync
os_url() { [ "$1" = blue ] && echo http://172.30.0.11:30920 || echo http://172.30.0.12:30920; }
mq_url() { [ "$1" = blue ] && echo http://172.30.0.11:30156 || echo http://172.30.0.12:30156; }
# RabbitMQ management login: from the environment (systemd gets it from OpenBao via bao-karaoke-env.service) or the
# rendered tmpfs file. No default login. curl reads the user from a config stream, so the password is not in `ps`.
_mq_env() {
  [ -n "${RABBITMQ_USER:-}" ] && return 0
  local f="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/karaoke/secrets.env"
  [ -r "$f" ] && { set -a; . "$f"; set +a; }
  return 0
}
mq_curl() {
  _mq_env
  curl -K <(printf 'user = "%s:%s"\n' "${RABBITMQ_USER:?RABBITMQ_USER not set (run bao_env.py)}" "${RABBITMQ_PASS:?RABBITMQ_PASS not set}") "$@"
}
# OpenSearch logins, least privilege per step: dump + verify read as `backup` (OS_USER/OS_PASSWORD from the tmpfs backup.env, exported
# snapshots (os_snapshot.py) and the Dashboards repair use `admin`.
# The wrappers read the environment when the command RUNS, so a --dry-run never prints a password.
_os_env() {
  local d="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/karaoke" f
  for f in "$d/secrets.env" "$d/backup.env"; do [ -r "$f" ] && { set -a; . "$f"; set +a; }; done
  return 0
}
_os_env
as_admin() { OS_USER=admin OS_PASSWORD="$(python3 "$HERE/../os_login.py" admin)" "$@"; }
# Freeze EVERY running karaoke service (API, MCP, radio and the rest all write), except the Obot tunnel.
# Exactly these are started again afterwards.
WRITERS="$(systemctl --user list-units 'karaoke*.service' --state=running --no-legend --plain 2>/dev/null \
  | awk '{print $1}' | grep -v '^karaoke-obot-tunnel' | tr '\n' ' ' || true)"

STATE_DIR="$(dirname "$STATE")"
say() { echo "[switch $FROM->$TO] $*"; }
run() { if [ "$DRY" = 1 ]; then echo "  + $*"; else eval "$*"; fi; }

# The logical dump/load does not preserve aliases or dashboard time ranges.
repair_dashboards() {
  as_admin "$REPO/.venv/bin/python" "$HERE/repair_dashboards.py" \
    --source "$1" --target "$2" --context "$3"
}
snap() { "$REPO/.venv/bin/python" "$HERE/os_snapshot.py" "$@"; }

psql_in() { kubectl --context "$1" -n karaoke exec -i deploy/postgres -- psql -U karaoke -v ON_ERROR_STOP=1 -At "${@:2}"; }
databases() { psql_in "$1" -d karaoke -c "select datname from pg_database where not datistemplate and datname <> 'postgres' order by 1" </dev/null; }
# Every database (karaoke AND celery_results), straight from pod to pod, each restored in one transaction.
sync_postgres() {
  local db
  for db in $(databases "$FROM_CTX"); do
    [ "$(psql_in "$TO_CTX" -d karaoke -c "select 1 from pg_database where datname = '$db'" </dev/null)" = 1 ] \
      || psql_in "$TO_CTX" -d karaoke -c "create database \"$db\"" </dev/null >/dev/null
    kubectl --context "$FROM_CTX" -n karaoke exec deploy/postgres -- pg_dump -U karaoke -Fc -d "$db" \
      | kubectl --context "$TO_CTX" -n karaoke exec -i deploy/postgres -- \
          pg_restore -U karaoke --clean --if-exists --no-owner --no-privileges --single-transaction -d "$db"
    say "   postgres $db copied"
  done
}
row_counts() {  # exact rows of every user table in every database
  local db
  for db in $(databases "$1"); do
    echo "select format('select %L, count(*) from %I.%I', '$db.' || schemaname || '.' || tablename, schemaname, tablename)
          from pg_tables where schemaname not in ('pg_catalog', 'information_schema') order by 1 \\gexec" | psql_in "$1" -d "$db"
  done
}

say "1. preflight: target $TO_CTX ready"
if [ "$DRY" = 0 ]; then
  kubectl --context "$TO_CTX" wait --for=condition=Ready pod --all -A --timeout=180s >/dev/null
fi

say "2. freeze writers on host"
if [ "$REHEARSE" = 1 ]; then
  say "   rehearsal: nothing is stopped"; WRITERS=""
fi
[ -z "$WRITERS" ] || run "systemctl --user stop $WRITERS || true"
if [ "$DRY" = 0 ] && [ "$REHEARSE" = 0 ]; then
  # safety net: if anything below aborts, do not leave the writers stopped
  trap 'for u in $WRITERS; do systemctl --user start "$u" >/dev/null 2>&1 || true; done' EXIT
fi
if [ "$DRY" = 0 ] && [ "$REHEARSE" = 0 ]; then
  sleep 5
  ready="$(mq_curl -fsS "$(mq_url "$FROM")/api/queues" | \
    python3 -c 'import json,sys; print(sum(q.get("messages_ready",0) for q in json.load(sys.stdin)))')"
  if [ "$ready" -gt 0 ]; then
    if [ "$PURGE" = 1 ]; then
      say "   $ready queued messages: purging (--purge-queues)"
      run "mq_curl -fsS -X DELETE $(mq_url "$FROM")/api/queues/%2F/celery/contents || true"
    else
      echo "ABORT: $ready messages ready on $FROM; drain them or rerun with --purge-queues" >&2
      for u in $WRITERS; do systemctl --user start "$u" || true; done
      exit 1
    fi
  else
    say "   queues drained"
  fi
fi

if [ "$NOSYNC" = 0 ]; then
  say "3. final sync $FROM -> $TO (OpenSearch + Postgres)"
  SNAP="switch-$(date -u +%Y%m%dt%H%M%Sz)"
  run "snap writer --url $(os_url "$FROM") --other $(os_url "$TO")"
  run "snap take --url $(os_url "$FROM") --snapshot $SNAP"
  run "snap restore --url $(os_url "$TO") --snapshot $SNAP --overwrite"
  if [ "$DRY" = 0 ]; then
    repair_dashboards "$(os_url "$FROM")" "$(os_url "$TO")" "$TO_CTX"
  else
    echo "  + repair dashboards aliases and time ranges on $TO_CTX"
  fi
  run "bash \"$HERE/pg_backup.sh\" $FROM_CTX"     # safety copy on the host
  run "sync_postgres"
else
  say "3. --no-sync: skipping final data sync"
fi

say "4. verify parity AFTER freeze/sync"
if [ "$DRY" = 0 ]; then
  ok=1
  "$REPO/.venv/bin/python" "$HERE/verify.py" --a-os "$(os_url "$FROM")" --b-os "$(os_url "$TO")" \
    --out "${TMPDIR:-/tmp}/restore-test-$(date -u +%Y%m%dT%H%M%SZ).md" || ok=0
  if [ "$NOSYNC" = 0 ]; then
    diff <(row_counts "$FROM_CTX") <(row_counts "$TO_CTX") && say "   postgres row counts equal" || ok=0
  fi
  if [ "$REHEARSE" = 1 ]; then
    say "rehearsal done, parity $([ $ok = 1 ] && echo PASS || echo 'differs (the app kept writing)'). Nothing was switched."
    exit 0
  fi
  [ $ok = 1 ] || { echo "verify failed; aborting before the flip" >&2; exit 1; }
elif [ "$REHEARSE" = 1 ]; then
  say "rehearsal ends here"; exit 0
fi

say "5. flip dnsmasq names -> $TO"
run "sudo -n python3 \"$HERE/hosts.py\" $TO --out $HOSTS"
run "sudo pkill -HUP dnsmasq || true"
run "mkdir -p \"$STATE_DIR\""
run "printf 'color=%s\\ncontext=%s\\nswitched_at=%s\\n' $TO $TO_CTX \"$(date -u +%FT%TZ)\" > $STATE"
if [ "$DRY" = 0 ]; then
  got="$(dig +short os.active.karaoke.internal @127.0.0.1 | head -1)"
  say "   os.active -> $got (want $(os_url "$TO" | sed -E 's#http://([^:]+):.*#\1#'))"
fi

run "snap writer --url $(os_url "$TO") --other $(os_url "$FROM") || echo '   WARNING: snapshot repository not handed over'"

say "6. restart host clients"
# Only what was running before: restarting karaoke.target would also open the kiosk and other stopped units.
[ -z "$WRITERS" ] || run "systemctl --user start $WRITERS || true"

say "7. post-checks"
if [ "$DRY" = 0 ]; then
  sleep 5
  curl -fsS "$(os_url "$TO" | sed -E 's#:30920#:30800#')/health" && echo || echo "   API health FAILED"
  for u in $WRITERS; do systemctl --user start "$u" || true; done
  trap - EXIT
  say "   writers restarted"
fi
say "done. $FROM left idle for the rollback window."
