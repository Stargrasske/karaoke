"""The stage's pixel layer: the mood image, moved and lifted by the beat (MIX inside the rings, and PIXELS).

The pixel math runs in Node, in the stage's own script. The page checks that the stage no longer fetches cover art
and no longer reshuffles its pixels at random.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from karaoke import stage_view

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="needs node to run the stage's script")

HARNESS = r"""
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = cases.map((c) => {
  const o = new Uint8ClampedArray(c.n * c.n * 4);
  beatPixelCells(Uint8ClampedArray.from(c.src), Float32Array.from(c.jitter), c.n, c.amp, c.lift, o);
  return Array.from(o);
});
console.log(JSON.stringify(out));
"""


def _run(tmp_path: Path, cases: list) -> list:
    script = tmp_path / "pixels.js"
    script.write_text(stage_view._PIXELS_MATH_JS + HARNESS)
    run = subprocess.run([NODE, str(script)], input=json.dumps(cases),
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr[-500:]
    return json.loads(run.stdout)


def _ramp(n: int) -> list:
    """An n*n RGBA image whose red channel counts the cells: cell i has red 10 * i."""
    out = []
    for i in range(n * n):
        out += [10 * i, 0, 0, 255]
    return out


@needs_node
def test_no_motion_and_no_lift_gives_the_image_back(tmp_path):
    n = 4
    (out,) = _run(tmp_path, [{"n": n, "src": _ramp(n), "jitter": [4.0, -4.0] * (n * n),
                              "amp": 0.0, "lift": 0.0}])
    assert out == _ramp(n)


@needs_node
def test_a_moved_cell_takes_its_neighbours_colour(tmp_path):
    n = 4
    jitter = [0.0] * (n * n * 2)
    jitter[5 * 2] = 4.0        # cell 5 = (x=1, y=1): x jitter +4 is +1 cell at amp 1
    (out,) = _run(tmp_path, [{"n": n, "src": _ramp(n), "jitter": jitter, "amp": 1.0, "lift": 0.0}])
    red = out[0::4]
    assert red[5] == 10 * 6    # takes the red of cell 6 = (x=2, y=1)
    assert all(red[i] == 10 * i for i in range(n * n) if i != 5)


@needs_node
def test_a_lift_moves_the_channels_towards_white(tmp_path):
    n = 2
    src = [100, 50, 0, 255] * (n * n)
    (out,) = _run(tmp_path, [{"n": n, "src": src, "jitter": [0.0] * (n * n * 2), "amp": 0.0, "lift": 0.2}])
    assert out[:4] == [131, 91, 51, 255]   # 100 + 155*0.2, 50 + 205*0.2, 0 + 255*0.2


@needs_node
def test_moves_stay_inside_the_image(tmp_path):
    n = 4
    jitter = [0.0] * (n * n * 2)
    jitter[(n - 1) * 2] = 4.0  # the top-right cell pushed right, past the edge
    (out,) = _run(tmp_path, [{"n": n, "src": _ramp(n), "jitter": jitter, "amp": 1.0, "lift": 0.0}])
    assert out[((n - 1)) * 4] == 10 * (n - 1)


def test_the_stage_shows_only_the_playing_songs_cover_and_never_reshuffles():
    html = stage_view.render_mood_html()
    assert "/api/mood-cover-image?library=0&art_url=" in html   # the playing song's cover, never a library cover
    assert "loadCoverImage(artUrl)" in html and "loadCoverImage(currentArtUrl)" in html
    for gone in ("updateMosaicBuffer", "reseedPixelRandomizer", "pixelPermutation", "window.lastBeat",
                 "PIXELS_CHORD", "chordFix"):
        assert gone not in html, gone


def test_mix_and_pixels_both_move_with_the_beat_and_mix_keeps_the_rings():
    html = stage_view.render_mood_html()
    assert "function updatePixelsBeat(" in html
    assert "if (visualMode === 'mosaic' || visualMode === 'mix') {\n        updatePixelsBeat(beatPulse, soundPower);" in html
    assert "renderGenerativeRingsFrame(moodCanvasCtx" in html


def test_a_new_scene_comes_with_each_song_not_each_beat():
    html = stage_view.render_mood_html()
    assert "window.lastSongKey" in html
    assert "Math.abs(currentBeat - window.lastBeat)" not in html


def test_chord_figure_gives_the_onset_and_the_triad():
    timeline = {"chords": [
        {"at": 10.0, "end": 12.5, "name": "Am", "roman": "vi"},
        {"at": 12.5, "end": 15.0, "name": "F", "roman": "IV"},
    ]}
    assert stage_view._chord_figure(timeline, 13.0, "F") == {
        "chord_since": 0.5, "chord_root": 5, "chord_intervals": [0, 4, 7]}
    assert stage_view._chord_figure(timeline, 13.0, None) == {
        "chord_since": None, "chord_root": None, "chord_intervals": None}


def test_the_room_mic_starts_off_and_the_visuals_never_read_it():
    html = stage_view.render_mood_html()
    assert "let micActive = false;" in html
    assert "ENABLE ROOM MIC [R]" in html
    # Only the button and the R key switch the mic on; no load or click handler does.
    assert html.count("toggleMic();") == 2
    for gone in ("roomVibeLevel * 0.25", "micPeakImpulse", "roomVibeLevel * 0.35", "roomVibeLevel * 1.6"):
        assert gone not in html, gone


def test_sound_level_squashes_the_timeline_arousal():
    assert stage_view._sound_level({"arousal": 0.0}) == 0.5
    assert stage_view._sound_level({"arousal": 2.0}) > 0.98
    assert stage_view._sound_level({"arousal": -2.0}) < 0.02
    assert stage_view._sound_level(None) is None
    assert stage_view._sound_level({"valence": 0.1}) is None
