import io
import shutil

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from karaoke import coverart, moodframe, moodpic, moodpic_web


def test_parse_chord_reads_the_names_the_timelines_use():
    cases = {
        "A#": (10, "major"), "Cm": (0, "minor"), "Dm7": (2, "min7"), "Bdim": (11, "dim"),
        "C": (0, "major"), "G#m": (8, "minor"), "Bmaj7": (11, "maj7"), "C#m": (1, "minor"),
        "G#m7": (8, "min7"), "G#m6": (8, "min6"), "Cm6": (0, "min6"), "D#sus4": (3, "sus"),
        "G7": (7, "dom7"), "Bb": (10, "major"), "Bbm": (10, "minor"), "Cdim7": (0, "dim7"),
        "Caug": (0, "aug"), "Cmaj": (0, "major"),
    }
    for name, expected in cases.items():
        assert moodpic.parse_chord(name) == expected, name


def test_unreadable_chord_names_have_no_tones():
    for name in ("", None, "N.C.", "X", "?"):
        assert moodpic.chord_tones(name) is None, name


def test_chord_rings_are_deterministic_and_move_with_time():
    a = moodpic.chord_rings("happy", "C", 0.0, 64, 0.5)
    assert a.shape == (64, 64, 3) and a.dtype == np.uint8
    assert np.array_equal(a, moodpic.chord_rings("happy", "C", 0.0, 64, 0.5))
    assert not np.array_equal(a, moodpic.chord_rings("happy", "C", 1.0, 64, 0.5))


def test_triad_figure_is_brightest_at_the_chord_change():
    black = np.zeros((64, 64, 3), np.uint8)
    fresh = moodpic._figure(black, "C", 0.0).astype(float).mean()
    steady = moodpic._figure(black, "C", 10.0).astype(float).mean()
    assert fresh > steady > 0


def test_triad_figure_is_visible_on_a_bright_base_and_differs_by_chord():
    base = np.full((64, 64, 3), (230, 230, 120), np.uint8)
    c_major = moodpic._figure(base, "C", 10.0).astype(int)  # steady, not the flash
    a_minor = moodpic._figure(base, "Am", 10.0).astype(int)
    changed = np.abs(c_major - base.astype(int)).max(axis=-1)
    assert (changed > 60).sum() > 100  # the figure reads on bright art, at steady level
    assert (np.abs(c_major - a_minor).max(axis=-1) > 60).sum() > 100  # and it differs by chord


def test_mix_keeps_the_base_dominant():
    base = np.full((64, 64, 3), (200, 40, 40), np.uint8)
    rings = moodpic.chord_rings("angry", "C", 0.0, 64, 0.5)
    mixed = moodpic._mix(base, rings).astype(int)
    shift = np.abs(mixed - base.astype(int)).max()
    assert shift <= 255 * moodpic.RING_ALPHA + 1


def test_cover_shows_in_whole_blocks_on_the_mask_only():
    base = np.zeros((64, 64, 3), np.uint8)
    cover = np.full((64, 64, 3), 255, np.uint8)
    rings = moodpic.chord_rings("happy", "C", 0.0, 64, 0.5)
    mask = moodpic._triad_mask("C", rings, 64)
    out = moodpic._mosaic(base, cover, mask)
    shown = out.sum(axis=-1) > 0
    per_block = shown.reshape(16, 4, 16, 4).mean(axis=(1, 3))
    assert set(np.unique(per_block)) <= {0.0, 1.0}  # every block is all-on or all-off
    assert int(mask.sum()) == round(moodpic.COVER_SHARE * 16 * 16)
    assert int(per_block.sum()) == int(mask.sum())


def test_cover_blocks_follow_the_chord():
    rings = moodpic.chord_rings("happy", "C", 0.0, 64, 0.5)
    c_mask = moodpic._triad_mask("C", rings, 64)
    a_mask = moodpic._triad_mask("Am", rings, 64)
    assert not np.array_equal(c_mask, a_mask)
    assert int(c_mask.sum()) == int(a_mask.sum()) == round(moodpic.COVER_SHARE * 16 * 16)


def test_picture_is_deterministic_and_says_what_it_drew(monkeypatch):
    monkeypatch.setattr(moodframe, "art_pool", lambda directory=None: [])
    first = moodpic.picture("tender", seed=5, chord="F", since=0.5)
    second = moodpic.picture("tender", seed=5, chord="F", since=0.5)
    assert np.array_equal(first.pixels, second.pixels)
    assert first.figure and first.chord == "F" and first.source == "feeling"
    no_chord = moodpic.picture("tender", seed=5, chord="N.C.")
    assert not no_chord.figure and no_chord.chord == ""
    assert moodpic.picture("tender", seed=5, mode="rings", chord="F").source == "rings"


def test_base_choice_uses_scenes_or_rings_only(tmp_path):
    scenes, rings = tmp_path / "scenes", tmp_path / "rings"
    (scenes / "happy").mkdir(parents=True)
    Image.new("RGB", (64, 64), (255, 0, 0)).save(scenes / "happy" / "1.png")
    (rings / "happy").mkdir(parents=True)
    Image.new("RGB", (64, 64), (0, 0, 255)).save(rings / "happy" / "ring-01.png")
    kwargs = {"pool": [], "scenes_dir": scenes, "rings_dir": rings}
    assert moodpic.picture("happy", base="scene", **kwargs).base_file == "happy/1.png"
    assert moodpic.picture("happy", base="ring", **kwargs).base_file == "happy/ring-01.png"
    seen = {moodpic.picture("happy", seed=s, base="any", **kwargs).base_file for s in range(20)}
    assert seen == {"happy/1.png", "happy/ring-01.png"}
    with pytest.raises(ValueError):
        moodpic.picture("happy", base="pixels", **kwargs)


def test_add_bases_writes_rings_beside_the_scenes(tmp_path):
    scenes, rings = tmp_path / "scenes", tmp_path / "rings"
    (scenes / "happy").mkdir(parents=True)
    scene = scenes / "happy" / "1.png"
    scene.write_bytes(b"keep")
    made = moodpic.add_bases("happy", 2, scenes_dir=scenes, rings_dir=rings)
    assert [p.name for p in made] == ["ring-01.png", "ring-02.png"]
    assert all(p.parent == rings / "happy" for p in made)
    more = moodpic.add_bases("happy", 1, scenes_dir=scenes, rings_dir=rings)
    assert [p.name for p in more] == ["ring-03.png"]
    assert scene.read_bytes() == b"keep"
    assert moodpic.moods(scenes, rings) == {"happy": {"scenes": 1, "rings": 3}}


def test_add_bases_refuses_unknown_mood(tmp_path):
    scenes, rings = tmp_path / "scenes", tmp_path / "rings"
    (scenes / "happy").mkdir(parents=True)
    with pytest.raises(ValueError):
        moodpic.add_bases("../etc", 1, scenes_dir=scenes, rings_dir=rings)
    with pytest.raises(ValueError):
        moodpic.add_bases("new-mood", 1, scenes_dir=scenes, rings_dir=rings)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_square_crop_drops_the_side_bars(tmp_path):
    frame = tmp_path / "frame.png"
    img = Image.new("RGB", (160, 90), (0, 0, 0))
    img.paste((200, 30, 30), (35, 0, 125, 90))  # a 90x90 red square between black bars
    img.save(frame)
    squeezed = coverart.sample(frame, 16, 16)
    cropped = coverart.sample(frame, 16, 16, square=True)
    assert squeezed is not None and cropped is not None
    assert squeezed[8][0][0] < 60  # squeezed: the left cell is still black bar
    assert cropped[8][0][0] > 150  # cropped: the left cell is red


def test_mood_image_api_takes_chord_since_and_base(monkeypatch):
    monkeypatch.setattr(moodframe, "art_pool", lambda directory=None: [])
    client = TestClient(moodpic_web.app)
    r = client.get("/api/mood-image", params={"mood": "happy", "chord": "Am", "since": 0.42,
                                              "base": "scene", "px": 128})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["x-chord"] == "Am" and r.headers["x-figure"] == "true"
    assert r.headers["x-since"] == "0.4" and r.headers["x-base"] == "scene"
    assert r.headers["x-base-file"].startswith("happy/")
    assert Image.open(io.BytesIO(r.content)).size == (128, 128)
    assert client.get("/api/mood-image", params={"mood": "happy", "since": 2.2}).headers["x-since"] == "2.2"


def test_mood_image_api_rejects_bad_input():
    client = TestClient(moodpic_web.app)
    assert client.get("/api/mood-image", params={"mood": "nope"}).status_code == 404
    assert client.get("/api/mood-image", params={"mood": "happy", "mode": "pixels"}).status_code == 400
    assert client.get("/api/mood-image", params={"mood": "happy", "base": "pixels"}).status_code == 400
    assert client.get("/api/mood-image", params={"mood": "happy", "cells": 48}).status_code == 400
    assert client.get("/api/mood-image", params={"mood": "happy", "seed": -1}).status_code == 400
    assert client.get("/api/mood-image", params={"mood": "happy", "since": -1}).status_code == 400


def test_chord_onset_uses_the_previous_prediction():
    moodpic_web._chord.update(chord=None, changed_at=0.0, predicted=None)
    t0 = 1000.0
    moodpic_web._track_chord({"chord": "C", "next_chord": "G", "next_chord_in": 2.0, "timestamp": t0}, t0)
    onset = moodpic_web._track_chord(
        {"chord": "G", "next_chord": "Am", "next_chord_in": 3.0, "timestamp": t0 + 2.6}, t0 + 2.6)
    assert onset == pytest.approx(t0 + 2.0)  # due at t0+2.0, not when the poll arrived


def test_live_reports_offline_when_stage_is_down(monkeypatch):
    monkeypatch.setattr(moodpic_web, "STAGE_STATE_URL", "http://127.0.0.1:9/api/stage/state")
    moodpic_web._live.update(at=0.0, data=None)  # drop any cached stage state
    body = TestClient(moodpic_web.app).get("/api/live").json()
    assert body["live"] is False and "error" in body
