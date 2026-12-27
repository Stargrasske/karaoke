# Mood art: what the pictures are, and where they come from

Current as of 2026-12-27, fifth revision. On the stage, MIX is the rings visualiser with the classic mosaic inside its circle, as before. PIXELS shows the chord's triad in cover pixels on a 128-cell grid. RINGS is unchanged. The preview on port 8770 shows the triad picture for trying inputs by hand. The concept has changed many times (see [History](#history)); this page says what the code does now.

## The stage

The mood square on the stage shows one of five sources, chosen by endpoint. PIXELS does not use this table; it draws the triad picture described under [The stage's PIXELS](#the-stages-pixels).

| Source | Endpoint | Size | What it is | Random? |
|---|---|---|---|---|
| Cover from the pool | `/api/mood-cover-image` | the cover's own size | A cached album cover, scored against the mood by colour | yes, among close scores |
| Base image | `/api/mood-feeling-image` | 64 × 64 PNG | A scene from the mood's folder | yes, one file of the folder |
| Computed mosaic | `moodart.generate()`, used by `/api/mood-art` and the `moodframe` fallback | 64 × 64 | A colour field from the track's own analysis, no image file | no, deterministic per track |
| Mood still | `/api/mood-still` | 1920 × 1080 PNG | Rings, glow and a title plate, driven by key, BPM, energy, mood and chord | deterministic per query |
| Pixel grid | `/api/mood-pixels` | 32 × 32 JSON | The computed mosaic as cell values, for web clients | no |

MIX draws the rings visualiser with the classic mosaic inside its circle. The mosaic mixes the cover and the base image cell by cell, at random, on a 64-cell grid (`stage_view.reseedPixelRandomizer`, seed 1337). The images reload every 9 beats, so the pattern follows the beat, not the chord. The stage page does not call `/api/mood-art`.

## The stage's PIXELS

PIXELS draws the chord's triad in cover pixels. `KARAOKE_STAGE_PIXELS=classic` in the service environment restores the old 64-cell random mosaic.

- The base is the mood's scene, drawn soft over the whole square.
- The blocks where the cover shows are the 30% of 4 × 4-cell blocks nearest the chord's triad: the same rule as the preview's mosaic (`moodpic._triad_mask`). They are rebuilt only when the chord changes.
- Inside those blocks the cover is drawn cell by cell on a 128 × 128 grid (`PIXEL_GRID`, was 64). On a 720 px stage a cell is about 5.6 px and a block about 22 px.
- The cover is square-cropped and read once per cover, not every frame.
- At each chord change the cover lifts towards white by up to 45%, settling over 1.5 s.
- No chord: the base alone.
- The base and cover reload on a song or mood change only, not every 9 beats.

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
- `mosaic`: the base, with a cached cover cut to a square and shown in 4 × 4-cell blocks. The blocks are the 30% nearest the triad's shape, so the cover follows the chord and changes when it does. Without a chord, the blocks are the brightest rings. The stage's PIXELS uses the same block rule, at 128 cells with the cover per cell (see [The stage's PIXELS](#the-stages-pixels)).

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

- **Stage** (`:8765`): the mood square. MIX is the rings visualiser with the classic mosaic. PIXELS is the triad picture. RINGS is unchanged.
- **Dashboard** (`:8900`): `/mood/embedded` renders the same page in the dashboard process, so it shows the same MIX and PIXELS.
- **TUI**: the mood panel uses `moodframe.image_for()` in-process.
- **Preview** (`:8770`): the new API and the viewer. Not on stage.

## Code map

| File | What it does |
|---|---|
| `src/karaoke/moodpic.py` | the triad figure, rings, base choice, the three modes, `add_bases()` |
| `src/karaoke/moodpic_web.py` | the `:8770` API and viewer, the chord onset from stage states |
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
9. The chord logic first went into MIX, which replaced the rings visualiser. It went back: MIX is the rings visualiser again, and the chord logic moved to PIXELS on a 128-cell grid.

## Known issues

- **The figure competes with some base images.** `energetic/2.png` already has spokes, so the triad has to share the picture with the scene's own pattern.
- **The change flash is subtle.** Full brightness at 0 s and 0.6 at steady. It reads in side-by-side frames, but not at a glance on a moving picture.
- **Rings-only colours look flat.** The colour is the mood's target, so `happy` is yellow-olive. The colour was kept at your request, not tuned.
- **Thin lines at small grids.** At 16 cells the spokes are one cell wide and mostly disappear.
- **MIX's pixels are still the old 64-cell mosaic.** The rings visualiser and the mosaic are both drawn, as before. The mosaic has not moved to the triad logic or the 128 grid. Say if it should.
- **The preview's `since` lags.** It is measured from stage polls, which can take a few seconds under load. The stage's own picture uses `chord_since` and does not lag this way.
- **Stage cover stretch.** On the stage, covers are stretched to 64 × 64 without a crop. The preview crops them.
- **Cover pool shape.** Of 935 cached covers, 585 are 16:9, and 70 of those have black side bars. Scoring uses colour only, not content.
- **`/api/health` is slow under load.** It answered in 14 s at 14:22, while `/api/stage/state` answered in 0.2 s at the same time. The dashboard probe gives up at 1.5 s, so the dashboard shows the stage API red.

## Checks

2026-12-27, the preview, read with the vision tool at native size:

- Chord C, mood `happy`, scene base, mix, 0 s, 0.6 s and 3 s after the change: the base scene is readable, the three spokes and dots are clear, the 0 s frame is brighter, and there is no speckle.
- Chord C, Am, F and G7 at 3 s: each triad differs, and the base shows in each. G7 has four notes and reads busier.
- Mosaic, `happy`, Am and C: the cover sits in blocks around the triad, and the block area changes between the two chords. A reviewer would still say the cover blocks are coarse at 64 cells.
- Scenes against ring images for six moods: the rings take the mood's colour and do not look like noise. They look different from the scenes.
- Stage, 12 requests to `/api/mood-feeling-image?mood=sad`: only scene images (6 of `1.png`, 6 of `2.png`).
- Stage, live, 2026-12-27: MIX shows the rings visualiser with the mosaic inside its circle. PIXELS shows the base with the cover in blocks shaped like the chord's triad (A7 at the time). No script errors in either mode. Frame rate in a headless browser on this machine: 48 in MIX, 80 in PIXELS.
- The rings visualiser in the stage script is identical to its version before the chord switch.
- The cover on that track was a 150 × 83 image with almost no variation, so its area in PIXELS is close to flat.
- `tests/test_stage_chord_picture.py`: the block mask matches `moodpic._triad_mask` at 128 cells (every block count the same, at least 99% of blocks agree); the overlay keeps the cover inside the mask only; the flash is full at 0 s and gone at 1.5 s.

Earlier the same day: the feeling image for `angry` is a fire field with sparks, readable at 64 px. The cover sample for `sad` is a 1280 × 720 frame with black side bars.

The samples are in `~/.hermes/cache/scratch/moodpic/`. They are not committed.
