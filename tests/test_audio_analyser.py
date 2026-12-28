"""Tests for live desktop-monitor audio analyser DSP and :8770/live preview routes."""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient

from karaoke import audio_analyser, moodpic_web
from karaoke.live_viz_html import LIVE_VIZ_HTML


def _sine(freq_hz: float, amp: float = 0.5, n: int = audio_analyser.FFT_SIZE) -> np.ndarray:
    t = np.arange(n, dtype=np.float32) / float(audio_analyser.SAMPLE_RATE)
    return (amp * np.sin(2.0 * np.pi * freq_hz * t)).astype(np.float32)


def test_analyze_pcm_silence():
    frame, mag = audio_analyser.analyze_pcm_frame(np.zeros(audio_analyser.FFT_SIZE, dtype=np.float32))
    assert frame["silent"] is True
    assert frame["rms"] == 0.0
    assert frame["bass"] == 0.0
    assert frame["mid"] == 0.0
    assert frame["high"] == 0.0
    assert len(frame["bands"]) == audio_analyser.NUM_BANDS
    assert len(frame["wave"]) == audio_analyser.NUM_WAVE
    assert all(v == 0.0 for v in frame["wave"])
    assert mag.shape[0] == audio_analyser.FFT_SIZE // 2 + 1


def test_bass_vs_high_bands():
    bass_frame, _ = audio_analyser.analyze_pcm_frame(_sine(85.0, amp=0.6))
    high_frame, _ = audio_analyser.analyze_pcm_frame(_sine(4200.0, amp=0.6))

    assert bass_frame["silent"] is False
    assert high_frame["silent"] is False
    assert bass_frame["bass"] > bass_frame["high"]
    assert high_frame["high"] > high_frame["bass"]
    assert high_frame["centroid"] > bass_frame["centroid"]
    # Zero-crossing aligned oscilloscope wave should carry real non-zero signal
    assert max(abs(v) for v in bass_frame["wave"]) > 0.3


def test_analyze_pcm_onset_triggers_on_transient():
    _, quiet_mag = audio_analyser.analyze_pcm_frame(np.zeros(audio_analyser.FFT_SIZE, dtype=np.float32))
    hit_frame, hit_mag = audio_analyser.analyze_pcm_frame(_sine(120.0, amp=0.8) + _sine(1800.0, amp=0.4), prev_mag=quiet_mag)
    steady_frame, _ = audio_analyser.analyze_pcm_frame(_sine(120.0, amp=0.8) + _sine(1800.0, amp=0.4), prev_mag=hit_mag)

    assert hit_frame["onset"] > 0.25
    assert steady_frame["onset"] < hit_frame["onset"]


def test_live_viz_html_script_syntax():
    m = re.search(r"<script>([\s\S]*?)</script>", LIVE_VIZ_HTML)
    assert m is not None, "LIVE_VIZ_HTML must contain an inline <script>"
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=True) as fh:
        fh.write(m.group(1))
        fh.flush()
        res = subprocess.run([node, "--check", fh.name], capture_output=True, text=True)
        assert res.returncode == 0, f"JS syntax error: {res.stderr}"


def test_moodpic_web_live_routes_and_websocket():
    fake_frame = audio_analyser.empty_frame(source="test.monitor", active=True)
    fake_frame["silent"] = False
    fake_frame["bass"] = 0.72

    class _FakeAnalyser:
        def ensure_running(self) -> None:
            pass

        def snapshot(self, auto_start: bool = True) -> dict:
            return dict(fake_frame)

    client = TestClient(moodpic_web.app)
    r_live = client.get("/live")
    assert r_live.status_code == 200
    for mode in ("combined", "kaleido", "ascii", "pixels"):
        assert f'data-mode="{mode}"' in r_live.text

    with patch.object(audio_analyser, "get_analyser", return_value=_FakeAnalyser()):
        r_frame = client.get("/api/audio/frame")
        assert r_frame.status_code == 200
        body = r_frame.json()
        assert body["active"] is True
        assert body["bass"] == 0.72
        assert len(body["bands"]) == audio_analyser.NUM_BANDS

        with client.websocket_connect("/ws/audio-analyser") as ws:
            msg = ws.receive_json()
            assert msg["active"] is True
            assert msg["source"] == "test.monitor"
            assert len(msg["wave"]) == audio_analyser.NUM_WAVE
