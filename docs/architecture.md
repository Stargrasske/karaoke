# Architecture

Karaoke has three planes: data, ingest and client runtime.

```mermaid
flowchart LR
    subgraph Client[Host CLI]
        K[karaoke]
        S[lyricsearch]
        I[music-index]
    end

    subgraph Inputs[Music and identity inputs]
        Files[Local audio files\nMP3/FLAC/M4A/etc.]
        Spotify[Spotify playback API\ncurrent track + progress]
        Mic[Microphone or output monitor\nsongrec/Shazam fingerprint]
        Query[Artist - Title query]
    end

    subgraph Services[External/local services]
        LRCLIB[LRCLIB API\nplain + synced lyrics]
        Whisper[faster-whisper\nlocal transcription fallback]
        Embed[sentence-transformers\n384-dim vectors]
        OS[(OpenSearch tracks index\nmetadata + lyrics + vectors)]
    end

    Files --> I
    I -->|mutagen tags| LRCLIB
    I --> Embed
    I --> OS

    Query --> K
    Files --> K
    Spotify --> K
    Mic --> K
    K -->|cache read| OS
    K -->|cache miss| LRCLIB
    K -->|LRCLIB miss + local file| Whisper
    K -->|write-through lyrics cache| OS

    S --> Embed
    S -->|kNN or keyword query| OS
```

## Runtime components

| Module | Responsibility |
| --- | --- |
| `config` | Loads environment configuration and `.env` defaults. |
| `tags` | Extracts audio metadata using mutagen. |
| `lyrics` | Fetches LRCLIB lyrics and parses LRC timestamps. |
| `scanner` | Walks local music files and builds OpenSearch documents. |
| `spotify_import` | Converts Spotify library exports/API objects into metadata documents. |
| `embed` | Lazily loads the sentence-transformer model and creates normalized vectors. |
| `osclient` | Creates the OpenSearch client and ensures the `tracks` index/mapping exists. |
| `search` | Runs semantic, keyword and exact cache lookups. |
| `localcache` | PostgreSQL store for lyrics cache, track metadata, analysis, play/discovery stats. The `karaoke-api` in kind has its own Postgres; desktop tooling and Celery use the host Postgres. |
| `identify` | Resolves songs from files, queries or live songrec matches. |
| `youtube` | Resolves a SongRef from a YouTube URL (yt-dlp metadata + smart title parser). |
| `whisper_sync` | Transcribes local audio into approximate LRC when LRCLIB has no synced lyrics. |
| `player` | Converts lyrics to timelines and renders Rich terminal karaoke views. |
| `beats` | Optional beat detection and fallback lyric-line pulse logic. |
| `sentiment` | Lightweight lyric mood classification for renderer tinting. |
| `cli` | Console entrypoints: `karaoke`, `lyricsearch`, `music-index`. |

## Main playback flow

```mermaid
sequenceDiagram
    autonumber
    participant User
    participant CLI as karaoke CLI
    participant Identify as identify.py
    participant Cache as OpenSearch cache
    participant LRCLIB
    participant Whisper
    participant Player as player.py

    User->>CLI: karaoke "Artist - Title" / --file / --spotify / --listen / --youtube
    CLI->>Identify: resolve SongRef
    Identify-->>CLI: artist, title, optional offset/path
    CLI->>Cache: exact artist/title cache lookup
    alt synced lyrics cached
        Cache-->>CLI: synced_lyrics LRC
    else cache miss
        CLI->>LRCLIB: artist/title/album/duration lookup
        alt LRCLIB synced lyrics found
            LRCLIB-->>CLI: syncedLyrics
        else local file + --transcribe
            CLI->>Whisper: transcribe audio to LRC
            Whisper-->>CLI: approximate synced LRC
        end
        CLI->>Cache: write-through lyrics cache
    end
    CLI->>Player: LyricTimeline + sync mode
    Player-->>User: terminal lyrics with active line/word highlight
```

## Cache-first lyrics lookup

The cache is deliberately conservative: exact artist/title matching is used for lyrics lookup so a fuzzy OpenSearch match cannot return the wrong song's lyrics.

```mermaid
flowchart TD
    A[Need lyrics for artist/title] --> B{use_cache?}
    B -- yes --> C[search.find_track\nmatch_phrase title + artist]
    C --> D{exact case-insensitive guard passes?}
    D -- yes --> E{synced_lyrics present?}
    E -- yes --> Z[Return cached Lyrics]
    E -- no --> F[Fetch LRCLIB]
    D -- no --> F
    B -- no --> F
    F --> G{synced lyrics found?}
    G -- yes --> H[Write-through cache\nsource=lrclib-cache]
    G -- no --> I{local audio and transcribe?}
    I -- yes --> J[faster-whisper -> LRC]
    J --> H
    I -- no --> K[Return plain/no lyrics]
    H --> Z
```

## Live sync modes

| Mode | Position source | Re-lock behavior | Notes |
| --- | --- | --- | --- |
| File/text | User presses Enter at music start | None | Optional `--offset`; file mode can detect real beats. |
| Spotify | Spotify Web API `progress_ms` | Polls current playback; moves to next track automatically. | Does not download audio; lyrics are LRCLIB/cache only. |
| Listen/output | songrec match `offset` + `time.monotonic()` anchor | One-shot lock | `--lead` applies a default forward bias for recognition latency. |
| Radio | Repeated songrec matches | Re-anchors same track, swaps timeline on new track | Keeps rendering while speech/ad/quiet sections do not match. |
| YouTube | User presses Enter at music start | None | yt-dlp title → smart parse → LRCLIB; `--download` unlocks Whisper/beats and auto-prunes downloaded audio to `KARAOKE_YT_CACHE_MAX_MB`; `--cookies-from-browser`/`--cookies` authenticate for Premium-quality/library access. Live-position sync not available — use `--output`/`--radio` for that. |

## Ingest and semantic search flow

```mermaid
flowchart TD
    A[music-index --dir ~/Music] --> B[iter_audio_files]
    B --> C[mutagen extract_tags]
    C --> D[LRCLIB fetch]
    D --> E[plain lyrics + synced LRC]
    C --> F[metadata fallback text]
    E --> G[embedding source\nlyrics if present else metadata]
    F --> G
    G --> H[sentence-transformers\nnormalized 384-d vector]
    H --> I[(OpenSearch document)]
    I --> J[lyricsearch query]
    J --> K[embed query]
    K --> L[kNN over lyrics_vector]
```

## Deployment boundary

Since 2026-11-28 there are **two** kind clusters: blue (`kind-karaoke`, node `172.30.0.11`, idle standby) and green (`kind-karaoke-green`, node `172.30.0.12`, active). Host clients reach the active one through dnsmasq `*.active.karaoke.internal` names on fixed-IP NodePorts — `os.active` :30920, `mq.active` :30567, `api.active` :30800, `dash.active` :30601 — not through `localhost:9200` or kubectl port-forward units. The CLI, audio devices, Spotify credentials and terminal rendering stay on the host.

- **In the active cluster:** OpenSearch (one node, derived indices), RabbitMQ, Argo Events and the read-only `karaoke-api` with its own `postgres:18-alpine`. Argo CD core in each cluster manages only that cluster. Obot/obot-mcp are single-instance (the tunnel token can register only one tunnel) and were cut over to green on 2026-11-29 with `scripts/kind_bg/migrate_obot.sh`; the blue deployments are scaled to 0 until blue retires.
- **On the host:** desktop tooling, Celery workers and the MCP server use the host Postgres `karaoke`, which was the seed source for the cluster DB. The in-cluster DB is backed up daily to the separate host DB `karaoke_k8s` by `karaoke-k8s-pgbackup.timer`.
- **Backups:** the single-node OpenSearch can be corrupted or wiped, so audio-derived indices are copied into Postgres (`vector_backup`) and a portable JSONL.gz, and whole indices are dumped by `os_dump.py` for blue/green switches. See [Blue/green kind upgrade](howto-blue-green-kind-upgrade.md).

```mermaid
flowchart TB
    subgraph Host[Linux host]
        CLI[karaoke / lyricsearch / music-index]
        Auth[~/.hermes/auth.json\nSpotify refresh token]
        Audio[PipeWire/Pulse sources\nmic + monitor]
        OSName[os.active.karaoke.internal:30920]
        MQName[mq.active.karaoke.internal:30567]
        HostPG[(host Postgres karaoke)]
        BackupPG[(host Postgres karaoke_k8s)]
    end

    subgraph Kind["Active kind cluster (green)"]
        OS[(OpenSearch single node\nderived indices)]
        RMQ[RabbitMQ]
        API[karaoke-api read-only]
        PG[(in-cluster Postgres 18)]
    end

    CLI --> OSName --> OS
    CLI --> MQName --> RMQ
    CLI --> Auth
    CLI --> Audio
    API --> PG
    PG -->|nightly pg_backup.sh| BackupPG
    OS -->|os_dump + vector_backup| HostPG
```

Switch and rollback are DNS-based (`scripts/kind_bg/switch.sh`, `rollback.sh`); a 2026-11-29 DNS-only drill flipped green → blue → green without copying data.
