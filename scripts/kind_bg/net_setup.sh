#!/usr/bin/env bash
# net_setup.sh -- one-time karaoke-net + dnsmasq names (idempotent, additive).
# Safe to run while blue is live: attaching a second docker network to a running
# node adds an interface without disrupting it. Needs sudo for /etc writes.
set -euo pipefail

NET=karaoke-net
SUBNET=172.30.0.0/24
GW=172.30.0.1
HOSTS=/etc/dnsmasq.karaoke-hosts
CONF=/etc/dnsmasq.d/karaoke-bg.conf
HERE="$(cd "$(dirname "$0")" && pwd)"

echo "[net] docker network $NET"
if ! docker network inspect "$NET" >/dev/null 2>&1; then
  docker network create --subnet "$SUBNET" --gateway "$GW" "$NET"
else
  echo "  exists"
fi

attach() {  # <node> <ip>
  local node="$1" ip="$2"
  docker inspect "$node" >/dev/null 2>&1 || { echo "  node $node absent, skip"; return; }
  if docker inspect "$node" -f '{{json .NetworkSettings.Networks}}' | grep -q "\"$NET\""; then
    echo "  $node already on $NET"
  else
    docker network connect --ip "$ip" "$NET" "$node"
    echo "  $node -> $ip"
  fi
}
echo "[net] attach nodes"
attach karaoke-blue-control-plane 172.30.0.11
attach karaoke-green-control-plane 172.30.0.12

echo "[net] dnsmasq addn-hosts"
# Default active colour = whatever ~/.config/karaoke/active-cluster says, else blue.
ACTIVE="$(sed -n 's/^color=//p' "$HOME/.config/karaoke/active-cluster" 2>/dev/null || true)"
ACTIVE="${ACTIVE:-blue}"
python3 "$HERE/hosts.py" "$ACTIVE" | sudo tee "$HOSTS" >/dev/null
if [ ! -f "$CONF" ]; then
  echo "addn-hosts=$HOSTS" | sudo tee "$CONF" >/dev/null
  echo "  wrote $CONF (dnsmasq restart needed once)"
  sudo systemctl restart dnsmasq 2>/dev/null || sudo pkill -HUP dnsmasq || true
else
  sudo pkill -HUP dnsmasq || true
fi
echo "[net] resolve check:"
for n in os.active.karaoke.internal os.blue.karaoke.internal; do
  echo "  $n -> $(dig +short "$n" @127.0.0.1 || true)"
done
