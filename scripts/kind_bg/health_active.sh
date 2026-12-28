#!/usr/bin/env bash
# health_active.sh -- run the platform health check against the ACTIVE colour.
# Reads ~/.config/karaoke/active-cluster (written by switch.sh) so the
# karaoke-healthcheck.timer follows blue/green without a unit edit.
set -euo pipefail
STATE="$HOME/.config/karaoke/active-cluster"
CTX="$(sed -n 's/^context=//p' "$STATE" 2>/dev/null || echo kind-karaoke-green)"
export KUBE_CONTEXT="$CTX"
export RABBITMQ_HOST=mq.active.karaoke.internal
export RABBITMQ_PORT=30567
export RABBITMQ_MGMT_URL=http://mq.active.karaoke.internal:30156
export OPENSEARCH_URL=http://os.active.karaoke.internal:30920
exec /home/tina/karaoke/.venv/bin/python /home/tina/karaoke/scripts/healthcheck.py "$@"
