"""The stage's triad pixels, checked by running the stage's own script in Node.

The block mask must match karaoke.moodpic's rule (the preview's mosaic) at the stage's grid. The overlay and the
flash are checked on made-up inputs. The stage's chord onset comes from the chord timeline.
"""
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from karaoke import moodpic, stage_view

NODE = shutil.which("node")
GRID = 128
needs_node = pytest.mark.skipif(NODE is None, reason="needs node to run the stage's script")

HARNESS = r"""
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = cases.map((c) => {
  if (c.kind === 'mask') return Array.from(triadBlockMask(c.root, c.intervals, c.n, c.block, c.share));
  if (c.kind === 'overlay') {
    const result = new Uint8ClampedArray(c.n * c.n * 4);
    composePixels(Uint8Array.from(c.mask), c.n, c.block, Uint8ClampedArray.from(c.cover), c.lift, result);
    return Array.from(result);
  }
  return flashLift(c.since);
});
console.log(JSON.stringify(out));
"""


def _run(tmp_path: Path, cases: list) -> list:
    script = tmp_path / "pixels.js"
    script.write_text(stage_view._CHORD_MATH_JS + HARNESS)
    run = subprocess.run([NODE, str(script)], input=json.dumps(cases),
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr[-500:]
    return json.loads(run.stdout)


@needs_node
def test_stage_mask_agrees_with_preview(tmp_path):
    names = ["A", "F", "Gm7", "D#sus4", "Bdim", "C", "Dmaj7"]
    cases, refs = [], []
    for name in names:
        root, intervals = moodpic.chord_tones(name)
        cases.append({"kind": "mask", "root": root, "intervals": list(intervals), "n": GRID,
                      "block": moodpic.BLOCK, "share": moodpic.COVER_SHARE})
        refs.append(moodpic._triad_mask(name, np.zeros((GRID, GRID, 3)), GRID))
    m = GRID // moodpic.BLOCK
    for name, ref, js in zip(names, refs, _run(tmp_path, cases)):
        js = np.array(js, dtype=bool).reshape(m, m)
        assert int(js.sum()) == int(ref.sum()), name
        assert (js == ref).mean() >= 0.99, name


@needs_node
def test_overlay_shows_the_cover_only_inside_the_mask_and_lifts_it(tmp_path):
    n, block = 8, 2
    m = n // block
    mask = [0] * (m * m)
    for b in (0, 5, 15):
        mask[b] = 1
    cover = [200, 50, 10, 255] * (n * n)
    (out,) = _run(tmp_path, [{"kind": "overlay", "mask": mask, "n": n, "block": block,
                              "cover": cover, "lift": 0.2}])
    got = np.array(out, dtype=np.uint8).reshape(n, n, 4)
    inside = np.zeros((n, n), dtype=bool)
    for b in (0, 5, 15):
        by, bx = divmod(b, m)
        inside[by * block:(by + 1) * block, bx * block:(bx + 1) * block] = True
    assert (got[..., 3][inside] == 255).all()
    assert (got[..., 3][~inside] == 0).all()
    lifted = np.array([200, 50, 10]) + (255 - np.array([200, 50, 10])) * 0.2
    assert np.abs(got[inside][:, :3].astype(int) - lifted).max() <= 1


@needs_node
def test_flash_lift_is_full_at_the_change_and_gone_after_1_5_s(tmp_path):
    lifts = _run(tmp_path, [{"kind": "flash", "since": s} for s in (0.0, 0.75, 1.5, 3.0, None)])
    assert lifts[0] == pytest.approx(0.45)
    assert lifts[1] == pytest.approx(0.225)
    assert lifts[2:] == [0, 0, 0]


def test_chord_figure_gives_the_onset_and_the_triad():
    timeline = {"chords": [
        {"at": 10.0, "end": 12.5, "name": "Am", "roman": "vi"},
        {"at": 12.5, "end": 15.0, "name": "F", "roman": "IV"},
    ]}
    assert stage_view._chord_figure(timeline, 13.0, "F") == {
        "chord_since": 0.5, "chord_root": 5, "chord_intervals": [0, 4, 7]}
    assert stage_view._chord_figure(timeline, 13.0, None) == {
        "chord_since": None, "chord_root": None, "chord_intervals": None}


def test_pixels_are_triad_driven_and_mix_keeps_the_rings_visualiser(monkeypatch):
    monkeypatch.delenv("KARAOKE_STAGE_PIXELS", raising=False)
    assert stage_view._chord_pixels_enabled() is True
    html = stage_view.render_mood_html()
    assert "const PIXELS_CHORD = true;" in html
    assert "const PIXEL_GRID = 128;" in html
    assert "if (visualMode === 'mosaic' && PIXELS_CHORD) {" in html
    # MIX runs the classic path: the mosaic inside the rings visualiser, both drawn
    assert "if (visualMode === 'mosaic' || visualMode === 'mix') {" in html
    assert "renderGenerativeRingsFrame(moodCanvasCtx" in html
    assert "visualMode === 'mix' && CHORD_MIX" not in html
    assert "chordFrameFor" not in html
    monkeypatch.setenv("KARAOKE_STAGE_PIXELS", "classic")
    assert stage_view._chord_pixels_enabled() is False
    html = stage_view.render_mood_html()
    assert "const PIXELS_CHORD = false;" in html
    assert "__CHORD_" not in html
