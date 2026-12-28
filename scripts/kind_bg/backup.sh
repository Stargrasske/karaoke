#!/usr/bin/env bash
# backup.sh <kube-context>
# Full logical backup of a karaoke kind cluster into /home/tina/karaoke-backups/<UTC>/:
#   config (inventory.sh), RabbitMQ definitions, OpenSearch dump (os_dump.py),
#   host-Postgres safety nets, PVC tarballs, in-cluster Postgres dump (if present).
# Then MANIFEST.sha256 + backup.json + updates the 'latest' symlink.
set -euo pipefail

CTX="${1:-kind-karaoke-green}"   # the live colour; blue (kind-karaoke) only exists again after the next rotation
REPO="/home/tina/karaoke"
ROOT="/home/tina/karaoke-backups"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="$ROOT/$TS"
HERE="$(cd "$(dirname "$0")" && pwd)"
K() { kubectl --context "$CTX" "$@"; }
mkdir -p "$OUT"
echo "[backup] -> $OUT (context $CTX)"

# 1.1 config inventory
bash "$HERE/inventory.sh" "$CTX" "$OUT"

# 1.2 RabbitMQ definitions via the cluster NodePort (mgmt 15672 -> 30156) on the dnsmasq *.active name.
# Nothing listens on the host's localhost:15672; the old default made this step always skip.
RABBITMQ_MGMT="${RABBITMQ_MGMT:-http://mq.active.karaoke.internal:30156}"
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
mkdir -p "$OUT/rabbitmq"
if mq_curl -fsS "$RABBITMQ_MGMT/api/definitions" -o "$OUT/rabbitmq/definitions.json" 2>/dev/null; then
  mq_curl -fsS "$RABBITMQ_MGMT/api/queues" -o "$OUT/rabbitmq/queues.json" 2>/dev/null || true
  echo "[backup] rabbitmq definitions captured"
else
  echo "[backup] WARN: RabbitMQ mgmt ($RABBITMQ_MGMT) unreachable; skipped"
fi

# 1.3 OpenSearch logical dump (read-only: dump never writes to the cluster). OS_URL > OPENSEARCH_URL (set for the
# karaoke units by deploy/systemd/karaoke-.service.d) > the NodePort via the dnsmasq *.active name. Nothing listens
# on the host's localhost:9200, so the old default made set -e abort the whole backup here.
OS_URL="${OS_URL:-${OPENSEARCH_URL:-http://os.active.karaoke.internal:30920}}"
# The dump logs in as the read-everything `backup` role: OS_USER/OS_PASSWORD from the tmpfs file bao_env.py renders (no service loads
# it). While OpenSearch still allows anonymous access a missing file only warns; once it is closed the dump fails with HTTP 401.
BACKUP_ENV="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/karaoke/backup.env"
if [ -r "$BACKUP_ENV" ]; then set -a; . "$BACKUP_ENV"; set +a
else echo "[backup] WARN: no backup login ($BACKUP_ENV): run bao_env.py; the OpenSearch dump only works while anonymous access is allowed"; fi
echo "[backup] OpenSearch dump from $OS_URL"
"$REPO/.venv/bin/python" "$HERE/os_dump.py" dump --url "$OS_URL" --out "$OUT/opensearch" \
  --include "karaoke-*" "tracks*" ".kibana_1"

# 1.5 karaoke-data PVC
mkdir -p "$OUT/pvc"
if K -n karaoke get deploy/karaoke-api >/dev/null 2>&1; then
  K -n karaoke exec deploy/karaoke-api -- tar -C /data -czf - . > "$OUT/pvc/karaoke-data.tgz" 2>/dev/null \
    && echo "[backup] karaoke-data PVC tarred" || echo "[backup] WARN: karaoke-data tar failed"
fi

# 1c in-cluster Postgres dump (only if deployed)
if K -n karaoke get deploy/postgres >/dev/null 2>&1; then
  mkdir -p "$OUT/postgres"
  K -n karaoke exec deploy/postgres -- pg_dump -Fc -U karaoke karaoke > "$OUT/postgres/karaoke-k8s.dump" 2>/dev/null \
    && echo "[backup] in-cluster postgres dumped" || echo "[backup] WARN: postgres dump failed"
fi

# manifest + metadata
( cd "$OUT" && find . -type f ! -name MANIFEST.sha256 -print0 | sort -z | xargs -0 sha256sum > MANIFEST.sha256 )
GIT_SHA="$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo unknown)"
NODE_IMG="$(docker inspect "${CTX#kind-}-control-plane" -f '{{.Config.Image}}' 2>/dev/null || echo unknown)"
python3 - "$OUT" "$CTX" "$GIT_SHA" "$NODE_IMG" <<'PY'
import json, sys, pathlib
out, ctx, sha, img = sys.argv[1:5]
p = pathlib.Path(out)
counts = {}
cj = p / "opensearch" / "counts.json"
if cj.exists():
    counts = {k: v.get("dumped") for k, v in json.loads(cj.read_text()).items()}
(p / "backup.json").write_text(json.dumps({
    "timestamp": p.name, "context": ctx, "git_sha": sha, "node_image": img,
    "kind_version": __import__("subprocess").run(["kind","version"],capture_output=True,text=True).stdout.strip(),
    "os_index_docs": counts,
}, indent=2))
print("[backup] backup.json written")
PY

ln -sfn "$OUT" "$ROOT/latest"
echo "[backup] verify MANIFEST:"
( cd "$OUT" && sha256sum -c MANIFEST.sha256 >/dev/null && echo "  MANIFEST OK ($(wc -l < MANIFEST.sha256) files)" )
du -sh "$OUT" | awk '{print "[backup] size: "$1}'
echo "[backup] done: $OUT"
