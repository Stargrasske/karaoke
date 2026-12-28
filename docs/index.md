# Karaoke

Karaoke is a local terminal sing-along and lyric search platform.

It combines local music metadata, LRCLIB synced lyrics, optional Whisper transcription, Spotify playback position sync, live song identification through songrec, a PostgreSQL operational database, and optional OpenSearch vector indexes for semantic search/training experiments.

## What it provides

- `karaoke`: render time-synced lyrics in the terminal.
- PostgreSQL database: source of truth for known tracks, source URLs/URIs, lyrics, play/radio stats and backfill gaps. See [Database backend](database.md).
- `lyricsearch`: semantic "find the song that goes '...'" via lyric embeddings (OpenSearch-derived index).
- `music-index`: scan local audio files into OpenSearch when vector search/training indexes are wanted.
- OpenSearch vector indexes: optional derived metadata/lyrics/line vectors for semantic search, sentiment and timing-training experiments.
- Local operational cache: offline lyrics for known songs + play/discovery stats (no cluster needed).
- Live sync modes: Spotify position, microphone/room audio, laptop output monitor and continuous radio mode.

## Documentation map

- [Architecture](architecture.md): components, runtime modes and data flows.
- [Flows](flows.md): schemas for the detection, sample, record/decompile and
  lyric-rescue flows.
- [The TUI](tui.md): the player-aware Textual shell.
- [TUI visuals](tui-visuals.md): mood imagery, sentiment arc, rhythm bar and cartwheel.
- [Modes](modes/index.md): a page per mode — scan, spotify, browse, radio, record, sample.
- [Cache schema](cache-schema.md): the optional OpenSearch vector index and cache/id conventions.
- [Concepts & research](concepts/index.md): design notes and measured research — dashboard/mood visualizer, fingerprinting, dead-reckoned sync, RAG grounding, APU inference.
- [Local cache and stats](local-cache-and-stats.md): PostgreSQL source-of-truth schema, cached lyrics and `make stats`.
- [Vector search and training plan](archive/vector-search-plan.md): rebuild OpenSearch from PostgreSQL for semantic search, sentiment and timing experiments.
- [Artist vector retrieval prototype](artist-retrieval-benchmark.md): measured lexical vs kNN vs fused retrieval over the DJ artist cache.
- [API reference](api.md): generated from Python docstrings via mkdocstrings.
- [Workflow](workflow.md): operational project flow.
- [Smart playlists](smart-playlists.md): auto-generated Genre: and Smart: playlists refreshed with mood and CLAP flow.
- [Karaoke DJ & MCP](mcp-server.md): MCP server, AI DJ booth, and Cytoscape similarity graph.
- [Choosing the AI DJ model](dj-model-benchmark.md): benchmark of local Ollama models against the library (facts, speed, GPU load) and the recommended default.
- [Next-song suggestion weights](next-song-suggestion.md): the DJ booth's per-strategy fit formulas and the queue autopilot's whole-queue scoring, both validated against real radio DJ transitions.
- [Troubleshooting](troubleshooting.md): known runtime and setup issues.

## Quick start

```bash
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
make test
```

Build the docs locally:

```bash
make docs
```
