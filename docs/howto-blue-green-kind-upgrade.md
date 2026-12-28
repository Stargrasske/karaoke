# Blue/green kind cluster upgrade

This is the runbook for rebuilding or upgrading the local karaoke kind cluster without losing state. The design is "clusters are cattle, backups are the source of truth": each colour owns its own stateless apps, and stateful data is moved by OpenSearch snapshots and Postgres dumps. Since 2026-12-28 **blue (Cilium) is active** and green is the way back.

Sections 1 to 8 are the older procedure and its history. Where they differ from "Current layout", "Network setup", "Blue with Cilium" or "OpenSearch snapshots", those four are right.

## Current layout (checked 2026-12-28)

| Item | Blue (active) | Green (standby) |
| --- | --- | --- |
| kind context | `kind-karaoke-blue` | `kind-karaoke-green` |
| Kubernetes | v1.37.0 | v1.37.0 |
| network plugin | Cilium 1.20.6, no kube-proxy | kindnet, kube-proxy |
| address on `karaoke-net` | `172.30.0.11` | `172.30.0.12` |
| address on the `kind` bridge | `172.18.0.4` | `172.18.0.2` |
| pod range | `10.245.0.0/16` | `10.244.0.0/16` |
| karaoke, OpenSearch, Argo Events, External Secrets | live | running, data as of the switch |
| agent and model proxy | not deployed | running |
| Obot and its MCP server | not deployed | running |
| Argo CD | not installed | running |

**Do not delete green yet**: the agent and Obot only exist there.

## Network setup

```
workstation
  dnsmasq   *.active.karaoke.internal  -> 172.30.0.11 (blue)      /etc/dnsmasq.karaoke-hosts, written by hosts.py
            *.standby.karaoke.internal -> 172.30.0.12 (green)
            obot.karaoke.internal      -> 172.30.0.12 (green)     fixed line, /etc/dnsmasq.d/karaoke-tls.conf
  OpenBao   172.30.0.1:8200   <- pods of both colours (External Secrets, model proxy)
  Postgres  172.18.0.1:5432   <- Obot (its database is on the host)

karaoke-net 172.30.0.0/24:  blue .11, green .12
kind bridge 172.18.0.0/16:  shared by all kind clusters
smith-net   172.31.0.0/24:  Agent Smith (.11), a separate cluster
```

| Port on the node | What | Colour |
| --- | --- | --- |
| 30432 | Postgres | both |
| 30920 | OpenSearch | both |
| 30567, 30156 | RabbitMQ, its management | both |
| 30800 | karaoke API | both |
| 30601 | Dashboards | both |
| 8080 | gateway by hostname (`api.`, `os.`, `mq.`, `dash.`) | blue |
| 30080 | Obot | green |
| 30131 | agent (A2A) | green |

- Host programs use the `active` names, so a switch moves them without a config change.
- Per-colour names (`os.blue…`, `mq.green…`) never move.
- Do **not** edit `/etc/dnsmasq.d/kind.conf`; another tool owns it. The host's dnsmasq and nginx files are managed with OpenTofu in `agent-fleet/tofu/host`.
- The API servers listen on `127.0.0.1` only. Node ports are on the docker bridges, not on the LAN.

## Agents in the cluster (on green)

Code: `~/projects/agent-kind/src/agent-kind-000` (`agent.sh`, `gvisor.sh`).

```
you -> localhost:9131 -> agent.sh forward -> node:30131 -> agent pod (gVisor) -> model-proxy:8080 -> Anthropic
```

| Pod | May receive | May connect to |
| --- | --- | --- |
| `agent` (namespace `agent`) | port 9131 | `model-proxy` port 8080, nothing else; no DNS |
| `model-proxy` (namespace `model-proxy`) | from the agent | Anthropic's address ranges |

- The agent pod holds no model token. The proxy gets it from OpenBao through External Secrets.
- The agent has no DNS: `hostAliases` pins `model-proxy` to the service address `10.96.77.10`.
- gVisor is per pod (`runtimeClassName: gvisor`) and installed per node: `./gvisor.sh install <context>`.
- `kubectl port-forward` does not work to a gVisor pod; `agent.sh forward` goes through the node port.
- The policies are plain `NetworkPolicy`. On green kindnet enforces them and lets traffic through if it stops; on Cilium they stay blocked.
- Smoke test: `./agent.sh smoke kind-karaoke-green` (passed 2026-12-28, after the switch).

**Careful:** without a context `agent.sh` follows the active colour, so it now points at blue. `agent.sh down` on either colour also deletes the OpenBao role both would use.

Moving the agent to blue (not tested): `./agent.sh up kind-karaoke-blue`, then `./agent.sh smoke kind-karaoke-blue`.

## Prerequisites

- `kind` 0.33.0, `kubectl`, `kustomize`, `helm`, `argocd` 3.6.x (core mode).
- `karaoke-api:dev` built and loaded into **both** nodes:
  ```bash
  make k8s-build
  kind load docker-image karaoke-api:dev --name karaoke
  kind load docker-image karaoke-api:dev --name karaoke-green
  ```
- Enough space on `/var/lib/docker`; kind node images plus two clusters need ~15G. PV data for new clusters goes to `/home/tina/kind-data/<cluster>` via `extraMounts`.
- The host Postgres database `karaoke_k8s` is the backup target for the in-cluster Postgres; the live host DB `karaoke` is never touched by the backup script.

## 1. Backup

```bash
make kind-backup CTX=kind-karaoke     # or bash scripts/kind_bg/backup.sh <ctx>
```

This writes `cluster/`, `helm/<release>/`, `k8s/<ns>/`, `secrets/` (mode 600), `host/`, `opensearch/`, `rabbitmq/`, `pvc/` and `postgres/` into `/home/tina/karaoke-backups/<UTC timestamp>/`, then `MANIFEST.sha256` and the `latest` symlink. Verify with `sha256sum -c MANIFEST.sha256`.

OpenSearch has no `path.repo` on the legacy cluster, so the logical export in `scripts/kind_bg/os_dump.py` writes settings, mappings, aliases and compressed NDJSON per index; `counts.json` is checked before and after every dump. The existing `vector_backup.py` / `backup_opensearch_to_postgres.py` scripts remain a second safety net.

OpenSearch is a single node with no replicas, so a corrupt index is a real risk. The audio-derived indices (`karaoke-clap`, `karaoke-audio`, `karaoke-progression`) are the irreplaceable ones: most embedded tracks no longer have their audio, so they cannot be regenerated. Keep a second copy in Postgres and a portable file:

```bash
.venv/bin/python scripts/vector_backup.py backup    # OpenSearch -> host Postgres vector_backup table
.venv/bin/python scripts/vector_backup.py verify    # compares live ids with the backup
.venv/bin/python scripts/vector_backup.py export /home/tina/karaoke-backups/latest/vectors-$(date -u +%Y%m%dT%H%M%SZ).jsonl.gz
```

`vector_backup.py` now reads `OPENSEARCH_URL` from the environment (defaulting to `http://os.active.karaoke.internal:30920`), so it follows the active colour. The 2026-11-29 run backed up 38,660 live vectors (39,604 backed-up rows; historical deleted docs remain as restore candidates) and exported 39,604 rows to a 51 MB JSONL.gz under `karaoke-backups/latest/`. `backup_opensearch_to_postgres.py` additionally snapshots `tracks`, `tracks-lines`, `tracks-notes` and the vector indices into `opensearch_snapshots`, but its restore does bulk indexing only — it does not recreate mappings, so use `os_dump.py load --recreate` when restoring a whole index.

## 2. Render and deploy

```bash
make kustomize-check
kubectl kustomize --enable-helm deploy/kustomize/overlays/green >/dev/null
```

`deploy/kustomize/base/` wraps `deploy/k8s/` plus the pinned Helm charts (OpenSearch 3.8.0, Dashboards 3.8.0) and argo-events 1.9.6. `components/snapshots` adds `/snapshots` to OpenSearch on green; `components/nodeports` pins the NodePorts the host uses (OS 30920, AMQP 30567, mgmt 30156, API 30800, Dashboards 30601).

Argo CD is installed in **each** cluster in core mode, managing only itself:

```bash
kubectl --context <ctx> apply --server-side --force-conflicts -k deploy/argocd/base
kubectl config set-context argocd-<colour> --cluster=<ctx> --user=<ctx> --namespace=argocd
argocd login --core --kube-context argocd-<colour> --config ~/.config/argocd/<colour>-core.config
kubectl --context <ctx> apply -k deploy/argocd/apps/<colour>
argocd --core --kube-context argocd-<colour> --config ~/.config/argocd/<colour>-core.config app list
```

The core CLI needs a kube context whose namespace is `argocd`. Sync is **manual** (`argocd app sync <name>`); no self-heal yet. `argo-events-*` is intentionally left OutOfSync because its upstream diff is larger than tracking annotations.

## 3. Restore test (gate)

Never switch without a passing restore test:

```bash
.venv/bin/python scripts/kind_bg/verify.py \
  --a-os http://172.30.0.11:30920 --b-os http://172.30.0.12:30920 \
  --a-api http://172.30.0.11:30800 --b-api http://172.30.0.12:30800 \
  --out <backup>/restore-test-$(date -u +%Y%m%dT%H%M%SZ).md
```

`verify.py` compares index set, per-index counts, mappings (including `dense_vector`/kNN), top-10 ids by `_id`, both API healths, and the `.kibana` alias on each endpoint. On 2026-11-28 the first run found six count-only drifts from live writers; freezing writers, re-dumping those indices and reloading them on green produced a 32/32 PASS. A report is stored as `restore-test-20261128T200503Z.md` in the backup dir.

On the first switch the counts passed but Dashboards was empty. Two causes: green had created `.kibana` as a **concrete** index with two config docs (saved objects live in `.kibana_1`, aliased on blue), and its saved dashboards had `timeRestore: false`, so the default "Last 15 minutes" hid a library whose data views have no time field. The data view `karaoke-artists` also relies on an alias to `karaoke-artists-20261026-185804`, which the logical dump/load does not copy. `scripts/kind_bg/repair_dashboards.py` (called by `switch.sh` after the OpenSearch load) now copies missing aliases from the source, restores `.kibana -> .kibana_1`, and sets every saved dashboard to `now-10y` / `now`. All 3 index patterns, 4 dashboards, 30 visualizations and 5 searches then show data. Fixing it manually is safe: the concrete `.kibana` only holds dismissible config.

Blockers seen on the first build and fixed: green's `amqp-celery-eventsource` pod needed `rabbitmq-secret` copied from blue's `argo-events` namespace; plain `kubectl apply -k deploy/argocd/base` fails on a CRD annotation >256 KB, so use server-side apply.

## 4. Postgres

The API uses in-cluster Postgres (`deploy/k8s/postgres.yaml`, image `18-alpine`), not the host DB. Seed once from the host `karaoke` DB with `pg_dump -Fc | kubectl exec -i … pg_restore -U karaoke`. The daily `karaoke-k8s-pgbackup.timer` copies the in-cluster DB to the separate host DB `karaoke_k8s` through `scripts/kind_bg/pg_backup.sh`; that script uses `sudo -n -u postgres` for host-side psql tools and stages its dump under the 755 backups root so the postgres user can read it. Restore into the other colour with:

```bash
sudo -n -u postgres pg_dump -Fc -d karaoke_k8s | \
  kubectl --context <target-ctx> -n karaoke exec -i deploy/postgres -- \
  pg_restore -U karaoke --clean --no-owner --no-privileges -d karaoke
```

## 5. Switch

```bash
bash scripts/kind_bg/switch.sh --to green [--dry-run] [--no-sync] [--purge-queues]
```

The script, in order:

1. waits for every pod on the target to be Ready;
2. freezes the host writers **and the dashboard/Web TUI** (a `POST /api/follow` can restart the queue follower mid-dump);
3. checks RabbitMQ has no ready messages and refuses to continue otherwise unless `--purge-queues` is given;
4. re-dumps `karaoke-*` / `tracks*` from the source and reloads them into the target, then syncs Postgres via `karaoke_k8s`;
5. re-runs `verify.py` — a failure aborts before the flip and an EXIT trap restarts the writers;
6. atomically rewrites `/etc/dnsmasq.karaoke-hosts`, SIGHUPs dnsmasq and writes `~/.config/karaoke/active-cluster`;
7. restarts `karaoke.target`, checks API health on the target, then restarts the writers.

Expected downtime: a few minutes. The full `tracks-lines` dump/load is slow (~20 min total on this host), so run the script in the background with `notify_on_complete`; a 600 s foreground timeout is not enough.

Host clients must use the active names, not port-forwards: `.env` has `OPENSEARCH_URL=http://os.active.karaoke.internal:30920`, `RABBITMQ_HOST=mq.active.karaoke.internal`, `RABBITMQ_PORT=30567`. The `karaoke-mq-forward` and `karaoke-dashboards-forward` units are disabled and removed from `karaoke.target` Wants; their files are kept for rollback.

## 6. Rollback

`scripts/kind_bg/rollback.sh [--fast] [--to blue]` delegates to `switch.sh` in reverse. `--fast` maps to `--no-sync` and drops writes made on the new colour; without it the data is synced back. The normal window is 7 days. Blue's legacy `0.0.0.0:9200` hostPort still listens while blue exists, but no host service uses it; it disappears when blue is recreated from `deploy/kind/cluster-blue.yaml`.

### DNS-only rollback test (no data copy)

`scripts/kind_bg/rollback_test.sh` proves the DNS switch path without touching data. It:

1. freezes the host writers and the dashboard/Web TUI for the duration of the drill (so no writes are created on the standby colour);
2. flips `*.active` names to the other colour, verifies `dig` returns the expected fixed IP, writes the active-cluster state file and restarts `karaoke-obot-tunnel.service`;
3. prints every relevant pod with its pod IP on both clusters so the switch is visible;
4. runs `scripts/kind_bg/health_active.sh` (the health check now reads the active context from the state file and uses `*.active` names/NodePorts);
5. asks the MCP server one question via `scripts/kind_bg/mcp_probe.py` (Streamable HTTP `initialize` + `tools/call get_dj_stats`);
6. restores the original colour in an EXIT trap and restarts the frozen units.

Run it as `bash scripts/kind_bg/rollback_test.sh`; it restores the original colour even if a step fails. The dashboards probe on blue is informational: legacy blue has no Dashboards NodePort, only green does. The first successful drill ran 2026-11-29: green → blue → green, both health checks HEALTHY, MCP answered `933 tracks, 662 artists, 7358 events`, `drill_exit=0`. Log: `~/.hermes/cache/scratch/rollback-test-execution-2.log`.

## 7. Single-instance Obot cut-over

Obot and obot-mcp are **not** blue/green: the tunnel token can register only one active tunnel, so two live instances would fight. They follow the main switch as a separate, one-way cut-over. `scripts/kind_bg/migrate_obot.sh [FROM_CTX] [TO_CTX]` makes this repeatable (default `kind-karaoke` → `kind-karaoke-green`):

1. backs up the 8Gi `obot-pvc` from the source to `<backup>/pvc/obot-pvc.tgz`;
2. sanitizes the captured manifests/secrets with `scripts/kind_bg/obot_manifest.py` (strips cluster-bound PVC annotations, sets `OBOT_SERVER_HOSTNAME` to the target node IP, starts Deployments at 0 replicas);
3. scales source Obot and obot-mcp to 0 **before** starting the target, so only one tunnel is registered;
4. applies secrets, RBAC, services, PVC and deployments on the target, restores the PVC via a one-shot helper pod, then scales the target up;
5. rewrites only `OBOT_BASE_URL` in `~/.config/obot/tunnel.env` to the target node (mode 600 preserved), restarts `karaoke-obot-tunnel.service` and probes the MCP over the moved tunnel;
6. leaves the source scaled down until it retires; an EXIT trap restores the source if the script fails **before** the tunnel is repointed.

Run it when the active cluster changes, after the DNS switch has settled. First execution 2026-11-29 moved Obot from blue to green: both pods Running on green, blue at 0 replicas, tunnel on `172.18.0.3:30080`, MCP answered `933 tracks, 662 artists, 7358 events`. The captured PVC manifest has a `WaitForFirstConsumer` claim, so the helper pod must exist before waiting for the PVC phase to become `Bound`.

## 8. After the switch: update the backup config (we forgot once — do not skip)

The 2026-11-29 switch moved traffic and Obot but **left the backup config pointing at the wrong thing**. Found on 2026-12-11:

- The **live database is the host Postgres `karaoke`** (~2.2 GB; written continuously). The in-cluster `postgres` (both colours) is a **frozen snapshot from 2026-11-28 20:17Z**; the in-cluster `karaoke-api` pods only answer `/health`.
- `karaoke-k8s-pgbackup.timer` dumps the *in-cluster* Postgres (context from `~/.config/karaoke/active-cluster`) into host DB `karaoke_k8s`. So it faithfully backs up a stale copy, and it had started **failing** (exit 1 at the restore step; `karaoke_k8s_restore_tmp` left with 0 tables; likely cause: host PG18 has no `pgvector`, unconfirmed).
- **Nothing scheduled backed up the host `karaoke` DB** (no user/system timer, no cron). The only dump on disk was from 2026-11-28.
- **Obot's state is the host DB `obot`** (56 MB), not `obot-pvc` (40 KB). Back that up too.
- Obot could not reach Postgres after reboots: Postgres starts ~2 s before Docker creates the `172.18.0.1` bridge, logs `could not bind IPv4 address "172.18.0.1"`, and falls back to localhost only. Needs ordering after `docker.service` (or a restart after Docker).

Checklist after every switch (and before retiring the old colour):

1. Find where the live writes go (`select datname, numbackends from pg_stat_database`; compare `max(created_at)` of `events` between host `karaoke` and the in-cluster copy). Point the backup at *that*.
2. Back up host DBs `karaoke` and `obot` plus roles: `sudo -u postgres pg_dump -Fc karaoke`, `... obot`, `pg_dumpall --globals-only` (the globals file holds password hashes: `chmod 600`, directory `700`). Do a real restore into a scratch DB and compare counts before trusting it.
3. Confirm the backup timer's last run succeeded (`journalctl --user -u karaoke-k8s-pgbackup`), not only that the timer is enabled.
4. Before deleting the old colour: tarball its PVCs read-only straight from the node (`docker exec <node> tar czf - -C /var/local-path-provisioner/<pv> .`), then `kind delete cluster --name <old>`. Fix scripts whose default context is the old one (`backup.sh`, `pg_backup.sh`, `Makefile BG_CONTEXT`).

One-off backup taken 2026-12-11 before retiring blue: `/home/tina/karaoke-backups/pre-delete-20261211T140609Z/`.

## Pitfalls

- **Re-check the backup config after a switch** — see section 8. A timer that is `enabled` and "runs" can still be backing up the wrong database.
- `hosts.py --out` must write mode 0644 — dnsmasq drops privileges to the `dnsmasq` user and cannot read an mkstemp 0600 file.
- dnsmasq re-reads `addn-hosts` files on SIGHUP but not `address=` lines from conf files.
- `extraPortMappings` only apply at cluster create time and bind `0.0.0.0` unless `listenAddress` is set; new clusters use NodePorts on the fixed IP instead.
- OpenSearch Dashboards is now at `http://dash.active.karaoke.internal:30601/app/kibana` (or `http://172.30.0.12:30601` while green is active). The old `http://localhost:5601` port-forward is intentionally disabled; the `DOCKER-USER` hardening only drops non-docker traffic to port 9200, not 30601. The NodePort lives on the Docker bridge, so it is host-only, not reachable on the Wi-Fi IP.
- `backup_opensearch_to_postgres.py --restore` does not recreate mappings; use `os_dump.py load --recreate`.
- Always pass an explicit `--context`; two clusters make a wrong-context apply easy.
- Long-lived clients keep the old IP after a DNS flip; restart `karaoke.target`.

## Blue with Cilium (built and switched to 2026-12-28)

`make kind-create COLOR=blue` runs `scripts/kind_bg/create_cilium.sh`: no kindnet, no kube-proxy, Cilium 1.20.6 from
`deploy/kind/cilium-values.yaml`, Gateway API CRDs. Then:

```bash
/home/tina/projects/agent-kind/src/agent-kind-000/gvisor.sh install kind-karaoke-blue    # only for gVisor pods
K=~/.config/karaoke; c=kind-karaoke-blue
kubectl --context $c create namespace external-secrets
kubectl --context $c -n external-secrets create secret generic vault-approle-eso \
  --from-file=role-id=$K/eso-role-id --from-file=secret-id=$K/eso-secret-id
kubectl --context $c create namespace obot
kubectl kustomize --enable-helm deploy/kustomize/overlays/blue | kubectl --context $c apply --server-side -f -
# run the last line again once the external-secrets webhook is Ready: the first pass misses the custom resources
```

The blue overlay adds a gateway on port 8080 of the node, by hostname: `api.`, `os.`, `mq.` and `dash.` under
`blue.karaoke.internal` and `active.karaoke.internal`. NodePorts stay as they were.

Not done yet: Argo CD on blue (its apps read `main` on GitHub), the agent, and Obot. `migrate_obot.sh
kind-karaoke-green kind-karaoke-blue` moves Obot (not run); then the fixed `obot.karaoke.internal` line in dnsmasq must
point at `172.30.0.11` (change it in `agent-fleet/tofu/host`).

## OpenSearch snapshots

```bash
.venv/bin/python scripts/kind_bg/os_snapshot.py take                                      # active cluster, app keeps running
.venv/bin/python scripts/kind_bg/os_snapshot.py restore --url http://172.30.0.11:30920    # into the other cluster
```

Measured 2026-12-28, 413,811 documents: first snapshot 18.5 s (731 MB), the next 0.3 s, restore 20 s; the logical dump
took about 24 minutes. The restore was checked on blue: counts, mappings, aliases, 200 sampled documents per vector
index and 75 vector searches all matched green.

- Restore never deletes an index. It fails on an index that is open, unless `--overwrite` is given (standby only),
  which closes it first and restores over it.
- Only one cluster may write to the repository, so a restore registers it read-only.
- The folder is on the same disk as the clusters, and green can delete from it. Keep running `backup.sh` for a portable
  copy. A snapshot only restores into the same or the next major OpenSearch version.
- A nightly snapshot runs at about 04:15 (`karaoke-os-snapshot.timer`) and keeps the newest 14.

`switch.sh` (and so `rollback.sh`) now works like this, replacing the dump and load described in section 5:

1. stops every running karaoke service except the Obot tunnel;
2. snapshots the active cluster and restores it over the standby's indices (closed, never deleted);
3. copies every Postgres database pod to pod, after a safety copy on the host with `pg_backup.sh`;
4. compares OpenSearch (`verify.py`) and the row count of every Postgres table, and stops before the DNS flip if they differ;
5. flips the names, hands the snapshot repository to the new active cluster, and starts the services that were running.

`switch.sh --to <colour> --rehearse` does the sync and the checks with karaoke running and switches nothing.

First use, 2026-12-28 (green to blue): 398 s, 35 checks passed, row counts equal.
