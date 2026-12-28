#!/usr/bin/env bash
# inventory.sh <kube-context> <outdir>
# Read-only capture of a kind cluster's config: nodes, helm releases, namespaced
# manifests (sanitised), cluster-scoped bits, secrets (separate, 0600) and host units.
# NEVER mutates the cluster. Always drives kubectl/helm by explicit --context because
# the host's default context is a remote AKS cluster.
set -euo pipefail

CTX="${1:?usage: inventory.sh <kube-context> <outdir>}"
OUT="${2:?usage: inventory.sh <kube-context> <outdir>}"
K() { kubectl --context "$CTX" "$@"; }
H() { helm --kube-context "$CTX" "$@"; }

# Namespaces we own (skip kube-system et al.)
NS_LIST=(karaoke default argo-events obot obot-mcp)
# Namespaced kinds worth keeping; everything else (events, pods, rs...) is noise.
KINDS=(deployment statefulset daemonset service configmap persistentvolumeclaim \
       serviceaccount role rolebinding ingress cronjob job networkpolicy \
       eventsource.argoproj.io sensor.argoproj.io eventbus.argoproj.io)

# NOTE: yq here is the Python (kislyuk) yq -> jq syntax, YAML out via -y.
sanitise() {  # strip server-managed + volatile fields (reads stdin, writes YAML)
  yq -y 'del(.items[].status, .items[].metadata.managedFields,
    .items[].metadata.uid, .items[].metadata.resourceVersion,
    .items[].metadata.creationTimestamp, .items[].metadata.generation,
    .items[].metadata.annotations["kubectl.kubernetes.io/last-applied-configuration"],
    .items[].metadata.annotations["deployment.kubernetes.io/revision"],
    .items[].spec.clusterIP, .items[].spec.clusterIPs)'
}
ilen() { yq '.items | length' 2>/dev/null || echo 0; }  # items count from stdin

mkdir -p "$OUT"/{cluster,helm,k8s,secrets,host,rabbitmq,opensearch,pvc,postgres}

echo "[inventory] cluster/"
NODE="$(docker ps --format '{{.Names}}' | grep -E "^${CTX#kind-}-control-plane$" || true)"
kind get clusters > "$OUT/cluster/kind-clusters.txt" 2>/dev/null || true
[ -n "$NODE" ] && docker inspect "$NODE" > "$OUT/cluster/node-inspect.json" 2>/dev/null || true
K version -o yaml > "$OUT/cluster/kubectl-version.yaml" 2>/dev/null || true
K get nodes -o yaml > "$OUT/cluster/nodes.yaml" 2>/dev/null || true
K get storageclass -o yaml > "$OUT/cluster/storageclasses.yaml" 2>/dev/null || true

echo "[inventory] helm/"
H list -A -o json > "$OUT/helm/releases.json" 2>/dev/null || echo '[]' > "$OUT/helm/releases.json"
jq -r '.[] | "\(.name)\t\(.namespace)\t\(.chart)"' "$OUT/helm/releases.json" |
while IFS=$'\t' read -r rel ns chart; do
  [ -z "$rel" ] && continue
  d="$OUT/helm/$rel"; mkdir -p "$d"
  echo "$chart" > "$d/chart.txt"
  H get values "$rel" -n "$ns" -o yaml        > "$d/values.user.yaml"  2>/dev/null || true
  H get values "$rel" -n "$ns" -a -o yaml      > "$d/values.all.yaml"   2>/dev/null || true
  H get manifest "$rel" -n "$ns"               > "$d/manifest.yaml"     2>/dev/null || true
  H history "$rel" -n "$ns" -o yaml            > "$d/history.yaml"      2>/dev/null || true
done

echo "[inventory] k8s/ (namespaced, sanitised)"
for ns in "${NS_LIST[@]}"; do
  K get ns "$ns" >/dev/null 2>&1 || continue
  mkdir -p "$OUT/k8s/$ns"
  for kind in "${KINDS[@]}"; do
    out="$(K get "$kind" -n "$ns" -o yaml 2>/dev/null || true)"
    [ -z "$out" ] && continue
    n="$(printf '%s' "$out" | ilen)"
    [ "$n" = "0" ] && continue
    printf '%s' "$out" | sanitise > "$OUT/k8s/$ns/${kind%%.*}.yaml" 2>/dev/null || true
  done
  # Secrets kept apart, 0600, values intact (needed to recreate on green).
  s="$(K get secret -n "$ns" -o yaml 2>/dev/null || true)"
  if [ -n "$s" ] && [ "$(printf '%s' "$s" | ilen)" != "0" ]; then
    printf '%s' "$s" | yq -y 'del(.items[].status, .items[].metadata.managedFields,
      .items[].metadata.uid, .items[].metadata.resourceVersion,
      .items[].metadata.creationTimestamp)' > "$OUT/secrets/$ns.yaml"
    chmod 600 "$OUT/secrets/$ns.yaml"
  fi
done

echo "[inventory] cluster-scoped CRDs / RBAC"
K get crd -o yaml 2>/dev/null | yq -y 'del(.items[].status, .items[].metadata.managedFields,
  .items[].metadata.uid, .items[].metadata.resourceVersion, .items[].metadata.creationTimestamp)' \
  > "$OUT/cluster/crds.yaml" 2>/dev/null || true

echo "[inventory] host/"
systemctl --user cat 'karaoke-*' > "$OUT/host/karaoke-units.txt" 2>/dev/null || true
cp /etc/dnsmasq.d/*.conf "$OUT/host/" 2>/dev/null || true
[ -f /home/tina/karaoke/.env ] && cut -d= -f1 /home/tina/karaoke/.env | sort -u > "$OUT/host/env.keys.txt" 2>/dev/null || true

echo "[inventory] done -> $OUT"
find "$OUT" -type f | wc -l | xargs echo "  files:"
