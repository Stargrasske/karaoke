# Concepts & research

Design notes and measured research behind the karaoke platform — the "why it works this way" pages, as distinct from the feature/how-to docs.

- [Karaoke dashboard & stage](karaoke-dashboard.md): the Vue 3 dashboard BFF (:8900), stage/TV view, and the generative mood visualizer (3D harmonic crystal, acoustic waveform superposition, mood pixel art).
- [songrec](songrec.md): the Shazam-compatible fingerprint client and its role across listen/radio/record modes.
- [Shazam-style audio fingerprinting](shazam-fingerprinting.md): how peak-pair hashing yields identity + offset, and the live-sync pitfalls.
- [Dead-reckoned lyric sync](dead-reckoned-lyric-sync.md): projecting a playhead from a fingerprint offset + monotonic clock when there is no player progress API.
- [RAG grounding for small LLMs](rag-grounding-small-llms.md): how retrieval + prompt shape make 0.6B-3B models answer factual DJ questions correctly.
- [APU LLM inference performance](apu-llm-inference-performance.md): GTT vs VRAM, memory-bandwidth-bound inference, and power-profile/heat tradeoffs on the Framework 13 APU.
- [Mood art](mood-art.md): the five picture sources (covers, feeling images, computed mosaic, mood still, pixel grid), how each is picked, and the known issues. Current; supersedes the older mood-imagery notes.
- [Playlist analysis](playlist-analysis.md): what a saved playlist's facts say (sort, tempo and energy arcs, genres, moods, keys), and why the AI write-up is split between two models.
