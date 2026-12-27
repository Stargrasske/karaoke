"""Live audio-reactive visualizer preview page served at ``:8770/live``.

Connects to ``/ws/audio-analyser`` (real-time desktop speaker monitor FFT +
oscilloscope, never the room mic) and polls ``/api/live`` for song/chord/mood
metadata. Offers four switchable visual concepts so they can be compared live
before anything touches the production stage (``:8765``).
"""
from __future__ import annotations

LIVE_VIZ_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Karaoke Live Audio Visualizer · Preview (:8770)</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@500;700;800&family=Outfit:wght@600;800;900&display=swap" rel="stylesheet">
  <style>
    :root {
      --bg: #05070c;
      --panel: rgba(11, 15, 25, 0.78);
      --border: rgba(255, 255, 255, 0.13);
      --accent: #00f2fe;
      --pink: #ff007f;
      --gold: #ffbe0b;
      --green: #22e58b;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 14px 18px 18px;
      background: var(--bg);
      color: #eef2ff;
      font-family: 'JetBrains Mono', monospace;
      min-height: 100vh;
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 12px;
      user-select: none;
    }

    /* Top control bar */
    #topbar {
      width: min(94vw, 1240px);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 8px 14px;
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 14px;
      backdrop-filter: blur(10px);
    }
    .bar-group {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }
    .brand {
      font-family: 'Outfit', sans-serif;
      font-weight: 800;
      font-size: 0.95rem;
      letter-spacing: 0.04em;
      color: #fff;
    }
    .brand a {
      color: rgba(255,255,255,0.5);
      text-decoration: none;
      font-size: 0.75rem;
      font-family: 'JetBrains Mono', monospace;
      margin-left: 8px;
    }
    .brand a:hover { color: var(--accent); }

    .mode-pills {
      display: inline-flex;
      gap: 4px;
      padding: 3px;
      background: rgba(255, 255, 255, 0.04);
      border: 1px solid var(--border);
      border-radius: 999px;
    }
    .pill {
      appearance: none;
      border: 0;
      background: transparent;
      color: rgba(255, 255, 255, 0.68);
      font-family: 'JetBrains Mono', monospace;
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.04em;
      padding: 5px 11px;
      border-radius: 999px;
      cursor: pointer;
      transition: all 0.15s ease;
    }
    .pill:hover { color: #fff; background: rgba(255, 255, 255, 0.09); }
    .pill.active {
      color: #05070c;
      background: var(--accent);
      box-shadow: 0 0 14px rgba(0, 242, 254, 0.45);
    }

    .mini-select {
      background: #101624;
      color: #e2e8f0;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 4px 8px;
      font-family: 'JetBrains Mono', monospace;
      font-size: 11px;
      cursor: pointer;
    }
    .mini-select option { background: #101624; color: #e2e8f0; }

    /* Audio status + live mini-meters */
    .audio-badge {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 4px 10px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: rgba(255,255,255,0.03);
      font-size: 11px;
    }
    .dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #64748b;
    }
    .dot.live { background: var(--green); box-shadow: 0 0 10px var(--green); }
    .dot.silent { background: var(--gold); box-shadow: 0 0 8px rgba(255, 190, 11, 0.5); }
    .dot.err { background: var(--pink); }

    .meter-strip {
      display: inline-flex;
      align-items: flex-end;
      gap: 2px;
      height: 16px;
      padding: 0 4px;
    }
    .m-bar {
      width: 3px;
      height: 2px;
      background: var(--accent);
      border-radius: 1px;
      transition: height 0.04s linear;
    }

    /* Main stage canvas */
    #stage-wrap {
      position: relative;
      width: min(94vw, 1240px);
      aspect-ratio: 16 / 9;
      max-height: 76vh;
      background: #06080f;
      border: 1px solid var(--border);
      border-radius: 16px;
      overflow: hidden;
      box-shadow: 0 18px 60px rgba(0, 0, 0, 0.82), 0 0 40px rgba(0, 242, 254, 0.10);
    }
    #viz-canvas {
      width: 100%;
      height: 100%;
      display: block;
    }

    #chord-card {
      position: absolute;
      left: 18px;
      bottom: 18px;
      padding: 8px 14px 10px;
      background: rgba(5, 8, 15, 0.68);
      border: 1px solid var(--border);
      border-radius: 12px;
      backdrop-filter: blur(8px);
      pointer-events: none;
      opacity: 0;
      transition: opacity 0.3s ease;
    }
    #chord-card.visible { opacity: 1; }
    #chord-name {
      font-family: 'Outfit', sans-serif;
      font-size: clamp(24px, 4.5vw, 48px);
      font-weight: 800;
      line-height: 1;
      color: #fff;
      text-shadow: 0 0 16px rgba(0, 242, 254, 0.55);
    }
    #chord-roman { font-size: 13px; color: var(--gold); margin-top: 3px; }
    #chord-next { font-size: 11px; color: rgba(255,255,255,0.6); margin-top: 2px; }

    #mode-desc {
      position: absolute;
      top: 14px;
      left: 16px;
      padding: 5px 11px;
      background: rgba(5, 8, 15, 0.62);
      border: 1px solid rgba(255,255,255,0.1);
      border-radius: 999px;
      font-size: 11px;
      color: rgba(255,255,255,0.75);
      pointer-events: none;
      backdrop-filter: blur(6px);
    }

    /* Bottom track & audio metrics strip */
    #footer-info {
      width: min(94vw, 1240px);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 8px 14px;
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      font-size: 12px;
    }
    #track-label {
      font-family: 'Outfit', sans-serif;
      font-weight: 700;
      font-size: 0.95rem;
      color: #fff;
    }
    #track-meta {
      color: rgba(255,255,255,0.62);
      font-size: 11px;
      display: flex;
      gap: 12px;
      flex-wrap: wrap;
    }
    .val { color: var(--accent); font-weight: 700; }
    .hint { color: rgba(255,255,255,0.42); font-size: 11px; }
  </style>
</head>
<body>
  <div id="topbar">
    <div class="bar-group">
      <div class="brand">
        LIVE VISUALIZER PREVIEW
        <a href="/" title="Back to static chord-picture preview">← static preview</a>
      </div>
      <div class="mode-pills" role="group" aria-label="Visualizer concept">
        <button type="button" class="pill" data-mode="combined">1 · RINGS + WAVE</button>
        <button type="button" class="pill" data-mode="kaleido">2 · KALEIDO + TERRAIN</button>
        <button type="button" class="pill" data-mode="ascii">3 · ASCII MATRIX</button>
        <button type="button" class="pill" data-mode="pixels">4 · PIXEL WAVE</button>
      </div>
    </div>

    <div class="bar-group">
      <select id="ascii-charset" class="mini-select" title="ASCII character set (for ASCII mode)" style="display:none;">
        <option value="auto">ASCII: Auto (Mood)</option>
        <option value="classic">ASCII: Classic (.:-=+*#%@)</option>
        <option value="blocks">ASCII: Blocks (░▒▓█)</option>
        <option value="braille">ASCII: Braille (⠀⠁⠃⠇⠏⠟⠿⡿⣿)</option>
      </select>
      <div class="audio-badge" id="audio-badge" title="Desktop speaker monitor stream (room mic stays off)">
        <span class="dot" id="audio-dot"></span>
        <span id="audio-status">CONNECTING...</span>
        <div class="meter-strip" id="meter-strip"></div>
      </div>
    </div>
  </div>

  <div id="stage-wrap">
    <canvas id="viz-canvas" width="1280" height="720"></canvas>
    <div id="mode-desc"></div>
    <div id="chord-card">
      <div id="chord-name"></div>
      <div id="chord-roman"></div>
      <div id="chord-next"></div>
    </div>
  </div>

  <div id="footer-info">
    <div>
      <span id="track-label">Waiting for stage…</span>
      <span id="mood-label" style="margin-left:10px; color: var(--gold); font-size:11px; text-transform:uppercase;"></span>
    </div>
    <div id="track-meta">
      <span>BASS <span id="v-bass" class="val">0%</span></span>
      <span>MID <span id="v-mid" class="val">0%</span></span>
      <span>HIGH <span id="v-high" class="val">0%</span></span>
      <span>ONSET <span id="v-onset" class="val">0%</span></span>
      <span>BPM <span id="v-bpm" class="val">--</span></span>
      <span>KEY <span id="v-key" class="val">--</span></span>
      <span class="hint">Keys: [1–4] mode · [F] fullscreen</span>
    </div>
  </div>

  <script>
    // ---- DOM refs ----
    const canvas = document.getElementById('viz-canvas');
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    const modeDescEl = document.getElementById('mode-desc');
    const asciiSelect = document.getElementById('ascii-charset');
    const audioDot = document.getElementById('audio-dot');
    const audioStatus = document.getElementById('audio-status');
    const meterStrip = document.getElementById('meter-strip');
    const chordCard = document.getElementById('chord-card');
    const chordNameEl = document.getElementById('chord-name');
    const chordRomanEl = document.getElementById('chord-roman');
    const chordNextEl = document.getElementById('chord-next');
    const trackLabel = document.getElementById('track-label');
    const moodLabel = document.getElementById('mood-label');
    const vBass = document.getElementById('v-bass');
    const vMid = document.getElementById('v-mid');
    const vHigh = document.getElementById('v-high');
    const vOnset = document.getElementById('v-onset');
    const vBpm = document.getElementById('v-bpm');
    const vKey = document.getElementById('v-key');

    // Build 12 mini spectrum bars in the top HUD
    const meterBars = [];
    for (let i = 0; i < 12; i++) {
      const b = document.createElement('div');
      b.className = 'm-bar';
      meterStrip.appendChild(b);
      meterBars.push(b);
    }

    // ---- Mode management ----
    const MODES = ['combined', 'kaleido', 'ascii', 'pixels'];
    const MODE_DESCRIPTIONS = {
      combined: 'RINGS + SOUNDWAVE · FFT-reactive rings, live oscilloscope + chord hybrid, dot-wave terrain & onset starburst',
      kaleido: 'KALEIDO + TERRAIN · Radial mandala tunnel, electric particle tendrils, 3D dot-wave ocean & onset starburst',
      ascii: 'ASCII MATRIX · Cover-colored character grid, mood glyph palette, live FFT ripples & soundwave trace',
      pixels: 'PIXEL WAVE · Clean cover pixels (no random speckle), radial bass ripple, oscilloscope scanline & FFT bars'
    };
    const urlMode = new URLSearchParams(window.location.search).get('mode');
    let savedMode = null;
    try { savedMode = localStorage.getItem('karaoke_live_preview_mode'); } catch (e) {}
    let activeMode = MODES.includes(urlMode) ? urlMode : (MODES.includes(savedMode) ? savedMode : 'combined');

    function setMode(m) {
      if (!MODES.includes(m)) return;
      activeMode = m;
      try { localStorage.setItem('karaoke_live_preview_mode', m); } catch (e) {}
      document.querySelectorAll('.pill').forEach(btn => {
        btn.classList.toggle('active', btn.getAttribute('data-mode') === m);
      });
      modeDescEl.textContent = MODE_DESCRIPTIONS[m] || '';
      asciiSelect.style.display = (m === 'ascii') ? 'inline-block' : 'none';
    }
    document.querySelectorAll('.pill').forEach(btn => {
      btn.addEventListener('click', () => setMode(btn.getAttribute('data-mode')));
    });
    window.addEventListener('keydown', (e) => {
      if (e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT')) return;
      if (e.key === '1') setMode('combined');
      else if (e.key === '2') setMode('kaleido');
      else if (e.key === '3') setMode('ascii');
      else if (e.key === '4') setMode('pixels');
      else if (e.key === 'f' || e.key === 'F') {
        const wrap = document.getElementById('stage-wrap');
        if (!document.fullscreenElement) wrap.requestFullscreen().catch(() => {});
        else document.exitFullscreen().catch(() => {});
      }
    });
    setMode(activeMode);

    // ---- Live Audio Analyser WebSocket ----
    const audio = {
      connected: false,
      active: false,
      silent: true,
      source: '',
      error: '',
      rms: 0,
      bass: 0,
      mid: 0,
      high: 0,
      onset: 0,
      centroid: 0,
      bands: new Float32Array(32),
      wave: new Float32Array(64),
      lastFrameAt: 0
    };

    let ws = null;
    let wsRetryTimer = null;

    function connectAudioWS() {
      if (wsRetryTimer) { clearTimeout(wsRetryTimer); wsRetryTimer = null; }
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      try {
        ws = new WebSocket(`${proto}//${window.location.host}/ws/audio-analyser`);
      } catch (e) {
        audio.connected = false;
        wsRetryTimer = setTimeout(connectAudioWS, 2000);
        return;
      }
      ws.onopen = () => {
        audio.connected = true;
      };
      ws.onmessage = (ev) => {
        try {
          const f = JSON.parse(ev.data);
          audio.active = Boolean(f.active);
          audio.silent = Boolean(f.silent);
          audio.source = f.source || '';
          audio.error = f.error || '';
          audio.rms = Number(f.rms || 0);
          audio.bass = Number(f.bass || 0);
          audio.mid = Number(f.mid || 0);
          audio.high = Number(f.high || 0);
          audio.onset = Number(f.onset || 0);
          audio.centroid = Number(f.centroid || 0);
          if (Array.isArray(f.bands)) {
            for (let i = 0; i < 32 && i < f.bands.length; i++) audio.bands[i] = f.bands[i];
          }
          if (Array.isArray(f.wave)) {
            for (let i = 0; i < 64 && i < f.wave.length; i++) audio.wave[i] = f.wave[i];
          }
          audio.lastFrameAt = performance.now();
        } catch (err) {}
      };
      ws.onclose = () => {
        audio.connected = false;
        audio.active = false;
        wsRetryTimer = setTimeout(connectAudioWS, 1500);
      };
      ws.onerror = () => {
        try { ws.close(); } catch (e) {}
      };
    }
    connectAudioWS();

    // ---- Stage state & same-origin cover/feeling images ----
    const stage = {
      live: false,
      artist: '',
      title: '',
      status: '',
      mood: 'neutral',
      feeling: 'neutral',
      energy: 0.55,
      bpm: 120,
      key: '',
      chord: '',
      chord_roman: '',
      next_chord: '',
      next_chord_in: null,
      art_url: '',
      position_s: 0,
      fetched_at: 0
    };

    const IMG_N = 96;
    const coverBuf = document.createElement('canvas');
    coverBuf.width = IMG_N; coverBuf.height = IMG_N;
    const coverCtx = coverBuf.getContext('2d', { willReadFrequently: true });
    let coverData = null;
    let coverLoaded = false;
    let lastArtUrl = '';

    const feelBuf = document.createElement('canvas');
    feelBuf.width = IMG_N; feelBuf.height = IMG_N;
    const feelCtx = feelBuf.getContext('2d', { willReadFrequently: true });
    let feelData = null;
    let feelLoaded = false;
    let lastFeeling = '';

    function loadCover(artUrl) {
      coverLoaded = false;
      coverData = null;
      if (!artUrl) return;
      const img = new Image();
      img.onload = () => {
        if (!img.naturalWidth || !img.naturalHeight) return;
        const side = Math.min(img.naturalWidth, img.naturalHeight);
        coverCtx.imageSmoothingEnabled = true;
        coverCtx.clearRect(0, 0, IMG_N, IMG_N);
        coverCtx.drawImage(
          img,
          (img.naturalWidth - side) / 2,
          (img.naturalHeight - side) / 2,
          side,
          side,
          0, 0, IMG_N, IMG_N
        );
        coverData = coverCtx.getImageData(0, 0, IMG_N, IMG_N).data;
        coverLoaded = true;
      };
      img.onerror = () => { coverLoaded = false; coverData = null; };
      img.src = '/api/cover-proxy?art_url=' + encodeURIComponent(artUrl);
    }

    function loadFeeling(mood) {
      const img = new Image();
      img.onload = () => {
        feelCtx.imageSmoothingEnabled = true;
        feelCtx.clearRect(0, 0, IMG_N, IMG_N);
        feelCtx.drawImage(img, 0, 0, IMG_N, IMG_N);
        feelData = feelCtx.getImageData(0, 0, IMG_N, IMG_N).data;
        feelLoaded = true;
      };
      img.onerror = () => { feelLoaded = false; feelData = null; };
      img.src = '/api/feeling-proxy?mood=' + encodeURIComponent(mood || 'neutral');
    }

    let lastChordSeen = '';
    let chordFlash = 0.0;

    async function pollStage() {
      try {
        const r = await fetch('/api/live');
        if (!r.ok) return;
        const d = await r.json();
        stage.live = Boolean(d.live);
        if (!d.live) {
          trackLabel.textContent = 'Stage offline · audio monitor active';
          chordCard.classList.remove('visible');
          return;
        }
        stage.artist = d.artist || '';
        stage.title = d.title || '';
        stage.status = d.status || '';
        stage.mood = (d.mood || 'neutral').toLowerCase();
        stage.feeling = (d.mood_feeling || stage.mood).toLowerCase();
        stage.energy = d.energy !== null && d.energy !== undefined ? Number(d.energy) : 0.55;
        stage.bpm = Number(d.bpm) || 120;
        stage.key = d.key || '';
        stage.chord = d.chord || '';
        stage.chord_roman = d.chord_roman || '';
        stage.next_chord = d.next_chord || '';
        stage.next_chord_in = d.next_chord_in;
        stage.position_s = Number(d.position_s || 0);
        stage.fetched_at = performance.now();

        if (stage.chord && lastChordSeen && stage.chord !== lastChordSeen) {
          chordFlash = 1.0;
        }
        if (stage.chord) lastChordSeen = stage.chord;

        trackLabel.textContent = (stage.title && stage.artist)
          ? `${stage.title} — ${stage.artist}`
          : (stage.title || 'Waiting for music…');
        moodLabel.textContent = stage.feeling;
        vBpm.textContent = stage.bpm ? Math.round(stage.bpm) : '--';
        vKey.textContent = stage.key || '--';

        chordCard.classList.toggle('visible', Boolean(stage.chord && stage.status === 'Playing'));
        if (stage.chord) {
          chordNameEl.textContent = stage.chord;
          chordRomanEl.textContent = stage.chord_roman || '';
          chordNextEl.textContent = (stage.next_chord && stage.next_chord_in !== null)
            ? `next ${stage.next_chord} · ${Number(stage.next_chord_in).toFixed(1)}s` : '';
        }

        const artUrl = d.art_url || '';
        if (artUrl !== lastArtUrl) {
          lastArtUrl = artUrl;
          loadCover(artUrl);
        }
        if (stage.feeling !== lastFeeling || !feelLoaded) {
          lastFeeling = stage.feeling;
          loadFeeling(stage.feeling);
        }
      } catch (e) {}
    }
    pollStage();
    setInterval(pollStage, 1200);

    // ---- Color & Harmonic Helpers ----
    const NOTE_SEMITONES = {
      c:0, 'c#':1, db:1, d:2, 'd#':3, eb:3, e:4, f:5, 'f#':6, gb:6, g:7, 'g#':8, ab:8, a:9, 'a#':10, bb:10, b:11
    };
    function stringHashHue(str) {
      if (!str) return 0.56;
      let h = 0;
      for (let i = 0; i < str.length; i++) { h = ((h << 5) - h) + str.charCodeAt(i); h |= 0; }
      return (Math.abs(h) % 360) / 360.0;
    }
    function parsePitch(text) {
      if (!text) return null;
      const m = String(text).match(/^\s*([A-Ga-g])([#b]?)/);
      if (!m) return null;
      const k = (m[1] + (m[2] || '')).toLowerCase();
      return k in NOTE_SEMITONES ? NOTE_SEMITONES[k] : null;
    }
    function parseChordIntervals(chordName) {
      if (!chordName) return [0, 4, 7];
      const m = String(chordName).trim().match(/^[A-Ga-g][#b]?(.*)/);
      const q = m ? m[1].toLowerCase() : '';
      if (q.includes('dim') || q.includes('°')) return [0, 3, 6];
      if (q.includes('aug') || q.includes('+')) return [0, 4, 8];
      if (q.startsWith('m7')) return [0, 3, 7, 10];
      if (q.startsWith('maj7')) return [0, 4, 7, 11];
      if (q.startsWith('7')) return [0, 4, 7, 10];
      if (q.startsWith('m') && !q.startsWith('maj')) return [0, 3, 7];
      if (q.includes('sus4')) return [0, 5, 7];
      if (q.includes('sus2')) return [0, 2, 7];
      return [0, 4, 7];
    }
    function hsvToRgb(h, s, v) {
      h = ((h % 1) + 1) % 1;
      s = Math.min(1, Math.max(0, s));
      v = Math.min(1, Math.max(0, v));
      const f = h * 6 - Math.floor(h * 6);
      const i = Math.floor(h * 6) % 6;
      const p = v * (1 - s), q = v * (1 - s * f), t = v * (1 - s * (1 - f));
      const c = [[v,t,p],[q,v,p],[p,v,t],[p,q,v],[t,p,v],[v,p,q]][i];
      return [Math.round(c[0]*255), Math.round(c[1]*255), Math.round(c[2]*255)];
    }
    function rgba(rgb, a) {
      return `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${Math.min(1, Math.max(0, a)).toFixed(3)})`;
    }
    function lerpHue(a, b, t) {
      const d = ((b - a + 0.5) % 1 + 1) % 1 - 0.5;
      return ((a + d * t) % 1 + 1) % 1;
    }

    // ---- Shared live audio signal (real monitor audio, or smooth fallback when silent) ----
    let smoothHue = 0.55;
    let starburstFlash = 0.0;
    const liveBands = new Float32Array(32);
    const liveWave = new Float32Array(64);

    function computeSignals(tSec) {
      const fresh = audio.active && !audio.silent && (performance.now() - audio.lastFrameAt < 1200);
      let bass, mid, high, rms, onset;
      if (fresh) {
        bass = audio.bass;
        mid = audio.mid;
        high = audio.high;
        rms = audio.rms;
        onset = audio.onset;
        for (let i = 0; i < 32; i++) liveBands[i] = liveBands[i] * 0.45 + audio.bands[i] * 0.55;
        for (let i = 0; i < 64; i++) liveWave[i] = liveWave[i] * 0.35 + audio.wave[i] * 0.65;
      } else {
        // Gentle idle/synthetic motion so the canvas never freezes dead when paused
        const bpm = stage.bpm || 120;
        const bp = (tSec * (bpm / 60)) % 1.0;
        const pulse = Math.max(0, 1 - bp * 2.4);
        const e = stage.status === 'Playing' ? stage.energy : 0.22;
        bass = 0.14 + 0.32 * pulse * e;
        mid = 0.12 + 0.22 * (0.5 + 0.5 * Math.sin(tSec * 2.1)) * e;
        high = 0.08 + 0.18 * (0.5 + 0.5 * Math.cos(tSec * 3.7)) * e;
        rms = 0.15 + 0.25 * e + 0.18 * pulse * e;
        onset = bp < 0.06 && stage.status === 'Playing' ? 0.55 * e : 0.0;
        for (let i = 0; i < 32; i++) {
          const shape = Math.exp(-Math.pow((i - 6) / 10, 2)) * bass + Math.exp(-Math.pow((i - 18) / 8, 2)) * mid + (i > 22 ? high * 0.7 : 0);
          liveBands[i] = liveBands[i] * 0.7 + Math.min(1, shape * (0.75 + 0.25 * Math.sin(tSec * 3 + i * 0.5))) * 0.3;
        }
        for (let i = 0; i < 64; i++) {
          const x = (i / 64) * Math.PI * 2;
          const v = (0.35 * Math.sin(x * 2 + tSec * 5) + 0.2 * Math.sin(x * 5 - tSec * 8) + 0.1 * Math.sin(x * 11 + tSec * 13)) * (0.3 + rms);
          liveWave[i] = liveWave[i] * 0.6 + v * 0.4;
        }
      }

      // Starburst trigger on strong real onset or chord change
      if (onset > 0.46) {
        starburstFlash = Math.max(starburstFlash, Math.min(1.0, onset * 1.25));
      }
      if (chordFlash > 0.01) {
        starburstFlash = Math.max(starburstFlash, chordFlash * 0.9);
        chordFlash *= 0.90;
      }
      starburstFlash *= 0.88;

      // Update HUD badge & mini spectrum
      if (!audio.connected) {
        audioDot.className = 'dot err';
        audioStatus.textContent = 'WS RECONNECTING';
      } else if (fresh) {
        audioDot.className = 'dot live';
        audioStatus.textContent = 'MONITOR LIVE';
      } else if (audio.active) {
        audioDot.className = 'dot silent';
        audioStatus.textContent = 'MONITOR IDLE';
      } else {
        audioDot.className = 'dot err';
        audioStatus.textContent = audio.error ? 'NO MONITOR' : 'STARTING...';
      }
      vBass.textContent = Math.round(bass * 100) + '%';
      vMid.textContent = Math.round(mid * 100) + '%';
      vHigh.textContent = Math.round(high * 100) + '%';
      vOnset.textContent = Math.round(onset * 100) + '%';
      for (let i = 0; i < 12; i++) {
        const bIdx = Math.floor((i / 12) * 32);
        const hPx = Math.max(2, Math.round(liveBands[bIdx] * 16));
        meterBars[i].style.height = hPx + 'px';
        meterBars[i].style.background = i < 3 ? '#ff007f' : (i < 8 ? '#00f2fe' : '#ffbe0b');
      }

      // Target hue from song + key + mood
      const idStr = stage.artist + ' - ' + stage.title;
      const pc = parsePitch(stage.key);
      const baseH = pc !== null ? (pc / 12) : stringHashHue(idStr);
      smoothHue = lerpHue(smoothHue, (baseH + audio.centroid * 0.08) % 1, 0.04);

      return { fresh, bass, mid, high, rms, onset, hue: smoothHue };
    }

    // ---- Shared visual building blocks (inspired by reference sheet) ----

    // 1) Multi-strand glowing dotted sound-wave terrain along the bottom (t=36-48s motif)
    function drawDotWaveTerrain(ctx, W, H, tSec, sig, strandCount = 6, baseHFrac = 0.87) {
      const baseY = H * baseHFrac;
      const cols = 96;
      const stepX = W / (cols - 1);
      ctx.save();
      for (let s = 0; s < strandCount; s++) {
        const depth = s / Math.max(1, strandCount - 1); // 0 = back, 1 = front
        const yOffset = (depth - 0.5) * H * 0.11;
        const amp = H * (0.045 + 0.075 * depth) * (0.45 + sig.rms * 0.85 + sig.bass * 0.45);
        const strandHue = (sig.hue + 0.14 * depth + 0.08 * Math.sin(tSec * 0.4 + s)) % 1;
        const col = hsvToRgb(strandHue, 0.72, 0.96);
        const coreCol = [255, 250, 238];

        // Faint connecting thread behind dots
        ctx.beginPath();
        const ptsY = new Float32Array(cols);
        for (let i = 0; i < cols; i++) {
          const u = i / (cols - 1);
          const wIdx = Math.min(63, Math.floor(u * 63));
          const bIdx = Math.min(31, Math.floor(Math.abs(u - 0.5) * 2 * 31));
          const waveVal = liveWave[(wIdx + s * 3) % 64];
          const bandVal = liveBands[bIdx];
          const swell = Math.sin(u * Math.PI * (3 + s * 0.6) - tSec * (1.8 + depth * 1.4) + s) * 0.32;
          const edgeEnv = Math.sin(u * Math.PI);
          const y = baseY + yOffset - (bandVal * amp * 0.75) + (waveVal * amp * 0.70 + swell * amp * 0.45) * (0.35 + 0.65 * edgeEnv);
          ptsY[i] = y;
          if (i === 0) ctx.moveTo(i * stepX, y);
          else ctx.lineTo(i * stepX, y);
        }
        ctx.strokeStyle = rgba(col, 0.16 + 0.22 * depth);
        ctx.lineWidth = 1.1 + depth * 1.2;
        ctx.stroke();

        // Luminous wave dots along the strand
        const dotR = 1.4 + depth * 1.8 + sig.high * 0.9;
        for (let i = 0; i < cols; i++) {
          const x = i * stepX;
          const y = ptsY[i];
          const bright = (i % 3 === 0) ? 1.0 : 0.65;
          ctx.fillStyle = (i % 5 === 0 && sig.high > 0.25) ? rgba(coreCol, 0.85 * depth + 0.15) : rgba(col, (0.38 + 0.55 * depth) * bright);
          ctx.beginPath();
          ctx.arc(x, y, dotR, 0, Math.PI * 2);
          ctx.fill();
        }
      }
      ctx.restore();
    }

    // 2) Sharp diffraction starburst flare (t=52-60s motif)
    function drawStarburst(ctx, cx, cy, minDim, tSec, intensity, hue) {
      if (intensity < 0.04) return;
      ctx.save();
      ctx.globalCompositeOperation = 'lighter';
      const maxLen = minDim * (0.20 + 0.34 * intensity);
      const colOuter = hsvToRgb((hue + 0.52) % 1, 0.75, 1.0);
      const spikes = 10;
      for (let i = 0; i < spikes; i++) {
        const isPrimary = (i % 2 === 0);
        const angle = (i / spikes) * Math.PI * 2 + (isPrimary ? 0.12 : 0.27) + Math.sin(tSec * 0.9) * 0.06;
        const len = maxLen * (isPrimary ? 1.0 : 0.55) * (0.85 + 0.3 * Math.sin(i * 2.1 + tSec * 4));
        const x2 = cx + Math.cos(angle) * len;
        const y2 = cy + Math.sin(angle) * len;
        const g = ctx.createLinearGradient(cx, cy, x2, y2);
        g.addColorStop(0.0, `rgba(255,255,255,${(0.95 * intensity).toFixed(3)})`);
        g.addColorStop(0.28, rgba(colOuter, 0.55 * intensity));
        g.addColorStop(1.0, 'rgba(255,255,255,0)');
        ctx.strokeStyle = g;
        ctx.lineWidth = (isPrimary ? 3.2 : 1.6) * intensity;
        ctx.beginPath();
        ctx.moveTo(cx, cy);
        ctx.lineTo(x2, y2);
        ctx.stroke();
      }
      const coreR = minDim * (0.04 + 0.06 * intensity);
      const cg = ctx.createRadialGradient(cx, cy, 0, cx, cy, coreR);
      cg.addColorStop(0.0, `rgba(255,255,255,${Math.min(1, intensity * 1.1).toFixed(3)})`);
      cg.addColorStop(0.35, rgba(colOuter, 0.55 * intensity));
      cg.addColorStop(1.0, 'rgba(255,255,255,0)');
      ctx.fillStyle = cg;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }

    // 3) Rotating 3D Triad Crystal
    function drawTriadCrystal(ctx, cx, cy, scale, tSec, sig, waveRgb) {
      const intervals = parseChordIntervals(stage.chord);
      const rotY = tSec * 0.95 + sig.bass * 0.8;
      const rotX = 0.42 + 0.2 * Math.sin(tSec * 0.55);
      const r3d = (44 * scale) * (1.0 + 0.35 * sig.bass + 0.55 * starburstFlash);
      const D = 300 * scale;
      const nodes = intervals.map((s, idx) => {
        const a = (s / 12) * Math.PI * 2;
        const x0 = Math.cos(a) * r3d, y0 = Math.sin(a) * r3d, z0 = (s - 6) * 5.5 * scale;
        const y1 = y0 * Math.cos(rotX) - z0 * Math.sin(rotX);
        const z1 = y0 * Math.sin(rotX) + z0 * Math.cos(rotX);
        const x2 = x0 * Math.cos(rotY) + z1 * Math.sin(rotY);
        const z2 = -x0 * Math.sin(rotY) + z1 * Math.cos(rotY);
        const sc = D / Math.max(12, z2 + D);
        return { px: cx + x2 * sc, py: cy + y1 * sc, sc, idx };
      });

      ctx.save();
      if (nodes.length >= 3) {
        ctx.beginPath();
        ctx.moveTo(nodes[0].px, nodes[0].py);
        for (let i = 1; i < nodes.length; i++) ctx.lineTo(nodes[i].px, nodes[i].py);
        ctx.closePath();
        ctx.fillStyle = rgba(waveRgb, 0.16 + 0.18 * sig.rms + starburstFlash * 0.28);
        ctx.fill();
      }
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          ctx.beginPath();
          ctx.moveTo(nodes[i].px, nodes[i].py);
          ctx.lineTo(nodes[j].px, nodes[j].py);
          ctx.strokeStyle = rgba(waveRgb, 0.62 + starburstFlash * 0.35);
          ctx.lineWidth = Math.max(1.5, 2.2 * scale);
          ctx.stroke();
        }
      }
      for (const n of nodes) {
        const nr = Math.max(3, (4.8 + sig.high * 2.5 + starburstFlash * 3.0) * scale * n.sc);
        ctx.fillStyle = rgba(waveRgb, 0.35);
        ctx.beginPath(); ctx.arc(n.px, n.py, nr * 2.1, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = 'rgba(255,255,255,0.96)';
        ctx.beginPath(); ctx.arc(n.px, n.py, nr, 0, Math.PI * 2); ctx.fill();
      }
      ctx.restore();
    }

    // ---- MODE 1: COMBINED (Rings + Live Sound Wave + Dot Terrain + Starburst) ----
    function renderCombined(W, H, tSec, sig) {
      const cx = W * 0.5;
      const cy = H * 0.45;
      const minDim = Math.min(W, H);
      const scale = minDim / 720;

      // Deep cosmic background
      const bgCore = hsvToRgb(sig.hue, 0.58, 0.14 + sig.rms * 0.10);
      const bgMid = hsvToRgb(sig.hue + 0.05, 0.50, 0.06);
      const bgDeep = [5, 7, 13];
      const bg = ctx.createRadialGradient(cx, cy, 4, cx, cy, Math.max(W, H) * 0.72);
      bg.addColorStop(0.0, rgba(bgCore, 1));
      bg.addColorStop(0.55, rgba(bgMid, 1));
      bg.addColorStop(1.0, rgba(bgDeep, 1));
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, W, H);

      // Concentric rings: inner rings clean, mid/outer rings radially deformed by live 32-band FFT!
      const ringCol = hsvToRgb((sig.hue + 0.05) % 1, 0.80, 0.94);
      const pulseCol = hsvToRgb((sig.hue + 0.36) % 1, 0.85, 0.98);
      const RING_CNT = 8;
      const stepR = minDim * 0.054;

      for (let i = RING_CNT - 1; i >= 0; i--) {
        const baseR = (i + 1) * stepR * (0.92 + 0.10 * Math.sin(tSec * 1.4 - i * 0.7));
        const alpha = 0.46 + 0.48 * ((RING_CNT - i) / RING_CNT);
        const fftScale = (i >= 2 && i <= 6) ? (minDim * 0.055 * (0.4 + 0.6 * (i / RING_CNT))) : 0;

        ctx.beginPath();
        const segs = 96;
        for (let k = 0; k <= segs; k++) {
          const ang = (k / segs) * Math.PI * 2;
          // Mirror FFT bands symmetrically around the circle for balanced beauty
          const sym = Math.abs(((k % segs) / segs) * 2 - 1);
          const bIdx = Math.min(31, Math.floor(sym * 31));
          const rOff = fftScale > 0 ? (liveBands[bIdx] * fftScale) : (sig.bass * 12 * scale);
          const r = baseR + rOff + sig.bass * 8 * scale;
          const x = cx + Math.cos(ang) * r;
          const y = cy + Math.sin(ang) * r;
          if (k === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.closePath();

        // Outer soft halo
        ctx.strokeStyle = rgba(ringCol, alpha * 0.24);
        ctx.lineWidth = (7 + (i % 3) * 2.5) * scale;
        ctx.stroke();

        // Crisp ring band
        ctx.strokeStyle = rgba(i % 2 === 0 ? ringCol : pulseCol, alpha);
        ctx.lineWidth = (2.2 + (i === 4 ? 1.4 : 0)) * scale;
        ctx.stroke();
      }

      // Live Oscilloscope + Chord Harmonic Hybrid Sound Wave across center
      let waveHue = (sig.hue + 0.48) % 1;
      if (waveHue > 0.58 && waveHue < 0.72) waveHue = 0.51; // keep high luminance cyan
      const waveRgb = hsvToRgb(waveHue, 0.84, 1.0);
      const intervals = parseChordIntervals(stage.chord);
      const ratios = intervals.map(s => Math.pow(2, s / 12));
      const amp = H * (0.045 + 0.135 * Math.min(1, sig.rms * 0.85 + sig.bass * 0.45));

      // Subtle filled mirrored spectrum aura behind the live wave
      ctx.save();
      ctx.beginPath();
      const pts = 128;
      for (let i = 0; i <= pts; i++) {
        const u = i / pts;
        const x = u * W;
        const bIdx = Math.min(31, Math.floor(Math.abs(u - 0.5) * 2 * 31));
        const env = 0.25 + 0.75 * Math.sin(u * Math.PI);
        const h = liveBands[bIdx] * H * 0.12 * env;
        if (i === 0) ctx.moveTo(x, cy - h);
        else ctx.lineTo(x, cy - h);
      }
      for (let i = pts; i >= 0; i--) {
        const u = i / pts;
        const x = u * W;
        const bIdx = Math.min(31, Math.floor(Math.abs(u - 0.5) * 2 * 31));
        const env = 0.25 + 0.75 * Math.sin(u * Math.PI);
        const h = liveBands[bIdx] * H * 0.12 * env;
        ctx.lineTo(x, cy + h);
      }
      ctx.closePath();
      ctx.fillStyle = rgba(waveRgb, 0.11 + 0.12 * sig.rms);
      ctx.fill();

      // Main sound-wave trace: 75% real oscilloscope PCM + 25% chord harmonic resonance
      ctx.beginPath();
      for (let i = 0; i <= pts; i++) {
        const u = i / pts;
        const x = u * W;
        const wPos = u * 63;
        const wi0 = Math.floor(wPos), wi1 = Math.min(63, wi0 + 1);
        const frac = wPos - wi0;
        const realW = liveWave[wi0] * (1 - frac) + liveWave[wi1] * frac;

        let chordW = 0;
        for (let v = 0; v < ratios.length; v++) {
          chordW += Math.sin((u * 6.0 - tSec * 1.6) * ratios[v] * Math.PI * 2);
        }
        chordW /= Math.sqrt(ratios.length);

        const env = 0.32 + 0.68 * Math.exp(-Math.pow((u - 0.5) / 0.36, 2));
        const y = cy + (realW * 0.78 + chordW * 0.22 * (0.4 + sig.mid)) * amp * env;
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = 'rgba(4, 6, 12, 0.78)';
      ctx.lineWidth = 11 * scale;
      ctx.stroke();

      ctx.strokeStyle = rgba(waveRgb, 0.72 + 0.25 * sig.rms);
      ctx.lineWidth = (5.0 + sig.bass * 4.5) * scale;
      ctx.stroke();

      ctx.strokeStyle = 'rgba(255, 255, 255, 0.96)';
      ctx.lineWidth = 2.0 * scale;
      ctx.stroke();
      ctx.restore();

      // 3D triad crystal & diffraction starburst on onset/chord hit
      drawTriadCrystal(ctx, cx, cy, scale, tSec, sig, waveRgb);
      drawStarburst(ctx, cx, cy, minDim, tSec, starburstFlash, sig.hue);

      // Undulating dotted wave terrain along bottom edge
      drawDotWaveTerrain(ctx, W, H, tSec, sig, 6, 0.87);
    }

    // ---- MODE 2: KALEIDO + TERRAIN (Directly inspired by reference sheet) ----
    const PARTICLE_COUNT = 85;
    const tendrils = Array.from({ length: PARTICLE_COUNT }, (_, i) => ({
      x: 0.2 + Math.random() * 0.6,
      y: 0.2 + Math.random() * 0.55,
      vx: 0, vy: 0,
      phase: i * 0.37,
      trail: []
    }));

    function renderKaleido(W, H, tSec, sig) {
      const cx = W * 0.5;
      const cy = H * 0.46;
      const minDim = Math.min(W, H);
      const maxR = Math.hypot(W, H) * 0.62;

      // Dark moody base
      ctx.fillStyle = '#07060d';
      ctx.fillRect(0, 0, W, H);

      // 1) Radial psychedelic kaleidoscope / mandala stripe field (t=36-60s motif)
      const slices = 24;
      const rings = 9;
      const rot = tSec * (0.14 + sig.bass * 0.18);
      const palette = [
        [20, 140, 225],  // electric blue
        [18, 195, 130],  // emerald
        [190, 35, 155],  // magenta
        [170, 32, 48],   // crimson
        [95, 55, 210]    // deep violet
      ];
      ctx.save();
      for (let rIdx = rings - 1; rIdx >= 0; rIdx--) {
        const bandVal = liveBands[Math.min(31, rIdx * 3 + 1)];
        const rOuter = maxR * ((rIdx + 1) / rings) * (0.94 + 0.10 * sig.bass + bandVal * 0.08);
        const rInner = maxR * (rIdx / rings) * 0.90;
        const twist = rot * (rIdx % 2 === 0 ? 1 : -1.15) + rIdx * 0.22;
        for (let s = 0; s < slices; s++) {
          const a0 = twist + (s / slices) * Math.PI * 2;
          const a1 = a0 + (Math.PI * 2 / slices) * 0.72;
          const col = palette[(s + rIdx + Math.floor(tSec * 0.5)) % palette.length];
          const alpha = (0.11 + 0.20 * bandVal + 0.08 * sig.rms) * (0.45 + 0.55 * (rIdx / rings));
          ctx.beginPath();
          ctx.arc(cx, cy, rOuter, a0, a1);
          ctx.arc(cx, cy, Math.max(4, rInner), a1, a0, true);
          ctx.closePath();
          ctx.fillStyle = rgba(col, alpha);
          ctx.fill();
        }
      }
      // Radial center vignette so foreground tendrils & starburst pop cleanly
      const vig = ctx.createRadialGradient(cx, cy, minDim * 0.06, cx, cy, maxR);
      vig.addColorStop(0.0, 'rgba(18, 8, 18, 0.42)');
      vig.addColorStop(0.55, 'rgba(6, 5, 12, 0.18)');
      vig.addColorStop(1.0, 'rgba(4, 4, 9, 0.72)');
      ctx.fillStyle = vig;
      ctx.fillRect(0, 0, W, H);
      ctx.restore();

      // 2) Electric gold/white particle-ribbon tendrils drifting in curl flow (t=12-48s motif)
      ctx.save();
      ctx.globalCompositeOperation = 'lighter';
      const speed = 0.0022 + sig.mid * 0.0055 + sig.onset * 0.006;
      for (const p of tendrils) {
        const ang = Math.sin(p.x * 5.2 + tSec * 0.7) * Math.cos(p.y * 5.2 - tSec * 0.5) * Math.PI * 2
                  + Math.sin(p.phase + tSec * 1.1) * 0.7;
        p.vx = p.vx * 0.86 + Math.cos(ang) * speed;
        p.vy = p.vy * 0.86 + Math.sin(ang) * speed;
        p.x += p.vx;
        p.y += p.vy;
        // Soft pull toward center band (y: 0.15..0.72)
        p.vx += (0.5 - p.x) * 0.00028;
        p.vy += (0.42 - p.y) * 0.00035;
        if (p.x < 0.05 || p.x > 0.95 || p.y < 0.05 || p.y > 0.78) {
          p.x = 0.35 + Math.random() * 0.3;
          p.y = 0.25 + Math.random() * 0.35;
          p.trail.length = 0;
        }
        const px = p.x * W, py = p.y * H;
        p.trail.push([px, py]);
        if (p.trail.length > 10) p.trail.shift();

        if (p.trail.length > 2) {
          ctx.beginPath();
          ctx.moveTo(p.trail[0][0], p.trail[0][1]);
          for (let k = 1; k < p.trail.length; k++) ctx.lineTo(p.trail[k][0], p.trail[k][1]);
          const hot = sig.high * 0.5 + sig.onset * 0.5;
          ctx.strokeStyle = hot > 0.35 ? 'rgba(255, 250, 220, 0.55)' : 'rgba(255, 215, 110, 0.36)';
          ctx.lineWidth = 1.2 + sig.mid * 1.8;
          ctx.stroke();
        }
        ctx.fillStyle = 'rgba(255, 252, 235, 0.85)';
        ctx.fillRect(px - 1, py - 1, 2.2, 2.2);
      }
      ctx.restore();

      // 3) Undulating 3D dot-wave sound ocean across the bottom (t=36-48s motif)
      drawDotWaveTerrain(ctx, W, H, tSec, sig, 8, 0.84);

      // 4) Center diffraction starburst on transients/beats (t=52-60s motif)
      const burst = Math.max(starburstFlash, sig.bass > 0.52 ? (sig.bass - 0.35) * 1.2 : 0.14);
      drawStarburst(ctx, cx, cy, minDim, tSec, burst, sig.hue);
    }

    // ---- MODE 3: ASCII / BRAILLE AUDIO MATRIX ----
    const RAMPS = {
      classic: ' .:-=+*#%@',
      blocks: ' ░▒▓█',
      braille: ' ⠀⠁⠃⠇⠏⠟⠿⡿⣿'
    };
    const MOOD_RAMP = {
      energetic: 'blocks', angry: 'blocks', aggressive: 'blocks', defiant: 'blocks', intense: 'blocks', frustrated: 'blocks',
      dreamy: 'braille', calm: 'braille', tender: 'braille', sad: 'braille', melancholic: 'braille', wistful: 'braille', blue: 'braille', longing: 'braille'
    };

    function renderAsciiMatrix(W, H, tSec, sig) {
      ctx.fillStyle = '#05070c';
      ctx.fillRect(0, 0, W, H);

      const sel = asciiSelect.value;
      const rampKey = sel === 'auto' ? (MOOD_RAMP[stage.feeling] || 'classic') : sel;
      const ramp = RAMPS[rampKey] || RAMPS.classic;
      const rLen = ramp.length;

      const cellW = 14;
      const cellH = 18;
      const cols = Math.floor(W / cellW);
      const rows = Math.floor(H / cellH);
      const offX = Math.floor((W - cols * cellW) * 0.5);
      const offY = Math.floor((H - rows * cellH) * 0.5);

      ctx.font = `700 ${cellH - 2}px 'JetBrains Mono', monospace`;
      ctx.textBaseline = 'top';

      const srcData = coverLoaded ? coverData : (feelLoaded ? feelData : null);
      const cx = cols * 0.5;
      const cy = rows * 0.48;
      const maxDist = Math.hypot(cx, cy);

      for (let ry = 0; ry < rows; ry++) {
        const ny = ry / Math.max(1, rows - 1);
        const wSample = liveWave[Math.min(63, Math.floor(ny * 63))];
        const rowShift = Math.round(wSample * (1.5 + sig.bass * 3.5));

        for (let rx = 0; rx < cols; rx++) {
          const nx = rx / Math.max(1, cols - 1);
          const dist = Math.hypot(rx - cx, (ry - cy) * 1.25) / maxDist;
          const bIdx = Math.min(31, Math.floor(dist * 31));
          const band = liveBands[bIdx];

          // Coherent concentric audio wave ripple across the ASCII field
          const ripple = 0.5 + 0.5 * Math.sin(dist * 16.0 - tSec * (3.2 + sig.bass * 2.5));
          let r, g, b, lum;

          if (srcData) {
            const sx = Math.min(IMG_N - 1, Math.max(0, Math.floor(((rx + rowShift) / cols) * IMG_N)));
            const sy = Math.min(IMG_N - 1, Math.max(0, Math.floor(ny * IMG_N)));
            const idx = (sy * IMG_N + sx) * 4;
            r = srcData[idx];
            g = srcData[idx + 1];
            b = srcData[idx + 2];
            lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0;
          } else {
            const h = (sig.hue + dist * 0.25 + ripple * 0.08) % 1;
            const rgb = hsvToRgb(h, 0.78, 0.25 + 0.65 * band + 0.18 * ripple);
            r = rgb[0]; g = rgb[1]; b = rgb[2];
            lum = 0.2 + 0.65 * band + 0.2 * ripple;
          }

          // Audio-driven brightness & glyph density boost
          const boost = band * 0.55 + ripple * 0.18 * sig.rms + starburstFlash * (1 - dist) * 0.45;
          const effLum = Math.min(1.0, Math.max(0.0, lum * 0.75 + boost));
          const chIdx = Math.min(rLen - 1, Math.floor(effLum * rLen));
          const ch = ramp[chIdx];
          if (ch === ' ') continue;

          // Keep dark pixels legible with gentle gamma lift
          const lift = 0.45 + 0.75 * Math.min(1, effLum + 0.2);
          const cr = Math.min(255, Math.round(r * lift + starburstFlash * (1 - dist) * 90));
          const cg = Math.min(255, Math.round(g * lift + starburstFlash * (1 - dist) * 90));
          const cb = Math.min(255, Math.round(b * lift + starburstFlash * (1 - dist) * 90));

          ctx.fillStyle = `rgb(${cr},${cg},${cb})`;
          ctx.fillText(ch, offX + rx * cellW, offY + ry * cellH);
        }
      }

      // Crisp live oscilloscope ribbon overlaid across lower band
      ctx.save();
      const wy = H * 0.84;
      const wAmp = H * (0.04 + 0.08 * sig.rms);
      const colWave = hsvToRgb((sig.hue + 0.48) % 1, 0.85, 1.0);
      ctx.beginPath();
      for (let i = 0; i < 64; i++) {
        const x = (i / 63) * W;
        const y = wy + liveWave[i] * wAmp;
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = 'rgba(5, 7, 12, 0.8)';
      ctx.lineWidth = 8;
      ctx.stroke();
      ctx.strokeStyle = rgba(colWave, 0.9);
      ctx.lineWidth = 2.6;
      ctx.stroke();
      ctx.restore();
    }

    // ---- MODE 4: CLEAN PIXEL WAVE (Coherent audio displacement, zero speckle) ----
    const pixBuf = document.createElement('canvas');
    pixBuf.width = IMG_N; pixBuf.height = IMG_N;
    const pixCtx = pixBuf.getContext('2d');
    const pixOut = pixCtx.createImageData(IMG_N, IMG_N);

    function renderPixelWave(W, H, tSec, sig) {
      ctx.fillStyle = '#05070c';
      ctx.fillRect(0, 0, W, H);

      const src = coverLoaded ? coverData : (feelLoaded ? feelData : null);
      const half = IMG_N * 0.5;
      const out = pixOut.data;
      const rippleAmp = 1.2 + sig.bass * 4.5 + starburstFlash * 3.0;
      const waveAmp = 0.8 + sig.mid * 3.2;

      for (let y = 0; y < IMG_N; y++) {
        const dy = y - half;
        const wShift = liveWave[Math.min(63, Math.floor((y / IMG_N) * 63))] * waveAmp;
        for (let x = 0; x < IMG_N; x++) {
          const dx = x - half;
          const dist = Math.hypot(dx, dy);
          const normD = dist / half;
          const ringPulse = Math.sin(normD * 10.0 - tSec * (4.0 + sig.bass * 3.0));
          const radialShift = dist > 0.5 ? (ringPulse * rippleAmp * (1.0 - Math.min(1, normD * 0.7))) : 0;

          const sx = Math.min(IMG_N - 1, Math.max(0, Math.round(x + (dist > 0.5 ? (dx / dist) * radialShift : 0) + wShift)));
          const sy = Math.min(IMG_N - 1, Math.max(0, Math.round(y + (dist > 0.5 ? (dy / dist) * radialShift : 0))));
          const dIdx = (y * IMG_N + x) * 4;

          if (src) {
            const sIdx = (sy * IMG_N + sx) * 4;
            const lift = Math.max(0, ringPulse) * sig.onset * 0.25;
            out[dIdx] = Math.min(255, src[sIdx] + (255 - src[sIdx]) * lift);
            out[dIdx + 1] = Math.min(255, src[sIdx + 1] + (255 - src[sIdx + 1]) * lift);
            out[dIdx + 2] = Math.min(255, src[sIdx + 2] + (255 - src[sIdx + 2]) * lift);
            out[dIdx + 3] = 255;
          } else {
            const rgb = hsvToRgb((sig.hue + normD * 0.25 + ringPulse * 0.05) % 1, 0.75, 0.25 + 0.55 * Math.max(0, ringPulse));
            out[dIdx] = rgb[0]; out[dIdx + 1] = rgb[1]; out[dIdx + 2] = rgb[2]; out[dIdx + 3] = 255;
          }
        }
      }
      pixCtx.putImageData(pixOut, 0, 0);

      // Draw crisp centered square pixel canvas
      const box = Math.min(W, H) * 0.88;
      const bx = (W - box) * 0.5;
      const by = (H - box) * 0.48;
      ctx.save();
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(pixBuf, bx, by, box, box);
      ctx.strokeStyle = 'rgba(255,255,255,0.14)';
      ctx.lineWidth = 2;
      ctx.strokeRect(bx, by, box, box);
      ctx.restore();

      // Crisp 32-band FFT bars framing the lower edge
      const barW = box / 32;
      const barBaseY = by + box;
      for (let i = 0; i < 32; i++) {
        const bh = Math.max(2, liveBands[i] * box * 0.28);
        const col = hsvToRgb((sig.hue + (i / 32) * 0.35) % 1, 0.86, 0.96);
        ctx.fillStyle = rgba(col, 0.82);
        ctx.fillRect(bx + i * barW + 2, barBaseY - bh, Math.max(2, barW - 4), bh);
      }
    }

    // ---- Main 60 FPS Render Loop ----
    function frame(now) {
      requestAnimationFrame(frame);
      const tSec = now / 1000;
      const sig = computeSignals(tSec);
      const W = canvas.width, H = canvas.height;

      if (activeMode === 'combined') renderCombined(W, H, tSec, sig);
      else if (activeMode === 'kaleido') renderKaleido(W, H, tSec, sig);
      else if (activeMode === 'ascii') renderAsciiMatrix(W, H, tSec, sig);
      else renderPixelWave(W, H, tSec, sig);
    }
    requestAnimationFrame(frame);
  </script>
</body>
</html>
"""
