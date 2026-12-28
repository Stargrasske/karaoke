"""Mood pictures that follow the music.

A picture is a function of what is on stage: the chord, how long ago it changed (``since``), the
mood's colour target, and a base image for the feeling. The same inputs always give the same pixels.
Nothing is shuffled per cell.

- Triad figure: each note of the chord is a coloured spoke from the centre, pointing round the circle
  by pitch class (the root at the top, as the stage's triad crystal), with a dot at its end. A dark
  outline keeps the spokes readable on bright art. At a chord change the figure flashes and settles
  to a steady level over FLASH_S seconds.
- Rings: concentric rings in the mood's colour that move outward every PULSE_S seconds. They carry
  the time since the chord changed; the chord itself is the figure.
- Base: a feeling image for the mood, a scene (``static/images/moods/<mood>/``) or a ring image
  (``static/images/moods-rings/<mood>/``). Mix shows it whole, with the rings tinting it by at most
  RING_ALPHA, and the triad figure on top.
- Mosaic: a cached cover cut into BLOCK x BLOCK blocks, shown only in the blocks around the triad's
  shape. The cover follows the chord instead of sitting as random dust.

Without a chord (none on stage, or a name that cannot be read) the picture uses seed-driven rings,
as before, and leaves the figure out.
"""
from __future__ import annotations

import argparse
import colorsys
import random
import threading
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

from . import coverart, moodart, moodframe

MODES = ("mix", "rings", "mosaic")
BASES = ("any", "scene", "ring")
CELLS = 64
BLOCK = 4  # the cover shows in blocks of this many cells
PULSE_S = 2.0  # seconds for the rings to move out by one ring
FLASH_S = 1.5  # the triad figure flashes at a chord change and settles over this long
STEADY = 0.6  # the triad figure's brightness once the change has settled
FIGURE_LENGTH = 0.42  # distance from the centre to each note's dot, as a share of the grid
RING_ALPHA = 0.30  # most the rings tint the base in mix mode
COVER_SHARE = 0.30  # share of blocks where the cover shows in mosaic mode
RING_TRIES = 5  # seeds tried for the no-chord rings; the one closest to the colour target wins
MAX_SQUARES = 1024
MOODS_DIR = Path(__file__).parent / "static" / "images" / "moods"
RINGS_DIR = Path(__file__).parent / "static" / "images" / "moods-rings"

PITCH = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
# Checked in order: "maj7" before "maj", "maj" before "m", "dim7" before "dim".
QUALITY_PREFIXES = (
    ("dim7", "dim7"), ("dim", "dim"), ("°", "dim"), ("aug", "aug"), ("+", "aug"),
    ("sus", "sus"), ("maj7", "maj7"), ("maj", "major"), ("min7", "min7"), ("m7", "min7"),
    ("min6", "min6"), ("m6", "min6"), ("min", "minor"), ("m", "minor"), ("7", "dom7"),
)
QUALITY_INTERVALS = {
    "major": (0, 4, 7), "minor": (0, 3, 7), "dim": (0, 3, 6), "aug": (0, 4, 8), "sus": (0, 5, 7),
    "dom7": (0, 4, 7, 10), "maj7": (0, 4, 7, 11), "min7": (0, 3, 7, 10), "min6": (0, 3, 7, 9),
    "dim7": (0, 3, 6, 9),
}

Pixels = list[list[tuple[int, int, int]]]
_squares: "OrderedDict[tuple[str, int, int], Optional[np.ndarray]]" = OrderedDict()
_squares_lock = threading.Lock()


@dataclass(frozen=True)
class Picture:
    pixels: np.ndarray  # (cells, cells, 3) uint8
    source: str  # rings | feeling | cover | cover+feeling
    ring_score: float  # how close the rings are to the mood's colour, 0..1
    cover_score: Optional[float]
    base_file: Optional[str]  # which base image was used, e.g. "happy/1.png"
    figure: bool  # whether the triad figure was drawn
    chord: str  # the chord the picture follows, "" when there is none


def parse_chord(name: Optional[str]) -> Optional[tuple[int, str]]:
    """Root pitch class and quality from a chord name, e.g. ``Cm7``, ``F#m6``, ``Bdim``, ``G7``.

    Returns None for names it cannot read (empty, ``N.C.``). The timelines use names like ``A#``,
    ``Cm``, ``Dm7``, ``Bdim``, ``G#m6``, ``D#sus4``.
    """
    if not name:
        return None
    letter = name[0].upper()
    if letter not in PITCH:
        return None
    pitch, rest = PITCH[letter], name[1:]
    while rest[:1] in ("#", "b"):
        pitch += 1 if rest[0] == "#" else -1
        rest = rest[1:]
    low = rest.lower()
    for prefix, quality in QUALITY_PREFIXES:
        if low.startswith(prefix):
            return pitch % 12, quality
    return pitch % 12, "major"


def chord_tones(name: Optional[str]) -> Optional[tuple[int, tuple[int, ...]]]:
    """The chord's root pitch class and its intervals above the root, or None if the name is unreadable."""
    parsed = parse_chord(name)
    if parsed is None:
        return None
    root, quality = parsed
    return root, QUALITY_INTERVALS[quality]


def flash(since: Optional[float]) -> float:
    """How bright the triad figure is: full at a chord change, settling to STEADY."""
    if since is None:
        return STEADY
    return STEADY + (1.0 - STEADY) * max(0.0, 1.0 - max(0.0, since) / FLASH_S)


def _direction(pitch: int) -> tuple[float, float]:
    """Unit vector (x, y) for a pitch class: the root at the top, clockwise, y pointing down the image."""
    a = pitch / 12 * 2 * np.pi
    return float(np.sin(a)), float(-np.cos(a))


def _hsv(h: np.ndarray, s: float, v: np.ndarray) -> np.ndarray:
    """Vectorised HSV to RGB, each channel 0..1. colorsys works per pixel and is too slow per request."""
    i = np.floor(h * 6).astype(int) % 6
    f = h * 6 - np.floor(h * 6)
    p = v * (1 - s)
    q = v * (1 - f * s)
    t = v * (1 - (1 - f) * s)
    r = np.choose(i, [v, q, p, p, t, v])
    g = np.choose(i, [t, v, v, q, p, p])
    b = np.choose(i, [p, p, t, v, v, q])
    return np.stack([r, g, b], axis=-1)


def chord_rings(mood: str, chord: str, since: Optional[float], cells: int, energy: float) -> np.ndarray:
    """Concentric rings in the mood's colour, moving outward with ``since``.

    The chord sets only the hue offset here; the figure carries the chord. Deterministic.
    """
    target = moodart.MOOD_TARGETS.get(mood, moodart.MOOD_TARGETS["neutral"])
    tones = chord_tones(chord)
    if tones is None:
        raise ValueError(f"not a chord name: {chord!r}")
    root = tones[0]
    ys, xs = np.mgrid[0:cells, 0:cells]
    x = (xs + 0.5) / cells - 0.5
    y = (ys + 0.5) / cells - 0.5
    radius = np.hypot(x, y) * 2.0
    count = 2 + round(4 * energy)  # more energy, more rings
    phase = 2 * np.pi * (max(0.0, since or 0.0) / PULSE_S)
    wave = 0.5 + 0.5 * np.cos(2 * np.pi * count * radius - phase)
    amp = min(0.5, 0.9 * target.contrast)
    value = np.clip(target.value + amp * (wave - 0.5), 0, 1)
    hue = (target.hue + 0.03 * (root / 12) + 0.04 * (wave - 0.5)) % 1.0
    sat = float(np.clip(target.saturation, 0, 1))
    return (_hsv(hue, sat, value) * 255).round().astype(np.uint8)


def _rings_at(mood: str, seed: int, cells: int, energy: float) -> np.ndarray:
    """Seed-driven rings for when there is no chord. The same seed always gives the same pixels."""
    target = moodart.MOOD_TARGETS.get(mood, moodart.MOOD_TARGETS["neutral"])
    g = np.random.default_rng(seed)
    ys, xs = np.mgrid[0:cells, 0:cells]
    x, y = (xs + 0.5) / cells, (ys + 0.5) / cells
    cx, cy = g.uniform(0.3, 0.7, 2)
    radius = np.hypot(x - cx, y - cy)
    angle = np.arctan2(y - cy, x - cx)
    rings = int(g.integers(2, 4 + round(5 * energy)))
    wave = 0.5 + 0.5 * np.cos(2 * np.pi * 2 * rings * radius + g.uniform(0, 2 * np.pi))
    spokes = int(g.integers(0, 11))
    if spokes:
        wave = 0.6 * wave + 0.4 * (0.5 + 0.5 * np.cos(spokes * angle + g.uniform(0, 2 * np.pi)))
    grain = min(0.08, 0.2 * target.contrast)
    wave = np.clip(wave + grain * (g.random((cells, cells)) * 2 - 1), 0, 1)
    value = np.clip(target.value + min(0.5, 0.9 * target.contrast) * (wave - 0.5), 0, 1)
    hue = (target.hue + g.uniform(-0.04, 0.04) + 0.05 * (wave - 0.5)) % 1.0
    sat = float(np.clip(target.saturation + g.uniform(-0.06, 0.06), 0, 1))
    return (_hsv(hue, sat, value) * 255).round().astype(np.uint8)


def _pixels(arr: np.ndarray) -> Pixels:
    """The rows-of-tuples shape that moodart.mood_score takes."""
    return [[(r, g, b) for r, g, b in row] for row in arr.tolist()]


def _best_rings(mood: str, seed: int, cells: int, energy: float) -> tuple[float, np.ndarray]:
    best: Optional[tuple[float, np.ndarray]] = None
    for k in range(RING_TRIES):
        pixels = _rings_at(mood, seed * RING_TRIES + k, cells, energy)
        score = moodart.mood_score(_pixels(pixels), mood)
        if best is None or score > best[0]:
            best = (score, pixels)
    assert best is not None
    return best


def _tone_maps(chord: str, n: int) -> list[tuple[int, np.ndarray, np.ndarray, np.ndarray]]:
    """For each chord note: (pitch class, spoke, outline, dot), as maps in 0..1 at grid size n. Geometry only."""
    tones = chord_tones(chord)
    if tones is None:
        return []
    root, intervals = tones
    ys, xs = np.mgrid[0:n, 0:n]
    px, py = xs + 0.5, ys + 0.5
    c = n / 2
    width = max(0.8, 0.8 * n / 64)  # spoke half-width in cells
    dot_sigma = max(1.0, 2.0 * n / 64)
    length = FIGURE_LENGTH * n
    maps = []
    for k, interval in enumerate(intervals):
        pitch = (root + interval) % 12
        dx, dy = _direction(pitch)
        t = np.clip(((px - c) * dx + (py - c) * dy) / length, 0, 1)
        dist = np.hypot(px - (c + t * dx * length), py - (c + t * dy * length))
        spoke = np.clip(1 - dist / width, 0, 1)
        outline = np.clip(1 - dist / (2 * width), 0, 1)
        ex, ey = c + dx * length, c + dy * length
        s = dot_sigma * (1.6 if k == 0 else 1.2)  # the root's dot is the largest
        dot = np.exp(-((px - ex) ** 2 + (py - ey) ** 2) / (2 * s * s))
        maps.append((pitch, spoke, outline, dot))
    return maps


def _figure_map(chord: str, n: int) -> np.ndarray:
    """Where the triad figure is, as one map: the spokes and dots of every note."""
    total = np.zeros((n, n))
    for _, spoke, _, dot in _tone_maps(chord, n):
        total = np.maximum(total, np.maximum(spoke, dot))
    return total


def _figure(image: np.ndarray, chord: str, since: Optional[float]) -> np.ndarray:
    """Draw the chord's triad: a coloured spoke and dot per note, outlined dark, at the flash level for ``since``."""
    n = image.shape[0]
    out = image.astype(float)
    level = flash(since)
    for pitch, spoke, outline, dot in _tone_maps(chord, n):
        col = np.array(colorsys.hsv_to_rgb(pitch / 12, 0.85, 1.0)) * 255.0
        out = out * (1 - 0.55 * level * outline)[..., None]  # dark outline: visible on bright art
        a = (0.95 * level * spoke)[..., None]
        out = out * (1 - a) + col * a
        b = (0.95 * level * dot)[..., None]
        out = out * (1 - b) + col * b
    return np.clip(out, 0, 255).round().astype(np.uint8)


def _mix(base: np.ndarray, rings: np.ndarray) -> np.ndarray:
    """The base, tinted by the rings: at most RING_ALPHA of the rings' colour, where the rings are bright."""
    lum = rings.mean(axis=-1, keepdims=True) / 255.0
    a = RING_ALPHA * lum
    return (base.astype(float) * (1 - a) + rings.astype(float) * a).round().astype(np.uint8)


def _block_mean(arr: np.ndarray, block: int) -> np.ndarray:
    n = arr.shape[0]
    m = n // block
    trimmed = arr[: m * block, : m * block]
    shape = (m, block, m, block) + trimmed.shape[2:]
    return trimmed.reshape(shape).mean(axis=(1, 3))


def _expand(arr: np.ndarray, block: int) -> np.ndarray:
    return np.repeat(np.repeat(arr, block, axis=0), block, axis=1)


def _smooth(a: np.ndarray) -> np.ndarray:
    """A 3x3 mean filter, so the blocks around the figure count too and the mask forms a region."""
    p = np.pad(a, 1, mode="edge")
    m = a.shape[0]
    return sum(p[i:i + m, j:j + m] for i in range(3) for j in range(3)) / 9.0


def _triad_mask(chord: str, rings: np.ndarray, n: int) -> np.ndarray:
    """The blocks where a cover may show: the COVER_SHARE of blocks nearest the triad's shape.

    With no chord, the blocks where the seed rings are brightest are used instead.
    """
    if chord_tones(chord) is not None:
        score = _smooth(_smooth(_block_mean(_figure_map(chord, n), BLOCK)))
    else:
        score = _block_mean(rings.mean(axis=-1), BLOCK)
    m = score.shape[0]
    take = max(1, round(COVER_SHARE * m * m))
    chosen = np.argsort(-score.ravel(), kind="stable")[:take]
    mask = np.zeros(m * m, dtype=bool)
    mask[chosen] = True
    return mask.reshape(m, m)


def _mosaic(base: np.ndarray, cover: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """The cover in whole BLOCK x BLOCK blocks, where ``mask`` is set; the base everywhere else."""
    keep = _expand(mask, BLOCK)[..., None]
    colour = _expand(_block_mean(cover.astype(float), BLOCK), BLOCK)
    return np.where(keep, colour, base.astype(float)).round().astype(np.uint8)


def _square(path: Path) -> Optional[np.ndarray]:
    """A cover cropped to its centre square and drawn at CELLS x CELLS. Decoded once per file version."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _squares_lock:
        if key in _squares:
            _squares.move_to_end(key)
            return _squares[key]
    cells = coverart.sample(path, CELLS, CELLS, square=True)
    arr = None if cells is None else np.array(cells, dtype=np.uint8)
    with _squares_lock:
        _squares[key] = arr
        while len(_squares) > MAX_SQUARES:
            _squares.popitem(last=False)
    return arr


def _cover(mood: str, rng: random.Random, pool: list[Path]) -> Optional[tuple[float, np.ndarray]]:
    """The best-matching cached cover in a random sample, if it clears the minimum score."""
    sample = rng.sample(pool, moodframe.POOL_SAMPLE) if len(pool) > moodframe.POOL_SAMPLE else pool
    scored: list[tuple[float, np.ndarray]] = []
    for path in sample:
        arr = _square(path)
        if arr is None:
            continue
        small = Image.fromarray(arr).resize((moodframe.SCORE_COLS, moodframe.SCORE_ROWS), Image.BOX)
        scored.append((moodart.mood_score(_pixels(np.asarray(small)), mood), arr))
    if not scored:
        return None
    best = max(score for score, _ in scored)
    close = [item for item in scored if best - item[0] <= moodframe.NEAR_BEST]
    score, arr = rng.choice(close)
    return (score, arr) if score >= moodframe.MIN_SCORE else None


def _pngs(folder: Path) -> list[Path]:
    """The scene images in a folder (ring images are excluded, even if one is left there)."""
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.glob("*.png") if not p.name.startswith("ring-"))


def _ring_pngs(folder: Path) -> list[Path]:
    return sorted(folder.glob("ring-*.png")) if folder.is_dir() else []


def _base_files(mood: str, base: str, scenes_dir: Path, rings_dir: Path) -> list[Path]:
    scenes = _pngs(scenes_dir / mood)
    rings = _ring_pngs(rings_dir / mood)
    files = {"any": scenes + rings, "scene": scenes, "ring": rings}[base]
    if not files:  # no image of this kind for the mood: use neutral's
        files = _pngs(scenes_dir / "neutral") + _ring_pngs(rings_dir / "neutral")
    return files


def _feeling(mood: str, rng: random.Random, base: str, scenes_dir: Path,
             rings_dir: Path) -> Optional[tuple[np.ndarray, str]]:
    files = _base_files(mood, base, scenes_dir, rings_dir)
    if not files:
        return None
    choice = rng.choice(files)
    with Image.open(choice) as im:
        arr = np.asarray(im.convert("RGB").resize((CELLS, CELLS), Image.BOX))
    return arr, f"{choice.parent.name}/{choice.name}"


def _fit(arr: np.ndarray, cells: int) -> np.ndarray:
    if arr.shape[0] == cells:
        return arr
    return np.asarray(Image.fromarray(arr).resize((cells, cells), Image.BOX))


def picture(mood: str, *, seed: int = 0, mode: str = "mix", cells: int = CELLS,
            energy: float = 0.5, chord: str = "", since: Optional[float] = None,
            base: str = "any", pool: Optional[list[Path]] = None,
            scenes_dir: Optional[Path] = None, rings_dir: Optional[Path] = None) -> Picture:
    """The picture for a mood at one moment. The same arguments always give the same pixels.

    ``chord`` and ``since`` (seconds since that chord began) drive the triad figure and the pulse.
    Without a readable chord, seed-driven rings are used and no figure is drawn. ``base`` chooses
    scenes, ring images, or either.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if base not in BASES:
        raise ValueError(f"base must be one of {BASES}")
    energy = min(1.0, max(0.0, energy))
    has_chord = chord_tones(chord) is not None
    shown_chord = chord if has_chord else ""
    if has_chord:
        rings = chord_rings(mood, chord, since, cells, energy)
        ring_score = moodart.mood_score(_pixels(rings), mood)
    else:
        ring_score, rings = _best_rings(mood, seed, cells, energy)
    rng = random.Random(seed)
    feeling = _feeling(mood, rng, base, scenes_dir or MOODS_DIR, rings_dir or RINGS_DIR)
    base_file = feeling[1] if feeling is not None else None

    if mode == "rings":
        out = _figure(rings, shown_chord, since) if has_chord else rings
        return Picture(out, "rings", ring_score, None, None, has_chord, shown_chord)

    if mode == "mix":
        if feeling is None:
            out, source = rings, "rings"
        else:
            out, source = _mix(_fit(feeling[0], cells), rings), "feeling"
        if has_chord:
            out = _figure(out, shown_chord, since)
        return Picture(out, source, ring_score, None, base_file, has_chord, shown_chord)

    # mosaic: the cover shows in blocks around the triad's shape
    cover = _cover(mood, rng, moodframe.art_pool() if pool is None else pool)
    base_img = None if feeling is None else _fit(feeling[0], cells)
    cover_img = None if cover is None else _fit(cover[1], cells)
    if base_img is None and cover_img is None:
        out, source = rings, "rings"
    elif cover_img is None:
        out, source = base_img, "feeling"
    elif base_img is None:
        out, source = cover_img, "cover"
    else:
        mask = _triad_mask(shown_chord, rings, cells)
        out, source = _mosaic(base_img, cover_img, mask), "cover+feeling"
    cover_score = None if cover is None else cover[0]
    return Picture(out, source, ring_score, cover_score, base_file, False, shown_chord)


def moods(scenes_dir: Optional[Path] = None, rings_dir: Optional[Path] = None) -> dict[str, dict[str, int]]:
    """Each mood folder with its counts: ``scenes`` and ``rings`` (ring-NN.png in the rings folder)."""
    scenes = scenes_dir or MOODS_DIR
    rings = rings_dir or RINGS_DIR
    out: dict[str, dict[str, int]] = {}
    for d in sorted(p for p in scenes.iterdir() if p.is_dir()):
        out[d.name] = {"scenes": len(_pngs(d)), "rings": len(_ring_pngs(rings / d.name))}
    return out


def add_bases(mood: str, count: int = 2, *, scenes_dir: Optional[Path] = None,
              rings_dir: Optional[Path] = None) -> list[Path]:
    """Write ``count`` new ring base images into the rings folder as ``ring-NN.png``. Existing files stay.

    Ring images are kept apart from the scenes, so the stage's feeling endpoint does not serve them
    unless the stage is changed to read that folder too.
    """
    scenes = scenes_dir or MOODS_DIR
    rings = rings_dir or RINGS_DIR
    if mood not in moods(scenes):
        raise ValueError(f"no mood folder for {mood!r}")
    target = rings / mood
    target.mkdir(parents=True, exist_ok=True)
    taken = [int(p.stem[5:]) for p in target.glob("ring-*.png") if p.stem[5:].isdigit()]
    start = max(taken, default=0) + 1
    made: list[Path] = []
    for index in range(start, start + count):
        seed = zlib.crc32(f"{mood}:{index}".encode())
        _, pixels = _best_rings(mood, seed, CELLS, 0.5)
        path = target / f"ring-{index:02d}.png"
        Image.fromarray(pixels).save(path, "PNG")
        made.append(path)
    return made


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m karaoke.moodpic", description="Mood picture tools.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add-bases", help="write new ring base images into moods-rings/<mood>/")
    add.add_argument("--mood", action="append", help="one mood (repeatable); default every mood")
    add.add_argument("--count", type=int, default=2, help="images per mood (default 2)")
    args = parser.parse_args(argv)
    for mood in args.mood or sorted(moods()):
        for path in add_bases(mood, args.count):
            print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
