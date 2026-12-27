import io
import shutil

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from karaoke import coverart, moodframe, moodpic, moodpic_web


def test_rings_are_deterministic_and_vary_by_seed():
    a = moodpic._rings("sad", 1, 64, 0.5)
    assert a.shape == (64, 64, 3) and a.dtype == np.uint8
    assert np.array_equal(a, moodpic._rings("sad", 1, 64, 0.5))
    assert not np.array_equal(a, moodpic._rings("sad", 2, 64, 0.5))


def test_best_rings_reach_the_mood_colour():
    for mood in ("happy", "sad", "angry"):
        score, _ = moodpic._best_rings(mood, 7, 64, 0.5)
        assert score >= 0.6, (mood, score)


def test_modes_compose_as_documented():
    rings = np.full((64, 64, 3), 10, np.uint8)
    base = np.full((64, 64, 3), 200, np.uint8)
    assert np.array_equal(moodpic._compose("rings", rings, base), rings)
    assert np.array_equal(moodpic._compose("mosaic", rings, base), base)
    mix = moodpic._compose("mix", rings, base)
    assert mix[32, 32, 0] > 100 and mix[0, 0, 0] == 10  # base inside the circle only
    assert np.array_equal(moodpic._compose("mix", rings, None), rings)


def test_picture_is_deterministic_and_reports_its_source():
    first = moodpic.picture("tender", seed=5, pool=[])
    second = moodpic.picture("tender", seed=5, pool=[])
    assert np.array_equal(first.pixels, second.pixels)
    assert first.source == "feeling" and first.cover_score is None  # no covers in this pool
    assert moodpic.picture("tender", seed=5, mode="rings", pool=[]).source == "rings"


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


def test_mood_image_returns_png_with_provenance(monkeypatch):
    monkeypatch.setattr(moodframe, "art_pool", lambda directory=None: [])
    client = TestClient(moodpic_web.app)
    r = client.get("/api/mood-image", params={"mood": "happy", "seed": 3, "px": 256})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["x-mood-source"] == "feeling" and r.headers["x-cover-score"] == "-"
    assert Image.open(io.BytesIO(r.content)).size == (256, 256)


def test_mood_image_rejects_bad_input():
    client = TestClient(moodpic_web.app)
    assert client.get("/api/mood-image", params={"mood": "nope"}).status_code == 404
    assert client.get("/api/mood-image", params={"mood": "happy", "mode": "pixels"}).status_code == 400
    assert client.get("/api/mood-image", params={"mood": "happy", "cells": 48}).status_code == 400
    assert client.get("/api/mood-image", params={"mood": "happy", "seed": -1}).status_code == 400


def test_add_bases_keeps_old_files(tmp_path):
    (tmp_path / "happy").mkdir()
    (tmp_path / "happy" / "1.png").write_bytes(b"keep")
    assert [p.name for p in moodpic.add_bases("happy", 2, folder=tmp_path)] == ["ring-01.png", "ring-02.png"]
    assert [p.name for p in moodpic.add_bases("happy", 1, folder=tmp_path)] == ["ring-03.png"]
    assert (tmp_path / "happy" / "1.png").read_bytes() == b"keep"
    assert moodpic.moods(tmp_path) == {"happy": {"scenes": 1, "rings": 3}}


def test_add_bases_refuses_unknown_mood(tmp_path):
    (tmp_path / "happy").mkdir()
    with pytest.raises(ValueError):
        moodpic.add_bases("../etc", 1, folder=tmp_path)
    with pytest.raises(ValueError):
        moodpic.add_bases("new-mood", 1, folder=tmp_path)


def test_live_reports_offline_when_stage_is_down(monkeypatch):
    monkeypatch.setattr(moodpic_web, "STAGE_STATE_URL", "http://127.0.0.1:9/api/stage/state")
    moodpic_web._live.update(at=0.0, data=None)  # drop any cached stage state
    body = TestClient(moodpic_web.app).get("/api/live").json()
    assert body["live"] is False and "error" in body
