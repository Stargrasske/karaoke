#!/usr/bin/env bash
# migrate_obot.sh [FROM_CONTEXT] [TO_CONTEXT] -- move the single-instance Obot stack
# (obot + obot-mcp) between kind clusters as part of the blue/green upgrade.
#
# Uses the sanitized manifests and secrets captured in BACKUP (default: the
# karaoke-backups/latest symlink), copies the 8Gi obot PVC, scales the source
# down first to avoid two tunnels with the same token, repoints the host tunnel
# to the target node, and verifies health + MCP.
set -euo pipefail

FROM="${1:?from context}"
TO="${2:?to context}"
REPO=/home/tina/karaoke
BACKUP="${BACKUP:-/home/tina/karaoke-backups/latest}"
TUNNEL_ENV="$HOME/.config/obot/tunnel.env"

node_ip() {   # address on the shared `kind` bridge; it changes when a cluster is recreated, so ask docker
  docker inspect "${1#kind-}-control-plane" -f '{{.NetworkSettings.Networks.kind.IPAddress}}' || { echo "unknown context $1" >&2; exit 2; }
}
TO_IP="$(node_ip "$TO")"
OUT="$(mktemp -d /home/tina/karaoke-backups/.obot-migrate.XXXXXX)"
DONE=0; TUNNEL_UPDATED=0

cleanup() {
  rm -rf "$OUT"
  if [ "$DONE" != 1 ]; then
    if [ "$TUNNEL_UPDATED" = 0 ]; then
      echo "[obot] failed before tunnel switch; restoring $FROM Obot deployments" >&2
      kubectl --context "$FROM" -n obot scale deploy/obot-obot --replicas=1 >/dev/null 2>&1 || true
      kubectl --context "$FROM" -n obot-mcp scale deploy/sms1obot-mcp-server --replicas=1 >/dev/null 2>&1 || true
    else
      echo "[obot] failed AFTER tunnel switch: source left scaled down, tunnel points at $TO" >&2
    fi
  fi
}
trap cleanup EXIT

say() { echo "[obot-migrate $FROM->$TO] $*"; }

say "preflight: source Obot running, target empty, tunnel env present"
kubectl --context "$FROM" -n obot get deploy/obot-obot >/dev/null
kubectl --context "$FROM" -n obot-mcp get deploy/sms1obot-mcp-server >/dev/null
if kubectl --context "$TO" -n obot get deploy/obot-obot >/dev/null 2>&1; then
  echo "target already has Obot; abort" >&2; exit 2
fi
[ -f "$TUNNEL_ENV" ] || { echo "missing $TUNNEL_ENV" >&2; exit 2; }
mkdir -p "$BACKUP/pvc"

say "backing up PVC from source"
kubectl --context "$FROM" -n obot exec deploy/obot-obot -- tar -C /data -czf - . > "$BACKUP/pvc/obot-pvc.tgz"
[ -s "$BACKUP/pvc/obot-pvc.tgz" ] || { echo "empty PVC backup" >&2; exit 1; }

say "sanitizing captured manifests for $TO ($TO_IP)"
"$REPO/.venv/bin/python" "$REPO/scripts/kind_bg/obot_manifest.py" \
  --backup "$BACKUP" --out "$OUT" --ip "$TO_IP"

say "scaling source down (single tunnel token)"
kubectl --context "$FROM" -n obot scale deploy/obot-obot --replicas=0 >/dev/null
kubectl --context "$FROM" -n obot-mcp scale deploy/sms1obot-mcp-server --replicas=0 >/dev/null

say "applying secrets, RBAC, services, PVC and deployments on target"
for ns in obot obot-mcp; do
  kubectl --context "$TO" create ns "$ns" >/dev/null 2>&1 || true
done
for f in "$OUT"/secrets/obot.yaml "$OUT"/secrets/obot-mcp.yaml; do
  kubectl --context "$TO" apply -f "$f" >/dev/null
done
for f in "$OUT"/k8s/obot/*.yaml "$OUT"/k8s/obot-mcp/*.yaml; do
  kubectl --context "$TO" apply -f "$f" >/dev/null
done

cat > "$OUT/restore-pod.yaml" <<'YAML'
apiVersion: v1
kind: Pod
metadata:
  name: obot-restore
  namespace: obot
spec:
  restartPolicy: Never
  containers:
    - name: restore
      image: postgres:18-alpine
      command: ["sleep", "3600"]
      volumeMounts:
        - name: data
          mountPath: /data
  volumes:
    - name: data
      persistentVolumeClaim:
        claimName: obot-pvc
YAML

say "restoring PVC data on target"
kubectl --context "$TO" apply -f "$OUT/restore-pod.yaml" >/dev/null
kubectl --context "$TO" -n obot wait --for=condition=Ready pod/obot-restore --timeout=120s >/dev/null
kubectl --context "$TO" -n obot wait --for=jsonpath='{.status.phase}'=Bound pvc/obot-pvc --timeout=240s >/dev/null
kubectl --context "$TO" -n obot cp "$BACKUP/pvc/obot-pvc.tgz" obot-restore:/tmp/obot-pvc.tgz
kubectl --context "$TO" -n obot exec obot-restore -- sh -c 'tar -C /data -xzf /tmp/obot-pvc.tgz && rm /tmp/obot-pvc.tgz'
kubectl --context "$TO" -n obot delete pod/obot-restore --wait=true >/dev/null

say "scaling target up"
kubectl --context "$TO" -n obot scale deploy/obot-obot --replicas=1 >/dev/null
kubectl --context "$TO" -n obot-mcp scale deploy/sms1obot-mcp-server --replicas=1 >/dev/null
kubectl --context "$TO" -n obot rollout status deploy/obot-obot --timeout=240s >/dev/null
kubectl --context "$TO" -n obot-mcp rollout status deploy/sms1obot-mcp-server --timeout=240s >/dev/null
curl -fsS "http://$TO_IP:30080/api/healthz" >/dev/null

say "repointing host tunnel to $TO_IP:30080"
python3 - "$TUNNEL_ENV" "$TO_IP" <<'PY'
import os, stat, sys
path, ip = sys.argv[1], sys.argv[2]
lines = open(path, encoding='utf-8').read().splitlines()
out = [f'OBOT_BASE_URL=http://obot.karaoke.internal:30080' if l.startswith('OBOT_BASE_URL=') else l for l in lines]
tmp = path + '.tmp'
with open(tmp, 'w', encoding='utf-8') as fh:
    fh.write('\n'.join(out) + '\n')
os.chmod(tmp, stat.S_IMODE(os.stat(path).st_mode))
os.replace(tmp, path)
PY
TUNNEL_UPDATED=1
systemctl --user restart karaoke-obot-tunnel.service
sleep 3
systemctl --user is-active karaoke-obot-tunnel.service >/dev/null

say "verifying MCP through the moved tunnel"
python3 "$REPO/scripts/kind_bg/mcp_probe.py"

DONE=1
say "done. Obot now runs on $TO; source scale-down is left in place until it retires."
