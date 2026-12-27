"""Mood pictures, lean rewrite: the one module behind the picture a mood shows.

A picture has two layers:

- **rings** are generated from the mood's colour target (``moodart.MOOD_TARGETS``) and a
  seed: concentric rings and spokes around one or two focal points, with grain capped per
  mood. Several seeds are tried and the one closest to the target colour is kept.
- **base** is a feeling image from ``static/images/moods/<mood>/``. Where a cached cover also
  scores well, the cover shows through on a fixed share of cells: the static version of what
  the stage does with sound level. Covers are cropped to a centre square first, so a 16:9
  frame is no longer squeezed into a square.

Modes: ``mix`` (default: the base as a soft circle over the rings), ``rings`` and ``mosaic``
(base alone). Nothing here calls an AI model. ``ring-NN.png`` base images are written by
:func:`add_bases` with this same code, so the file name says where they came from.
"""
from __future__ import annotations

import argparse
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
CELLS = 64
MOODS_DIR = Path(__file__).parent / "static" / "images" / "moods"
CIRCLE = 0.43       # radius of the base circle in mix mode, as a share of the grid (as on the stage)
MIX_ALPHA = 0.6     # how strongly the base shows inside that circle
COVER_SHARE = 0.35  # share of cells where a matching cover replaces the feeling image
RING_TRIES = 5      # seeds tried per picture; the one closest to the colour target wins
MAX_SQUARES = 1024

Pixels = list[list[tuple[int, int, int]]]
_squares: "OrderedDict[tuple[str, int, int], Optional[np.ndarray]]" = OrderedDict()
_squares_lock = threading.Lock()


@dataclass(frozen=True)
class Picture:
    pixels: np.ndarray  # (cells, cells, 3) uint8
    source: str  # rings | feeling | cover | cover+feeling
    ring_score: float  # how close the rings are to the mood's colour, 0..1
    cover_score: Optional[float]
    seed: int
    mode: str


def moods(folder: Optional[Path] = None) -> dict[str, dict[str, int]]:
    """Each mood folder with its counts: ``scenes`` (1.png, 2.png, ...) and ``rings`` (ring-NN.png)."""
    base = folder or MOODS_DIR
    out: dict[str, dict[str, int]] = {}
    for d in sorted(p for p in base.iterdir() if p.is_dir()):
        names = [f.name for f in d.glob("*.png")]
        rings = sum(n.startswith("ring-") for n in names)
        out[d.name] = {"scenes": len(names) - rings, "rings": rings}
    return out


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


def _rings(mood: str, seed: int, cells: int, energy: float) -> np.ndarray:
    """One ring picture for a mood. The same seed always gives the same pixels."""
    target = moodart.MOOD_TARGETS.get(mood, moodart.MOOD_TARGETS["neutral"])
    g = np.random.default_rng(seed)
    ys, xs = np.mgrid[0:cells, 0:cells]
    x, y = (xs + 0.5) / cells, (ys + 0.5) / cells
    cx, cy = g.uniform(0.3, 0.7, 2)
    radius = np.hypot(x - cx, y - cy)
    angle = np.arctan2(y - cy, x - cx)
    rings = int(g.integers(2, 4 + round(5 * energy)))  # more energy, more rings
    wave = 0.5 + 0.5 * np.cos(2 * np.pi * 2 * rings * radius + g.uniform(0, 2 * np.pi))
    spokes = int(g.integers(0, 11))
    if spokes:
        wave = 0.6 * wave + 0.4 * (0.5 + 0.5 * np.cos(spokes * angle + g.uniform(0, 2 * np.pi)))
    if g.random() < 0.5:  # a second focal point gives interference patterns
        ox, oy = g.uniform(0.2, 0.8, 2)
        r2 = np.hypot(x - ox, y - oy)
        w2 = 0.5 + 0.5 * np.cos(2 * np.pi * g.uniform(3, 8) * r2)
        wave = 0.5 * (wave + w2)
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
        pixels = _rings(mood, seed * RING_TRIES + k, cells, energy)
        score = moodart.mood_score(_pixels(pixels), mood)
        if best is None or score > best[0]:
            best = (score, pixels)
    assert best is not None
    return best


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


def _feeling(mood: str, rng: random.Random) -> Optional[np.ndarray]:
    """A feeling image for the mood (its folder, else neutral)."""
    folder = MOODS_DIR / mood
    files = sorted(folder.glob("*.png")) if folder.is_dir() else []
    if not files:
        files = sorted((MOODS_DIR / "neutral").glob("*.png"))
    if not files:
        return None
    with Image.open(rng.choice(files)) as im:
        return np.asarray(im.convert("RGB").resize((CELLS, CELLS), Image.BOX))


def _fit(arr: np.ndarray, cells: int) -> np.ndarray:
    if arr.shape[0] == cells:
        return arr
    return np.asarray(Image.fromarray(arr).resize((cells, cells), Image.BOX))


def _base(feeling: Optional[np.ndarray], cover: Optional[np.ndarray],
          rng: random.Random) -> Optional[np.ndarray]:
    if feeling is None:
        return cover
    if cover is None:
        return feeling
    mask = np.random.default_rng(rng.getrandbits(32)).random((CELLS, CELLS)) < COVER_SHARE
    return np.where(mask[..., None], cover, feeling)


def _compose(mode: str, rings: np.ndarray, base: Optional[np.ndarray]) -> np.ndarray:
    if base is None or mode == "rings":
        return rings
    if mode == "mosaic":
        return base
    n = rings.shape[0]
    ys, xs = np.mgrid[0:n, 0:n]
    distance = np.hypot(xs + 0.5 - n / 2, ys + 0.5 - n / 2)
    edge = np.clip((CIRCLE * n - distance) / 2 + 0.5, 0, 1) * MIX_ALPHA
    a = edge[..., None]
    return (rings * (1 - a) + base * a).round().astype(np.uint8)


def picture(mood: str, *, seed: int = 0, mode: str = "mix", cells: int = CELLS,
            energy: float = 0.5, pool: Optional[list[Path]] = None) -> Picture:
    """The picture for a mood. The same arguments always give the same pixels."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    energy = min(1.0, max(0.0, energy))
    ring_score, rings = _best_rings(mood, seed, cells, energy)
    if mode == "rings":
        return Picture(rings, "rings", ring_score, None, seed, mode)
    rng = random.Random(seed)
    candidates = moodframe.art_pool() if pool is None else pool
    cover = _cover(mood, rng, candidates)
    feeling = _feeling(mood, rng)
    base = _base(feeling, None if cover is None else cover[1], rng)
    if base is not None:
        base = _fit(base, cells)
    used = [name for name, part in (("cover", cover), ("feeling", feeling)) if part is not None]
    source = "+".join(used) if base is not None else "rings"
    cover_score = None if cover is None else cover[0]
    return Picture(_compose(mode, rings, base), source, ring_score, cover_score, seed, mode)


def add_bases(mood: str, count: int = 2, *, folder: Optional[Path] = None) -> list[Path]:
    """Write ``count`` new ring base images into a mood folder as ``ring-NN.png``. Existing files stay."""
    base = folder or MOODS_DIR
    if mood not in moods(base):
        raise ValueError(f"no mood folder for {mood!r}")
    target = base / mood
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
    add = sub.add_parser("add-bases", help="write new ring base images into mood folders")
    add.add_argument("--mood", action="append", help="one mood (repeatable); default every mood")
    add.add_argument("--count", type=int, default=2, help="images per mood (default 2)")
    args = parser.parse_args(argv)
    for mood in args.mood or sorted(moods()):
        for path in add_bases(mood, args.count):
            print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
