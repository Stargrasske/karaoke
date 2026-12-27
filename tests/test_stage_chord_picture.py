"""The stage's chord picture: its script's pure math, run in Node, against karaoke.moodpic.

The stage (MIX mode) and the :8770 preview must draw the same picture for the same inputs. The math
lives in stage_view._CHORD_MATH_JS; this runs it in Node and compares it with the Python reference.
"""
import json
import shutil
import subprocess

import numpy as np
import pytest
from PIL import Image

from karaoke import moodart, moodpic, stage_view

NODE = shutil.which("node")

HARNESS = r"""
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = cases.map((c) => {
  const n = c.n;
  const maps = c.intervals.length ? toneMaps(c.root, c.intervals, n) : [];
  const base = c.base ? Uint8ClampedArray.from(c.base) : null;
  const scratch = { rings: new Float64Array(n * n * 3), mixed: new Float64Array(n * n * 3) };
  const rgba = new Uint8ClampedArray(n * n * 4);
  renderChordFrame(c.target, c.root, c.intervals, maps, c.since, c.energy, n, base, scratch, rgba);
  const rgb = [];
  for (let i = 0; i < n * n; i++) rgb.push(rgba[i * 4], rgba[i * 4 + 1], rgba[i * 4 + 2]);
  return rgb;
});
console.log(JSON.stringify(out));
"""

CASES = [
    ("energetic", "E", 0.0, 0.9),
    ("happy", "Am", 0.7, 0.5),
    ("sad", "G7", 2.3, 0.2),
    ("angry", "Bdim", None, 0.5),
    ("tender", "D#sus4", 0.2, 1.0),
    ("calm", "Gm6", 1.1, 0.35),
]


def _base_rgb(mood):
    with Image.open(moodpic.MOODS_DIR / mood / "2.png") as im:
        return np.asarray(im.convert("RGB").resize((64, 64), Image.BOX))


@pytest.mark.skipif(NODE is None, reason="needs node to run the stage's script")
def test_stage_picture_matches_the_preview(tmp_path):
    targets = {
        name: {"hue": t.hue, "saturation": t.saturation, "value": t.value, "contrast": t.contrast}
        for name, t in moodart.MOOD_TARGETS.items()
    }
    payload, refs = [], []
    for mood, chord, since, energy in CASES:
        base = _base_rgb(mood)
        root, intervals = moodpic.chord_tones(chord)
        rgba = np.dstack([base, np.full((64, 64), 255, np.uint8)]).reshape(-1).tolist()
        payload.append({"n": 64, "target": targets[mood], "root": root, "intervals": list(intervals),
                        "since": since, "energy": energy, "base": rgba})
        rings = moodpic.chord_rings(mood, chord, since, 64, energy)
        refs.append(moodpic._figure(moodpic._mix(base, rings), chord, since))
    script = tmp_path / "picture.js"
    script.write_text(stage_view._CHORD_MATH_JS + HARNESS)
    run = subprocess.run([NODE, str(script)], input=json.dumps(payload),
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr[-500:]
    for (mood, chord, since, _), js, ref in zip(CASES, json.loads(run.stdout), refs):
        js = np.array(js, dtype=int).reshape(64, 64, 3)
        diff = np.abs(js - ref.astype(int))
        assert diff.max() <= 1, (mood, chord, since, int(diff.max()))
        assert (diff == 0).mean() >= 0.98, (mood, chord, since, float((diff == 0).mean()))


def test_chord_figure_gives_the_onset_and_the_triad():
    timeline = {"chords": [
        {"at": 10.0, "end": 12.5, "name": "Am", "roman": "vi"},
        {"at": 12.5, "end": 15.0, "name": "F", "roman": "IV"},
    ]}
    assert stage_view._chord_figure(timeline, 13.0, "F") == {
        "chord_since": 0.5, "chord_root": 5, "chord_intervals": [0, 4, 7]}
    assert stage_view._chord_figure(timeline, 13.0, None) == {
        "chord_since": None, "chord_root": None, "chord_intervals": None}


def test_mix_switch_defaults_to_the_chord_picture(monkeypatch):
    monkeypatch.delenv("KARAOKE_STAGE_MIX", raising=False)
    assert stage_view._chord_mix_enabled() is True
    assert "const CHORD_MIX = true;" in stage_view.render_mood_html()
    monkeypatch.setenv("KARAOKE_STAGE_MIX", "classic")
    assert stage_view._chord_mix_enabled() is False
    html = stage_view.render_mood_html()
    assert "const CHORD_MIX = false;" in html
    assert "__CHORD_" not in html and "/*__CHORD_MATH__*/" not in html
