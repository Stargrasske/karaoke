# Makefile targets
Generated from make help
```text
admin                        Run the backend operations & worker management TUI
analyze                      Detect + store key/BPM for a file (FILE=... ARTIST=... TITLE=...)
api                          Launch the FastAPI library backend (read-only: tracks, lyrics, stats)
artist-index                 Rebuild the karaoke-artists OpenSearch index from Postgres (Q="..." searches it instead)
artists                      Resolve artists to MusicBrainz, fetch Wikidata, rewrite their genres, rebuild the artist index
audio-check                  Report whether audio analysis is available (and from where)
auth-spotify                 Sign in to Spotify in the playback Chrome profile (persists for the kiosk window)
auth-status                  Report Spotify token validity and playback-window state
auth-youtube                 Sign in to YouTube / YT Music (Premium) in the playback Chrome profile
batch-enrich-vectors         Batch enrich tracks with chords, CLAP vectors, feeling & AV sync: [LIMIT=N] [WORKERS=N] [SYNC_AV=1] [ONLY_DISK=1]
batch-sync-av                Batch synchronize audio vs video lyrics & calculate offsets: [LIMIT=N] [WORKERS=N] [FORCE=1] [TRACK_ID=N] [FORCE_WAVEFORM=1]
bench-dj                     Benchmark the dashboard AI DJ per Ollama model: speed, facts vs DB, CPU/GPU load (MODELS="a b", TRACK=74)
bench-dj-smart               Benchmark the AI DJ on one analysed song per smart playlist (MODELS="a b", ONLY='^Genre', MAX=12 for a quick screen)
browse                       Launch the interactive song browser TUI
browse-log                   Follow TUI/open debug logs
celery-flower                Run the Celery/Flower dashboard on http://127.0.0.1:5555
celery-sync-worker           Run the Celery Whisper lyric-sync worker (queue karaoke-sync)
celery-worker                Run the Celery post-processing worker (CLAP/audio sync workflow tasks)
clean                        Remove build artifacts
clean-tools                  Remove cached helper tools
ctrl-api                     Launch the host-side control API (playback; needs a desktop session)
dashboard                    Launch the Unified Karaoke Stage & AI DJ Webapp (:8900)
dashboard-build              Build the Vue 3 dashboard frontend bundle
dashboards-forward           Expose in-cluster OpenSearch Dashboards on http://localhost:5601
dashboards-import            Regenerate and import OpenSearch Dashboards saved objects (index patterns, visualizations, dashboards)
dashboards-install           Deploy OpenSearch Dashboards 3.8.0 into kind-karaoke and import saved objects
dashboards-uninstall         Remove OpenSearch Dashboards Helm release and stop the port-forward unit
db-cleanup                   Run track deduplication (fuzzy title + duration guard), orphan source auto-fill, and cache healing
db-cleanup-dry-run           Preview duplicate-track merges without writing anything
deps-make2graph              Fetch and build makefile2graph locally
desktop-install              Install the "Karaoke Dashboard" app launcher (Chrome --app window for :8900)
desktop-uninstall            Remove the "Karaoke Dashboard" app launcher
dj                           Open the interactive Karaoke AI DJ Chat booth in terminal
docs                         [deprecated since 1.11.0] Build MkDocs site — use `make wiki`
docs-audit                   Audit documentation for drift (modules, unlinked docs, targets)
docs-confluence-prep         Generate Confluence-friendly docs tree
docs-confluence-publish      Build Confluence export site
docs-live                    [deprecated since 1.11.0] Serve MkDocs locally — use `make wiki`
docs-sync                    Auto-sync documentation (API modules and Makefile targets)
docs-write                   Regenerate generated docs
eso-bootstrap                Create Secret external-secrets/vault-approle-eso (AppRole for the ClusterSecretStore) from ~/.config/karaoke/eso-*-id
flatten-counts               Flatten play counts for dev/training: drop fixture/repeat plays, cap at CAP (default 1; DRY=1 previews)
folder-scan                  Scan a music folder: fingerprint, classify, resolve YT/Spotify, ingest (DIR=... LIMIT=... DRY_RUN=1)
format                       Run formatters
health                       Run the karaoke platform health check (services, ports, cluster, DB)
healthz                      Verify systemd karaoke services and K3s apps are healthy
help                         Show available targets
index-youtube-cache          Add cached YouTube downloads to PostgreSQL so they show in browse
install                      Install dependencies and the karaoke package
install-audio                Install the isolated key/tempo analysis stack (essentia, librosa) into $(AUDIO_VENV)
install-confluence           Install optional Confluence publishing dependencies
k8s-build                    Build the library API container image
k8s-deploy                   Deploy the library API to the kind cluster
k8s-load                     Load the image into the kind cluster
k8s-logs                     Follow library API pod logs
k8s-port-forward             Expose the library API on http://localhost:8080
k8s-seed-db                  [deprecated since 1.11.0] Legacy SQLite snapshot copy (obsolete for the PostgreSQL API; do not use)
k8s-status                   Show deployed karaoke resources
k8s-undeploy                 Remove the karaoke API from the cluster (keeps the PVC)
kind-backup                  Full backup of a cluster (CTX=kind-karaoke-green; default = COLOR)
kind-create                  Create a kind cluster for COLOR (green|blue)
kind-deploy                  Render+apply the COLOR overlay (server-side) to its cluster
kind-rollback                Roll back to the previous colour
kind-status                  Show pods across all namespaces for COLOR
kind-switch                  Flip active colour (TO=green|blue)
kustomize-check              Render both blue/green overlays (catches kustomize/helm errors)
lint                         Run lint checks
mcp                          Launch the Karaoke AI DJ MCP Server (SSE on :8888 for Obot / Claude)
mic-test                     Live mic VU meter to confirm capture level (SECS=4)
mpris                        Run the Karaoke MPRIS D-Bus Controller service daemon
mq-port-forward              Expose the in-cluster RabbitMQ AMQP on localhost:5672 (management on 15672)
postprocess-enqueue-all      Enqueue every track missing key/BPM or word-timing for post-processing
postprocess-worker           Run the host-side post-processing worker (analysis + word-timing)
radio-playlist               Push radio-discovered songs to the 'Karaoke: Radio Discoveries' YTMusic playlist
radio-playlist-ingest        Download + full pipeline (CLAP/chords) for the Radio Discoveries playlist [FORCE_HARMONY=1]
recording-analyse            Decompile a recording into the DB (ID=...)
recording-show               Show a recording's derived track list (ID=...)
recordings                   List record-mode sessions
sample                       Detect key/BPM by recording what is playing (SECS=45 ARTIST=... TITLE=...)
smart-playlists              Rebuild and upload the Genre:/Smart:/Decade: playlists to YouTube Music (DRY=1 previews, LOCAL=1 skips upload, ONLY="...")
stats                        Show play + radio-discovery stats from the local cache
systemd-down                 Stop all karaoke services
systemd-install              Install/refresh the karaoke systemd --user units (symlinks to deploy/systemd)
systemd-status               Show status of all karaoke units + last health check
systemd-uninstall            Stop and remove the karaoke systemd --user units
systemd-up                   Start all karaoke services via the target
test                         Run tests
test-audio                   Verify the audio + identify + lyrics stack (mic, songrec, LRCLIB)
tui                          Launch the clean karaoke control-surface TUI prototype
upgrade-timings              [deprecated since 1.11.0] Backfill word-level timing on legacy cached lyrics via YouTube captions
upgrade-timings-dry-run      [deprecated since 1.11.0] Preview legacy line-only tracks that could gain word timing
vector-index                 Rebuild OpenSearch vector indexes from PostgreSQL (set LINES=1 for line docs)
vector-index-dry-run         Preview PostgreSQL -> OpenSearch vector indexing without writing
vector-status                Show OpenSearch vector index status and rebuild progress
venv                         Create virtual environment
view_makeflow                Open generated SVG locally
web                          Serve the TUI in a web browser using textual-serve
webtui                       Alias for make web
wiki                         Port docs/ into the Quartz wiki and serve it
wiki-api                     Regenerate only the API reference (docstrings) into the wiki
wiki-build                   Port docs/ into the Quartz wiki and build (no serve)
yt-playlist-ingest           Download & ingest a YT Music playlist: PLAYLIST=PLxxx [DRY_RUN=1] [SKIP_CACHED=1] [NO_VECTORS=1] [FORCE_HARMONY=1] [LIMIT=N]
ytmusic-sync                 Perform bi-directional playlist sync with YouTube Music
```
