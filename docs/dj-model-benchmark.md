# Choosing the AI DJ model (benchmark)

The dashboard AI DJ booth (`POST /api/dj/chat`, :8900) answers questions about the
song on stage: key and BPM, mood, chords, the band, and what to play next. It runs on a
local Ollama model. `scripts/bench_dj_models.py` measures which model does this best on
this machine. It goes through the real DJ path (retrieved facts, system prompt, SSE
stream) and scores every answer against the library, not by eye.

## Recommended model

**On this host the default is `qwen3:4b-instruct` since 2026-11-29**, set through the
`KARAOKE_DJ_MODEL` drop-in described below. The repository's built-in fallback is still
`qwen2.5:3b` (released as the default in 1.12.0), so a fresh install without the drop-in
keeps the faster model. On one song per smart playlist (58 songs, 5 questions each) the
original default answered 100% of the questions correctly, with a median of 2.6 s for a
full answer and 2.2 GiB of GPU memory.

| model | facts correct | first word | full answer | GPU memory |
|---|---|---|---|---|
| **qwen2.5:3b** | **100%** | 1.8 s | **2.6 s** | 2.2 GiB |
| qwen3:0.6b | 100% | 3.0 s | 3.4 s | 1.3 GiB |
| llama3.2:3b | 98% (suggest 92%) | 1.7 s | 3.0 s | 2.9 GiB |

A 12-song screen of lesser-known models (same run, `qwen2.5:3b` as baseline) found
nothing better:

| model | facts correct | full answer (vs qwen2.5:3b 5.9 s in that run) |
|---|---|---|
| granite4:micro-h, granite3.3:2b | 100% | ~11 s |
| phi4-mini:3.8b | 99% | 8.8 s |
| gemma3:4b | 99% | 17.7 s |
| gemma3:1b | 76% (mood 42%) | 3.4 s |

The second 12-song screen on 2026-11-29 closed the remaining shortlist (`balanced` profile, AC, baseline in the same run):

| model | facts | median TTFT | median total | note |
|---|---|---|---|---|
| `qwen2.5:3b` (baseline) | **100%** (57/57) | 2.2 s | 5.3 s | one baseline for comparison |
| `qwen3:4b-instruct` | **100%** (57/57) | 2.0 s | 4.1 s | fastest perfect model in this screen |
| `ministral-3:3b` | 97% | 1.8 s | 9.7 s | suggest 85% |
| `hermes3:3b` | 97% | 1.6 s | 5.0 s | suggest 88% |
| `smollm2:1.7b` | 92% | 1.2 s | 4.0 s | suggest 71%, one BPM miss |
| `llama3.2:1b` | 85% | 0.6 s | 1.9 s | suggest 38% |
| `exaone3.5:2.4b` | 91% | 1.4 s | 4.3 s | suggest 56% |

A full 58-song confirmation of the two perfect screeners was run the same day:

| model | facts | median TTFT | median total | max GPU mem | errors |
|---|---|---|---|---|---|
| `qwen2.5:3b` | **100%** (279/280) | 1.9 s | 4.4 s | 4.1 GiB | 0 |
| `qwen3:4b-instruct` | **100%** (280/280) | 2.5 s | 5.8 s | 5.7 GiB | 0 |

A clean retry the same day, after host memory had recovered (13 GiB free / 17 GiB available, `balanced`, AC), produced a **fair** comparison:

| model | facts | median TTFT | median total | max GPU mem | errors |
|---|---|---|---|---|---|
| `qwen2.5:3b` | 99% (278.5/280) | 1.4 s | **2.4 s** | 3.6 GiB | 0 |
| `qwen3:4b-instruct` | **100%** (280/280) | 1.9 s | 4.0 s | 5.1 GiB | 0 |

The two baseline misses were genuine: one `suggest` used `[Nirvana - Aneurysm]` instead of the required `[QUEUE: …]` tag, and one `key_bpm` said "B key" without major/minor. `qwen3:4b-instruct` was perfect in all three of its runs (screen, pressured full, clean full) but costs ~1.6 s more per answer and ~1.5 GiB more GPU memory. On 2026-11-29 the host default was deliberately switched to `qwen3:4b-instruct` to take the perfect accuracy despite the latency; the repository fallback remains `qwen2.5:3b`. Avoid "thinking" models (`qwen3` base tags, `deepseek-r1`, `lfm2.5-thinking`) for a live DJ: they spend 10-70 s before the first visible word, and the 8B ones take about a minute per answer.

Reports: `~/.local/share/karaoke/bench/dj-models-20261129-111902-resume-unscreened.*`, `dj-models-20261129-120323-resume-final.*` (memory-pressured) and `dj-models-20261129-130613-resume-final-clean.*` (clean).

### After the fused artist retriever was wired in (2026-11-29 16:51)

Full 58-song run (`balanced`, AC, 9.4 GiB available). The live runtime default was
`smollm2:1.7b` before the dashboard restart needed to load the new code; that runtime
choice was restored with `POST /api/dj/models` before the benchmark. The persistent
drop-in remains `qwen3:4b-instruct`.

| model | facts | median TTFT | median total | max GPU mem | errors |
|---|---|---|---|---|---|
| `smollm2:1.7b` (runtime default) | 89% (248.2/280) | 1.1 s | **3.7 s** | 5.8 GiB | 1 (chords timeout) |
| `qwen3:4b-instruct` | **100%** (279.5/280) | 2.0 s | 5.0 s | 5.3 GiB | 0 |

| model | key_bpm | mood | chords | artist | suggest |
|---|---|---|---|---|---|
| `smollm2:1.7b` | 93% | 91% | 93% | 98% | 69% |
| `qwen3:4b-instruct` | **100%** | **100%** | **100%** | 99% | **100%** |

`qwen3:4b-instruct`'s only low score was one artist answer with 1/2 members
(Django Reinhardt / Stéphane Grappelli), one of the four known retrieval misses in
the artist-rag benchmark; the small model's single error was a `chords` timeout,
not a wrong answer. Report: `dj-models-20261129-165142-smart-playlists.{md,json}`.

### Top four on suggest, on two lists (2026-12-26, balanced, AC)

The four models with the highest recorded suggest scores in the screens above were run on one song each from `Decade: 1970s` (Kraftwerk, Europa Endlos) and `Genre: Progressive Rock` (Faust, Die Entscheidung): qwen3:4b-instruct (suggest 100%), llama3.2:3b (92%), hermes3:3b (88%) and ministral-3:3b (85%). `qwen2.5:3b`, the repository fallback, was added as the baseline; it has no recorded suggest score. Profile `balanced`, on AC. Report: `dj-models-20261226-230928-suggest-top4-70s-prog-balanced.{md,json}`.

| model | facts | median TTFT | median total | GPU mem max |
|---|---|---|---|---|
| `qwen3:4b-instruct` | 100% (10/10) | 2.6 s | 4.7 s | 6.0 GiB |
| `llama3.2:3b` | 100% (10/10) | 2.3 s | 4.6 s | 5.2 GiB |
| `hermes3:3b` | 100% (10/10) | 2.2 s | 5.2 s | 5.1 GiB |
| `ministral-3:3b` | 100% (10/10) | 4.3 s | 21.6 s | 6.3 GiB |
| `qwen2.5:3b` | 100% (10/10) | 4.9 s | 7.7 s | 4.3 GiB |

Every suggest pick resolved to a library track other than the playing one. Read this table with its limits:

- Two tracks is too few to separate the models. All five are perfect, so this run does not rank accuracy. It shows that each model handles these two lists, and gives speed on them.
- Answer length was not recorded in this run, so the speed figures are not compared at equal length. `ministral-3:3b` is the slowest on total time (21.6 s median), and its suggest answer took 24 to 32 s on the two tracks.
- Faust has one listed member (Rudolf Sosna), so its artist question checks one name. Kraftwerk's artist question has five members.

### Setting the default

```bash
# persistent (survives restarts)
mkdir -p ~/.config/systemd/user/karaoke-dashboard.service.d
printf '[Service]\nEnvironment="KARAOKE_DJ_MODEL=qwen3:4b-instruct"\n' \
  > ~/.config/systemd/user/karaoke-dashboard.service.d/dj-model.conf
systemctl --user daemon-reload && systemctl --user restart karaoke-dashboard.service

# runtime only (the dashboard's model dropdown does the same)
curl -X POST http://127.0.0.1:8900/api/dj/models -H 'Content-Type: application/json' \
  -d '{"model":"qwen3:4b-instruct"}'
```

## Running the benchmark

```bash
make bench-dj MODELS="qwen2.5:3b llama3.2:3b"              # one song (TRACK=74 by default)
make bench-dj-smart MODELS="qwen2.5:3b gemma3:4b" MAX=12  # quick screen: 12 songs spread over smart playlists
make bench-dj-smart MODELS="qwen2.5:3b gemma3:4b"         # full: one analysed song per smart playlist
.venv/bin/python scripts/bench_dj_models.py --rescore <run>.json   # re-score a saved run, no model calls
```

`--smart-playlists [REGEX]` picks, per smart playlist, a track that has key, BPM, a mood
timeline and chords (preferring an artist with a member list); each track and artist is
used once. Reports land in `~/.local/share/karaoke/bench/dj-models-<stamp>-<label>.{md,json}`
and are saved after each model, so an interrupted run keeps its results.

Each model is unloaded before the next, so the cold-load time is separate. During every
answer the script samples CPU %, load, RAM, GPU busy % and GPU memory (VRAM + GTT).

### What is scored

| question | correct when the answer contains |
|---|---|
| key_bpm | the key (enharmonics and the Camelot code accepted) and the BPM within ±3 ("162 BPM", "BPM is a steady 162", or a bare number in a short answer) |
| mood | the dominant feeling or quadrant from `track_moods` |
| chords | 2 of the 6 most-used chords from `track_chords` |
| artist | 2 band members from the artist cache (1 for a single-member act) |
| suggest | exactly one `[QUEUE: Artist - Title]` that is a real library track other than the playing one |

A question with no ground truth in the library (no member list, no chords) scores `n/a`
and is left out of the totals; it is not counted as wrong.

### Suggest is deliberately strict

The DJ prompt hands the model ready-to-copy `[QUEUE: Artist - Title]` lines from
`suggest_next_tracks`, and every one of those lines resolves through the same
`find_track_id` / `find_track_id_relaxed` path the scorer uses. The scorer requires
**exactly one `[QUEUE: …]` tag** naming a library track other than the playing one:
the dashboard only queues tagged suggestions, so a bare `Artist - Title` in prose
scores 0 even when that track is in the library.

In the 2026-11-29 screen, every "not in library (invented?)" note was a model
deviation, not a scorer bug: swapped artist/title (`Reducer - Pigs Pigs…` for the
library's `Pigs Pigs Pigs Pigs Pigs Pigs Pigs – Reducer`), a typo
(`fluorescents adolescent` vs the library's `flourescent adolescent (2007)`), a
wrong artist (`Florence + The Machine – The Scientist` is a Coldplay song), or a
real-world song absent from this library (`Metallica – The Thing That Should Not
Be`, `Depeche Mode – Everything Counts`). Don't loosen the scorer to accept those,
or the benchmark stops measuring whether the DJ copies the grounded queue line.

## What the benchmark found in the DJ itself

When several models fail on the **same songs**, the cause is the tooling, not the models.
The benchmark found four such bugs, all fixed in 1.12.0:

- The "current track analysis" fact selected a column that doesn't exist, so it failed
  silently and the model got no key/BPM/chords.
- The uploader-name repair turned "The Slits - Typical Girls" into the band "Girls".
- When the artist had no exact entry in the artist cache, `dj_chat_endpoint` blanked the
  playing artist, so for duos and "feat."/"aka" credits the model was told nothing was
  playing.
- Fuzzy OpenSearch searches on the question text ("after", "song") put unrelated artists
  next to the real recommendations, and small models mixed them into invented picks.

The prompt now leads with the verified facts, skips the fuzzy searches for analysis and
suggestion questions, and lists the recommendations as ready-to-copy
`[QUEUE: Artist - Title]` lines (current song already excluded). With these changes
`qwen3:0.6b` went from 1/5 to 5/5 on the reference song.

## Hardware notes (Framework 13, Ryzen AI 300, Radeon 890M)

- **Power profile:** `performance` boosts the GPU to 2.7 GHz, reaches ~100 °C and
  throttles to ~1.4 GHz within seconds. It is up to 45% slower than `balanced` for
  sustained use. `power-saver` is only 2-4% slower than `balanced` and runs ~12 °C
  cooler.
- **GPU memory:** the models run 100% on the GPU from GTT (shared system RAM, ~15 GiB,
  `ttm.pages_limit`), not from the 512 MiB BIOS VRAM carve-out. Raising GTT to 24 GiB did
  not change tokens/s, because the APU is memory-bandwidth bound. Use `amdgpu_top` to see GTT;
  COSMIC Monitor only shows the carve-out.
- After hours of load the laptop heat-soaks and absolute times can double. Compare speeds
  within one run, and always include the current default as the baseline.

See also [Configure AI providers](howto-configure-ai-providers.md) and
[Karaoke DJ & MCP](mcp-server.md).
