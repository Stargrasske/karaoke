"""The stage's live audio-reactive visualizer: coherent pixel wave, FFT rings, ASCII, Kaleido, and room-mic guards."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from karaoke import dashboard_api, stage_view

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="needs node to run the stage's script")

HARNESS = r"""
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = cases.map((c) => {
  const o = new Uint8ClampedArray(c.n * c.n * 4);
  coherentPixelWave(Uint8ClampedArray.from(c.src), c.n, c.tSec, c.rippleAmp, c.waveAmp, c.lift, c.wave, o);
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
    (out,) = _run(tmp_path, [{"n": n, "src": _ramp(n), "tSec": 0.0,
                              "rippleAmp": 0.0, "waveAmp": 0.0, "lift": 0.0, "wave": [0.0] * 16}])
    assert out == _ramp(n)


@needs_node
def test_horizontal_wave_shifts_scanlines_coherently(tmp_path):
    n = 4
    (out,) = _run(tmp_path, [{"n": n, "src": _ramp(n), "tSec": 0.0,
                              "rippleAmp": 0.0, "waveAmp": 1.0, "lift": 0.0, "wave": [1.0] * 16}])
    red = out[0::4]
    assert red[0] == 10 * 1
    assert red[1] == 10 * 2
    assert red[2] == 10 * 3
    assert red[3] == 10 * 3  # clamped inside image


@needs_node
def test_coherent_wave_stays_inside_bounds_and_valid_rgba(tmp_path):
    n = 6
    (out,) = _run(tmp_path, [{"n": n, "src": _ramp(n), "tSec": 1.2,
                              "rippleAmp": 4.0, "waveAmp": 3.0, "lift": 0.25, "wave": [0.9, -0.9] * 8}])
    assert len(out) == n * n * 4
    assert all(0 <= v <= 255 for v in out)
    assert all(out[i] == 255 for i in range(3, len(out), 4))


@needs_node
def test_mood_and_embedded_scripts_parse_cleanly(tmp_path):
    for label, html in [("mood", stage_view.render_mood_html()), ("embedded", dashboard_api.embedded_mood())]:
        m = re.search(r"<script>([\s\S]*?)</script>", html)
        assert m is not None, f"{label} missing <script>"
        js_file = tmp_path / f"{label}.js"
        js_file.write_text(m.group(1))
        run = subprocess.run([NODE, "--check", str(js_file)], capture_output=True, text=True, timeout=30)
        assert run.returncode == 0, f"{label} JS error: {run.stderr}"


def test_the_stage_shows_only_the_playing_songs_cover_and_wires_live_audio():
    html = stage_view.render_mood_html()
    assert "/api/mood-cover-image?library=0&art_url=" in html
    assert "loadCoverImage(artUrl)" in html and "loadCoverImage(currentArtUrl)" in html
    assert "/ws/audio-analyser" in html
    for mode in ("mix", "rings", "ascii", "kaleido", "mosaic"):
        assert f'data-mode="{mode}"' in html
    for gone in ("updateMosaicBuffer", "reseedPixelRandomizer", "pixelPermutation", "window.lastBeat",
                 "PIXELS_CHORD", "chordFix", "pixelsJitter"):
        assert gone not in html, gone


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
    assert html.count("toggleMic();") == 2
    for gone in ("roomVibeLevel * 0.25", "micPeakImpulse", "roomVibeLevel * 0.35", "roomVibeLevel * 1.6"):
        assert gone not in html, gone


def test_sound_level_squashes_the_timeline_arousal():
    assert stage_view._sound_level({"arousal": 0.0}) == 0.5
    assert stage_view._sound_level({"arousal": 2.0}) > 0.98
    assert stage_view._sound_level({"arousal": -2.0}) < 0.02
    assert stage_view._sound_level(None) is None
    assert stage_view._sound_level({"valence": 0.1}) is None
