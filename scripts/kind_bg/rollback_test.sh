#!/usr/bin/env bash
# rollback_test.sh -- DNS-only rollback drill, no data sync.
#
# Flips the active names to the standby colour, recreates the Obot tunnel,
# runs the health check and asks the MCP one question, then restores the
# original colour. Host writers stay frozen for the drill so no data drift is
# created; they are restarted only after the original colour is back.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO=/home/tina/karaoke
STATE="$HOME/.config/karaoke/active-cluster"
STATE_DIR="$(dirname "$STATE")"
HOSTS=/etc/dnsmasq.karaoke-hosts
ORIGINAL="$(sed -n 's/^color=//p' "$STATE" 2>/dev/null || echo green)"
[ "$ORIGINAL" = green ] && TARGET=blue || TARGET=green
CURRENT="$ORIGINAL"
FREEZE="karaoke-celery-worker karaoke-celery-clap karaoke-celery-sync karaoke-relay karaoke-queue-follow karaoke-dashboard karaoke-webtui"
IP_blue=172.30.0.11
IP_green=172.30.0.12

ctx()   { echo "kind-karaoke-$1"; }
ip()    { [ "$1" = blue ] && echo "$IP_blue" || echo "$IP_green"; }
say()   { echo "[rollback-test $ORIGINAL->$TARGET] $*"; }

print_pods() {
  local colour="$1" c
  c="$(ctx "$colour")"
  echo "--- pods on $colour ($c) ---"
  echo "NAMESPACE NAME POD_IP NODE STATUS"
  kubectl --context "$c" get nodes -o custom-columns='NODE:.metadata.name,IP:.status.addresses[?(@.type=="InternalIP")].address,K8S:.status.nodeInfo.kubeletVersion' --no-headers 2>/dev/null || true
  kubectl --context "$c" get pods -A \
    -o custom-columns='NAMESPACE:.metadata.namespace,NAME:.metadata.name,POD_IP:.status.podIP,NODE:.spec.nodeName,STATUS:.status.phase' \
    --no-headers 2>/dev/null | grep -E '^(karaoke|default|argo-events|argocd|obot|obot-mcp)[[:space:]]' || true
}

apply_colour() {
  local colour="$1" want
  want="$(ip "$colour")"
  sudo -n python3 "$HERE/hosts.py" "$colour" --out "$HOSTS"
  sudo -n pkill -HUP dnsmasq || true
  sleep 1
  local got
  got="$(dig +short os.active.karaoke.internal @127.0.0.1 | head -1)"
  if [ "$got" != "$want" ]; then
    echo "ABORT: os.active resolved to '$got', expected '$want'" >&2
    return 1
  fi
  mkdir -p "$STATE_DIR"
  printf 'color=%s\ncontext=%s\nswitched_at=%s\n' "$colour" "$(ctx "$colour")" "$(date -u +%FT%TZ)" > "$STATE.tmp"
  mv "$STATE.tmp" "$STATE"
  systemctl --user restart karaoke-obot-tunnel.service || true
  CURRENT="$colour"
  say "DNS now points to $colour ($got); obot tunnel recreated"
  print_pods "$colour"
}

cleanup() {
  trap - EXIT
  say "restoring original colour $ORIGINAL and restarting host units"
  if [ "$CURRENT" != "$ORIGINAL" ]; then
    apply_colour "$ORIGINAL" || echo "WARNING: restore failed" >&2
  fi
  for u in $FREEZE; do systemctl --user start "$u" >/dev/null 2>&1 || true; done
  print_pods "$ORIGINAL"
  say "done (no data was copied in either direction)"
}
trap cleanup EXIT

say "original=$ORIGINAL target=$TARGET; no data sync, writers frozen for the drill"
print_pods "$ORIGINAL"
for u in $FREEZE; do systemctl --user stop "$u" >/dev/null 2>&1 || true; done
sleep 2

say "step 1/4: flip DNS to $TARGET"
apply_colour "$TARGET"

say "step 2/4: health check against $TARGET"
(cd "$REPO" && \
  KUBE_CONTEXT="$(ctx "$TARGET")" \
  RABBITMQ_HOST=mq.active.karaoke.internal RABBITMQ_PORT=30567 \
  RABBITMQ_MGMT_URL=http://mq.active.karaoke.internal:30156 \
  OPENSEARCH_URL=http://os.active.karaoke.internal:30920 \
  make health)

say "step 3/4: ask a question through the MCP"
python3 "$HERE/mcp_probe.py"

say "step 4/4: probe API via the active name"
curl -fsS http://api.active.karaoke.internal:30800/health; echo
# Legacy blue has no Dashboards NodePort (only green does), so this probe is
# informational: a connection failure there is not a failed drill.
curl -fsS -o /dev/null -w 'dashboards %{http_code}\n' http://dash.active.karaoke.internal:30601/app/kibana \
  || echo "dashboards not exposed on $TARGET (legacy blue has no NodePort)"
