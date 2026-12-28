"""Live desktop audio-monitor analyser for music visualizers.

Captures the digital speaker output monitor via ``parec`` (never the room
microphone), computes real-time Hann-windowed FFT bands, time-domain
oscilloscope samples, and spectral-flux onset energy, and exposes the latest
frame to WebSocket/HTTP consumers.

Auto-starts on first consumer read and auto-stops after ``IDLE_STOP_S``
seconds with no readers, so idle CPU usage is zero.
"""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import threading
import time
from typing import Any, Optional

import numpy as np

from .logger import log

SAMPLE_RATE = 22050
FFT_SIZE = 1024
HOP_SIZE = 512  # ~43 frames/sec at 22050 Hz
NUM_BANDS = 32
NUM_WAVE = 64
IDLE_STOP_S = 15.0
SILENCE_RMS = 1e-4

# Precomputed Hann window and log-spaced FFT bin edges (35 Hz .. 10 kHz)
_HANN = np.hanning(FFT_SIZE).astype(np.float32)


def _make_band_edges(
    num_bands: int = NUM_BANDS,
    fft_size: int = FFT_SIZE,
    sample_rate: int = SAMPLE_RATE,
    f_min: float = 35.0,
    f_max: float = 10000.0,
) -> list[tuple[int, int]]:
    """Compute monotonically increasing (lo, hi) FFT bin ranges on a log scale."""
    max_bin = fft_size // 2
    freqs = np.geomspace(f_min, min(f_max, sample_rate * 0.48), num_bands + 1)
    bin_hz = sample_rate / float(fft_size)
    edges: list[tuple[int, int]] = []
    prev = 1
    for i in range(num_bands):
        lo = max(prev, int(math.floor(freqs[i] / bin_hz)))
        hi = max(lo + 1, int(math.ceil(freqs[i + 1] / bin_hz)))
        lo = min(lo, max_bin - 1)
        hi = min(max(hi, lo + 1), max_bin)
        edges.append((lo, hi))
        prev = lo
    return edges


_BAND_EDGES = _make_band_edges()


def _align_waveform(samples: np.ndarray, num_wave: int = NUM_WAVE) -> list[float]:
    """Extract a zero-crossing-aligned oscilloscope trace of length ``num_wave``.

    Aligning to a rising zero-crossing prevents the waveform from jittering
    horizontally across frames while preserving the real audio shape.
    """
    n = len(samples)
    if n < num_wave:
        padded = np.zeros(num_wave, dtype=np.float32)
        padded[:n] = samples
        return [round(float(v), 4) for v in padded]

    # Pick a clean 256-sample window (~11.6 ms) starting at a rising zero-crossing
    span = min(n, max(num_wave * 4, 256))
    search_end = max(1, n - span)
    start = 0
    for i in range(1, search_end):
        if samples[i - 1] <= 0.0 < samples[i]:
            start = i
            break

    seg = samples[start : start + span]
    # Downsample to num_wave points via linear interpolation
    idx = np.linspace(0, len(seg) - 1, num_wave)
    out = np.interp(idx, np.arange(len(seg)), seg)
    # Soft-normalize peak while keeping quiet passages quiet
    peak = float(np.max(np.abs(out)))
    if peak > 0.02:
        gain = min(4.0, 0.92 / peak)
        out = np.tanh(out * gain)
    else:
        out = out * 4.0
    return [round(float(np.clip(v, -1.0, 1.0)), 4) for v in out]


def analyze_pcm_frame(
    samples: np.ndarray,
    prev_mag: Optional[np.ndarray] = None,
    sample_rate: int = SAMPLE_RATE,
    num_bands: int = NUM_BANDS,
    num_wave: int = NUM_WAVE,
) -> tuple[dict[str, Any], np.ndarray]:
    """Analyze a float32 mono PCM window in ``[-1, 1]`` into visualizer features.

    Pure function (no I/O) so DSP math can be unit-tested deterministically.
    Returns ``(frame_dict, raw_mag_spectrum)``.
    """
    arr = np.asarray(samples, dtype=np.float32)
    if arr.size < FFT_SIZE:
        padded = np.zeros(FFT_SIZE, dtype=np.float32)
        padded[-arr.size :] = arr
        arr = padded
    elif arr.size > FFT_SIZE:
        arr = arr[-FFT_SIZE:]

    raw_rms = float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0
    silent = raw_rms < SILENCE_RMS

    # Remove DC offset and apply Hann window
    centered = arr - float(np.mean(arr))
    windowed = centered * _HANN
    mag = np.abs(np.fft.rfft(windowed)) / (FFT_SIZE * 0.5)

    # Log-spaced frequency bands with dB-like compression
    edges = _BAND_EDGES if num_bands == NUM_BANDS else _make_band_edges(num_bands, FFT_SIZE, sample_rate)
    bands: list[float] = []
    for idx, (lo, hi) in enumerate(edges):
        val = float(np.sqrt(np.mean(mag[lo:hi] ** 2))) if hi > lo else 0.0
        # Slight high-frequency tilt compensation (music energy rolls off ~1/f)
        tilt = 1.0 + (idx / max(1, num_bands - 1)) * 2.4
        compressed = math.log1p(val * tilt * 28.0) / math.log1p(12.0)
        bands.append(round(min(1.0, max(0.0, compressed)), 4))

    # Sub-bands: bass (0..5 ~ 35-180Hz), mid (6..19 ~ 180-2kHz), high (20..31 ~ 2-10kHz)
    n_b = len(bands)
    b_end = max(1, int(n_b * 0.20))
    m_end = max(b_end + 1, int(n_b * 0.62))
    bass = float(np.mean(bands[:b_end])) if bands[:b_end] else 0.0
    mid = float(np.mean(bands[b_end:m_end])) if bands[b_end:m_end] else 0.0
    high = float(np.mean(bands[m_end:])) if bands[m_end:] else 0.0

    # Perceptual RMS in 0..1
    rms = min(1.0, math.log1p(raw_rms * 18.0) / math.log1p(6.0)) if not silent else 0.0

    # Positive spectral flux -> onset / transient detector (kicks, snares, strums)
    onset = 0.0
    if prev_mag is not None and prev_mag.shape == mag.shape and not silent:
        diff = np.maximum(0.0, mag - prev_mag)
        flux = float(np.sum(diff))
        onset = min(1.0, math.log1p(flux * 6.5) / math.log1p(5.0))

    # Normalized spectral centroid (0 = dark/subby, 1 = bright/airy)
    mag_sum = float(np.sum(mag))
    if mag_sum > 1e-7 and not silent:
        bins = np.arange(mag.size, dtype=np.float32)
        centroid = float(np.sum(bins * mag) / mag_sum) / max(1.0, mag.size * 0.45)
        centroid = min(1.0, max(0.0, centroid))
    else:
        centroid = 0.0

    wave = [0.0] * num_wave if silent else _align_waveform(centered, num_wave=num_wave)

    frame = {
        "rms": round(rms, 4),
        "bass": round(bass, 4),
        "mid": round(mid, 4),
        "high": round(high, 4),
        "onset": round(onset, 4),
        "centroid": round(centroid, 4),
        "bands": bands,
        "wave": wave,
        "silent": silent,
    }
    return frame, mag


def empty_frame(source: str = "", active: bool = False, error: str = "") -> dict[str, Any]:
    """Zeroed frame shape returned while idle or when monitor capture is unavailable."""
    return {
        "active": active,
        "source": source,
        "error": error,
        "silent": True,
        "rms": 0.0,
        "bass": 0.0,
        "mid": 0.0,
        "high": 0.0,
        "onset": 0.0,
        "centroid": 0.0,
        "bands": [0.0] * NUM_BANDS,
        "wave": [0.0] * NUM_WAVE,
        "ts": round(time.time(), 3),
    }


class LiveAudioAnalyser:
    """Background ``parec`` monitor reader producing smoothed 30–43 Hz audio frames."""

    def __init__(self, source: Optional[str] = None, idle_stop_s: float = IDLE_STOP_S) -> None:
        self._explicit_source = source
        self._idle_stop_s = idle_stop_s
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen] = None
        self._stop_evt = threading.Event()
        self._last_read = 0.0
        self._latest: dict[str, Any] = empty_frame()
        self._smooth_bands = np.zeros(NUM_BANDS, dtype=np.float32)
        self._smooth_bass = 0.0
        self._smooth_mid = 0.0
        self._smooth_high = 0.0
        self._smooth_rms = 0.0
        self._smooth_onset = 0.0
        # Slow-adapting peak RMS for automatic gain control (keeps low speaker
        # volume lively without amplifying background noise during silence).
        self._peak_rms = 0.12

    def resolve_source(self) -> str:
        """Resolve the PipeWire/PulseAudio output monitor source name."""
        if self._explicit_source:
            return self._explicit_source
        env_src = os.environ.get("KARAOKE_AUDIO_MONITOR", "").strip()
        if env_src:
            return env_src
        try:
            from . import sample_audio

            return sample_audio.monitor_source() or ""
        except Exception as exc:
            log.debug("audio_analyser: monitor_source lookup failed: %s", exc)
            return ""

    def ensure_running(self) -> None:
        """Start the background capture thread if not already active."""
        with self._lock:
            self._last_read = time.monotonic()
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_evt.clear()
            self._thread = threading.Thread(
                target=self._run_loop, name="karaoke-audio-analyser", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        """Stop the background capture thread and terminate ``parec``."""
        self._stop_evt.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)

    def snapshot(self, auto_start: bool = True) -> dict[str, Any]:
        """Return the latest audio analysis frame (starting capture on demand)."""
        if auto_start:
            self.ensure_running()
        with self._lock:
            self._last_read = time.monotonic()
            return dict(self._latest)

    def _smooth_and_store(self, raw: dict[str, Any], source: str) -> None:
        """Apply fast-attack / smooth-decay envelope so visuals feel snappy, not jittery."""
        bands_np = np.asarray(raw["bands"], dtype=np.float32)
        # Fast attack (0.65), smooth decay (0.22)
        rising = bands_np > self._smooth_bands
        self._smooth_bands = np.where(
            rising,
            self._smooth_bands * 0.35 + bands_np * 0.65,
            self._smooth_bands * 0.78 + bands_np * 0.22,
        )

        def _env(curr: float, target: float, att: float = 0.60, dec: float = 0.20) -> float:
            k = att if target > curr else dec
            return curr * (1.0 - k) + target * k

        self._smooth_rms = _env(self._smooth_rms, raw["rms"], 0.55, 0.18)
        self._smooth_bass = _env(self._smooth_bass, raw["bass"], 0.68, 0.22)
        self._smooth_mid = _env(self._smooth_mid, raw["mid"], 0.60, 0.22)
        self._smooth_high = _env(self._smooth_high, raw["high"], 0.65, 0.25)
        self._smooth_onset = _env(self._smooth_onset, raw["onset"], 0.82, 0.28)

        frame = {
            "active": True,
            "source": source,
            "error": "",
            "silent": bool(raw["silent"]),
            "rms": round(float(self._smooth_rms), 4),
            "bass": round(float(self._smooth_bass), 4),
            "mid": round(float(self._smooth_mid), 4),
            "high": round(float(self._smooth_high), 4),
            "onset": round(float(self._smooth_onset), 4),
            "centroid": raw["centroid"],
            "bands": [round(float(v), 4) for v in self._smooth_bands],
            "wave": raw["wave"],
            "ts": round(time.time(), 3),
        }
        with self._lock:
            self._latest = frame

    def _run_loop(self) -> None:
        if not shutil.which("parec"):
            with self._lock:
                self._latest = empty_frame(error="parec not found on PATH")
            return

        ring = np.zeros(FFT_SIZE, dtype=np.float32)
        prev_mag: Optional[np.ndarray] = None
        hop_bytes = HOP_SIZE * 2  # int16 mono = 2 bytes/sample

        while not self._stop_evt.is_set():
            if time.monotonic() - self._last_read > self._idle_stop_s:
                break

            source = self.resolve_source()
            if not source:
                with self._lock:
                    self._latest = empty_frame(error="no desktop monitor source found")
                time.sleep(1.0)
                continue

            cmd = [
                "parec",
                "-d",
                source,
                f"--rate={SAMPLE_RATE}",
                "--channels=1",
                "--format=s16le",
                "--latency-msec=30",
            ]
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                self._proc = proc
            except Exception as exc:
                with self._lock:
                    self._latest = empty_frame(source=source, error=str(exc)[:120])
                time.sleep(1.5)
                continue

            try:
                stdout = proc.stdout
                assert stdout is not None
                while not self._stop_evt.is_set():
                    if time.monotonic() - self._last_read > self._idle_stop_s:
                        break
                    chunk = stdout.read(hop_bytes)
                    if not chunk or len(chunk) < hop_bytes:
                        break
                    hop = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0
                    ring = np.roll(ring, -HOP_SIZE)
                    ring[-HOP_SIZE:] = hop
                    hop_rms = float(np.sqrt(np.mean(hop * hop)))
                    if hop_rms >= SILENCE_RMS:
                        if hop_rms > self._peak_rms:
                            self._peak_rms = self._peak_rms * 0.72 + hop_rms * 0.28
                        else:
                            self._peak_rms = max(0.03, self._peak_rms * 0.994)
                        gain = min(10.0, 0.34 / max(0.03, self._peak_rms))
                        scaled = np.clip(ring * gain, -1.0, 1.0)
                    else:
                        scaled = ring
                    raw, prev_mag = analyze_pcm_frame(scaled, prev_mag=prev_mag)
                    self._smooth_and_store(raw, source=source)
            except Exception as exc:
                log.debug("audio_analyser: read loop error: %s", exc)
            finally:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                self._proc = None

            if not self._stop_evt.is_set() and (time.monotonic() - self._last_read <= self._idle_stop_s):
                time.sleep(0.5)

        with self._lock:
            self._latest = empty_frame(source=self._latest.get("source", ""), active=False)


_singleton: Optional[LiveAudioAnalyser] = None
_singleton_lock = threading.Lock()


def get_analyser() -> LiveAudioAnalyser:
    """Process-wide singleton analyser shared by WebSocket and HTTP endpoints."""
    global _singleton
    with _singleton_lock:
        if _singleton is None:
            _singleton = LiveAudioAnalyser()
        return _singleton
