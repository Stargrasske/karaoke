# Mood art: what the pictures are, and where they come from

Current as of 2026-12-27, second revision. The stage (`:8765`) still runs the original endpoints. The rewrite runs as a preview on `:8770`, not on the stage yet; see [The preview](#the-preview-port-8770).

## The sources on the stage

| Source | Endpoint | Size | What it is | Random? |
|---|---|---|---|---|
| Cover | `/api/mood-cover-image` | the cover file as cached (its own size) | A cached album cover, picked by colour from 12 random covers | yes, among close scores |
| Base image | `/api/mood-feeling-image` | 64 × 64 PNG | One file from the mood's folder: a scene or a ring image | yes, one file of the folder |
| Computed mosaic | `moodart.generate()` | 64 × 64 | A colour field from the track's analysis; no image file | no, deterministic per track |
| Mood still | `/api/mood-still` | 1920 × 1080 PNG | Rings, glow and a title plate, built from key, BPM, energy, mood and chord | deterministic per query |
| Pixel grid | `/api/mood-pixels` | 32 × 32 JSON | The computed mosaic as cell values | no |

`/api/mood-art` flips a coin on each request. Half the time it returns a base image from the folder. The other half it calls `moodframe.image_for()`: a cover sampled to 64 × 64 if the best of 8 covers scores at least 0.45 against the mood, otherwise the computed mosaic. The same request can return different pictures.

## Base images

Each mood folder under `src/karaoke/static/images/moods/` holds four 64 × 64 PNG files: `1.png` and `2.png` (scenes), and `ring-01.png` and `ring-02.png` (rings). There are 27 folders and 108 files.

- **Scenes** (54 files). `scripts/generate_mood_images.py` (added 2026-10-24) registers `2.png` for all 27 moods and `1.png` for 8 moods: aggressive, bluesy, uplifting, intense, dramatic, wistful, longing and ironic. The other 19 `1.png` files were added in commits from 2026-09-27 and 2026-10-24, and the script does not produce them. Git does not record how they were made, and a comment in `ctrl_api.py` (around line 1256) calls the library "AI generated". Until someone confirms the origin, call them existing scene images: not hand-made, not AI-made.
- **Ring images** (54 files). Written by `karaoke.moodpic add-bases`, from code, with no AI model. Each is the best of five seeds by colour fit to its mood. The fit is 0.90 or better, mean 0.94, across all 54. They are abstract concentric rings, not scenes.

The stage reads the folder on every request, so new files are served without a restart. Ring images are now about half of what the stage's base images show: in 16 requests for `sad`, 10 returned a ring image. To take them off the stage, delete the `ring-*.png` files or revert their commit; the change applies on the next request.

## The preview (port 8770)

`karaoke-moodpic.service` runs `karaoke.moodpic_web` on 127.0.0.1:8770. It is enabled at login; stop it with `systemctl --user disable --now karaoke-moodpic.service`. Open http://127.0.0.1:8770/ on this machine. The viewer follows the song on stage, through `/api/live` at most every 2.5 s, or takes mood, seed, energy, cells and mode by hand.

A picture has two layers, built in `src/karaoke/moodpic.py`:

1. **Rings**, from the mood's colour target (`moodart.MOOD_TARGETS`) and the seed: concentric rings and spokes around one or two focal points, with grain capped per mood. Five seeds are tried, and the one closest to the target colour wins (`mood_score`, 0 to 1).
2. **Base**: one feeling image from the mood's folder. If one of 8 random cached covers scores at least 0.45 against the mood, that cover replaces the base on 35% of the cells, chosen at random per cell. This is the static version of what the stage does with sound level.

Covers are cropped to a centre square before they are scored or drawn (`coverart.sample(..., square=True)`), so a 16:9 frame is not squeezed. The stage still squeezes them.

Modes: `mix` (default: the base as a soft circle over the rings), `rings` and `mosaic` (base only). Cells: 64 by default; the viewer also offers 32 and 16.

Not done: the stage still draws its own rings and blend in JavaScript. The preview draws rings in Python. Moving the stage over is a separate change.

## How the cover is picked

There are two code paths, and they differ.

- `/api/mood-cover-image` (the stage, and the dashboard proxy): if the caller passes `art_url` (a local file, or an http(s) URL that is fetched once and cached), that image is returned first. Otherwise it scores 12 random cached covers, picks at random among those within 0.06 of the best, and returns that file as cached. It has no minimum score, so a poor match is shown.
- `moodframe.image_for()` (the TUI, and the cover branch of `/api/mood-art`): scores 8 random covers the same way, and returns a sample at the requested size only if the best scores at least 0.45. Otherwise it returns the computed mosaic.

Scoring compares mean hue, saturation, value and contrast with a per-mood target (`MOOD_TARGETS` in `moodart.py`). A cover is chosen for its colours, not its content.

Decoded thumbnails are cached in memory (`MAX_THUMBS` 4096). After a restart the cache is empty, so the stage API decodes every cover once at startup on a low-priority thread (`moodframe.warm_thumbnails`).

## Mood still (1920 × 1080)

`mood_still.render()` builds one still from a track's measured features.

- Parameters: `mood`, `energy`, `bpm`, `key`, `genre`, `title`, `artist`, `form`, `seed` and `elapsed`. Missing measured values come from the playing track.
- `elapsed` is quantized to 0.1 s. It also selects the highlighted word, the mood and the chord from the stored timelines, and it is part of the cache key.
- The server keeps the last 32 PNGs, each about 1.3 MB.
- The still is built around the track's key palette (the module docstring lists a G# minor palette). I have not checked how much the mood moves it.

The preview does not use the still.

## Where it shows

- Stage (`:8765`): the mood square. Its JavaScript blends the feeling image with the cover and draws its own rings.
- Dashboard (`:8900`): `/mood/embedded` and its proxies call the stage on `:8765`.
- TUI: the mood panel calls `moodframe.image_for()` in-process.
- Preview (`:8770`): the new API and viewer.

## Code map

| File | What it does |
|---|---|
| `src/karaoke/moodpic.py` | rings, cover squares, base choice, the three modes, `add_bases()` |
| `src/karaoke/moodpic_web.py` | the `:8770` preview API and viewer |
| `src/karaoke/moodart.py` | `generate()` (computed mosaic), `mood_score()`, colour statistics, `MOOD_TARGETS` |
| `src/karaoke/moodframe.py` | cover pool, scoring, thumbnail cache, `warm_thumbnails()`, `image_for()` |
| `src/karaoke/mood_still.py` | 1920 × 1080 still (`render()`) |
| `src/karaoke/coverart.py` | decodes a cover with ffmpeg (`sample()`, with `square=`) |
| `src/karaoke/ctrl_api.py` | the stage endpoints, `FEELING_FALLBACKS`, the startup warm-up |
| `src/karaoke/dashboard_api.py` | the `:8900` proxies |
| `scripts/generate_mood_images.py` | the registered scene images |
| `src/karaoke/static/images/moods/` | the 108 base images |

## History

1. Before 2026-09-27: text rows in the TUI mood square, a computed gradient per track, and a cover pool scored by mood. The order is not recorded.
2. 2026-09-27: pixel-art feeling images (the first `1.png` files).
3. 2026-10-24: `scripts/generate_mood_images.py` added, with colour targets for the extra moods.
4. 2026-11-23: generative still, `/api/mood-still` (release 1.10.0).
5. 2026-12-27: the preview on `:8770`, with ring images and square-cropped covers.

## Known issues

- **Speckle.** On the stage, cover cells replace base cells at random thresholds. In the preview's mix mode the share is fixed at 35%. Five of six mood tiles in the check below look speckled. The stage's mosaic also sits at 46–76% opacity over the rings (`stage_view.py`, around line 2225).
- **64 cells is too many pixels for a stage square.** On sad, 32 has the detail, 16 is a blur, and 64 reads as noise.
- **The stage's cover endpoint has no minimum score.** It shows the best of 12 covers even when none matches the mood. Only `image_for()` falls back, at 0.45.
- **The stage squeezes 16:9 covers.** Of 935 cached covers, 585 are 16:9, and 70 of those have black side bars. The stage stretches every cover to a square; the preview crops it.
- **Ring images are a different family from the scenes**, and about half of the stage's base images are now rings.
- **The stage state is slow.** `/api/stage/state` took 4.8 s under the current load, so the preview caches it for 2.5 s.
- **`/api/mood-art` is not deterministic.** The coin flip returns different pictures for the same request.
- **Covers are scored by colour only.** A cover can show for any feeling.
- **Cold start on the stage.** Covers decode on demand until the startup warm-up finishes.

## Checks

Vision reads of the preview's own renders, 2026-12-27. The files are in `~/.hermes/cache/scratch/moodpic/`.

- Mix mode, six moods (happy, sad and angry on top; tender, calm and melancholic below), seed 11, 64 cells: each tile's colours fit its mood. Happy shows its palm and sun through the rings. Five tiles look speckled; angry is the cleanest.
- Cells, sad: 16 is a blur, 32 has the detail a stage square needs, 64 reads as noise.
- Scenes against rings, six moods: the rings are a different family, smooth ripples rather than speckle. The sad and melancholic rings are the flattest (lowest contrast).
- Served check: in 16 stage requests for `sad` (`/api/mood-feeling-image`), 10 returned a ring image and 6 a scene.
- Pixel check: the angry feeling image is a fire field with sparks. A sad cover is a 1280 × 720 frame with black side bars (the outer 10% on each side is pure black).
