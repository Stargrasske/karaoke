# Mood art: what the pictures are, and where they come from

Current as of 2026-12-27. This page replaces the older notes on mood imagery in `tui-visuals.md` and the "Mood Pixel Art" section of `karaoke-dashboard.md`. The concept changed several times (see [History](#history)); this is what the code does now.

The mood square shows a picture for the current feeling. Five sources can supply it, and they are picked by endpoint, not by one pipeline.

## The five sources

| Source | Endpoint | Size | What it is | Random? |
|---|---|---|---|---|
| Cover from the pool | `/api/mood-cover-image` | the cover's own size (a real album image) | A cached album cover, scored against the mood by colour | yes, among close scores |
| Feeling image | `/api/mood-feeling-image` | 64 × 64 PNG | A hand-made pixel-art scene for a mood (27 mood folders, 54 files) | yes, one file of the mood's folder |
| Computed mosaic | `moodart.generate()`, used by `/api/mood-art` and `moodframe` fallback | 64 × 64 | A colour field computed from the track's own analysis (no image file) | no, deterministic per track |
| Mood still | `/api/mood-still` | 1920 × 1080 PNG | A generative still: rings, glow and a title plate, driven by key, BPM, energy, mood and chord | deterministic per query |
| Pixel grid | `/api/mood-pixels` | 32 × 32 JSON | The computed mosaic as cell values, for web clients | no |

`/api/mood-art` flips a coin on each request: half the time it returns a feeling image, half the time the computed mosaic. The same request can therefore return two different pictures.

## How the pool picks a cover

`moodframe.image_for()` and `/api/mood-cover-image` do the same thing:

1. If the playing track's own art is on disk (or a Spotify art URL is cached), return it.
2. Otherwise list every cached cover (about 935 files in `~/.local/share/karaoke/art/`), sample 8 at random, and score each against the mood at 12 × 12 pixels with `moodart.mood_score()`.
3. Pick at random from the covers within `NEAR_BEST` (0.06) of the best score, so the same song does not always show the same cover.
4. If the best score is below `MIN_SCORE` (0.45), fall back to a feeling image; if there is no feeling image, fall back to the computed mosaic.

Scoring compares mean hue, saturation, value and contrast with a per-mood target (`MOOD_TARGETS` in `moodart.py`). A cover is only ever chosen for its colours, not for its content: a sad feeling can show a bright cover if its colours fit.

Decoded thumbnails are cached in memory (`MAX_THUMBS` = 4096, enough for the whole pool). After a restart the cache is empty, so the stage API now decodes every cover once at startup on a low-priority background thread (`moodframe.warm_thumbnails`). Before that, the first requests after a restart paid the decode cost.

## Mood still (1920 × 1080)

`mood_still.render()` builds one still from a track's measured features: rings and glow around a centre, a title plate with artist, BPM, key and energy, and a palette fixed to the track's key (G# minor, the "chain-breaking" palette in the module docstring). It is the richest of the five and the only one that carries text.

- Query parameters decide the still: `mood`, `energy`, `bpm`, `key`, `genre`, `title`, `artist`, and optionally `elapsed` (seconds into the song, quantized to 0.1 s), which also drives the highlighted word and chord.
- The server keeps the last 32 PNGs. Each `elapsed` value is a new cache key, so a still that advances with the song re-renders every time the key changes. Each PNG is about 1.3 MB.
- The palette follows the key, not the mood, so a "happy" still can still be dark violet and red. See [Known issues](#known-issues).

## Feeling images

27 mood folders under `src/karaoke/static/images/moods/`, 2 PNG each (54 files, 64 × 64). `FEELING_FALLBACKS` in `ctrl_api.py` maps moods without a folder to a parent: `frustrated`, `intense`, `dramatic` and `tense` go to `angry`, and so on. The files are pixel art of one scene per mood (for example, `angry` is a fire field with sparks).

## Where it shows

- **Dashboard** (`:8900`): `/mood/embedded` and its proxies (`/api/mood-cover-image`, `/api/mood-feeling-image`) call the stage API on `:8765`. Which page the live stage display uses for the mood square is not checked here.
- **TUI**: the mood panel uses `moodframe.image_for()` directly, in-process.
- **Web tools**: `/api/mood-still` and `/api/mood-pixels`. The mood-still endpoint is not on the stage yet (see the backlog in `todo.md`).

## Code map

| File | What it does |
|---|---|
| `src/karaoke/moodart.py` | `generate()` (computed mosaic), `mood_score()`, colour statistics, `MOOD_TARGETS` |
| `src/karaoke/moodframe.py` | cover pool, scoring, thumbnail cache, `warm_thumbnails()`, `image_for()` |
| `src/karaoke/mood_still.py` | 1920 × 1080 generative still (`render()`), palette, layers |
| `src/karaoke/coverart.py` | decodes a cover to a grid with ffmpeg (`sample()`), art cache dir |
| `src/karaoke/ctrl_api.py` | the endpoints above, `FEELING_FALLBACKS`, the startup warm-up |
| `src/karaoke/dashboard_api.py` | the `:8900` proxies (`/mood/embedded`, `/api/mood-cover-image`, `/api/mood-feeling-image`) |
| `src/karaoke/static/images/moods/` | the 54 feeling images |

## History

1. Eight rows of text in the TUI mood square (one word per row).
2. A computed gradient per track (`moodart.generate`), the mood square's only picture.
3. A cover pool scored by mood, with the computed gradient as fallback.
4. Hand-made feeling images for each mood, served next to the covers.
5. A generative still (1.10.0) for the stage, with key-based palette and song position.
6. A 64 × 64 sound-reactive mosaic (the `PIXELS` view in the older notes) and the `/api/mood-art` endpoint that flips between the two.

## Known issues

- **Too many pixels.** The stage draws a 64 × 64 mosaic: a blend of the feeling image and the cover, each stretched to 64 × 64 (`updateMosaicBuffer`, `stage_view.py` ~2873; cover draw at ~2776). In the default `mix` mode it is a sharp circle at 46–76% opacity over the rings (~2225); in `mosaic` mode it fills the square. At 640 px (10 px cells) the feeling images show heavy per-cell dithering, and the same-mood rings at 64 look calmer. Grain follows the mood's contrast: `angry` is busiest, `calm` smoothest (stage-scale check, 2026-12-27).
- **Covers are mostly landscape.** Of 935 cached covers, 585 are 16:9 and 70 of those have black side bars. The mosaic stretches every cover to a square, so a 16:9 image is squeezed. The colour score (`mood_score`) also sees the whole frame, bars included.
- **The still ignores the mood's colours.** A "happy" still is drawn in the key's palette. The vision check of the 1920 × 1080 sample said it reads as warm and tense rather than happy.
- **Non-deterministic `/api/mood-art`.** The coin flip makes the same request return different pictures.
- **Cold start.** Covers are decoded on demand until the startup warm-up finishes (about 935 decodes, a few minutes at low priority).
- **Covers are scored by colour only.** A cover that fits the colours can show for any feeling. Nothing checks the content.

## Vision check (2026-12-27, native size)

Four samples were rendered from the running stage API at native size (not stage scale; the 10 px-cell check is in Known issues). Read with the vision tool:

- Mood still, `happy`, key A minor, 120 BPM: one clear subject (glowing rings), calm, no clutter, title plate legible. It reads warm and tense; the palette does not look happy.
- Cover, `sad`: a 1280 × 720 frame with black side bars and a centred photo in blue light. The vision read guessed Portishead, *Dummy*; that is unverified. It is a photo, not a generated image.
- Feeling image, `angry`: a fire field with sparks, readable at 64 × 64.
- Computed mosaic, `tender`: clouds and pastel colours, readable as a picture; no distracting noise.

The samples are in `~/.hermes/cache/scratch/moodview/`. They are not committed.
