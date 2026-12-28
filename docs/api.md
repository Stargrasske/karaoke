# API reference

This reference is generated from Python docstrings with `mkdocstrings`.

## CORS (web dashboard)

The library API binds `0.0.0.0` for cluster deployment and now sends CORS
headers so a browser-based frontend (e.g. the Angular app at `karaoke/web/`)
can call it cross-origin. Allowed origins default to `http://localhost:4200`
and are configurable via the comma-separated `KARAOKE_WEB_ORIGIN` environment
variable.

## Background jobs

`POST /api/staging/youtube` and `POST /api/staging/whisper` return a `job_id`
alongside `status: "accepted"`; poll `GET /api/jobs/{job_id}` for
`pending`/`running`/`done`/`error`. See [Control API](control-api.md#jobs-background-task-status)
for the equivalent on the host-side control API (recording analysis, folder scans).

::: karaoke.jobs

## CLI

::: karaoke.cli

## Configuration

::: karaoke.config

## Song identification

::: karaoke.identify

## Lyrics and LRC parsing

::: karaoke.lyrics

## Timeline and terminal player

::: karaoke.player

## Search

::: karaoke.search

## Local cache and stats

::: karaoke.localcache

## Scanner and document building

::: karaoke.scanner

## OpenSearch client and index mapping

::: karaoke.osclient

## Embeddings

::: karaoke.embed

## Audio tags

::: karaoke.tags

## Spotify client

::: karaoke.spotify_client

## Spotify import

::: karaoke.spotify_import

## Whisper transcription

::: karaoke.whisper_sync

## Mood tinting

::: karaoke.sentiment

## Beat flash

::: karaoke.beats


## Admin & Operator TUI

::: karaoke.admin_tui

## Audio Key & Tempo Analysis

::: karaoke.analyze

## FastAPI Library REST API

::: karaoke.api

## FastAPI Client Library

::: karaoke.api_client

## Audio Feature Vector Embeddings

::: karaoke.audio_vector

## Automated Track Classification

::: karaoke.autoclassify

## Collection Metadata Backfill

::: karaoke.backfill

## Backfill Queue Runner

::: karaoke.backfill_runner

## Large Terminal Text Rendering

::: karaoke.bigtext

## Interactive Library Browser TUI

::: karaoke.browse

## Closed Caption & Subtitle Synchronization

::: karaoke.caption_sync

## Celery Task Queue & Orchestration

::: karaoke.celery_app

## CLAP Audio Genre Vectors

::: karaoke.clap_vector

## Artwork Storage & Caching

::: karaoke.cover_store

## Album Artwork Fetching & Embedding

::: karaoke.coverart

## Host Playback Control API

::: karaoke.ctrl_api

## Audio Fingerprinting & Recognition

::: karaoke.detect

## Song-Change Scan Planning

::: karaoke.songwatch

## Event Hooks & Pub/Sub System

::: karaoke.events

## Streaming & Local Source Resolution

::: karaoke.find_sources

## Collection & Directory Scanning

::: karaoke.folder_scan

## Genre Tagging & Classification

::: karaoke.genre

## OpenSearch & PostgreSQL Search Engine

::: karaoke.librarysearch

## Library & Playback Statistics

::: karaoke.librarystats

## Process Synchronization & File Locking

::: karaoke.lockfile

## Structured Logging & Diagnostics

::: karaoke.logger

## Lyric Alignment & Timings

::: karaoke.lyric_align

## Language Detection for Lyrics

::: karaoke.lyric_language

## Mood-Based Visual Artwork

::: karaoke.moodart

## Mood Video & Animation Framing

::: karaoke.moodframe

## Mood Pictures: HTTP and Tools

Two services serve mood pictures. The stage (`:8765`, `karaoke-ctrl-api`) keeps its original endpoints, and its feeling image reads the scene folder only. MIX and PIXELS move the mood image's pixels on the beat, from the stage's beat and sound level, with the playing song's cover blended over them. The page asks only for the playing song's cover, `/api/mood-cover-image?art_url=<url>&library=0`, which never returns a library cover. The preview (`:8770`, `karaoke-moodpic`) is the new API. It listens on 127.0.0.1 only and has no auth, like the other control APIs. The design and known issues are in [concepts/mood-art.md](concepts/mood-art.md).

| Service | Call | Returns |
|---|---|---|
| `:8765` | `GET /api/mood-feeling-image?mood=<mood>` | a scene from the mood folder, at random (unchanged) |
| `:8765` | `GET /api/mood-cover-image?mood=<mood>` | with `art_url`, the playing song's cover; without it, a cached cover scored by colour |
| `:8765` | `GET /api/mood-cover-image?art_url=<url>&library=0` | the playing song's cover only, the stage page's call. 404 when its art cannot be read; no library cover is sent instead |
| `:8765` | `GET /api/stage/state`, `GET /api/stage/stream` (SSE) | the stage's state. `sound_level` (0 to 1, or null) is the mood timeline's sound level at the playhead. Chord fields: `chord`, `chord_roman`, `next_chord`, `next_chord_in`, `chord_since` (seconds the chord has sounded, from the chord timeline), `chord_root` (pitch class, 0 = C), `chord_intervals` (semitones above the root). The pixel modes do not read them. |
| `:8765` | `GET /api/mood-still`, `/api/mood-art`, `/api/mood-pixels` | unchanged |
| `:8770` | `GET /api/mood-image?mood=<mood>&chord=<name>&since=<seconds>&mode=mix&base=any&seed=0&energy=0.5&cells=64&px=512` | the picture as PNG. Parameters below |
| `:8770` | `GET /api/live` | the song on stage: `chord`, `chord_roman`, `next_chord`, `next_chord_in`, `since` (seconds the chord has sounded, measured by the preview), `mood_feeling`, `energy`, `seed`, `position_s`, `fetched_at`. Cached for 2.5 s. `live: false` when the stage does not answer |
| `:8770` | `GET /api/moods` | every mood folder with its `scenes` and `rings` counts |
| `:8770` | `POST /api/mood-bases?mood=<mood>&count=2` | writes `ring-NN.png` into `static/images/moods-rings/<mood>/` (`count` 1 to 10). Existing files are kept |
| `:8770` | `GET /` | a viewer. It follows the chord, mood and energy on stage, or you set the same controls by hand |

Parameters of `/api/mood-image`:

- `mode`: `mix` (the default) shows the base, with the rings tinting it by at most 30%, and the triad on top. `rings` shows the rings and the triad only. `mosaic` shows the base with a cover in 4 × 4-cell blocks, only in the blocks around the triad's shape.
- `chord`: a chord name such as `C`, `Am`, `G#m7`, `Bdim`, `D#sus4`. Empty or unreadable means no triad, and seed-driven rings are used instead.
- `since`: seconds since the chord began, from 0 to 60, rounded to 0.2 s. The triad flashes at 0 and settles to a steady level after 1.5 s. The rings move outward with it.
- `base`: `any` (the default), `scene` or `ring`.
- `seed`: chooses the base image and the cover. The same arguments always give the same bytes.
- `energy` (0 to 1) sets the number of rings. `cells` is 16, 32 or 64. `px` is the output size, 64 to 1024.

Headers on the PNG: `X-Chord`, `X-Figure` (`true` when the triad is drawn), `X-Since`, `X-Base` (what was asked for), `X-Base-File` (what was used, e.g. `happy/1.png`), `X-Mood-Source` (`rings`, `feeling`, `cover` or `cover+feeling`), `X-Ring-Score`, `X-Cover-Score` (`-` if there is no cover), `X-Seed`, `X-Mode`.

Create base images without the API:

    .venv/bin/python -m karaoke.moodpic add-bases --count 2
    .venv/bin/python -m karaoke.moodpic add-bases --mood sad --count 1

Scene images (`1.png`, `2.png`) come from `scripts/generate_mood_images.py`. It writes the registered images that are missing, and `--force` rewrites them. Ring images are separate files in another folder, so the two never overwrite each other.

::: karaoke.moodpic

::: karaoke.moodpic_web

## Free-Text Mood and Vibe Matching

::: karaoke.mood_match

## Musical Scales, Keys, and Theory Helpers

::: karaoke.musictheory

## Follow-Mode Playback Controller

::: karaoke.player_follow

## Browser Kiosk & Media Player Launcher

::: karaoke.player_open

## Synced Playback State Coordination

::: karaoke.player_sync

## MPRIS / Media Controller Client

::: karaoke.playerctl

## Post-Processing Task Queue

::: karaoke.postprocess_queue

## Worker & Pipeline Status Reporting

::: karaoke.postprocess_status

## Background Post-Processing Worker

::: karaoke.postprocess_worker

## Smart Queue & Recommendation Engine

::: karaoke.queue_suggest

## Radio Session Recording & Library Import

::: karaoke.radio_pipeline

## Live Audio Capture & PipeWire Recording

::: karaoke.recorder

## Audio Segment Processing for Recordings

::: karaoke.recording_audio

## FLAC Slicing & Export for Recordings

::: karaoke.recording_slice

## Recording Cut & Transcode Worker

::: karaoke.recording_worker

## Audio Sampling & Quick Key/BPM Inspection

::: karaoke.sample_audio

## Silence Trimming & Audio Preprocessing

::: karaoke.silence

## Smart Playlists & Query Filters

::: karaoke.smartlist

## Source Priority & Selection Rules

::: karaoke.source_select

## Spotify Playlist Sync & Management

::: karaoke.spotify_playlist

## Staged Downloads & Pre-Ingestion

::: karaoke.stage_sources

## Staging Directory & File State

::: karaoke.staging

## Staging Control API

::: karaoke.staging_api

## Celery / Background Tasks Definition

::: karaoke.tasks

## Tone Analysis & Mood Scoring

::: karaoke.tone

## Multi-Modal Track Analysis Coordinator

::: karaoke.track_analysis

## Karaoke Terminal User Interface

::: karaoke.tui

## LRC Word-Timing Upgrade Engine

::: karaoke.upgrade_timings

## OpenSearch Vector Indexing & KNN Search

::: karaoke.vector_index

## Rich Terminal Visualizations & Meters

::: karaoke.visuals

## Web Interface & HTML Endpoints

::: karaoke.web

## Whisper Transcript Post-Processing

::: karaoke.whisper_clean

## YouTube Playback & Cache Resolution

::: karaoke.youtube

## YouTube Music API Client

::: karaoke.ytmusic_client

## YouTube Music Synced Lyrics Fetcher

::: karaoke.ytmusic_lyrics

## YouTube Music Playlist Synchronization

::: karaoke.ytmusic_playlist


## Artist Classifier

::: karaoke.artist_classifier

## Artist Identity

::: karaoke.artist_identity

## MusicBrainz Client

::: karaoke.musicbrainz

## Artist Wikidata

::: karaoke.artist_wikidata

## Wikidata Client

::: karaoke.wikidata

## Artist Index

::: karaoke.artist_index

## Artist RAG

::: karaoke.artist_rag

## Stage View

::: karaoke.stage_view


## Cache Ingest

::: karaoke.cache_ingest


## Event Store

::: karaoke.event_store

## Relay

::: karaoke.relay


## Dj Chat

::: karaoke.dj_chat

## DJ Next-Song Suggestions

::: karaoke.dj_suggest

## Smart Playlists

::: karaoke.smart_playlists

## Mcp Server

::: karaoke.mcp_server


## Chords

::: karaoke.chords

## Key Progression

::: karaoke.key_progression


## Graph View

::: karaoke.graph_view

## Live Caption

::: karaoke.live_caption

## Mpris Service

::: karaoke.mpris_service

## Supervisor

::: karaoke.supervisor


## Chord Timeline

::: karaoke.chord_timeline

## Harmony

::: karaoke.harmony


## Live State

::: karaoke.live_state

## Song Finder

::: karaoke.song_finder


## Mood Timeline

::: karaoke.mood_timeline


## Collection

::: karaoke.collection


## Reprocess

::: karaoke.reprocess


## Dashboard Api

::: karaoke.dashboard_api


## Av Align

::: karaoke.av_align

## Line Looper

::: karaoke.line_looper

## Queue Follower

::: karaoke.queue_follower


## Release Year

::: karaoke.release_year


## Ai Providers

::: karaoke.ai_providers


## Mood Still

::: karaoke.mood_still


## Live Queue

::: karaoke.live_queue


## Playlist Analysis

::: karaoke.playlist_analysis

## Youtube Views

::: karaoke.youtube_views


## Audio Analyser

::: karaoke.audio_analyser

## Live Viz Html

::: karaoke.live_viz_html

## `GET /api/workers/status`

Celery worker, queue and Flower dashboard status. Allows monitoring the
post-processing pipeline without screen-scraping the TUI.

```json
{
  "orchestrator": "celery",
  "available": true,
  "dashboard_url": "http://127.0.0.1:5555",
  "workers_active": 1,
  "queue_depth": 0,
  "queue_details": {
    "name": "karaoke-postprocess-celery",
    "messages": 0,
    "messages_ready": 0,
    "messages_unacknowledged": 0,
    "consumers": 1
  },
  "worker_details": [
    {
      "unit": "karaoke-celery-worker.service",
      "active": "active",
      "running": true
    }
  ]
}
```

The `orchestrator` field indicates the active backend (`celery` or `legacy`).
`available: false` means RabbitMQ is unreachable or no workers are running; a
`reason` field is also present on failure. CPU and memory metrics are no
longer exposed via this API directly.

### `POST /api/workers/scale`

Scales the Celery worker pool (starts/stops `karaoke-celery-worker.service`).

Request body:

```json
{
  "target": 1
}
```

`target` (integer): Desired number of active workers. `0` stops the worker;
`1` (or higher) starts it. Returns `200 OK` on success.
