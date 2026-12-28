#!/usr/bin/env bash
# Create a kind cluster with Cilium (kube-proxy replaced, Gateway API, Hubble). Platform only: no apps, no data.
#   create_cilium.sh <kind-config.yaml> <karaoke-net-ip>
# Does not touch DNS, the active colour or any other cluster. Delete with: kind delete cluster --name <name>
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
CONFIG=${1:?kind config}
IP=${2:?address on karaoke-net}
CILIUM_VERSION=1.20.6
GATEWAY_API_VERSION=v1.6.3
NAME=$(sed -n 's/^name: *//p' "$CONFIG")
CTX=kind-$NAME
NODE=$NAME-control-plane
[ -n "$NAME" ] || { echo "no name in $CONFIG" >&2; exit 1; }
grep -q 'disableDefaultCNI: true' "$CONFIG" || { echo "$CONFIG does not disable the default CNI" >&2; exit 1; }
kind get clusters 2>/dev/null | grep -qx "$NAME" && { echo "cluster $NAME already exists" >&2; exit 1; }
if docker network inspect karaoke-net -f '{{range .Containers}}{{.IPv4Address}} {{end}}' | tr ' ' '\n' | grep -qx "$IP/24"; then
  echo "$IP is already in use on karaoke-net" >&2; exit 1
fi

prev=$(kubectl config current-context 2>/dev/null || true)
restore_context() { [ -z "$prev" ] || kubectl config use-context "$prev" >/dev/null; }
trap restore_context EXIT
kind create cluster --config "$CONFIG"
docker network connect --ip "$IP" karaoke-net "$NODE"

for crd in gatewayclasses gateways httproutes referencegrants grpcroutes backendtlspolicies tlsroutes; do
  kubectl --context "$CTX" apply --server-side -f \
    "https://raw.githubusercontent.com/kubernetes-sigs/gateway-api/$GATEWAY_API_VERSION/config/crd/standard/gateway.networking.k8s.io_$crd.yaml"
done
helm repo add cilium https://helm.cilium.io/ >/dev/null 2>&1 || true
helm --kube-context "$CTX" install cilium cilium/cilium --version "$CILIUM_VERSION" -n kube-system \
  -f "$REPO/deploy/kind/cilium-values.yaml" --set k8sServiceHost="$NODE" --wait --timeout 10m
kubectl --context "$CTX" wait --for=condition=Ready "node/$NODE" --timeout=300s
kubectl --context "$CTX" -n kube-system rollout status ds/cilium --timeout=300s
