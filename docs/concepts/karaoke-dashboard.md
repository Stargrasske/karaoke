# Karaoke dashboard & stage

The browser dashboard is a Vue 3 SPA (`src/karaoke/webapp/src/`) served by a FastAPI backend-for-frontend, `src/karaoke/dashboard_api.py`, on `http://127.0.0.1:8900` under `karaoke-dashboard.service`. The BFF aggregates the control API (:8765), the read-only library API (:8000), the [karaoke MCP server](../mcp-server.md) (:8888), OpenSearch artist cache, and Ollama DJ chat (:11434). It is the main "Stage & AI DJ" surface of the platform, separate from the terminal TUI and the Web TUI (:8001).

## Stage view & Mood Visualizer
`src/karaoke/stage_view.py` provides:
1. **Full-screen Stage / TV view** (`/stage` or `/tv` on `:8765`): broadcasts playhead position, scrolling lyrics, word highlights, BPM, audio mood, and the up-next queue via SSE stream `/api/stage/stream`.
2. **Generative Mood Reactive Visualizer** (`/mood` on `:8765`, and embedded on the dashboard hub via `/mood/embedded` on `:8900`): a 60 FPS HTML5 canvas engine that renders musical harmony, tempo, lyrics, and acoustic intensity across three switchable modes:
   - **`RINGS`**: concentric radial energy rings and starburst rays.
   - **`PIXELS`**: 64×64 sound-reactive pixel-art mosaic mapped to song feeling and album cover.
   - **`MIX`**: concentric rings with composite sound-reactive pixel mosaic.

### 2026-12-07 Visualizer & Acoustic Architecture Overhaul

#### 1. 3D Rotating Triad Harmonic Crystal
- Chords are parsed into physical pitch-class intervals from `src/karaoke/chords.py` (`CHORD_INTERVALS_MAP`):
  - Major $(0, 4, 7)$, Minor $(0, 3, 7)$, Dominant 7th $(0, 4, 7, 10)$, Diminished $(0, 3, 6, 9)$, etc.
- In 3D pitch space, the notes of the triad form a glowing 3D geometric crystal rotating in real perspective around the center playhead:
  - Angle $\theta_k = 2\pi \cdot (\text{semitone}_k / 12)$ on the chromatic pitch circle.
  - Elevation $Z_k = (\text{semitone}_k - 6) \cdot 6.0$.
  - Projected via $X/Y$ perspective projection ($scale = D / (z + D)$).
- Features glowing node spheres for each voice in the chord, translucent harmonic face shading, and resonant neon edges.

#### 2. Beat-Correlated X-Axis & Center Chord Flash
- **Linear Beat Correlation**: the $X$-axis linearly maps to musical beats based on measured BPM:
  $$\text{beatAtX} = \text{currentSongBeat} + \left( \frac{x - c_x}{W} \right) \cdot 8.0$$
  Exactly 8 musical beats (2 bars in 4/4) span the screen, with rhythmic beat ticks pulsing along the ribbon on downbeats.
- **Center Playhead ($x = c_x$)**: the current moment is locked in the middle of the screen.
- **Chord Change Flash**: when a new chord strikes, the waveform and 3D crystal flash white-hot (`chordFlashIntensity = 1.0` decaying over ~320ms), emitting an expanding circular shockwave pulse and crossfading smoothly across the center playhead.

#### 3. Acoustic Chord Waveform Superposition
- Rather than an arbitrary sine wave, the ribbon represents the true acoustic physics of the chord by summing the fundamental sinusoids and instrument harmonics of each voice:
  $$y(x, t) = \frac{1}{\sqrt{N}} \sum_{v=0}^{N-1} \left( \sin(\theta_v) + 0.28\sin(2\theta_v) + 0.10\sin(3\theta_v) \right)$$
- Multi-voice resonance traces float behind the main composite ribbon, showing where individual notes sit in the harmonic spectrum.
- **Volume / Intensity Amplitude**: amplitude scales dynamically with audio energy, real-time sound power, beat drops, and room microphone input:
  $$\text{volumeLevel} = \operatorname{clamp}(0.12 \dots 1.0, \; 0.65 \cdot \text{soundPower} + 0.40 \cdot \text{energy} + 0.32 \cdot \text{beatPulse} + 0.35 \cdot \text{roomMic})$$

#### 4. High-Contrast Dark-Mode Lighting
- **Song Signature Palette**: every track computes a deterministic hash of its artist and title, ensuring every song receives its own distinct vibrant base hue rather than defaulting to purple.
- **Dynamic Lyric Tinting**: as lyrics scroll, each active line and highlighted word dynamically shifts the inner ring and ribbon hue.
- **Balanced Opacity**: concentric ring opacities are locked to a minimum of **0.48–0.90** with dark silhouette under-halos, eliminating center white-out burnout and making outer rings razor-sharp against the deep cosmic background (`rgb(12, 12, 18)` to `rgb(4, 4, 8)`).

## Mood Pixel Art & Cover Proxy Fixes

1. **CORS Tainted-Canvas Resolution**:
   - *Problem*: `/api/mood-cover-image` and `/api/art` returned `307 Redirect` to external Spotify CDN URLs (`https://i.scdn.co/...`). When the HTML5 canvas drew the image and called `coverCtx.getImageData()`, browsers threw `SecurityError: The operation is insecure`, crashing the mosaic layer and displaying "no base image".
   - *Fix*: `src/karaoke/ctrl_api.py` now downloads remote covers server-side, caches them locally under `~/.local/share/karaoke/art/spotify_<hash>.jpg`, and serves local binary bytes directly with `200 OK` and `Cache-Control: public, max-age=86400`.
2. **Procedural Base Image Fallback**:
   - If a song has no cover art anywhere, `moodart.generate(64, 64)` automatically creates a generative mood art image so the mosaic always has a base image.
3. **Unsynced Lyrics Guard**:
   - `src/karaoke/stage_view.py:379` previously compared `t <= position_s` where `t` was `None` for plain unsynced lyrics, raising a `TypeError` and 500 error on `:8765`. Guarded with `if t is None: continue`.

### Mood Pixel Art Roadmap & To-Dos
- [ ] **WebGL Shader Pipeline**: migrate the 64×64 software mosaic buffer to an offscreen WebGL shader pass to allow 128×128 or 256×256 particle mosaics with zero CPU overhead.
- [ ] **Offline Album Art Backfill**: cron script to scan tracks missing local album art and pre-populate `~/.local/share/karaoke/art/` from Spotify / Cover Art Archive.
- [ ] **Interactive Chord Inspector**: option in stage view to click or hover over the 3D triad to inspect chord voicing, Roman numeral function, and cadential resolution.

## Desktop app window
`scripts/karaoke-dashboard-app.sh` starts the dashboard service if `/api/health` is down, then launches Chrome with `--app=http://127.0.0.1:8900`, a dedicated `--user-data-dir` and `--class=karaoke-dashboard`. `make desktop-install` renders `deploy/desktop/karaoke-dashboard.desktop.in` into `~/.local/share/applications`; `StartupWMClass=karaoke-dashboard` gives it its own dock icon on COSMIC/Wayland. `appShortcuts.js` gates browser-chrome shortcuts (Ctrl+T/N/…) on `(display-mode: standalone)` so they stay inside the app window. Chrome is used because Firefox has no app/SSB mode.

## Operations
The dashboard is one of the units under `karaoke.target`; `make dashboard-build` rebuilds the static SPA served from `webapp_dist` (no service restart needed). Since the 2026-11-28 blue/green switch it reaches the active cluster through `*.active.karaoke.internal` names, not the old port-forwards — see [Blue/green kind upgrade](../howto-blue-green-kind-upgrade.md).
