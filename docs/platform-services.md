# Platform Services, Topology & Operations Schema

This document provides a comprehensive map of every service in the Karaoke platform, how they connect across the host and Kubernetes cluster, how the event-driven post-processing pipeline operates, and what controls are available directly inside the Admin Operations TUI (`make admin`).

> Since 2026-11-28 there are two kind clusters and host clients reach them through `*.active.karaoke.internal` names, not the port-forwards described below. See [Blue/green kind upgrade](howto-blue-green-kind-upgrade.md) for the current topology and the switch/rollback runbook. The tables below remain accurate for the legacy blue cluster.

---

## 1. End-to-End Topology Schema

The system is partitioned into four cooperating domains:

1. **Host-Side User Systemd Services**: Orchestrated by `karaoke.target`, handling APIs, media control, Celery post-processing worker, the MCP server, and monitoring.
2. **In-Cluster Services (Kubernetes: `kind-karaoke`)**: RabbitMQ message broker, OpenSearch vector search, the Obot MCP gateway, and the Argo Events workflow engine.
3. **Interactive Control Surfaces**: Terminal TUIs (`karaoke`, `karaoke-admin`), browser Web UI (`textual-serve`), and web dashboards (Flower, RabbitMQ Management).
4. **The AI Plane**: the MCP server exposing the library as tools, the DJ booth driving local Ollama, and external MCP clients reaching in either directly or through the Obot gateway.

Three edge types decide what breaks on a reboot, so they are drawn distinctly:
a **port-forward** is a host process (`karaoke-mq-forward`) and dies with it; a
**kind extraPortMapping** belongs to the cluster container; an **outbound
tunnel** is dialled from the host because Obot refuses to connect *to* a
private IP. See [What survives a reboot](#5-what-survives-a-reboot).

```mermaid
flowchart TB
    subgraph Clients["Interactive Clients & Web UIs"]
        TUI["Terminal Karaoke TUI\n(make tui / karaoke)"]
        WebTUI["Browser Web TUI\n(http://localhost:8001)\ntextual-serve"]
        AdminTUI["Admin Operations TUI\n(make admin / karaoke-admin)"]
        FlowerUI["Flower Celery Dashboard\nhttp://localhost:5555"]
        RabbitUI["RabbitMQ Management\nhttp://localhost:15672"]
        ChromeCDP["Chrome Kiosk Window\nCDP :9222 (YT Music / Spotify)"]
    end

    subgraph HostSystemd["Host Services (systemd --user / karaoke.target)"]
        CtrlAPI["karaoke-ctrl-api.service\n:8765\nPlayback & Worker Scaling API"]
        LibAPI["karaoke-api.service\n:8000\nRead-only Tracks & Lyrics API"]
        MCPSrv["karaoke-mcp.service\n:8888 /sse + /mcp\nMCP tools over SSE & Streamable HTTP"]
        Tunnel["karaoke-obot-tunnel.service\nobot tunnel (outbound)"]
        Relay["karaoke-relay.service\noutbox -> OpenSearch"]
        WebTUISvc["karaoke-webtui.service\ntextual-serve :8001"]
        Kiosk["karaoke-kiosk.service\nChrome kiosk window"]
        MQForward["karaoke-mq-forward.service\nkubectl port-forward\n5672 & 15672"]
        CeleryWorker["karaoke-celery-worker.service\nWorker Pool (concurrency=2)\nSlice: karaoke-postprocess.slice"]
        CeleryFlower["karaoke-celery-flower.service\nFlower Web Server (:5555)"]
        HealthTimer["karaoke-healthcheck.timer\n5-minute periodic sweep"]
    end

    subgraph AIPlane["AI Plane"]
        MCPClient["MCP clients\nClaude Code / Claude Desktop"]
        DJBooth["AI DJ Booth\nTUI 'D' / karaoke-dj"]
        Ollama["Ollama :11434\nqwen3 (host)"]
    end

    subgraph HostStorage["Host Storage & Media Drivers"]
        PG[("PostgreSQL 18\nkaraoke database\ntracks / lyrics / analysis / events")]
        CeleryDB[("celery-results.sqlite\nTask Result Backend")]
        YTCache["YouTube Audio Cache\n~/.local/share/karaoke/youtube"]
        MPRIS["Linux Desktop MPRIS\n(playerctl)"]
        PipeWire["PipeWire Audio Sinks\n(Sink Monitors & Mic)"]
    end

    subgraph K8sKaraoke["Kubernetes: namespace 'karaoke' & 'default'"]
        RMQ["RabbitMQ Broker Pod\nsvc/rabbitmq\nAMQP :5672 / Mgmt :15672"]
        QueueWork["Queue:\nkaraoke-postprocess-celery"]
        ExCeleryEV["Exchange (topic):\nceleryev"]
        OpenSearchPod[("OpenSearch 2.x\nopensearch-cluster-master\n:9200 (NodePort 30920)")]
        ObotGW["Obot MCP Gateway\nsvc/obot-obot :30080\naudit + access policies"]
    end

    subgraph K8sArgo["Kubernetes: namespace 'argo-events'"]
        EventBus["NATS EventBus\n(eventbus-default-stan 3-node)"]
        EventSource["AMQP EventSource\namqp-celery-eventsource\n(Queue: karaoke-celery-events)"]
        Sensor["Sensor:\ncelery-postprocess-sensor\n(filter: karaoke.tasks.*)"]
        K8sJob["Kubernetes Batch Job\nlog-celery-task-event-*"]
    end

    %% Client linkages
    TUI -->|MPRIS & CDP| ChromeCDP
    TUI -->|read lyrics/analysis| PG
    WebTUI -->|browser session| TUI
    AdminTUI -->|HTTP /api/workers/status| CtrlAPI
    AdminTUI -->|SIGTERM process| WebTUISvc
    AdminTUI -->|in-process / direct fallback| PG

    %% Host Service linkages
    CtrlAPI -->|systemctl --user /proc| CeleryWorker
    CtrlAPI -->|MPRIS & CDP| MPRIS
    LibAPI --> PG
    WebTUISvc -->|serves| WebTUI
    Kiosk --> ChromeCDP
    MQForward -.->|port-forward :5672/:15672| RMQ
    Relay -->|read outbox| PG
    Relay -->|index events| OpenSearchPod

    %% AI plane
    MCPClient -->|SSE / Streamable HTTP| MCPSrv
    MCPClient -.->|or via gateway, for audit| ObotGW
    MCPSrv -->|search, stats, playlists| PG
    MCPSrv -->|sounds-like / CLAP| OpenSearchPod
    MCPSrv -->|play_track| MPRIS
    DJBooth -->|in-process tools| MCPSrv
    DJBooth -->|chat completions| Ollama
    TUI -->|D opens| DJBooth
    Tunnel ==>|outbound, authenticated| ObotGW
    ObotGW ==>|proxied back through tunnel| MCPSrv

    %% Celery linkages
    CeleryWorker -->|AMQP localhost:5672| MQForward
    CeleryFlower -->|AMQP localhost:5672| MQForward
    CeleryWorker -->|read/write metadata| PG
    CeleryWorker -->|audio downloads| YTCache
    CeleryWorker -->|persist task states| CeleryDB
    CeleryWorker -->|rebuild vectors| OpenSearchPod

    %% Event pipeline linkages
    RMQ --> QueueWork
    QueueWork -->|consume tasks| CeleryWorker
    CeleryWorker -->|emit task.succeeded| ExCeleryEV
    ExCeleryEV -->|topic binding| EventSource
    EventSource -->|publish event| EventBus
    EventBus -->|dispatch| Sensor
    Sensor -->|trigger| K8sJob
```

---

## 2. Running Services Directory & Access Links

Every live service, its bound address, health check, and authentication details:

| Service | Address / URL | Transport | Host / Namespace | Description |
|---|---|---|---|---|
| **Control API** | `http://127.0.0.1:8765` | HTTP / REST | Host (`systemd`) | Playback control, active play sessions, worker scaling, logs |
| **Library API** | `http://127.0.0.1:8000` | HTTP / REST | Host (`systemd`) | Fast read-only track queries, lyrics search, and stats |
| **Flower Dashboard** | [http://127.0.0.1:5555](http://127.0.0.1:5555) | HTTP / Web UI | Host (`systemd`) | Live Celery worker inspection, task rates, args, runtime graphs |
| **RabbitMQ Mgmt** | [http://127.0.0.1:15672](http://127.0.0.1:15672) | HTTP / Web UI | Host / K8s tunnel | RabbitMQ web interface (login `karaoke`; password in OpenBao `kv-work/karaoke/rabbitmq`, no `guest` user) |
| **RabbitMQ AMQP** | `amqp://127.0.0.1:5672` | AMQP 0-9-1 | Host / K8s tunnel | Core broker connection for Celery worker & publisher |
| **OpenSearch REST** | `http://os.active.karaoke.internal:30920` | HTTP / REST | K8s (`default`) | Vector search indexes (`tracks`, `tracks-lines`, `tracks-notes`, `karaoke-artists`) |
| **OpenSearch Dashboards** | [http://127.0.0.1:5601](http://127.0.0.1:5601) | HTTP / Web UI | Host / K8s tunnel | Artists Overview, Lyrics & Library Coverage, and Lyric Lines Search dashboards (`karaoke-dashboards-forward.service`, localhost-only, no auth) |
| **Web Karaoke TUI** | [http://localhost:8001](http://localhost:8001) | HTTP / WebSockets | Host (`textual-serve`)| Interactive karaoke player rendered in the web browser |
| **Chrome CDP** | `http://127.0.0.1:9222` | HTTP / WebSocket | Host (`google-chrome`) | DevTools automation port for YouTube Music & Spotify playback |
| **MCP Server** | `http://127.0.0.1:8888` | SSE + Streamable HTTP | Host (`systemd`) | Library as MCP tools: search, now-playing, suggestions, lyric vibe, playlists, playback. `/health` for probes |
| **Obot Gateway** | [http://obot.karaoke.internal:30080](http://obot.karaoke.internal:30080) | HTTP / Web UI | K8s (`obot`) | MCP gateway: audit log and access policies in front of the MCP server. Not a chat product |
| **Ollama** | `http://127.0.0.1:11434` | HTTP / REST | Host | Local LLM behind the AI DJ booth (`qwen3`) |
| **MkDocs Live** | [http://127.0.0.1:8085](http://127.0.0.1:8085) | HTTP / HTML | Host (`make docs-live`)| Complete platform documentation site |

### Browser vhosts (canonical URLs)

The port columns above are bind addresses, not the URLs to use in a browser. Every browser app now has its own vhost on the host
nginx, so it is served at `/` and its own root-relative `/api`, `/tv`, `/mood`, `/graph` URLs work unchanged. All vhosts are
`127.0.0.1:443` with the same internal CA certificate; the DNS names are in `/etc/dnsmasq.d/karaoke-tls.conf`.

| App | URL | Upstream | Auth / notes |
|---|---|---|---|
| Karaoke dashboard | [https://karaoke.internal/](https://karaoke.internal/) | `127.0.0.1:8900` | None; loopback only. `/api` is same-origin and reaches the control/library/MCP BFFs |
| TV fullscreen | [https://tv.karaoke.internal/](https://tv.karaoke.internal/) | `127.0.0.1:8765` `/tv` | None; loopback only |
| Mood | [https://mood.karaoke.internal/](https://mood.karaoke.internal/) | `127.0.0.1:8765` `/mood` | None; loopback only |
| Graph | [https://graph.karaoke.internal/](https://graph.karaoke.internal/) | `127.0.0.1:8888` `/graph` | None; loopback only |
| Web TUI | [https://webui.karaoke.internal/](https://webui.karaoke.internal/) | `127.0.0.1:8001` | None; loopback only |
| Flower | [https://flower.karaoke.internal/](https://flower.karaoke.internal/) | `127.0.0.1:5555` | Flower login |
| RabbitMQ Mgmt | [https://mq.karaoke.internal/](https://mq.karaoke.internal/) | `127.0.0.1:30156` | RabbitMQ login `karaoke` (password in OpenBao) |
| OpenSearch Dashboards | [https://dash.karaoke.internal/](https://dash.karaoke.internal/) | `127.0.0.1:30601` | Internal; whatever auth OpenSearch/Dashboards enforces (the old localhost forward had none) |
| OpenSearch REST | [https://os.karaoke.internal/](https://os.karaoke.internal/) | `127.0.0.1:30920` | Internal; no separate vhost login, use OpenSearch auth when the security plugin asks |
| Legacy path host | [https://app.karaoke.internal/](https://app.karaoke.internal/) | nginx path router | Old `/karaoke/`, `/search/`, `/docs-*` URLs still work; canonical dashboard is `karaoke.internal` |

Control API, Library API, MCP, Ollama and Obot are not browser vhosts: the dashboard `/api` proxies them, and the rest are
loopback/K8s-only services. Do not expose an admin API just to get a nicer URL.

---

## 3. Admin TUI Control Matrix (`make admin`)

The Admin Operations TUI (`src/karaoke/admin_tui.py`) serves as the central control plane for operators. It is designed to remain fully functional even when parts of the infrastructure are degraded.

### Actions and Keybindings

| Key | Operation | Mechanism | Target / Effect |
|---|---|---|---|
| `+` | **Scale Up Worker** | `POST /api/workers/scale` (target=1) | Starts `karaoke-celery-worker.service` |
| `-` | **Scale Down Worker** | `POST /api/workers/scale` (target=0) | Stops `karaoke-celery-worker.service` |
| `R` | **Restart Workers** | Sequential stop + start | Restarts Celery post-processing workers |
| `c` | **Refresh Clients** | `ss -Htn` socket sweep + `/api/play/sessions` | Updates connected web tabs and active playback sessions |
| `X` | **Stop Web UI** | `SIGTERM` to `web_serve.py` processes | Cleanly closes WebSockets for open browser tabs |
| `b` | **Audio Backfill** | Subprocess via `ProcessLock("admin_pipeline")` | Runs `scripts/fill_analysis_and_vector_gaps.py` |
| `v` | **Rebuild Vectors** | `vector_index.rebuild_from_sqlite` | Rebuilds OpenSearch vector indices from the Postgres store (the function name predates the migration) |
| `a` | **Analyse Recordings** | `recording_worker.analyse` | Decompiles captured audio recordings and ingests vectors |
| `w` | **Whisper Align** | `postprocess_worker.run_sync_logic` | Forces word-level lyric alignment for specified track |
| `s` | **Folder Scan** | `POST /api/scan/folder` | Scans local music directory for fingerprinting & ingest |
| `r` | **Refresh All** | Polls status, error logs, and client sessions | Forces full status re-probe across all panels |
| `q` | **Quit** | Clean application exit | Closes the Admin TUI |

### Panel Containment and Layout

To prevent logs or error tracebacks from spilling across neighbouring controls:
- **Bounded Containers**: Every major functional area is isolated in a styled `#container` with defined padding and borders.
- **Dedicated Log Box (`#log-container`)**: The error log viewer uses a dedicated scrollable `OptionList` (`#error-list`) with `overflow-y: auto`, containing multi-line stack traces cleanly.
- **Scrollable Workspace (`#admin-workspace`)**: If the terminal height is reduced below the full height of all panels, the outer workspace activates smooth vertical scrolling without clipping or overlapping elements.

---

## 4. Review of the Event-Driven Architecture (Celery + Argo Events)

The integration between Celery and Argo Events connects host-side machine learning tasks to cloud-native workflows:

### Design Principles

1. **Zero Contention for Work**: Argo Events does **not** listen on the task queue (`karaoke-postprocess-celery`). Only `karaoke-celery-worker.service` consumes tasks.
2. **Dedicated Event Mirroring**: Celery workers are launched with `--events` and configured with:
   - `worker_send_task_events = True`
   - `task_send_sent_event = True`
   - `task_track_started = True`
   This instructs Celery to broadcast lifecycle notifications to the `celeryev` topic exchange in RabbitMQ.
3. **Dedicated AMQP EventSource Queue**: The Argo Events `amqp-celery-eventsource` creates its own durable queue (`karaoke-celery-events`) bound to `celeryev` with routing key `task.succeeded`. This guarantees that event delivery is independent of worker consumption.
4. **NATS EventBus Backplane**: Events from the EventSource are published to the 3-node NATS Streaming EventBus (`eventbus-default-stan-0..2`).
5. **Sensor Filtering & Job Execution**: The `celery-postprocess-sensor` listens on the EventBus, verifies that `body.name` matches `karaoke.tasks.*`, and instantiates a lightweight Kubernetes Batch Job (`log-celery-task-event-*`) with a 300s TTL.

### Task Processing & Event Lifecycle Sequence

```mermaid
sequenceDiagram
    autonumber
    participant App as TUI / Admin / API
    participant RMQ as RabbitMQ (Kind)
    participant HostWorker as Celery Worker (Host)
    participant Store as PostgreSQL / Storage
    participant ES as Argo EventSource
    participant Sensor as Argo Sensor
    participant Job as K8s Logging Job

    App->>RMQ: enqueue task -> karaoke-postprocess-celery
    RMQ-->>HostWorker: deliver task payload
    activate HostWorker
    HostWorker->>Store: execute resolve_track_id & download_audio
    HostWorker->>Store: execute analyze_audio (key/BPM/energy)
    HostWorker->>Store: execute upgrade_timings / sync_lyrics (Whisper)
    HostWorker->>Store: execute resolve_artist (MusicBrainz, Wikidata)
    HostWorker->>Store: execute rebuild_vectors (OpenSearch)
    HostWorker->>RMQ: emit event -> exchange 'celeryev' (task.succeeded)
    deactivate HostWorker
    RMQ-->>ES: deliver event to queue 'karaoke-celery-events'
    activate ES
    ES->>Sensor: route via NATS EventBus
    deactivate ES
    activate Sensor
    Sensor->>Job: create batch/v1 Job in namespace 'argo-events'
    deactivate Sensor
    activate Job
    Job-->>Job: log JSON payload & complete (TTL 300s)
    deactivate Job
```

---

## 5. What survives a reboot

Nothing here is started by hand, but the layers come back through four
different mechanisms, and a gap in any one is invisible until the machine
restarts mid-set.

| layer | what brings it back | verify |
|---|---|---|
| Host user services | `Linger=yes` for the user, plus `karaoke.target` enabled into `default.target.wants` | `systemctl --user list-units 'karaoke*'` |
| PostgreSQL | `postgresql-18.service` (system, enabled) | `systemctl is-enabled postgresql-18` |
| kind cluster | `docker.service` (enabled) + container restart policy `unless-stopped` | `docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' karaoke-control-plane` |
| OpenSearch · RabbitMQ · Obot | inside the cluster — they return with it, not separately | `kubectl get pods -A` |
| Ollama | `ollama.service` (system) | `systemctl is-enabled ollama` |
| Everything at once | — | `python scripts/healthcheck.py` |

**Lingering is the setting that decides all of it.** User units normally stop
at logout and do not start until the next login; `loginctl enable-linger tina`
is what makes `karaoke.target` come up on a headless boot. Check it with
`loginctl show-user tina -p Linger`.

**The cluster restart policy is the one that bites.** kind creates its
container with `on-failure` and `MaximumRetryCount=1`, which is not a restart
guarantee — and OpenSearch, RabbitMQ and Obot all live inside it, so the whole
in-cluster half of the diagram depends on that single container returning:

```bash
docker update --restart unless-stopped karaoke-control-plane
```

**Ordering is deliberately not enforced.** Host user units cannot order
themselves after system services like PostgreSQL, or after Docker. Rather than
fight that, every unit uses `Restart=` and retries: a service that starts
before its dependency fails its first connect and comes back. The health check
tolerates the same window, retrying the whole sweep (`KARAOKE_HEALTH_RETRIES`,
default 6 × 5s) before reporting `DEGRADED`.

---

## Secrets (OpenBao)

Passwords do not live in the repo or in files on disk. They live in the **local OpenBao** (`http://127.0.0.1:8200/ui/`,
mount `kv-work`, path `karaoke/<name>`):

| Secret | Keys | Used by |
| :--- | :--- | :--- |
| `kv-work/karaoke/rabbitmq` | `username`, `password` | host: `RABBITMQ_USER/PASS` (celery workers, Flower, `make kind-backup`, `switch.sh`); cluster (ESO): broker pod `rabbitmq-credentials`, argo-events `rabbitmq-secret` |
| `kv-work/karaoke/postgres` | `username`, `password` | host: `KARAOKE_PG_URL` and `CELERY_RESULT_BACKEND`, built by `bao_env.py` (host and database name are not secret, they live in the script); cluster (ESO): Postgres pod and API pod `postgres-credentials` |
| `kv-work/karaoke/ai-providers` | `gemini_api_key`, `openai_api_key` | host: `GEMINI_API_KEY`, `OPENAI_API_KEY` (no longer in `~/karaoke/.env`) |
| `kv-work/karaoke/obot` | `dsn`, `bootstrap_token` | cluster (ESO): Secret `obot/obot-config` (envFrom of the obot deployment) |

**Not in OpenBao (yet), so you know exactly what is left:**
- `~/.config/karaoke/ytmusic_auth.json` (YouTube Music browser headers/cookies): file mode 600. `ytmusic_client.py` reads and
  refreshes it and `ytmusic_playlist.py` writes it, so it needs a code change before it can be rendered from OpenBao.
- The two things OpenBao itself cannot provide (the root of trust): the AppRole files `~/.config/karaoke/bao-role-id`,
  `bao-secret-id`, `eso-role-id`, `eso-secret-id` (mode 600) and the cluster Secret `external-secrets/vault-approle-eso` made from them.
- Generated by their operators, not user secrets: the argo-events `eventbus-default-*` tokens, the ESO webhook certificate.
- OpenSearch and Dashboards: authenticated, per-client logins, anonymous access closed (2026-12-12); see
  [OpenSearch and Dashboards auth](#opensearch-and-dashboards-auth) below.

How a service gets it: `bao-karaoke-env.service` (user unit, runs at login) logs in with the **`karaoke` AppRole**
(`~/.config/karaoke/bao-role-id` and `bao-secret-id`, mode 600; policy `karaoke-secrets` = read/write
`kv-work/data/karaoke/*` only) and writes `$XDG_RUNTIME_DIR/karaoke/secrets.env` (tmpfs, mode 600, gone on reboot). The drop-in
`deploy/systemd/karaoke-.service.d/20-secrets.conf` loads it into every `karaoke-*` unit. Run `scripts/bao_env.py` by hand
to re-render after changing a secret, then restart the units that use it.

**Inside the kind cluster: External Secrets Operator.** ESO (Helm chart, pinned, Argo app `external-secrets-green`) and a
`ClusterSecretStore` named **`vault-backend`** (app `external-secrets-store-green`) — the same name and kind the platform
clusters use, so `ExternalSecret` manifests are portable between kind and AKS. It reads the local OpenBao at
`http://172.30.0.1:8200` (the docker bridge gateway; OpenBao has a second listener there, see below) with the
read-only AppRole **`karaoke-eso`** (policy `karaoke-eso`: read `kv-work/data/karaoke/*`, nothing else). Unlike the
platform store (unscoped, CM-168) only the namespaces under `spec.conditions` may use it (today: `argo-events`).
Today it feeds `argo-events/rabbitmq-secret` (an `ExternalSecret`; the eventsource reads that secret name).

Bring-up (once per cluster): `make eso-bootstrap` creates `external-secrets/vault-approle-eso` from
`~/.config/karaoke/eso-role-id` and `eso-secret-id` (mode 600, not in git), then sync `external-secrets-green` and, when its
CRDs are up, `external-secrets-store-green`. Use it for a new secret: store it at `kv-work/karaoke/<name>`, add the
namespace to the store's `conditions`, add an `ExternalSecret` with `secretStoreRef: vault-backend` and
`remoteRef.key: karaoke/<name>`.

**OpenBao listener.** `/etc/openbao/openbao.hcl` has a second `listener "tcp"` on `172.30.0.1:8200` (docker bridge `karaoke-net`
gateway, plain HTTP, reachable only from that bridge) next to `127.0.0.1:8200`. A drop-in for `openbao.service`
(`Restart=on-failure`, `RestartSec=10`, no start limit) makes it retry until docker has created the bridge at boot. The host firewall (UFW, INPUT policy DROP) needs one rule or pods get no answer:
`sudo ufw allow from 172.30.0.0/24 to 172.30.0.1 port 8200 proto tcp comment 'karaoke kind -> local OpenBao (ESO)'`
(only the karaoke bridge subnet, only that address and port; the Smith network and the LAN stay blocked; undo with
`sudo ufw delete allow from 172.30.0.0/24 to 172.30.0.1 port 8200 proto tcp`). A restart of
OpenBao seals it (Shamir, no auto-unseal): unseal it, then `systemctl --user restart bao-karaoke-env.service`.
Not TLS yet: before this carries work secrets, put TLS on that listener.

**Fresh install order** (the broker's login now comes from OpenBao, so it needs the secrets chain): (1) OpenBao unsealed with
the listener and the UFW rule above, `make eso-bootstrap`; (2) sync `karaoke-green` (creates the `karaoke` namespace; the
RabbitMQ pod waits in `CreateContainerConfigError` until its Secret exists) and `argo-events-green`; (3) sync
`external-secrets-green`, then `external-secrets-store-green` (it creates `ExternalSecret`s in `karaoke` and `argo-events`);
(4) the RabbitMQ pod starts by itself once `rabbitmq-credentials` exists. The broker has **no volume**: on every pod start its
only user is re-created from that Secret (OpenBao `kv-work/karaoke/rabbitmq`), which is why it must not be a literal in git.

Postgres runs with `max_connections=200` (default 100 was exhausted by the pools of the host services) and a 2 Gi limit
(`deploy/k8s/postgres.yaml`). Check: `kubectl -n karaoke exec deploy/postgres -- psql -U karaoke -d postgres -c 'show max_connections'`.

Add a secret for the host services: store it at `kv-work/karaoke/<name>` and add a line to `MAP` (key -> variable) or
`TEMPLATES` (a URL built from several keys) in `scripts/bao_env.py`. A shell, `make` target or CLI sees the same secrets
without any setup: `src/karaoke/__init__.py` reads `$XDG_RUNTIME_DIR/karaoke/secrets.env` (real environment variables win;
tests switch it off with `KARAOKE_SECRETS_ENV`). Without it a missing `KARAOKE_PG_URL` falls back to the old localhost database.

**Rotate the Postgres password** (an existing volume keeps its role password, so the manifest env alone changes nothing):
1. Write the new value to OpenBao `kv-work/karaoke/postgres`.
2. `ALTER ROLE karaoke PASSWORD '...'` inside the pod, with the statement on **stdin** (not argv).
3. `python3 scripts/bao_env.py`, then restart the `karaoke-*` units (they hold pooled connections).
4. `kubectl -n karaoke rollout restart deploy/karaoke-api` (Secret changes do not restart pods; ESO refreshes the Secret within 15 min).
5. Check: the old password is refused over the NodePort, the new one works.
Do 2-4 back to back: between them new connections fail.

**Deploy note:** when an existing Deployment's env entry changes from `value:` to `valueFrom:`, Argo's server-side sync fails
(`valueFrom may not be specified when value is not empty`: the old field is owned by an earlier client-side apply). Replace that one
object (`kubectl replace` of the rendered manifest, keeping the Argo tracking annotation) and sync again.

## OpenSearch and Dashboards auth

The security plugin is on. Everything comes from OpenBao `kv-work/karaoke/opensearch` (created once by
`scripts/os_security_seed.py`, never overwritten): our own CA + node/admin certificates and one random password (plus its
bcrypt hash) per client. The cluster gets them through the three ExternalSecrets in
`deploy/kustomize/base/external-secrets-store/externalsecret-opensearch.yaml` (the store now also allows namespace `default`).

| Login | May do | Used by |
|---|---|---|
| `admin` | everything (`all_access`) | people, Dashboards login, `securityadmin` |
| `kibanaserver` | the Dashboards server role | the Dashboards pod |
| `karaoke_app` | everything on `karaoke-*`, `tracks`, `tracks-*` | relay, ctrl-api, dashboard API, API pod |
| `a2a_writer` | write/create `a2a-fleet-*` and `watch-fleet-*` only (+ the index template) | `fleet-a2a-ship`, `fleet-watchdog` |
| `a2a_reader` | read `a2a-fleet-*` and `watch-fleet-*` only | `fleet-e2e`, activity scan |
| `backup` | read everything, snapshots | `kind-backup`, `os_dump`, snapshots |
| `sensor` | write `karaoke-events` only | the argo-events sensor |

**Status: closed (2026-12-12).** Rollout was (1) security on with a temporary `anon_transition` role (anonymous kept today's rights),
(2) every client moved to its own login, (3) anonymous closed. Anonymous callers are denied everything: **403** on the live cluster, **401** on a
fresh install (see below). Rollback of step 3 = `PUT /_plugins/_security/api/roles/anon_transition` + its role mapping from the JSON saved in
`~/karaoke-backups/anon_transition-rollback-*.json`.

**Why 403 live but 401 on a fresh install.** The security index is created from the files only on the first start. Switching
`anonymous_auth_enabled` off in a running cluster needs `securityadmin.sh`, which in 3.x talks to the REST port **over TLS**, and our HTTP side is
plain until TLS terminates at the gateway/ingress, so it cannot connect (`Unrecognized SSL message, plaintext connection?`). Removing the
anonymous *role* needs no TLS, works through the REST API and is equally closed: the anonymous user has no permissions at all. The templates in
git say `anonymous_auth_enabled: false`, so a rebuilt cluster is 401; the live one keeps the flag on with no role (403). `scripts/os_auth_check.py
--anonymous no` accepts either. Align them the next time the cluster is rebuilt, or once HTTP TLS exists.
**Changing a role on a live cluster:** edit it in `externalsecret-opensearch.yaml` (so a fresh install matches) and push it to the running cluster
with the security REST API as `admin` (`PUT /_plugins/_security/api/roles/<role>`; roles are updatable because `all_access` may use the
REST API). Only `config.yml` needs `securityadmin.sh` (see above). Example: the `backup` role needed the read-only metadata
actions (`indices:admin/mappings/get`, `.../aliases/get`) and the scroll actions before `os_dump` could run, which only a run against the real
cluster showed.
Prove any phase against any URL: `python3 scripts/os_auth_check.py --url <url> --anonymous yes|no` (reads the logins from OpenBao,
writes only to its own throw-away `*-authcheck` indices, never to a karaoke index).

**Who logs in how (phase 2).**
- Host services (relay, ctrl-api, dashboard API, ...): `OPENSEARCH_USER`/`OPENSEARCH_PASSWORD` (`karaoke_app`) are rendered into
  `$XDG_RUNTIME_DIR/karaoke/secrets.env` by `scripts/bao_env.py`; the URL stays plain (`10-endpoints.conf`), so no password sits in a URL or in `ps`.
- The in-cluster API pod: Secret `opensearch-credentials` (ExternalSecret, `karaoke_app`). The argo-events sensor: Secret `opensearch-sensor`
  (`sensor`) via the trigger's `basicAuth`.
- Backups/ops scripts: the read-everything `backup` login goes to its **own** tmpfs file `$XDG_RUNTIME_DIR/karaoke/backup.env`
  (`OS_USER`/`OS_PASSWORD`) that no service loads, so a service never holds a credential that can read the A2A logs.
- Backup/ops scripts (phase 2b): `kind_bg/backup.sh` sources `backup.env` itself; `os_dump`, `verify`, `vector_backup`, `bench_artist_retrieval`,
  `backfill_clap_vectors`, `repair_dashboards` and the health check send the login through `karaoke.osclient.auth()` /
  `auth_header()` (an explicit `OS_USER`/`OS_PASSWORD` wins over the service login). `kind_bg/switch.sh` uses one role per step:
  dump + verify = `backup` (read-only), the load into the new cluster = `karaoke_app` (`as_app`), and only the Dashboards alias
  repair = `admin` (`as_admin`, password fetched by `scripts/os_login.py` at run time; admin is in no env file). A `--dry-run`
  never prints a password. A wrong or missing login makes the dump fail loudly (HTTP 401) once anonymous access is closed.
- The fleet (agent-fleet): `/etc/agent-fleet/opensearch-a2a_writer.env` (root, 600, only that role's login), written by `scripts/fleet-os-creds`.

Choices and known limits, so nothing is a surprise:
- **Plain HTTP with basic auth** for now: port-forwards and NodePorts stay as they are. **TODO: terminate TLS at the gateway or ingress**
  (the same follow-up as TLS on the OpenBao listener); until then the passwords cross the docker bridge in clear text.
- Transport (node-to-node) TLS is on with our own CA, which the security plugin requires even for one node. The transport NodePort
  `30570` therefore needs a client certificate; it should still be closed.
- Dashboards: multitenancy is off (one global tenant) so the existing saved objects stay where they are.
- `a2a_writer` may put index templates (the ship tool installs `a2a-fleet`); a template can name any index pattern, so this is a
  wider right than it looks. Install the template once with `admin` and drop the permission if that matters.
- The store now lets any ExternalSecret in `default` read `kv-work/karaoke/*`; keep that namespace for OpenSearch/Dashboards only.

## TLS for the browser-facing services

Plan: **nginx on the host terminates TLS** for the web UIs and proxies to the plain NodePorts. The NodePorts, in-cluster traffic and the
blue/green logic do not change, and there is one certificate and a small set of names no matter which colour is live (no gateway to set up twice).
Names are under `.internal` (never `.local`: that is mDNS, and avahi runs on this host): `karaoke.internal` (dashboard),
`tv.karaoke.internal`, `mood.karaoke.internal`, `graph.karaoke.internal`, `webui.karaoke.internal`, `flower.karaoke.internal`,
`dash.karaoke.internal` (Dashboards), `os.karaoke.internal` (OpenSearch API), `mq.karaoke.internal` (RabbitMQ management), and the legacy
`app.karaoke.internal` path host. First scope: listen on **127.0.0.1 only**.

**Step 1 (done): the internal CA, in the local OpenBao.** `scripts/pki_setup.py setup` (idempotent) mounts `pki/`, generates one root CA
`karaoke internal CA` **inside OpenBao** (the key is not exportable), and creates:
- role `karaoke-internal`: only names under the three internal roots (`karaoke.internal`, `meemoo-fleet.internal`, `violetina-fleet.internal`), including bare apexes, EC P-256, **server** certificates only, 90 days;
- policy `pki-issue-karaoke`: may issue from that one role and nothing else (no reading secrets, no new root, cannot widen the role);
- AppRole `nginx-tls` for the renewal job; its credentials are in `/etc/karaoke-tls/` (root:root, directory 700, files 600).

`scripts/pki_setup.py check` proves it with the AppRole itself: it issues a certificate for the fifteen names (the ten karaoke names plus the meemoo/violetina components), verifies the chain against the CA,
and shows that the negative cases are denied (a name outside the internal roots, a `kv-work` read, a new root, listing mounts, widening the role).
The CA certificate is public: `curl http://127.0.0.1:8200/v1/pki/ca/pem`. Rollback of the whole step: `bao secrets disable pki`, delete policy
`pki-issue-karaoke` and AppRole `nginx-tls`, remove `/etc/karaoke-tls`.

**Step 2 (done 2026-12-12; split into one vhost per app 2026-12-14): nginx on the host, 127.0.0.1 only.** Installed by the system agent as a proposal that the operator approved
(`vsys-approve`; the agent cannot run `emerge` itself). Files in git, installed by hand:
- `deploy/nginx/nginx.conf` -> `/etc/nginx/nginx.conf` (Gentoo default kept as `nginx.conf.gentoo-default`). Seventeen server blocks (the ten existing, five new HTTPS hub blocks, and two loopback-only hub pages), every
  `listen` is `127.0.0.1`, http on :80 only redirects. The six app vhosts are root (`karaoke.internal`, `tv`, `mood`, `graph`,
  `webui`, `flower`); the legacy `app` path host and the `dash|os|mq` blocks stay; the five fleet hub blocks are meemoo-fleet (static hub), flight-control (public dashboard/docs behind basic auth), wiki (docs behind basic auth), smith (personal agent behind basic auth) and violetina-fleet (static hub), plus two loopback-only hub pages on 8911/8912. Upstreams are `os|dash|mq.active.karaoke.internal:<NodePort>`
  through `resolver 127.0.0.1` + `set $up ...; proxy_pass $up;`, so the colour is looked up per request and a blue/green flip needs no reload.
- `deploy/dnsmasq/karaoke-tls.conf` is the karaoke copy; the live `/etc/dnsmasq.d/karaoke-tls.conf` is generated by OpenTofu from `agent-fleet/tofu/host/templates/dnsmasq/karaoke-tls.conf.tftpl` (`make tofu-plan-host`, then a targeted apply plus `terraform_data.dnsmasq_restart`). Every browser name -> 127.0.0.1, except `obot.karaoke.internal` -> 172.30.0.12 (see `howto-obot.md`).
  Do **not** add a wildcard `address=/karaoke.internal/...`: it would also swallow `*.active.karaoke.internal` and break the blue/green
  upstreams.
- `scripts/tls_renew.py` -> `/usr/local/lib/karaoke-tls/`, run daily by `karaoke-tls-renew.timer` (`deploy/nginx/*.service|timer` ->
  `/etc/systemd/system/`): AppRole login, issue, atomic write to `/etc/nginx/tls/` (key 600), `nginx -t`, reload. Renews at < 30 days left;
  `--force` issues now. A failed issue leaves the old certificate in place. `NAMES` carries all fifteen names, so adding a vhost is one
  `server_name` + one dnsmasq line + one entry here, and the next renew (or `--force`) updates the certificate.
- The CA is trusted system-wide the Gentoo way ([wiki: Certificates](https://wiki.gentoo.org/wiki/Certificates)): a `.crt` file in
  `/usr/local/share/ca-certificates/` (create the dir; no entry in `ca-certificates.conf` needed) + `update-ca-certificates`, which links it into
  `/etc/ssl/certs` and the bundle. curl, python and openssl verify without `-k`.
  **Firefox has its own store**: Settings > Privacy & Security > Certificates > View Certificates > Authorities > Import the file from
  `curl http://127.0.0.1:8200/v1/pki/ca/pem`.
- URLs: the canonical dashboard is **https://karaoke.internal/** (root; `/api` is same-origin, so the BFF URLs in the app do not change).
  TV is **https://tv.karaoke.internal/**, mood **https://mood.karaoke.internal/**, graph **https://graph.karaoke.internal/**,
  the web TUI **https://webui.karaoke.internal/**, Flower **https://flower.karaoke.internal/**; RabbitMQ and Dashboards/OpenSearch stay on
  `https://mq.karaoke.internal/`, `https://dash.karaoke.internal/`, `https://os.karaoke.internal/`. Each app is at `/` and its own
  `/api`, `/tv`, `/mood`, `/graph` URLs keep working. The legacy host `https://app.karaoke.internal/` still serves `/karaoke/`,
  `/search/`, `/docs-*` and `/api`; keep it only for old bookmarks/docs. The certificate carries all fifteen names; `tls_renew.py`
  re-issues by itself when a name is added to `NAMES`. The plain NodePorts are unchanged.
- Rollback: `systemctl disable --now nginx karaoke-tls-renew.timer`, remove `/etc/dnsmasq.d/karaoke-tls.conf` (restart dnsmasq), restore
  `nginx.conf.gentoo-default`, delete the CA file and run `update-ca-certificates --fresh`.

**Not done:** a colour flip was not actually performed (only the per-request resolution is designed in); Dashboards
`opensearch_security.cookie.secure` stays false until everyone uses the https name; listening on the LAN address needs a deliberate
change + a narrow UFW rule; Postgres/AMQP stay plain (not HTTP).

`https://app.karaoke.internal/flight-control/` serves **agent-flight-control** (separate repo `violetina/agent-flight-control`, user unit
`agent-flight-control.service`, loopback :8910): a live, read-only view of the generated fleet hubs (`agent-fleet`, `operator-todo`,
`plans-overview`, `agent-activity`, `day-reflector`) read from `/srv/wiki/meemoo/hubs/` on every request, so they no longer depend on a static
wiki rebuild. Same login as `/docs-violetina/` (nginx basic auth; the app itself has none, so do not bind it beyond loopback).

`https://app.karaoke.internal/vault` redirects (302) to the OpenBao UI at `http://127.0.0.1:8200/ui/`: a redirect on purpose (the UI uses absolute
`/ui` and `/v1` paths) and loopback-only, so it works from this host only; OpenBao's own listener has no TLS yet and is not proxied.

**Docs sites (static Quartz builds, same host).** One Quartz project folder per site (`~/wiki-sites/<site>/`, engine and `node_modules` shared
from `~/wiki-web`), each with its OWN `quartz.config.yaml` in git under `deploy/docs-sites/<site>/` (no more swapping a `.bak` over one config).
`scripts/docs_sites.sh [karaoke|violetina|all]` builds and publishes to `/srv/docs/docs-<site>/` (directory names equal the URL prefixes).
- `https://app.karaoke.internal/docs-karaoke/`: karaoke project docs (`~/wiki-web/content`, filled by `make wiki-build`). Open.
- `https://app.karaoke.internal/docs-violetina/`: the personal wiki (`~/wiki`). **Basic auth**: login in OpenBao
  `kv-work/karaoke/docs-violetina`, rendered as an apr1 hash into `/etc/nginx/htpasswd-docs-violetina` (root:nginx 640) by
  `scripts/docs_auth.py setup|render|show`. Quartz itself has no auth (it is a static site generator). Rotate: change the value in OpenBao, `render`.
- `~/wiki` mixes three domains by symlink: its own (AI/ML and audio research), `fleet-wiki` -> `/srv/wiki/meemoo` (work fleet KB) and
  `outbox` -> `/srv/agent-outbox` (raw agent output). The violetina site ignores the last two in its config. Links from the six hub pages
  into `outbox/...` therefore 404 on this site (10 found by the crawl); fixing that means separating the sources, not un-ignoring them.
- Open: the old live-preview `quartz build --serve ... --port 8080` (`wiki-web.service`) still listens on `*:8080` without auth, serving
  `~/wiki` including the fleet wiki and outbox. It is meant to be stopped once these sites are accepted.
- Gotcha fixed here: a helper that wrote a file into `/etc/nginx` also ran `install -d -m 700` on the parent and made `/etc/nginx` private,
  so the workers could not read the password file (500 on every login attempt). Writing a file must never change an existing directory's mode.

Known limit: a terminating proxy does not enable `securityadmin.sh` (it needs TLS on the OpenSearch node itself plus a client certificate), so
the live "403 instead of 401" note under OpenSearch auth stays as documented.

## Next step (planned, not started): try the OpenBao Agent Injector

The goal is to try the **Agent Injector** (the sidecar that renders secrets into a pod from annotations) next to, or instead of,
External Secrets for putting secrets into pods. Why it is worth trying: the secret stays a file in a tmpfs volume of the pod
(`/vault/secrets/...`) and never becomes a Kubernetes `Secret` object in etcd; the app can be given a rendered env file; short-lived
tokens per pod. What it needs, so nothing is a surprise:
- The injector (mutating webhook + chart) installed in `kind-karaoke-green`, pinned and synced by Argo like the other apps.
- Kubernetes auth on the local OpenBao, replacing AppRole for pods: OpenBao (on the host) must call the kind API server for
  TokenReview (`172.30.0.12:6443`) with a reviewer service account and the cluster CA; a role per service account bound to a
  policy that reads only that service's `kv-work/karaoke/<name>`. The pod side already works: pods reach OpenBao on
  `172.30.0.1:8200` (second listener plus the UFW rule above).
- Each app reads a file (or sources it) instead of an env var from a Secret; a sidecar per pod costs memory.
- Keep `vault-backend` / `ExternalSecret` where the platform clusters use them (portability with AKS); try the injector on one
  consumer first, for example the API pod's Postgres URL, and compare the two before deciding.

## 6. Verification & Health Commands

Use these commands to verify that every layer of the platform is operating correctly:

### Host Services & Systemd

```bash
# Check status of all karaoke user units
systemctl --user status 'karaoke*'

# View recent unified logs across all platform units
journalctl --user -u 'karaoke-*' --since '10 min ago' --no-pager

# Run the platform health probe
make health
```

### Celery & Flower Monitoring

```bash
# Check if Celery worker is receiving tasks
celery -A karaoke.celery_app:app inspect active

# Check registered Celery tasks
celery -A karaoke.celery_app:app inspect registered

# Check Flower web dashboard
curl -fsS http://localhost:5555/api/workers
```

### OpenSearch Dashboards

```bash
# Check Dashboards health via the host port-forward
curl -fsS http://localhost:5601/api/status

# Re-import saved objects (index patterns, searches, visualizations, dashboards)
make dashboards-import

# Rollback / undeploy OpenSearch Dashboards
make dashboards-uninstall
```

### Argo Events in Kubernetes

```bash
# Verify EventBus, EventSource, and Sensor pods are Running
kubectl --context kind-karaoke -n argo-events get pods,eventsource,sensor

# Inspect recent event-triggered Jobs
kubectl --context kind-karaoke -n argo-events get jobs

# View the log output from the latest triggered event Job
kubectl --context kind-karaoke -n argo-events logs -l events.argoproj.io/sensor-name=celery-postprocess-sensor --tail=50
```

### Synthetic Event Smoke Test

Publish a synthetic task completion event without enqueueing heavy audio work:

```bash
kubectl --context kind-karaoke -n karaoke exec deploy/rabbitmq -- \
  rabbitmqadmin publish exchange=celeryev routing_key=task.succeeded \
  payload='{"name":"karaoke.tasks.event_smoke","uuid":"test-manual-event","state":"SUCCESS"}'

# Verify that the Argo Sensor picked up the event and spawned a Job
kubectl --context kind-karaoke -n argo-events get jobs --sort-by=.metadata.creationTimestamp | tail -n 3
```
