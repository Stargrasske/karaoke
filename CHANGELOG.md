# Changelog

## 1.13.0 — Live audio-reactive visualizer, host TLS & blue/green kind upgrade

### Live audio-reactive stage & dashboard visualizer

- Added `karaoke.audio_analyser` (`parec` reader on the PipeWire/PulseAudio speaker output monitor with adaptive auto-gain and 15 s idle auto-stop) streaming 32-band log FFT, spectral-flux onset, and zero-crossing-aligned 64-sample oscilloscope frames at ~30 fps over `/ws/audio-analyser` and `GET /api/audio/frame` on `:8765`, `:8900`, and `:8770`. The room mic stays off by default.
- Upgraded `/mood` (`:8765`) and `/mood/embedded` (`:8900`) in `stage_view.py` to five live audio-reactive modes:
  - **MIX**: 6 curated nocturnal multi-stop ring palettes (`RING_PALETTES`) with FFT-deformed concentric rings, a 36 × 36 palette-harmonized circular LED pixel medallion + 48 radial FFT rim ticks, live oscilloscope + chord hybrid center wave, bottom multi-strand glowing dot-wave terrain, and center diffraction starburst on onsets/chord changes.
  - **RINGS**: Curated multi-stop FFT rings with same-hue additive bloom, live soundwave, 3D triad crystal, dot-wave terrain, and onset starburst.
  - **ASCII**: Full-res cover-colored ASCII / Braille / Blocks audio matrix with mood-selected glyph ramps and live oscilloscope ribbon.
  - **KALEIDO**: Radial kaleidoscope mandala tunnel, electric gold/white particle tendrils, 3D dot-wave terrain, and onset starburst.
  - **PIXELS**: Replaced random per-pixel jitter and scene/cover double-exposure with a 48 × 48 LED pixel-tile matrix (`coherentPixelWave`), ambient palette wings, stair-stepped 8-bit live oscilloscope, and segmented LED pixel-EQ bricks with peak-hold caps.
- Updated `:8770` (`moodpic_web.py` + `live_viz_html.py`) so `/` serves the live audio visualizer preview directly (old static chord-picture viewer moved to `/static`).

### Host TLS front: one vhost per app, same CA

- `deploy/nginx/nginx.conf` now has a separate TLS vhost for every host-facing service: dashboard (`karaoke.internal`), TV (`tv.karaoke.internal`), Mood (`mood.karaoke.internal`), Graph (`graph.karaoke.internal`), Web TUI (`webui.karaoke.internal`), Flower (`flower.karaoke.internal`), RabbitMQ (`mq.karaoke.internal`), OpenSearch Dashboards (`dash.karaoke.internal`), OpenSearch (`os.karaoke.internal`), and the legacy path host (`app.karaoke.internal`).
- The dashboard is served at root with root-relative `/api`; the dashboard's `/api` proxy now passes the original URI (fixes a double `/api` prefix). TV/Mood/Graph are served at root with `/tv`, `/mood`, `/graph` preserved. All apps keep working over HTTPS with the same OpenBao-issued cert; HTTP on :80 redirects.
- dnsmasq and the renewal script carry all ten names; `scripts/pki_setup.py check` still proves the CA cannot issue outside `karaoke.internal` and the AppRole is unchanged.
- Tests updated for the new name set and for the local-only literal upstreams (TV/Mood/Graph/Flower/WebUI/Dashboard); no remote upstream is resolved at startup.

### Work fleet hubs

- `deploy/nginx/nginx.conf` adds one HTTPS vhost per work-fleet component: meemoo-fleet (static hub), flight-control.meemoo-fleet.internal (public dashboard/docs behind basic auth), wiki.meemoo-fleet.internal (static Quartz docs behind basic auth), smith.meemoo-fleet.internal (active-colour dashboard) and violetina-fleet.internal (static hub), plus loopback-only 8911/8912 hub pages.
- `deploy/dnsmasq/karaoke-tls.conf` resolves the fleet names to 127.0.0.1; the legacy `/docs-violetina` and `/flight-control` paths on `app.karaoke.internal` redirect to the canonical hosts.
- `scripts/tls_renew.py` and `scripts/pki_setup.py` carry all fifteen names (ten karaoke plus five fleet components); `pki_setup.py check` proves the role cannot issue outside the three internal roots. The live certificate was reissued with the new SANs and nginx reloaded; the new HTTPS names verify against the OpenBao CA.
- Tests updated for the new vhosts and the `/docs-violetina` redirect; docs updated for the seventeen server blocks and the fifteen names.

### Ops: blue/green kind cluster upgrade

- New runbook: [Blue/green kind upgrade](docs/howto-blue-green-kind-upgrade.md). Backups, kustomize overlays, Argo CD core per cluster, restore-test gate, DNS-based switch and rollback.
- Two kind clusters: legacy `karaoke` (blue, 172.30.0.11) and `karaoke-green` (172.30.0.12); host clients use `*.active.karaoke.internal` names instead of port-forwards.
- OpenSearch dump/load tooling (`scripts/kind_bg/os_dump.py`), parity `verify.py`, atomic dnsmasq hosts renderer, `switch.sh` / `rollback.sh`, in-cluster Postgres backed up to host DB `karaoke_k8s` on a daily timer.
- 2026-11-28 first switch to green completed: restore test PASS, DNS flipped, clients and writers repointed. Blue stays idle for a 7-day rollback window.
- 2026-11-29 DNS-only rollback drill passed (`scripts/kind_bg/rollback_test.sh`): green → blue → green, obot tunnel recreated, health check HEALTHY, MCP probe answered through the active names, pod IPs printed for verification. No data was copied.
- `vector_backup.py` now follows `OPENSEARCH_URL` (active colour); refreshed the audio-vector copy in host Postgres (`vector_backup`) with a portable JSONL.gz export for the single-node OpenSearch risk. Wiki hub TODOs closed with new dashboard, data-plane and smart-playlist pages.
- AI DJ host default switched to `qwen3:4b-instruct` (100% facts across all 2026-11-29 runs, ~1.6 s slower than `qwen2.5:3b`); persistent `KARAOKE_DJ_MODEL` drop-in set, repository fallback unchanged.
- `docs/architecture.md` deployment boundary updated for blue/green kind clusters, `*.active` NodePort names, in-cluster Postgres and the backup layers; the raw wiki capture was re-ingested with the corrected sha256.
- Obot/obot-mcp moved to green as a single-instance cut-over (`scripts/kind_bg/migrate_obot.sh`): PVC restored, source scaled to 0, tunnel repointed to `172.18.0.3:30080`, MCP verified. This is now part of the blue/green upgrade procedure.
- Dashboards repair added to the switch (`scripts/kind_bg/repair_dashboards.py`): copies data-view aliases, fixes `.kibana -> .kibana_1`, and sets saved dashboards to `now-10y` so panels show data instead of "No results". `verify.py` now checks the `.kibana` alias.
- Artist vector retrieval added to the DJ (`scripts/bench_artist_retrieval.py`, `dashboard_api._fused_artist_docs`): derived `karaoke-artist-rag` index, grounded 20-question benchmark and weighted RRF behind the existing `skip_fuzzy` guard, with legacy cache fallback. Measured R@2 0.50 -> 0.75 and MRR 0.475 -> 0.685 over the DJ's lexical query.
- New artists are now indexed during postprocess: `artist_rag.upsert_artists` runs after `artist_index.upsert` in `run_artist_logic`, writing both the cache doc and an embedded RAG doc; shared query/fusion helpers moved to `karaoke.artist_rag`.

## 1.12.0 — AI DJ that gets the facts right on small models + one live queue

### AI DJ: grounded answers, fast default model

- **New default model `qwen2.5:3b`** (built-in fallback for `KARAOKE_DJ_MODEL`, was
  `qwen3:latest` / `qwen3:1.7b` in the TUI). On one song per smart playlist it answers
  100% of key/BPM, mood, chord, band-member and next-song questions in ~2.6 s, about
  20× faster than the 8B models. See [Choosing the AI DJ model](docs/dj-model-benchmark.md).
- **Facts lead the prompt.** The playing song's key, BPM, mood and chords come first as
  "VERIFIED FACTS"; recommendations are ready-to-copy `[QUEUE: Artist - Title]` lines
  with the playing song already excluded; at most one QUEUE tag per reply. `qwen3:0.6b`
  went from 1/5 to 5/5 on the reference song.
- **Fixed: the DJ thought nothing was playing** for duos, "feat."/"aka" credits and acts
  missing from the artist cache (the playing artist was blanked); a fuzzy artist-cache
  hit no longer renames the playing artist.
- **Fixed: invented suggestions.** Fuzzy OpenSearch searches on the question text
  ("after", "song") are skipped for analysis and suggestion questions; they injected
  unrelated artists that small models blended into made-up picks.
- **Fixed:** the current-track analysis fact read a non-existent column and silently
  dropped key/BPM/chords; "The Slits - Typical Girls" was rewritten to the band "Girls".

### DJ model benchmark (new)

- `scripts/bench_dj_models.py`, `make bench-dj` / `make bench-dj-smart`: runs each Ollama
  model through the real `/api/dj/chat` path and scores answers against the library,
  with time to first word, full-answer time, CPU/GPU load and GPU memory.
- `--smart-playlists [REGEX]` uses one fully analysed song per smart playlist;
  `--max-tracks N` (`MAX=12`) for a quick screen; `--rescore` re-scores a saved run.
- Questions without ground truth score n/a instead of wrong; results are saved after
  each model.

### One live queue + radio Keep Going

- **One queue for everything.** The dashboard Up Next panel, the dashboard
  graph's "Queue next", the AI DJ (booth chip and MCP tools), the :8888 graph
  collector and the TUI all edit the same `active_queue_state` row through
  `karaoke.live_queue`, a locked read-modify-write, so concurrent writers no
  longer drop each other's songs.
- **Dashboard Up Next:** 🗑 Clear (everything after the playing song), 🔀
  shuffle, per-song ✕ remove and ⤒ play next, "Show all N". New BFF endpoints
  `GET /api/queue` and `POST /api/queue/{add,clear,remove,move,shuffle}`.
- **AI DJ:** new MCP tool `edit_live_queue`; `get_live_queue` rows carry
  `index` / `is_current`.
- **Graph collector:** new "➕ Add to queue" appends instead of replacing.
- **Radio Keep Going:** with Keep going on and an empty queue, each newly heard
  radio song adds 5 matching tracks, up to 25, then the oldest 5 rotate out.
  No duplicates; a song not analysed yet is retried for up to 10 minutes while
  radio still hears it.
- **Follower fixes:** queueing a song no longer restarts the playing track;
  advancing no longer drops songs queued in the meantime.
- `active_queue_state.updated_at` widened from `REAL` to `DOUBLE PRECISION`.

### Audio vs video lyrics sync

- **Fixed: lookups without a mode got the shifted video lyrics** (#162).
  `get_lyrics_by_track_id(media_type=None)` now returns the audio row; before, it returned
  the newest row, the shifted video copy for 14 tracks (library view, mood-still timeline,
  lyric-vibe MCP tool, sentiment, TUI/CLI fetch). The TUI no longer shifts twice in video
  mode.
- **Every sync path writes `av_sync_log`** with method and confidence (#162); before, only
  the batch did, and all 1497 rows had method `NULL`.
- **`--force-waveform` / `FORCE_WAVEFORM=1`** re-runs the waveform method even when a
  non-zero offset is stored (#162). The batch script accepts `--track-id` more than once.
- Batch candidates are listed once per track (#163).
- **Fixed: stale derived video lyrics** (#164). `derived_from_audio` rows are no longer
  treated as real captions, so they follow the current offset (7 of 13 were stale, 0 after).
- **Guard** (#164): a waveform result more than 5 s from a stored non-zero offset at
  confidence below 0.3 is rejected and logged as `kept_stored`.
- See [Audio vs video lyrics sync](docs/av-sync.md). On the newest 200 tracks: 75 of 105
  candidates synced by waveform in 9 minutes, 0 errors.

### Desktop app launcher

- **`make desktop-install` / `desktop-uninstall`** (#160): a "Karaoke Dashboard" launcher
  that opens :8900 as a Chrome `--app` window with its own profile and window class, and
  starts `karaoke-dashboard.service` first if it isn't up (`scripts/karaoke-dashboard-app.sh`).
- In that window, browser shortcuts (Ctrl+T/N, Ctrl+Shift+N/T, Ctrl+D/H/J/O/S/P/U, ...) no
  longer open tabs or windows; they are re-emitted as a `karaoke:shortcut` event. Close,
  reload, find, zoom, DevTools and clipboard keep working; normal browser tabs are untouched.

### Artist genres

- **Fixed: wrong artists in "Genre: Latin"** (#161), e.g. Jason Derulo, Liminal, Sinatra/Jobim
  duets. Without MusicBrainz votes, Wikidata genres count; without either, the name-searched
  classifier's guess is dropped (it was often another artist with the same name).
- Removed the clause that let any artist with a matching tag into a genre list, bypassing
  the main-genre rule. More MusicBrainz genres map to broad genres (dance, edm,
  neo-psychedelia, bolero, mpb, ...).
- Existing playlists change after `make artists` and `make smart-playlists`.

### Docs

- `scripts/doc_sync.py` compares the whole Makefile-targets page, so changed help text is
  caught and `--fix` rewrites it; `make docs-write` uses the same generator (#159).
- Fixed three links to archived plans that made the strict MkDocs build fail (#166).

## 1.11.0 — Docs cleanup: archive shipped plans, version-stamped wiki, make-target deprecation sweep

### Docs reorg

- Archived 8 "plan" docs that already shipped (`artist_metadata_plan`, `vector-search-plan`,
  `browse_mode_enhancements_plan`, `lyrics_waterfall_timed_detection_plan`,
  `events_and_postgres_plan`, `saved_playlists_postgres_migration_plan`,
  `scan_track_mcp_tool_plan`, the doc-workflow design plan) into `docs/archive/`,
  each banner-linked to the live doc that actually describes current behaviour.
  Still-open plans (`disk_chord_backfill_plan`, the Chromecast dual-playback plan)
  stay where they are.
- `docs/releases/` stopped being hand-authored after 1.4.0 and silently drifted
  6 versions stale. `CHANGELOG.md` is now the documented single source of truth
  for release notes going forward; `docs/releases/index.md` says so and the old
  0.7.0–1.4.0 pages are kept only as historical snapshots.
- **The wiki now always names its own version.** `scripts/build_docs.py` stamps
  the homepage with `Docs for karaoke vX.Y.Z (commit)` read straight from
  `pyproject.toml` + `git rev-parse` on every port — there's no second version
  number to remember to bump, so the docs can't silently drift behind the code
  again the way the release pages did.

### Make targets

- `[deprecated since 1.11.0]` added to the targets already marked deprecated
  (`docs`, `docs-live`, `upgrade-timings`, `upgrade-timings-dry-run`) and to
  `k8s-seed-db` (previously just said "obsolete, do not use" with no version).
  They still run; `make help` now tells you when and that an alternative exists.

## 1.10.0 — Mood-still API and smart-playlist rotation

### Mood-still API (new)

- New `GET /api/mood-still` on the control API (`127.0.0.1:8765`) renders a 1920×1080 PNG "mood still" for a track — a dark field with a bright core whose colour, saturation and geometry are driven by the song's measured features (musical key → base hue, BPM → ring frequency, energy → saturation/value/vignette, dominant mood → hue shift, chord quality → shape). It joins the existing mood-image family (`/api/mood-pixels`, `/api/mood-art`, `/api/mood-feeling-image`, `/api/mood-cover-image`) as a loopback-only, desktop-only, no-auth endpoint returning `image/png`.
- When no features are passed, the route auto-resolves the **currently playing** track's measured key/BPM/energy/genre from the MCP `get_now_playing` payload (falling back to a direct Postgres lookup of `track_analysis`/`track_genre` if the MCP cache is cold). Any query argument (`energy`, `bpm`, `key`, `genre`, `title`, `artist`, `form`, `seed`) overrides the live value; `energy`/`bpm` default to `None` so omitting them yields the song's real shape rather than a generic default.
- **Advances with the song:** passing `elapsed` folds the current highlighted lyric word, the current mood from the v2 mood timeline, and the active-line progress into the render, so the same track produces a different still as it plays. Rendered PNG bytes are cached per resolved `(mood, energy, bpm, key, genre, title, artist, form, seed, elapsed, word, mood, phase)` tuple for byte-identical, ~0.1 s repeat responses.
- New `src/karaoke/mood_still.py` renderer. Two new covered moods — `aggressive` (blazing red, max contrast — a notch past *angry*) and `bluesy` (deep, dim club-blue) — added to `moodart.MOOD_TARGETS`, with generated pixel-art (`scripts/generate_mood_images.py`) and `aggressive`/`bluesy` entries in the control API's `FEELING_FALLBACKS`, so those feelings no longer silently fall back to *angry*/*blue*.

### Smart playlists: sub-genres, rotation, upload by default

- 24 new `Genre:` sub-genre lists (Alternative Rock, Indie Rock, Post-Punk, Shoegaze & Dream Pop, Trip Hop & Downtempo, Swing & Gypsy Jazz, Ska & Dub, Industrial ...), defined in `SUBGENRES`. They match on OpenSearch (`karaoke-artists` genres and the `tracks` genre fields) as well as PostgreSQL (`artist_genres`, `track_genre`), because the specific tags are richer in the index.
- Lists no longer open with the same songs after every rebuild. On repopulate, unplayed songs from the tail of the previous list move up, fresh songs follow, and songs from the previous opening third and already-played songs go to the back with a small flow-order penalty (`STALE_PENALTY`). Selectors now rank fewer plays first. `Smart: Sing-along Favourites` and the `Decade:` lists keep ranking by plays.
- The YouTube Music sync now follows the new order: items ahead of the new opener are removed and re-appended, so a rotated start shows at the top there too (playlist ids are unchanged).
- `make smart-playlists` now uploads to YouTube Music by default. `LOCAL=1` rebuilds without uploading, `DRY=1` previews, `ONLY="Genre: Industrial"` rebuilds one list. `PUSH=1` is no longer needed.

## 1.9.0 — Multi-provider AI DJ chat, ingestion fixes, and playlist analysis

### Multi-provider AI DJ (new)

- New `karaoke.ai_providers` registry: the AI DJ chat (`/api/dj/chat`) can now run against Claude (Anthropic), GPT (OpenAI) or Gemini (Google) in addition to the existing local Ollama default. Each cloud provider is enabled by setting its API key in `.env` (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`) — none are required, and a provider with no key simply doesn't appear as available. `GET /api/dj/providers` lists configured providers and whether each is currently usable. Optional `config/ai_providers.json` overrides model lists/base URLs without code changes (never raw keys, only env var names).
- The dashboard's AI DJ dock now has a provider dropdown alongside the existing model dropdown, persisted per-browser via `localStorage`.
- See `docs/howto-configure-ai-providers.md`.

### Fix: "vibe of" questions about a currently-playing, not-yet-ingested track

- The DJ chat used to free-style an unrelated suggestion when asked about the vibe of a track that was playing but not yet in the library, because detection was gated on whether a generic OpenSearch fuzzy search returned *any* facts — which it almost always does, even for a made-up title. Detection now checks directly whether the specific (artist, title) pair resolves in the library.
- Fixed a real event-loop stall: the ingestion branch ran a synchronous RabbitMQ publish (~1s) and a blocking DB insert directly inside the async SSE generator, which could block uvicorn from flushing even the already-queued acknowledgment token. Both now run via `asyncio.to_thread`.
- On a cache miss for the currently-playing track, the chat now acknowledges immediately, triggers real ingestion (download, analysis, mood, chords, vectors) through the existing Celery pipeline, and streams the grounded answer once it lands (bounded poll, falls back to a "still working" message on timeout).

### YouTube Music playlist import can push tracks through full analysis

- `karaoke-ytmusic-playlist --import-playlist <ID> --enqueue` additionally publishes each imported track that isn't already fully analyzed to the post-processing pipeline (download, key/BPM, mood, chords, CLAP vectors), gated per-track on `needs_postprocessing` so tracks the library already has analyzed are skipped rather than wastefully re-queued.

## 1.8.0 — Release years, decade playlists, and index hygiene

### Release year per track (new)

- New `track_year`, `album_release` and `recording_year_lookup` tables and `karaoke.release_year`. The year is looked up once per *album* (one MusicBrainz release-group request shared by all its tracks), with this priority: album, recording, `(YYYY)` in the title, a year in the album name (a range uses its first year), and last a remaster/remix year found in a title (a reissue date, fallback only). Live albums and live titles are skipped; compilations are ruled out by name or MusicBrainz secondary type.
- `scripts/backfill_release_years.py` fills the library (resumable, about 1.05 s per request; run as a transient `systemd-run --user` unit). `--recordings` adds an opt-in per-track recording lookup for tracks still without a year. Coverage went from 0 to 82.7% of the library.
- New chain step `resolve_year` (after `resolve_artist`, before the search document is built): one request per new album, none for known ones. The `tracks` index carries an integer `year`, written by the full build, `update_audio_fields` and `reconcile_index.py`.

### Decade smart playlists (new)

- `Decade: Before 1960`, `1960s` ... `2020s`, built by release year. Few songs have been played, so ranking mixes plays (2 points each, up to 3), how many other Smart:/Genre: lists picked the song (1.5 each, up to 3) and synced lyrics (1 / 0.5). Pushed to YouTube Music with the existing lists.

### Index hygiene

- New `scripts/reconcile_index.py` (report by default, `--apply`): deletes orphan docs in `tracks`, `tracks-lines`, `karaoke-clap` and `karaoke-progression`, rebuilds library tracks missing from `tracks`, and syncs artist, title, album, Mood/Chords v2, genre and year fields from PostgreSQL.
- Fix: `vector_index.rebuild_from_db(track_ids=...)` read bare `tracks` rows, which lack the source, lyrics, genre and mood joins, so a targeted rebuild wrote no documents. It now uses the same joins as a full rebuild.
- `scripts/label_genres.py` builds its OpenSearch fields through `vector_index.genre_fields` like the chain does, and clearing a verdict removes every genre field (`audio_genre*` and `genre_runner_up_score` used to linger).
- `docs/vectors.md` rewritten with the real index sizes, the writer list and the backup procedure.

### Titles and artists

- `parse_youtube_title` no longer reads `Song - Remastered 2012` as `Artist - Title`, nor splits on a dash inside brackets (`Song (2002 - Remaster)`); the qualifier stays on the title. `scripts/fix_version_only_titles.py` repaired 17 existing rows (12 merged into the correct track, 5 renamed); 12 with no album to infer the artist from are reported only.

### Operations

- The database pool is capped at 10 connections per process with idle connections closed after 30 s (`KARAOKE_PG_POOL_MAX`, `KARAOKE_PG_POOL_MAX_IDLE`).
- `scripts/enqueue_mood_chords.py` decides CLAP need from the vector index rather than `track_genre` rows.

## 1.7.1 — Genre verdict stays on the search index

- The CLAP genre verdict (`genre`, `genre_score`, `genre_runner_up`, new `genre_runner_up_score`, plus `audio_genre*`) is now built into the `tracks` document from `track_genre` and refreshed by `embed_clap` after the CLAP step. Before, only `scripts/label_genres.py` wrote it, so any reindex dropped it (`genre_score` was on 569 of 18,823 docs, now 15,240). Blank verdicts produce no genre field.
- `scripts/enqueue_mood_chords.py` also queues the `clap` step for tracks with no genre row (no CLAP vector yet), so the batch labels their genre too.
- Orphan vector docs left by the artist cleanup were removed from `karaoke-clap` and `karaoke-progression`.

## 1.7.0 — OpenSearch Dashboards, Mood/Chords v2 search, and artist cleanup

### OpenSearch Dashboards (new)

- Deploy OpenSearch Dashboards 3.8.0 into `kind-karaoke` (`make dashboards-install`), reachable on `http://localhost:5601` through the `karaoke-dashboards-forward` user unit. Localhost only, no auth, like the OpenSearch it fronts. `make dashboards-import` regenerates and imports the saved objects; `make dashboards-uninstall` removes it.
- Four dashboards: **Artists Overview** (type, genre, country, decade, labels, track counts), **Lyrics and Library Coverage** (synced vs unsynced, lyrics source, per-artist gaps), **Lyric Lines Search** (full-text over every lyric line) and **Audio Analysis** (Mood v2 and Chords v2).
- Index patterns ship with their field lists, so visualizations resolve fields without a manual "refresh field list".

### Mood v2 and Chords v2 in search

- The `tracks` index now carries the sound-derived fields: `audio_mood`, `audio_feeling`, `mood_arc`, `feeling_arc`, `mood_swings_per_minute`, `mood_share_*`, `harmony_style`, `key_mode`, `blues_score`, `ii_v_i`, `tritone_subs` and related. Only current-version rows are indexed; `dominant_mood` remains the lyric-sentiment mood.
- `embed_clap` refreshes a track's audio fields as soon as its mood is stored (mood is the last step of the chain).

### Artist and library cleanup

- Stop the now-playing path re-creating uploader-named tracks such as "Vidiot411 - Roger And Out": it matches by source URL first, then to a unique resolved track when the artist is an unmatched uploader handle.
- `folder_scan` no longer takes a bare track number as the artist; it parses `NN - Artist - Title` filenames and falls back to the parent artist folder.
- `db_cleanup` gains a second pass (`find_channel_artist_dupes.py`) that classifies cross-artist duplicates (typos, reordered collaborations, uploader handles) using MusicBrainz lookup status, repairs numeric artists from their file paths and merges the safe ones. Covers by other artists and collaboration subsets are left alone. `merge_tracks` now carries genre, mood, chords, tone, art, artist links, sync offsets, notes, playlist and radio references, duration and play counts.

### Post-processing

- The CLAP worker runs 4 processes instead of 1 (about 2.4x mood throughput on a 24-core host); each holds its own model copy (about 1.5 GB resident).
- Add `scripts/enqueue_mood_chords.py`: a bounded batch of tracks missing current Mood/Chords v2, grouped by primary MusicBrainz artist with `--exclude-top`.
- `fill_library_gaps.py` takes a single-instance lock, passes browser cookies to downloads and flushes progress.

### Dashboard and prompter

- Show unsynced lyrics as text-only lines with a "Text-only (unsynced)" tag instead of an empty prompter.
- AI DJ prompt and parsing hardening since 1.6.0: no invented titles, placeholders or side-projects, malformed `[QUEUE]` brackets and quotes are stripped before track resolution, the booth adapts when nothing is playing, bad YouTube artist names resolve to their canonical identities, and the prompt is seeded with a random selection of library tracks and playlists. New smart playlists for borderline moods and discovery.
- Fix the genre gap-fill retrying blank verdicts forever, and make Backstage gap-fill vector only the missing tracks.
- AI DJ: model selection endpoints (`/api/dj/models`), prompt grounding with facts retrieved for the user's query, and relaxed "Artist - Title" matching when queueing.
- Refresh `webapp_dist`; the previous refresh removed the old bundles without adding the new ones.
- Drop the retired Gemini 1.5 Flash and Gemma 3 27B options from live captions.

### Running and upgrading

- Restart `karaoke-celery-worker` and `karaoke-celery-clap` after upgrading (`systemctl --user daemon-reload` first, for the new CLAP unit), and `karaoke-dashboard`. Run `make systemd-install` to link the new `karaoke-dashboards-forward` unit.
- Purging a Celery queue does not release in-flight song claims; re-queuing the same tracks within 15 minutes is skipped as "already in progress".

## 1.6.0 — Backstage admin page, A/V sync, and queue autopilot

### Backstage (new)

- Add a "Backstage" page to the Vue dashboard, porting the admin TUI's (`admin_tui.py`) operations screen to the web: Celery worker status with scale controls, connected Web TUI/playback clients, live recording start/stop, kiosk Chrome restart, radio session listing and one-click import, the lyrics staging queue with approve/reject, and recent events/error-log viewers.
- Add songrec radio mode control and a main playback transport card (previous/play-pause/next/seek ±10s, now-playing status) to Backstage, reusing the dashboard's existing player/radio endpoints.
- Add a library/playlist browse table (search the library or pick a saved playlist) with a right-click context menu per track: Process, Reprocess (forces every pipeline step), Try Whisper (forces lyric re-sync), and A-V Sync (new `karaoke.tasks.sync_av` Celery task, force-re-verifies the waveform Audio/Video offset).
- Add a Live Captions panel with a Whisper/Gemini model chooser and language selector, streaming transcription over SSE.
- Add the **Line Looper**: a manual lyric word-timing correction tool. Loop a line's current estimate, nudge the start in ±50/500ms steps until it lands on the first word, play through once and mark the last word heard, then calculate interior word times from the two confirmed anchors using the same weighting rules (word/character count plus punctuation pauses) `lyric_align.line_weight` already applies to whole lines — not an even split. Plays the track's own locally cached audio/video file directly in the page. Saving automatically advances to the next line.
- Wire `scripts/enqueue_playlists.py` (bulk-process every track in a saved playlist) and `scripts/fill_analysis_and_vector_gaps.py` (library-wide missing Key/BPM/genre/vector backfill, launched as a transient systemd unit with start/stop/status and a live log tail) into Backstage buttons. Fixed a latent bug in the gap-fill script found by actually running it: it built SQLite-style `?` placeholders against the Postgres backend and crashed immediately; now uses a parameterized `= ANY(%s)`.

### Audio/Video sync

- Add a waveform cross-correlation aligner to detect the time offset between a track's audio-oriented and video-oriented YouTube sources, integrated as the first-choice method ahead of caption-based alignment, with an opt-in Whisper transcript as a last resort.
- Skip the waveform attempt on clear duration mismatches (e.g. a much longer "intro" video) using a threshold tied to the aligner's own search window, so the two settings can't drift apart.
- Fix the Audio/Video toggle reading and exposing the wrong state; add a `force_waveform` re-verify option to bypass the "already has an offset" skip for re-checking stale, pre-waveform offsets.
- Fix `track_id`-targeted batch syncing to accept multiple `--track-id` flags.

### AI DJ, queue, and playback

- Add a "Keep going" autopilot toggle (Playlists and Queue panels) that auto-refills the local queue with fitting tracks as it nears the end, and forces YouTube Music's own Autoplay off while it's active.
- Add a dashboard queue follower service that drives and advances the local queue; make Next/Previous instant (one load instead of a YouTube Music detour).
- Show the Up Next queue (next 4 tracks) and a next-lyric-line countdown on the dashboard prompter; show an instrumental-break rest marker.
- Stop the AI DJ booth from suggesting the song already playing; seed DJ suggestions on the resolved track_id rather than artist/title text.
- Document the weights and empirical validation behind both next-song-suggestion algorithms (`dj_suggest.py`'s single-next-track strategies, `queue_suggest.py`'s whole-queue autopilot refill) in `docs/next-song-suggestion.md`.

### Lyrics and Whisper fixes

- Fix `get_lyrics_by_track_id`'s audio/video fallback lookups being clobbered by a newer row of the other media type whenever its `source` string didn't match a hardcoded list — affected every track with both audio and AV-sync-derived video lyrics.
- Fix the stage view always serving the newest lyrics row regardless of the actual Audio/Video playback mode; it now reads the live AV mode before choosing which row to serve.
- Add a structural filter (`whisper_clean.py`) that drops a leading run of Whisper-transcribed spoken metadata (artist/title/album announced before the real lyrics start), requiring 2+ distinct metadata fields to avoid false positives on songs that legitimately open with their own title.

### Running and upgrading

- Restart `karaoke-dashboard.service`, `karaoke-ctrl-api.service`, and `karaoke-celery-worker.service` after upgrading; rebuild the frontend with `npm ci --prefix src/karaoke/webapp && npm run build --prefix src/karaoke/webapp` and hard-refresh the browser.
- The Line Looper and Backstage media playback read a track's already-locally-cached audio/video file directly (served with Range support by `ctrl_api.py` for seeking); a track with no cached file yet needs Processing first.
- The library gap-fill job can take minutes to hours on a large library; it runs as the transient `karaoke-backstage-gapfill` systemd user unit and is safe to start and leave running.

## 1.5.0 — Unified dashboard and artist identities

### Unified stage dashboard

- Add a Vue 3 dashboard backed by FastAPI on port 8900, with a prebuilt frontend and a `karaoke-dashboard` entry point.
- Combine highlighted live lyrics, the animated mood canvas with in-square chord overlays, mood-over-time summaries, song metadata, play counts, and saved-playlist membership.
- Embed the Ollama AI DJ chat beside the mood display. Answers cannot automatically queue or play songs; queue suggestions require an explicit button click.
- Provide player transport/seek controls, artwork served over HTTP, artist library tracks, and saved/smart playlist playback.
- Add artist/member/side-project and song-similarity graphs. Left-click inspects without interrupting playback; right-click offers explicit play, queue, DJ-list, and processing actions.
- Navigate artist relations by Wikidata IDs, support MusicBrainz IDs, and reject partial-name substitutions. Protect the artist pane from stale asynchronous responses.
- Refresh artist context on each song change, resolving missing artist links through the existing MusicBrainz/Wikidata pipeline.
- Add dashboard regression tests and frontend build/chat-safety CI checks.

### Artist metadata and search

- Resolve library artist strings to canonical MusicBrainz identities and track credits.
- Cache Wikidata artist facts and relations, derive genres from MusicBrainz votes, and index artist documents in OpenSearch.
- Link newly ingested tracks to known artists and enrich new artists during post-processing.
- Combine similarity facts in the constellation and improve required-fact searches and key/tempo links.

### Playlists and maintenance

- Increase smart-playlist capacity to 99 tracks, with genre-family, mood, harmonic-key, and tempo flow ordering.
- Improve main-genre ranking/filtering, CLAP genre coverage, and library-gap backfill controls.
- Include the opt-in dirty-record maintenance script and updated schema/API/Makefile documentation. The cleanup script is not run automatically.

### Running and upgrading

- Start the host control API (:8765) and MCP/graph server (:8888), then run `make dashboard` or `karaoke-dashboard` and open http://127.0.0.1:8900.
- The built frontend is included in the Python wheel. Rebuild source changes with `npm ci --prefix src/karaoke/webapp` and `make dashboard-build`.
- Restart the dashboard after upgrading Python code and hard-refresh the browser after frontend changes.
- OpenSearch supplies derived artist/search data; Ollama powers chat; existing Celery workers execute full song processing. Queueing requires a running YouTube Music kiosk and a queueable source.
- The dashboard is an unauthenticated host control surface. Use a trusted local network or set `DASHBOARD_HOST=127.0.0.1`; do not expose it directly to the internet.
