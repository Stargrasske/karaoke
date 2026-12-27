# Mood art: what the pictures are, and where they come from

Current as of 2026-12-27, tenth revision. On the stage (`/mood` on `:8765`) and in the dashboard (`/mood/embedded` on `:8900`), the visualizer runs on live desktop-monitor audio (`audio_analyser.py` via `parec`, with automatic gain control and synthetic fallback when idle) over `/ws/audio-analyser`. The room mic stays off by default and only feeds the VU meter when switched on by hand. Five modes are selectable via the mode pills: `MIX` (default), `RINGS`, `ASCII`, `KALEIDO`, and `PIXELS`. On `:8770`, `/` opens the live audio visualizer preview (`live_viz_html.py`) and `/static` keeps the static chord-picture viewer.

## The stage

The mood square on the stage shows one of five sources, chosen by endpoint. MIX and PIXELS draw the base image and the playing song's cover, described under [The stage's pixels](#the-stages-pixels).

| Source | Endpoint | Size | What it is | Random? |
|---|---|---|---|---|
| Playing song's cover | `/api/mood-cover-image?art_url=<url>&library=0` | the cover's own size, cut to a square on the stage | The album cover of the song playing. Never a library cover | no |
| Base image | `/api/mood-feeling-image` | 64 × 64 PNG | A scene from the mood's folder | yes, one file of the folder |
| Computed mosaic | `moodart.generate()`, used by `/api/mood-art` and the `moodframe` fallback | 64 × 64 | A colour field from the track's own analysis, no image file | no, deterministic per track |
| Mood still | `/api/mood-still` | 1920 × 1080 PNG | Rings, glow and a title plate, driven by key, BPM, energy, mood and chord | deterministic per query |
| Pixel grid | `/api/mood-pixels` | 32 × 32 JSON | The computed mosaic as cell values, for web clients | no |

MIX and PIXELS draw the mood image's pixels, moved by the beat, with the playing song's cover blended over them. MIX puts the rings visualiser around them, inside the circle; PIXELS draws no rings. Both fetch the cover with `library=0`, so a song without readable art shows the mood image alone.

## The stage's modes and live audio

- **Live desktop-monitor analyser (`src/karaoke/audio_analyser.py`).** Captures the PipeWire/PulseAudio speaker output monitor (`sample_audio.monitor_source()`, never the room mic) via `parec` at 22,050 Hz, computes 32 log-spaced FFT bands, spectral-flux onset, spectral centroid, and a zero-crossing-aligned 64-sample oscilloscope trace with adaptive auto-gain (AGC). Streams at ~30 fps over `/ws/audio-analyser` on `:8765`, `:8900`, and `:8770` (plus `GET /api/audio/frame`), auto-starting on first client and stopping after 15 s idle. Falls back smoothly to BPM/energy when silent.
- **MIX (default).** Curated nocturnal multi-stop concentric rings (`RING_PALETTES`, 6 mood palettes, mid/outer rings deformed by live 32-band FFT), a crisp 36 × 36 circular LED pixel-tile medallion harmonized with the active palette + 48 radial FFT rim ticks, a live oscilloscope + chord hybrid center wave, 3D triad crystal, bottom multi-strand glowing dot-wave terrain, and center diffraction starburst on audio onsets and chord changes.
- **RINGS.** Same curated FFT-reactive concentric rings, live oscilloscope/chord hybrid wave, 3D triad crystal, dot-wave terrain, and onset starburst without the inner pixel medallion.
- **ASCII.** Full-resolution cover-colored ASCII/Braille/Blocks audio matrix (` .:-=+*#%@`, ` ░▒▓█`, ` ⠀⠁⠃⠇⠏⠟⠿⡿⣿`, selected by mood) with concentric FFT wave ripples and a live oscilloscope ribbon.
- **KALEIDO.** Radial kaleidoscope mandala tunnel, electric gold/white particle tendrils, 3D dot-wave terrain, and onset diffraction starburst.
- **PIXELS (`mosaic`).** Clean 48 × 48 LED pixel-tile matrix using the playing song's cover alone (mood scene only as fallback, fetched with `library=0`, no random speckle or double-exposure), driven by coherent radial bass ripple and oscilloscope scanline shift (`coherentPixelWave` in `stage_view._PIXELS_MATH_JS`), stair-stepped 8-bit live oscilloscope, and segmented palette LED pixel-EQ bricks with gravity peak-hold caps.

## Base images

Each mood has two kinds of base image, 64 × 64 PNG:

- **Scenes** in `src/karaoke/static/images/moods/<mood>/`: `1.png` and `2.png` for each of the 27 moods, 54 files. `2.png` for every mood, and `1.png` for eight moods, come from `scripts/generate_mood_images.py`. The other 19 `1.png` files were added on 2026-09-27 (commit `85b8cdc`). The current script does not produce them, and git does not record how they were made. Do not describe them as hand-made. Some scenes already carry a pattern of their own: `energetic/2.png` is a spider-web of orange and blue rings with white spokes.
- **Ring images** `ring-01.png`, `ring-02.png` in `src/karaoke/static/images/moods-rings/<mood>/`: 54 files, made by `python -m karaoke.moodpic add-bases`. No AI model is involved. They are kept out of the stage's folder, because the stage's feeling endpoint serves every file in a mood folder, and these looked different from the scenes. They are used by the preview only (`base=ring` or `base=any`).

## The preview (port 8770)

`karaoke-moodpic.service` runs `karaoke.moodpic_web` on 127.0.0.1:8770. Open http://127.0.0.1:8770/ on this machine. The viewer follows the chord, mood and energy on stage, or you set them by hand.

A picture is built in `src/karaoke/moodpic.py` from four inputs, and is the same for the same inputs:

1. **Triad figure.** Each note of the chord is a coloured spoke from the centre, pointing round the circle by pitch class (the root at the top, clockwise), with a dot at its end. The colour follows the pitch (C is red, E green, G blue). A dark outline keeps the spoke visible on bright art. This is the same idea as the triad crystal in the stage's rings visualiser.
2. **Chord change.** The figure flashes at 0 s and settles to a steady level after 1.5 s. `since` is the number of seconds the chord has sounded.
3. **Rings.** Concentric rings in the mood's colour target (`moodart.MOOD_TARGETS`). They move outward with `since` (one ring every 2 s), and the chord only nudges their hue.
4. **Base.** A base image for the mood, scene or ring, chosen by `seed`. In `mix` mode it is shown whole, and the rings tint it by at most 30%.

Modes:

- `mix` (default): the base, the rings tint, and the triad figure on top. No cover.
- `rings`: the rings and the triad figure only.
- `mosaic`: the base, with a cached cover cut to a square and shown in 4 × 4-cell blocks. The blocks are the 30% nearest the triad's shape, so the cover follows the chord and changes when it does. Without a chord, the blocks are the brightest rings. The stage blends the playing song's cover over its mood picture instead (see [The stage's pixels](#the-stages-pixels)).

Without a chord (none on stage, or a name that cannot be read), the picture falls back to seed-driven rings and no figure, as before.

The endpoint and all parameters are in [api.md](../api.md#mood-pictures-http-and-tools).

### How `since` is measured

The stage state now gives `chord_since` (seconds the chord has sounded, from the chord timeline), `chord_root` and `chord_intervals`, so the stage's picture needs no estimate. While the stage is paused, its clock stops. The preview does not get `chord_since`. It keeps the time at which the stage first reported each change and uses that as the onset, so its `since` can lag the stage by a few seconds under load.

## Mood still (1920 × 1080)

`mood_still.render()` builds one still from a track's measured features: rings and glow around a centre, a title plate with artist, BPM, key and energy, and a palette fixed to the track's key. It is the only source with text, and the preview does not use it.

- Parameters: `mood`, `energy`, `bpm`, `key`, `genre`, `title`, `artist`, and optionally `elapsed` (seconds into the song, quantized to 0.1 s).
- The server keeps the last 32 PNGs, about 1.3 MB each.
- The palette follows the key, not the mood, so a "happy" still can be dark violet and red.

## Where it shows

- **Stage** (`:8765`): the mood square. MIX is the rings with the mood image's pixels and the cover inside them. PIXELS is the mood image's pixels with the cover blended in. RINGS is unchanged.
- **Dashboard** (`:8900`): `/mood/embedded` renders the same page in the dashboard process, so it shows the same MIX and PIXELS.
- **TUI**: the mood panel uses `moodframe.image_for()` in-process.
- **Preview** (`:8770`): the new API and the viewer. Not on stage.

## Code map

| File | What it does |
|---|---|
| `src/karaoke/audio_analyser.py` | live desktop-monitor `parec` FFT + oscilloscope analyser with AGC and idle auto-stop |
| `src/karaoke/live_viz_html.py` | `:8770/` live 4-mode audio-reactive visualizer preview page |
| `src/karaoke/moodpic.py` | the triad figure, rings, base choice, the three modes, `add_bases()` |
| `src/karaoke/moodpic_web.py` | `:8770` live visualizer (`/` and `/live`), static preview (`/static`), audio WS & image proxies |
| `src/karaoke/moodart.py` | `generate()` (computed mosaic), `mood_score()`, colour statistics, `MOOD_TARGETS` |
| `src/karaoke/moodframe.py` | cover pool, scoring, thumbnail cache, `warm_thumbnails()`, `image_for()` |
| `src/karaoke/mood_still.py` | 1920 × 1080 generative still (`render()`) |
| `src/karaoke/coverart.py` | decodes a cover with ffmpeg (`sample()`, with `square=`), art cache dir |
| `src/karaoke/ctrl_api.py` | the stage endpoints, `FEELING_FALLBACKS`, the startup warm-up |
| `src/karaoke/dashboard_api.py` | the `:8900` proxies |
| `scripts/generate_mood_images.py` | the registered scene images |
| `src/karaoke/static/images/moods/` | 54 scene images |
| `src/karaoke/static/images/moods-rings/` | 54 ring images (preview only) |

## History

1. Eight rows of text in the TUI mood square, one word per row.
2. A computed gradient per track (`moodart.generate`), the mood square's only picture.
3. A cover pool scored by mood, with the computed gradient as fallback.
4. Pixel-art scenes for each mood, served next to the covers.
5. A generative still (1.10.0) for the stage, with a key-based palette and song position.
6. A 64 × 64 sound-reactive mosaic (the `PIXELS` view in older notes) and `/api/mood-art`, which flips between the two.
7. A first preview on `:8770`: rings from the colour target, square-cropped covers, and ring base images. Covers were mixed in per cell at random, which read as speckle.
8. The current preview: the triad figure drawn from the chord on stage, a flash at each change, covers only in blocks around the triad in `mosaic` mode, and the ring images kept off the stage.
9. The beat pixels replaced the cover mosaic in MIX and PIXELS. A chord-driven cover design in PIXELS was tried and dropped.
10. The stage showed no cover after the random cover was dropped. The playing song's cover is back, blended over the scene and fetched with `library=0`, so no library cover reaches the stage.

## Known issues

- **The figure competes with some base images.** `energetic/2.png` already has spokes, so the triad has to share the picture with the scene's own pattern.
- **The change flash is subtle.** Full brightness at 0 s and 0.6 at steady. It reads in side-by-side frames, but not at a glance on a moving picture.
- **Rings-only colours look flat.** The colour is the mood's target, so `happy` is yellow-olive. The colour was kept at your request, not tuned.
- **Thin lines at small grids.** At 16 cells the spokes are one cell wide and mostly disappear.
- **The audio visualiser is the rings, and it follows the song, not the room.** The waveform's shape comes from the chord. The waveform's height and the pixels take their strength from `soundPower`: the song's energy and the timeline's sound level, plus the beat. The sound level steps at the timeline's segment boundaries, and 62% of stored timelines have one segment, so for those tracks it is constant. Nothing draws a spectrum from the audio yet. The room mic is off by default; when someone switches it on by hand, the VU bars show the room level, and no visual reads it.
- **The moves are small.** 3 cells at most on a full beat. `BEAT_MOTION_CELLS` tunes it.
- **The preview's `since` lags.** It is measured from stage polls, which can take a few seconds under load. The stage's own picture uses `chord_since` and does not lag this way.
- **Stage cover load time.** The cover takes seconds to arrive under load (5.8 s once, with the machine swapping). Until it arrives, the scene shows alone.
- **Cover pool shape.** Of 935 cached covers, 585 are 16:9, and 70 of those have black side bars. Scoring uses colour only, not content.
- **`/api/health` is slow under load.** It answered in 14 s at 14:22, while `/api/stage/state` answered in 0.2 s at the same time. The dashboard probe gives up at 1.5 s, so the dashboard shows the stage API red.

## Reference: a music visualizer (inspiration only)

- Source: the visualizer for Jefferson Airplane's "White Rabbit (slowed + reverb)", on the Jefferson Airplane channel: https://www.youtube.com/watch?v=2KWTyBYybEs (2:51, 854 × 480).
- Rights: a third-party music video. The rights stay with the rights holder. The stills are for reference only and are not in the repository.
- Capture: on the YouTube website, in a browser, muted. At each sampled time the player was seeked and a screenshot taken. Nothing was downloaded.
- Usable range: 0 to 62 s. From 63 s the player shows "Something went wrong. Refresh or try again later." Frames from 63 to 127 s are not kept. Nothing after 127 s was captured.
- Provenance: the frames are unaltered screenshots. The contact sheets were assembled by a script, with time labels added and the frames resized.

### Samples

Two contact sheets with time labels: `docs/concepts/mood-art-reference/sheet-0-6s.jpg` (0 to 5.5 s, one frame every half second) and `sheet-4-60s.jpg` (4 to 60 s, one frame every 4 seconds).

All 103 usable frames are in `docs/concepts/mood-art-reference/frames/`, named by time (for example `t036.000s.jpg`). They run eight a second from 0.25 to 5.875 s, then one a second from 6 to 62 s. The two black frames at 0 and 0.125 s are left out. The folder is gitignored, so none of these files are in the repository.

What they show:

- 0 to 6 s: black at 0 s. From about 1 s, a dark navy field with warm orange and red filaments, blue at their edges, that rise and fold into loops. The motion is smooth, with a hard change at about 5.5 s. The frame-to-frame motion has no clear repeat (strongest correlation 0.19), so no steady beat shows here.
- 8 to 32 s: a dark red field. At 8 s it has faint orange dots in a grid. From about 12 s, white and yellow jagged strands gather at the left and centre, grow and move.
- 36 to 48 s: from about 36 s, a radial stripe field in blue, green, magenta and red, radiating from the centre. A band of wavy, vibrating lines runs along the bottom edge. At 44 s a bright white line figure fills the left side.
- 52 to 60 s: a white starburst with long thin spikes, low in the frame, over the stripes. At 56 s it is smaller and sits over concentric rings.

Ideas for us (none built):

1. A starburst that flashes on strong beats, with its spike length set from the sound level.
2. A radial stripe layer behind the mood picture, coloured by the mood and moving with the energy.
3. A band of vibrating lines along the bottom edge, its height from the sound level. The VU meter already shows the level in bars; this would be a larger visual.

Where we differ: our stage moves the mood image's own pixels with the beat and blends the playing song's cover in. The reference builds its look from generated effects: stripes, starbursts and strands. With the video muted, its cuts cannot be checked against the music.

Drafted with AI assistance. Review before anything is pushed.

## Checks

2026-12-27, the preview, read with the vision tool at native size:

- Chord C, mood `happy`, scene base, mix, 0 s, 0.6 s and 3 s after the change: the base scene is readable, the three spokes and dots are clear, the 0 s frame is brighter, and there is no speckle.
- Chord C, Am, F and G7 at 3 s: each triad differs, and the base shows in each. G7 has four notes and reads busier.
- Mosaic, `happy`, Am and C: the cover sits in blocks around the triad, and the block area changes between the two chords. A reviewer would still say the cover blocks are coarse at 64 cells.
- Scenes against ring images for six moods: the rings take the mood's colour and do not look like noise. They look different from the scenes.
- Stage, 12 requests to `/api/mood-feeling-image?mood=sad`: only scene images (6 of `1.png`, 6 of `2.png`).
- Stage, live, 2026-12-27, browser-agent screenshots, mic off (the default): no getUserMedia call on load or after a page click, and the label reads ENABLE ROOM MIC [R]. The VU panel reads (energy + sound level) / 2 from the stage state: 56% in the 0 to 30 s segment and 81% in the 30 to 60 s segment of Wavves, Demon To Lean On (2013). PIXELS: 134 of 211 frames changed in 3.5 s. MIX shows the rings and the mosaic inside the circle (vision check). No script errors.
- Stage, after the cover came back: the browser agent reads `coverLoaded` true on `/mood`. Whether the cover is recognisable inside the 64-cell mosaic was not confirmed by eye.
- The rings visualiser in the stage script is identical to its version before the chord switch.
- `tests/test_stage_pixels.py`: the pixel math in Node (no motion gives the image back; a moved cell takes its neighbour's colour; a lift moves channels towards white; moves stay inside the image), and the page fetches only the playing song's cover (`library=0`) and never reshuffles. `tests/test_playing_song_cover.py`: `library=0` never sends a library cover, and the dashboard's card reads its artwork from the player's file, so a slow stage API does not blank it.

Earlier the same day: the feeling image for `angry` is a fire field with sparks, readable at 64 px. The cover sample for `sad` is a 1280 × 720 frame with black side bars.

The samples are in `~/.hermes/cache/scratch/moodpic/`. They are not committed.
