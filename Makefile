SHELL := /bin/bash

VENV ?= .venv
PYTHON := PYTHONPATH=src $(VENV)/bin/python
MKDOCS := $(VENV)/bin/mkdocs
# mkdocs defaults to :8000, which karaoke-api already listens on (systemd --user),
# so serving the docs there fails to bind. Default to 127.0.0.1:8085 (free port).
DOCS_ADDR ?= 127.0.0.1:8085
# Quartz wiki (new docs path; replaces MkDocs). Doc source stays in docs/;
# `make wiki` ports it into the Quartz site and builds. The site is a separate
# git repo at $(WIKI_WEB); override to point elsewhere.
WIKI_WEB ?= $(HOME)/wiki-web
AUDIO_VENV ?= .venv-audio
AUDIO_PY := $(AUDIO_VENV)/bin/python

# Dedicated Chrome profile for the playback window. Kept separate from the
# everyday browser so its logins (Spotify, YouTube Premium) persist unattended,
# and shared by `tui` and the `auth-*` targets so signing in once is enough.
KIOSK_PROFILE ?= $(HOME)/.config/google-chrome-kiosk
CHROME ?= google-chrome

TOOLS_DIR := .tools/bin
CACHE_DIR := .cache
MAKE2GRAPH_DIR := $(CACHE_DIR)/makefile2graph
MAKE2GRAPH_BIN := $(TOOLS_DIR)/make2graph
MAKE2GRAPH_REPO := https://github.com/lindenb/makefile2graph.git
MAKE2GRAPH_REF ?= master

# Deployment (kind cluster)
IMAGE ?= karaoke-api:dev
KIND_CLUSTER ?= karaoke
KUBE_CONTEXT ?= kind-karaoke
K8S_NAMESPACE ?= karaoke

.DEFAULT_GOAL := help

.PHONY: help venv install install-confluence docs docs-live docs-write docs-audit docs-sync docs-confluence-prep \
        docs-confluence-publish wiki wiki-build wiki-api deps-make2graph view_makeflow lint format \
        test test-audio mic-test stats clean clean-tools browse tui browse-log \
        install-audio analyze api ctrl-api mcp dj dashboard dashboard-build desktop-install desktop-uninstall mpris ytmusic-sync \
        k8s-build k8s-load k8s-deploy k8s-seed-db k8s-status k8s-logs k8s-undeploy \
        kustomize-check kind-backup kind-create kind-deploy kind-status kind-switch kind-rollback \
        upgrade-timings upgrade-timings-dry-run \
        index-youtube-cache db-cleanup db-cleanup-dry-run flatten-counts vector-index vector-index-dry-run vector-status folder-scan \
        mq-port-forward postprocess-worker celery-worker celery-sync-worker celery-flower postprocess-enqueue-all \
        systemd-install eso-bootstrap systemd-uninstall systemd-up systemd-down systemd-status health \
        auth-spotify auth-youtube auth-status sample audio-check \
        recordings recording-show recording-analyse batch-enrich-vectors batch-sync-av \
        artists artist-index

help: ## Show available targets
	@grep -E '^[a-zA-Z0-9_.-]+:.*?## ' $(MAKEFILE_LIST) | sort | \
	awk 'BEGIN {FS = ":.*?## "}; {printf "%-28s %s\n", $$1, $$2}'

venv: ## Create virtual environment
	python3 -m venv $(VENV)

install: venv ## Install dependencies and the karaoke package
	$(PYTHON) -m pip install --upgrade pip
	$(PYTHON) -m pip install -r requirements.txt
	$(PYTHON) -m pip install -e ".[dev]"

install-confluence: install ## Install optional Confluence publishing dependencies
	$(PYTHON) -m pip install -r requirements-confluence.txt

install-audio: ## Install the isolated key/tempo analysis stack (essentia, librosa) into $(AUDIO_VENV)
	python3 -m venv $(AUDIO_VENV)
	$(AUDIO_PY) -m pip install --upgrade pip
	$(AUDIO_PY) -m pip install -r requirements-audio.txt
	@echo "[ok] audio stack ready in $(AUDIO_VENV) — set KARAOKE_AUDIO_PYTHON=$(PWD)/$(AUDIO_PY)"

deps-make2graph: ## Fetch and build makefile2graph locally
	@mkdir -p "$(TOOLS_DIR)" "$(CACHE_DIR)"
	@if [ ! -d "$(MAKE2GRAPH_DIR)/.git" ]; then \
		git clone "$(MAKE2GRAPH_REPO)" "$(MAKE2GRAPH_DIR)"; \
	fi
	@git -C "$(MAKE2GRAPH_DIR)" fetch --tags --force origin
	@git -C "$(MAKE2GRAPH_DIR)" checkout "$(MAKE2GRAPH_REF)"
	@$(MAKE) -C "$(MAKE2GRAPH_DIR)"
	@cp "$(MAKE2GRAPH_DIR)/make2graph" "$(MAKE2GRAPH_BIN)"
	@chmod +x "$(MAKE2GRAPH_BIN)"
	@echo "[ok] make2graph ready at $(MAKE2GRAPH_BIN)"

docs: ## [deprecated since 1.11.0] Build MkDocs site — use `make wiki`
	$(MKDOCS) build

docs-live: ## [deprecated since 1.11.0] Serve MkDocs locally — use `make wiki`
	$(MKDOCS) serve --dev-addr $(DOCS_ADDR)

wiki: docs-write docs-sync ## Port docs/ into the Quartz wiki and serve it
	$(PYTHON) scripts/build_docs.py
	cd $(WIKI_WEB) && npx quartz build --serve

wiki-build: docs-write docs-sync ## Port docs/ into the Quartz wiki and build (no serve)
	$(PYTHON) scripts/build_docs.py
	cd $(WIKI_WEB) && npx quartz build

wiki-api: docs-sync ## Regenerate only the API reference (docstrings) into the wiki
	$(PYTHON) scripts/build_docs.py --api-only

docs-audit: ## Audit documentation for drift (modules, unlinked docs, targets)
	$(PYTHON) scripts/doc_sync.py --check

docs-sync: ## Auto-sync documentation (API modules and Makefile targets)
	$(PYTHON) scripts/doc_sync.py --fix

docs-write: deps-make2graph ## Regenerate generated docs
	@mkdir -p docs/generated docs/assets || true
	$(PYTHON) scripts/doc_sync.py --fix >/dev/null   # docs/makefile-targets.md: one locale-independent generator
	@LC_ALL=C $(MAKE) -Bnd | "$(MAKE2GRAPH_BIN)" --format M > docs/generated/makeflow.mmd
	@LC_ALL=C $(MAKE) -Bnd | "$(MAKE2GRAPH_BIN)" --format d > docs/generated/makeflow.dot

	@if command -v dot >/dev/null 2>&1; then \
		dot -Tsvg docs/generated/makeflow.dot > docs/assets/makeflow.svg; \
		echo "[ok] wrote docs/assets/makeflow.svg"; \
	else \
		echo "[warn] graphviz 'dot' not found; skipping SVG render"; \
	fi

docs-confluence-prep: ## Generate Confluence-friendly docs tree
	$(PYTHON) tools/snippet_expander.py

docs-confluence-publish: docs-confluence-prep ## Build Confluence export site
	$(MKDOCS) build -f mkdocs-confluence.yml

view_makeflow: ## Open generated SVG locally
	xdg-open docs/assets/makeflow.svg

lint: ## Run lint checks
	$(PYTHON) -m compileall -q src tests

format: ## Run formatters
	@echo "Add ruff format / prettier here"

test: ## Run tests
	$(PYTHON) -m pytest -v

test-audio: ## Verify the audio + identify + lyrics stack (mic, songrec, LRCLIB)
	scripts/soundcheck.sh

mic-test: ## Live mic VU meter to confirm capture level (SECS=4)
	scripts/soundcheck.sh --meter $(or $(SECS),4)

stats: ## Show play + radio-discovery stats from the local cache
	$(PYTHON) -c "import sys; from karaoke.cli import stats_main; sys.argv=['karaoke-stats']; raise SystemExit(stats_main())"

clean-tools: ## Remove cached helper tools
	rm -rf "$(TOOLS_DIR)" "$(CACHE_DIR)"

clean: ## Remove build artifacts
	rm -rf site docs_confluence build dist
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type d -name '*.egg-info' -prune -exec rm -rf {} +
	
browse: ## Launch the interactive song browser TUI
	$(PYTHON) -m karaoke.browse

tui: ## Launch the clean karaoke control-surface TUI prototype
	$(PYTHON) -m karaoke.tui

sample: ## Detect key/BPM by recording what is playing (SECS=45 ARTIST=... TITLE=...)
	$(PYTHON) -m karaoke.sample_audio --seconds $${SECS:-45} \
		$${ARTIST:+--artist "$(ARTIST)"} $${TITLE:+--title "$(TITLE)"}

recordings: ## List record-mode sessions
	$(PYTHON) -m karaoke.recording_worker --list

recording-show: ## Show a recording's derived track list (ID=...)
	$(PYTHON) -m karaoke.recording_worker --show $(ID)

# Runs in the main venv, not $(AUDIO_VENV). This writes to Postgres, and the
# audio venv is a DSP-only sidecar with no psycopg -- routing a database entry
# point through it failed at import with "No module named 'psycopg'".
# analyze_audio already delegates to the audio venv by itself when the calling
# interpreter lacks essentia, so nothing is lost by calling this normally.
recording-analyse: ## Decompile a recording into the DB (ID=...)
	$(PYTHON) -m karaoke.recording_worker --analyse $(ID)

analyze: ## Detect + store key/BPM for a file (FILE=... ARTIST=... TITLE=...)
	$(PYTHON) -c "import sys; from karaoke.cli import analyze_main; sys.exit(analyze_main(['--file','$(FILE)','--artist','$(ARTIST)','--title','$(TITLE)']))"

auth-spotify: ## Sign in to Spotify in the playback Chrome profile (persists for the kiosk window)
	@$(MAKE) --no-print-directory _auth-window URL="https://accounts.spotify.com/login" WHAT=Spotify

auth-youtube: ## Sign in to YouTube / YT Music (Premium) in the playback Chrome profile
	@$(MAKE) --no-print-directory _auth-window URL="https://accounts.google.com/ServiceLogin?service=youtube" WHAT="YouTube (Premium)"

# Shared body. Chrome refuses to attach a second process to a profile already in
# use, so a running kiosk window has to be closed first -- say so plainly rather
# than killing it, which would drop whatever is playing.
_auth-window:
	@if ss -lnt | grep -q :9222; then \
		echo "The playback window is running (CDP :9222)."; \
		echo "Close it first, then re-run this target -- Chrome cannot open"; \
		echo "a second window against the same profile."; \
		exit 1; \
	fi
	@echo "Opening $(WHAT) sign-in in $(KIOSK_PROFILE)."
	@echo "Sign in by hand, then close the window; the session persists for 'make tui'."
	@$(CHROME) --user-data-dir=$(KIOSK_PROFILE) "$(URL)" >/dev/null 2>&1 &

audio-check: ## Report whether audio analysis is available (and from where)
	@$(PYTHON) -c "from karaoke import analyze; \
	  local = analyze.stack_available(); other = analyze.audio_python(); \
	  print('in-process DSP stack :', 'yes' if local else 'no'); \
	  print('audio venv fallback  :', other or 'not found'); \
	  print('analysis available   :', 'yes' if (local or other) else \
	        'NO -- run: make install-audio')"

auth-status: ## Report Spotify token validity and playback-window state
	$(PYTHON) scripts/auth_status.py

browse-log: ## Follow TUI/open debug logs
	tail -f "$${XDG_DATA_HOME:-$$HOME/.local/share}/karaoke/logs/karaoke.log" "$${XDG_DATA_HOME:-$$HOME/.local/share}/karaoke/logs/xdg-open.stderr.log"

api: ## Launch the FastAPI library backend (read-only: tracks, lyrics, stats)
	$(PYTHON) -m karaoke.api

ctrl-api: ## Launch the host-side control API (playback; needs a desktop session)
	$(PYTHON) -m karaoke.ctrl_api

dev: ## Launch both APIs and the Angular dashboard
	$(PYTHON) scripts/dev.py
mcp: ## Launch the Karaoke AI DJ MCP Server (SSE on :8888 for Obot / Claude)
	$(PYTHON) -m karaoke.mcp_server --host 0.0.0.0 --port 8888

dj: ## Open the interactive Karaoke AI DJ Chat booth in terminal
	$(PYTHON) -m karaoke.dj_chat

bench-dj: ## Benchmark the dashboard AI DJ per Ollama model: speed, facts vs DB, CPU/GPU load (MODELS="a b", TRACK=74)
	$(PYTHON) scripts/bench_dj_models.py $(foreach m,$(MODELS),--model $(m)) $(if $(TRACK),--track-id $(TRACK))

bench-dj-smart: ## Benchmark the AI DJ on one analysed song per smart playlist (MODELS="a b", ONLY='^Genre', MAX=12 for a quick screen)
	$(PYTHON) scripts/bench_dj_models.py --smart-playlists $(ONLY) $(if $(MAX),--max-tracks $(MAX)) --label smart-playlists $(foreach m,$(MODELS),--model $(m))

dashboard: ## Launch the Unified Karaoke Stage & AI DJ Webapp (:8900)
	$(PYTHON) -m karaoke.dashboard_api

dashboard-build: ## Build the Vue 3 dashboard frontend bundle
	cd src/karaoke/webapp && npm run build

DESKTOP_APPS_DIR ?= $(HOME)/.local/share/applications
DESKTOP_ICON_DIR ?= $(HOME)/.local/share/icons/hicolor/scalable/apps

desktop-install: ## Install the "Karaoke Dashboard" app launcher (Chrome --app window for :8900)
	chmod +x $(CURDIR)/scripts/karaoke-dashboard-app.sh
	mkdir -p $(DESKTOP_APPS_DIR) $(DESKTOP_ICON_DIR)
	install -m644 deploy/desktop/karaoke-dashboard.svg $(DESKTOP_ICON_DIR)/karaoke-dashboard.svg
	sed 's|@LAUNCHER@|$(CURDIR)/scripts/karaoke-dashboard-app.sh|' deploy/desktop/karaoke-dashboard.desktop.in \
		> $(DESKTOP_APPS_DIR)/karaoke-dashboard.desktop
	-desktop-file-validate $(DESKTOP_APPS_DIR)/karaoke-dashboard.desktop
	-update-desktop-database -q $(DESKTOP_APPS_DIR)
	-gtk-update-icon-cache -q -t $(HOME)/.local/share/icons/hicolor

desktop-uninstall: ## Remove the "Karaoke Dashboard" app launcher
	rm -f $(DESKTOP_APPS_DIR)/karaoke-dashboard.desktop $(DESKTOP_ICON_DIR)/karaoke-dashboard.svg
	-update-desktop-database -q $(DESKTOP_APPS_DIR)

smart-playlists: ## Rebuild and upload the Genre:/Smart:/Decade: playlists to YouTube Music (DRY=1 previews, LOCAL=1 skips upload, ONLY="...")
	$(PYTHON) -m karaoke.smart_playlists $(if $(or $(DRY),$(LOCAL),$(filter 0,$(PUSH))),,--push) $(if $(DRY),--dry-run,) $(if $(ONLY),--only "$(ONLY)",)

artists: ## Resolve artists to MusicBrainz, fetch Wikidata, rewrite their genres, rebuild the artist index
	$(PYTHON) scripts/resolve_artists.py
	$(PYTHON) scripts/enrich_artists_wikidata.py
	$(PYTHON) scripts/resolve_artists.py --genres-only
	$(PYTHON) scripts/index_artists.py

artist-index: ## Rebuild the karaoke-artists OpenSearch index from Postgres (Q="..." searches it instead)
	$(PYTHON) scripts/index_artists.py $(if $(Q),--search "$(Q)",)

k8s-build: ## Build the library API container image
	# --network=host: the default docker bridge has no working DNS on this host,
	# so pip cannot resolve pypi.org during the build without it.
	docker build --network=host -t $(IMAGE) -f deploy/Dockerfile .

k8s-load: k8s-build ## Load the image into the kind cluster
	kind load docker-image $(IMAGE) --name $(KIND_CLUSTER)

k8s-deploy: k8s-load ## Deploy the library API to the kind cluster
	kubectl --context $(KUBE_CONTEXT) apply -k deploy/k8s
	kubectl --context $(KUBE_CONTEXT) -n $(K8S_NAMESPACE) rollout status deploy/karaoke-api --timeout=120s

k8s-seed-db: ## [deprecated since 1.11.0] Legacy SQLite snapshot copy (obsolete for the PostgreSQL API; do not use)
	./scripts/seed_db.sh

k8s-status: ## Show deployed karaoke resources
	kubectl --context $(KUBE_CONTEXT) -n $(K8S_NAMESPACE) get all,pvc

k8s-port-forward: ## Expose the library API on http://localhost:8080
	# The pre-existing kind cluster only maps the OpenSearch NodePort. Recreating
	# it to add a mapping would destroy the OpenSearch release, so forward instead.
	kubectl --context $(KUBE_CONTEXT) -n $(K8S_NAMESPACE) port-forward svc/karaoke-api 8080:8000

k8s-logs: ## Follow library API pod logs
	kubectl --context $(KUBE_CONTEXT) -n $(K8S_NAMESPACE) logs -f deploy/karaoke-api

k8s-undeploy: ## Remove the karaoke API from the cluster (keeps the PVC)
	kubectl --context $(KUBE_CONTEXT) delete -k deploy/k8s --ignore-not-found

# --- Blue/green kind upgrade (scripts/kind_bg) -------------------------------
# COLOR selects the cluster: legacy=karaoke (blue), new=karaoke-green.
COLOR ?= green
BG_CLUSTER = $(if $(filter legacy,$(COLOR)),karaoke,karaoke-$(COLOR))
BG_IP = 172.30.0.$(if $(filter blue legacy,$(COLOR)),11,12)
BG_CONTEXT = kind-$(BG_CLUSTER)

kustomize-check: ## Render both blue/green overlays (catches kustomize/helm errors)
	kubectl kustomize --enable-helm deploy/kustomize/overlays/blue  > /dev/null && echo "blue  overlay OK"
	kubectl kustomize --enable-helm deploy/kustomize/overlays/green > /dev/null && echo "green overlay OK"

kind-backup: ## Full backup of a cluster (CTX=kind-karaoke-green; default = COLOR)
	bash scripts/kind_bg/backup.sh $(or $(CTX),$(BG_CONTEXT))

kind-create: ## Create a kind cluster for COLOR (green|blue)
	@if grep -q 'disableDefaultCNI: true' deploy/kind/cluster-$(COLOR).yaml; then \
		bash scripts/kind_bg/create_cilium.sh deploy/kind/cluster-$(COLOR).yaml $(BG_IP); \
	else \
		kind create cluster --config deploy/kind/cluster-$(COLOR).yaml && \
		docker network connect --ip $(BG_IP) karaoke-net $(BG_CLUSTER)-control-plane; \
	fi
	kind load docker-image $(IMAGE) --name $(BG_CLUSTER)

kind-deploy: ## Render+apply the COLOR overlay (server-side) to its cluster
	kubectl kustomize --enable-helm deploy/kustomize/overlays/$(COLOR) | \
		kubectl --context $(BG_CONTEXT) apply --server-side --force-conflicts -f -

kind-status: ## Show pods across all namespaces for COLOR
	kubectl --context $(BG_CONTEXT) get pods -A

kind-switch: ## Flip active colour (TO=green|blue)
	bash scripts/kind_bg/switch.sh --to $(TO)

kind-rollback: ## Roll back to the previous colour
	bash scripts/kind_bg/rollback.sh $(if $(FAST),--fast,)

index-youtube-cache: ## Add cached YouTube downloads to PostgreSQL so they show in browse
	$(PYTHON) scripts/index_youtube_cache.py

yt-playlist-ingest: ## Download & ingest a YT Music playlist: PLAYLIST=PLxxx [DRY_RUN=1] [SKIP_CACHED=1] [NO_VECTORS=1] [FORCE_HARMONY=1] [LIMIT=N]
	$(PYTHON) scripts/yt_playlist_ingest.py $(PLAYLIST) \
	  $(if $(DRY_RUN),--dry-run,) \
	  $(if $(SKIP_CACHED),--skip-cached,) \
	  $(if $(NO_VECTORS),--no-vectors,) \
	  $(if $(FORCE_HARMONY),--force-harmony,) \
	  $(if $(LIMIT),--limit $(LIMIT),)

batch-enrich-vectors: ## Batch enrich tracks with chords, CLAP vectors, feeling & AV sync: [LIMIT=N] [WORKERS=N] [SYNC_AV=1] [ONLY_DISK=1]
	$(PYTHON) scripts/batch_enrich_chords_and_vectors.py \
	  $(if $(LIMIT),--limit $(LIMIT),) \
	  $(if $(WORKERS),--workers $(WORKERS),) \
	  $(if $(SYNC_AV),--sync-av,) \
	  $(if $(ONLY_DISK),--only-on-disk,)

batch-sync-av: ## Batch synchronize audio vs video lyrics & calculate offsets: [LIMIT=N] [WORKERS=N] [FORCE=1] [TRACK_ID=N] [FORCE_WAVEFORM=1]
	$(PYTHON) scripts/batch_sync_audio_video.py \
	  $(if $(LIMIT),--limit $(LIMIT),) \
	  $(if $(WORKERS),--workers $(WORKERS),) \
	  $(if $(FORCE),--force,) \
	  $(if $(FORCE_WAVEFORM),--force-waveform,) \
	  $(if $(TRACK_ID),--track-id $(TRACK_ID),)

RADIO_PLAYLIST_ID := PLA9C-EXX-pyg

radio-playlist: ## Push radio-discovered songs to the 'Karaoke: Radio Discoveries' YTMusic playlist
	$(PYTHON) - <<'EOF'
	from karaoke import localcache
	from karaoke.ytmusic_client import YTMusicClient
	from karaoke.ytmusic_playlist import build_or_sync_ytmusic_playlist, Candidate, extract_video_id
	conn = localcache.connect()
	rows = conn.execute("""
	    SELECT DISTINCT ON (lower(m.artist), lower(m.title)) m.artist, m.title, s.url
	    FROM recording_marks m
	    JOIN tracks t ON lower(t.artist)=lower(m.artist) AND lower(t.title)=lower(m.title)
	    JOIN sources s ON s.track_id = t.track_id AND s.url LIKE '%youtu%'
	    WHERE m.artist IS NOT NULL AND m.title IS NOT NULL AND m.artist != '' AND m.title != ''
	    ORDER BY lower(m.artist), lower(m.title)
	""").fetchall()
	conn.close()
	candidates = [Candidate(artist=r['artist'], title=r['title'], video_id=extract_video_id(r['url'] or ''), resolved_by='stored') for r in rows if extract_video_id(r['url'] or '')]
	result = build_or_sync_ytmusic_playlist(candidates=candidates, name="Karaoke: Radio Discoveries", description="Songs shazam-identified from radio / mic sessions.", client=YTMusicClient())
	print(f"✓ {result.name}  id={result.playlist_id}  added={result.added}  already={result.already_present}")
	EOF

radio-playlist-ingest: ## Download + full pipeline (CLAP/chords) for the Radio Discoveries playlist [FORCE_HARMONY=1]
	$(PYTHON) scripts/yt_playlist_ingest.py $(RADIO_PLAYLIST_ID) \
	  --skip-cached \
	  $(if $(FORCE_HARMONY),--force-harmony,)

folder-scan: ## Scan a music folder: fingerprint, classify, resolve YT/Spotify, ingest (DIR=... LIMIT=... DRY_RUN=1)
	$(PYTHON) -c "import sys; from karaoke.cli import folder_scan_main; args=['$(DIR)']+(['--limit','$(LIMIT)'] if '$(LIMIT)' else [])+(['--dry-run'] if '$(DRY_RUN)' else []); raise SystemExit(folder_scan_main(args))"

db-cleanup: ## Run track deduplication (fuzzy title + duration guard), orphan source auto-fill, and cache healing
	$(PYTHON) scripts/db_cleanup.py

db-cleanup-dry-run: ## Preview duplicate-track merges without writing anything
	$(PYTHON) scripts/db_cleanup.py --dry-run

flatten-counts: ## Flatten play counts for dev/training: drop fixture/repeat plays, cap at CAP (default 1; DRY=1 previews)
	$(PYTHON) scripts/flatten_play_counts.py --cap $(or $(CAP),1) $${DRY:+--dry-run}

mq-port-forward: ## Expose the in-cluster RabbitMQ AMQP on localhost:5672 (management on 15672)
	# The pre-existing kind cluster has no AMQP port mapping; forward instead of
	# recreating it (which would destroy the OpenSearch release).
	kubectl --context $(KUBE_CONTEXT) -n $(K8S_NAMESPACE) port-forward svc/rabbitmq 5672:5672 15672:15672

postprocess-worker: ## Run the host-side post-processing worker (analysis + word-timing)
	KARAOKE_ORCHESTRATOR=legacy $(PYTHON) -m karaoke.postprocess_worker

celery-worker: ## Run the Celery post-processing worker (CLAP/audio sync workflow tasks)
	KARAOKE_ORCHESTRATOR=celery PYTHONPATH=src $(VENV)/bin/celery \
		-A karaoke.celery_app:app worker -Q karaoke-postprocess-celery \
		--loglevel=$${LOGLEVEL:-INFO} --concurrency=$${CONCURRENCY:-4} \
		--events

celery-sync-worker: ## Run the Celery Whisper lyric-sync worker (queue karaoke-sync)
	KARAOKE_ORCHESTRATOR=celery PYTHONPATH=src OMP_NUM_THREADS=$${THREADS:-3} $(VENV)/bin/celery \
		-A karaoke.celery_app:app worker -Q karaoke-sync \
		--loglevel=$${LOGLEVEL:-INFO} --concurrency=$${CONCURRENCY:-2} \
		--hostname=sync@%h --events

celery-flower: ## Run the Celery/Flower dashboard on http://127.0.0.1:5555
	KARAOKE_ORCHESTRATOR=celery PYTHONPATH=src $(VENV)/bin/celery \
		-A karaoke.celery_app:app flower \
		--address=$${FLOWER_HOST:-127.0.0.1} --port=$${FLOWER_PORT:-5555}

postprocess-enqueue-all: ## Enqueue every track missing key/BPM or word-timing for post-processing
	$(PYTHON) scripts/enqueue_postprocess.py

upgrade-timings-dry-run: ## [deprecated since 1.11.0] Preview legacy line-only tracks that could gain word timing
	$(PYTHON) -m karaoke.upgrade_timings --dry-run

upgrade-timings: ## [deprecated since 1.11.0] Backfill word-level timing on legacy cached lyrics via YouTube captions
	$(PYTHON) -m karaoke.upgrade_timings

vector-index-dry-run: ## Preview PostgreSQL -> OpenSearch vector indexing without writing
	$(PYTHON) -m karaoke.vector_index --dry-run --no-embed --lines

health: ## Run the karaoke platform health check (services, ports, cluster, DB)
	$(PYTHON) scripts/healthcheck.py
healthz: ## Verify systemd karaoke services and K3s apps are healthy
	@echo "Running systemd service health check..."
	@systemctl --user is-active karaoke-webtui.service >/dev/null && \
	  systemctl --user is-active karaoke-mpris.service >/dev/null && \
	  systemctl --user is-active karaoke-queue.service >/dev/null || \
	  (echo "❌ One or more karaoke systemd services are not active" && exit 1)
	@echo "Running K3s apps health check..."
	@SCRIPT_DIR=$$(dirname $$0)/scripts && \
	  $$SCRIPT_DIR/health_check.sh

webtui: web ## Alias for make web

admin: ## Run the backend operations & worker management TUI
	$(PYTHON) -m karaoke.admin_tui

web: ## Serve the TUI in a web browser using textual-serve
	$(PYTHON) scripts/web_serve.py

mpris: ## Run the Karaoke MPRIS D-Bus Controller service daemon
	$(PYTHON) -m karaoke.mpris_service --daemon

ytmusic-sync: ## Perform bi-directional playlist sync with YouTube Music
	$(PYTHON) -m karaoke.ytmusic_playlist --sync --bidirectional

systemd-install: ## Install/refresh the karaoke systemd --user units (symlinks to deploy/systemd)
	mkdir -p $(HOME)/.config/systemd/user
	ln -sf $(CURDIR)/deploy/systemd/karaoke-api.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-os-snapshot.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-os-snapshot.timer $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-ctrl-api.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-mpris.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-mq-forward.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-dashboards-forward.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-celery-worker.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-celery-clap.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-celery-sync.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-celery-flower.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-kiosk.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-webtui.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-relay.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-mcp.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-dashboard.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-radio.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-queue-follow.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-moodpic.service $(HOME)/.config/systemd/user/
	# karaoke.target Wants this, so a missing symlink makes the target fail to
	# pull it in. It was linked by hand on the live host and absent here.
	ln -sf $(CURDIR)/deploy/systemd/karaoke-obot-tunnel.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-postprocess@.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-postprocess.slice $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-healthcheck.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-healthcheck.timer $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-k8s-pgbackup.service $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke-k8s-pgbackup.timer $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/karaoke.target $(HOME)/.config/systemd/user/
	ln -sf $(CURDIR)/deploy/systemd/bao-karaoke-env.service $(HOME)/.config/systemd/user/
	# one drop-in for every karaoke-*.service: where the cluster-hosted backends are (OPENSEARCH_URL ...)
	ln -sfn $(CURDIR)/deploy/systemd/karaoke-.service.d $(HOME)/.config/systemd/user/karaoke-.service.d
	systemctl --user daemon-reload
	systemctl --user enable karaoke.target karaoke-healthcheck.timer karaoke-k8s-pgbackup.timer karaoke-os-snapshot.timer bao-karaoke-env.service
	@echo "Installed. Start with: make systemd-up"

eso-bootstrap: ## Create Secret external-secrets/vault-approle-eso (AppRole for the ClusterSecretStore) from ~/.config/karaoke/eso-*-id
	@ctx=$$(sed -n 's/^context=//p' $(HOME)/.config/karaoke/active-cluster); [ -n "$$ctx" ] || { echo "no active cluster in ~/.config/karaoke/active-cluster"; exit 1; }; \
	for f in eso-role-id eso-secret-id; do [ -s $(HOME)/.config/karaoke/$$f ] || { echo "missing $(HOME)/.config/karaoke/$$f (see docs/platform-services.md#secrets-openbao)"; exit 1; }; done; \
	kubectl --context $$ctx create namespace external-secrets --dry-run=client -o yaml | kubectl --context $$ctx apply -f - && \
	kubectl --context $$ctx -n external-secrets create secret generic vault-approle-eso \
	  --from-file=role-id=$(HOME)/.config/karaoke/eso-role-id --from-file=secret-id=$(HOME)/.config/karaoke/eso-secret-id \
	  --dry-run=client -o yaml | kubectl --context $$ctx apply -f - && echo "vault-approle-eso ready in $$ctx"

systemd-uninstall: ## Stop and remove the karaoke systemd --user units
	-systemctl --user disable --now karaoke.target karaoke-healthcheck.timer
	-systemctl --user stop karaoke-api karaoke-ctrl-api karaoke-mpris karaoke-mq-forward karaoke-dashboards-forward karaoke-celery-worker karaoke-celery-clap karaoke-celery-sync karaoke-celery-flower karaoke-kiosk karaoke-webtui karaoke-relay karaoke-mcp karaoke-obot-tunnel 'karaoke-postprocess@*'
	rm -f $(HOME)/.config/systemd/user/karaoke-*.service \
	      $(HOME)/.config/systemd/user/karaoke-*.timer \
	      $(HOME)/.config/systemd/user/karaoke-*.slice \
	      $(HOME)/.config/systemd/user/karaoke.target
	systemctl --user daemon-reload

dashboards-install: ## Deploy OpenSearch Dashboards 3.8.0 into kind-karaoke and import saved objects
	helm --kube-context $(KUBE_CONTEXT) upgrade --install opensearch-dashboards opensearch/opensearch-dashboards \
		--version 3.8.0 -n default -f deploy/kustomize/base/opensearch-dashboards/values.yaml --wait --timeout 5m
	ln -sf $(CURDIR)/deploy/systemd/karaoke-dashboards-forward.service $(HOME)/.config/systemd/user/
	systemctl --user daemon-reload
	systemctl --user enable --now karaoke-dashboards-forward.service
	$(PYTHON) scripts/setup_opensearch_dashboards.py

dashboards-import: ## Regenerate and import OpenSearch Dashboards saved objects (index patterns, visualizations, dashboards)
	$(PYTHON) scripts/setup_opensearch_dashboards.py

dashboards-forward: ## Expose in-cluster OpenSearch Dashboards on http://localhost:5601
	kubectl --context $(KUBE_CONTEXT) -n default port-forward svc/opensearch-dashboards 5601:5601 --address 127.0.0.1

dashboards-uninstall: ## Remove OpenSearch Dashboards Helm release and stop the port-forward unit
	-systemctl --user disable --now karaoke-dashboards-forward.service
	-helm --kube-context $(KUBE_CONTEXT) -n default uninstall opensearch-dashboards

systemd-up: ## Start all karaoke services via the target
	systemctl --user start karaoke.target karaoke-healthcheck.timer

systemd-down: ## Stop all karaoke services
	systemctl --user stop karaoke.target

systemd-status: ## Show status of all karaoke units + last health check
	-systemctl --user --no-pager status 'karaoke*' || true
	@echo "--- last health check ---"
	-journalctl --user -u karaoke-healthcheck.service -n 12 --no-pager || true


vector-index: ## Rebuild OpenSearch vector indexes from PostgreSQL (set LINES=1 for line docs)
	$(PYTHON) -m karaoke.vector_index --rebuild $(if $(LINES),--lines,)

vector-status: ## Show OpenSearch vector index status and rebuild progress
	$(PYTHON) -m karaoke.vector_index --status