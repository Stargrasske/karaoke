"""Preview of the mood-picture API on its own port. The stage (:8765) keeps its own endpoints.

Run with ``python -m karaoke.moodpic_web``. The port comes from ``KARAOKE_MOODPIC_PORT`` (default
8770), and the server listens on 127.0.0.1 only, like the other karaoke control APIs: no auth.
``GET /`` is a viewer that follows the chord and mood on stage.
"""
from __future__ import annotations

import asyncio
import io
import json
import math
import os
import threading
import time
import urllib.parse
import urllib.request
import zlib
from collections import OrderedDict
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from PIL import Image

from . import audio_analyser, moodpic
from .live_viz_html import LIVE_VIZ_HTML

PORT = int(os.environ.get("KARAOKE_MOODPIC_PORT", "8770"))
STAGE_STATE_URL = os.environ.get("KARAOKE_STAGE_STATE_URL", "http://127.0.0.1:8765/api/stage/state")
STAGE_BASE_URL = STAGE_STATE_URL.rsplit("/api/", 1)[0] if "/api/" in STAGE_STATE_URL else "http://127.0.0.1:8765"
MAX_PNG = 96

app = FastAPI(title="Karaoke mood pictures (preview)")
_png: "OrderedDict[tuple, tuple[bytes, dict[str, str]]]" = OrderedDict()
_png_lock = threading.Lock()

VIEWER_HTML = """<!doctype html>
<meta charset="utf-8">
<title>Mood pictures (preview)</title>
<style>
body { background: #070910; color: #d8dde8; font: 14px system-ui, sans-serif; margin: 0; padding: 24px;
       display: flex; gap: 28px; flex-wrap: wrap; align-items: flex-start; }
#pic { width: 512px; height: 512px; image-rendering: pixelated; border-radius: 8px; background: #000; }
fieldset { border: 1px solid #2a3142; border-radius: 8px; margin: 0 0 12px; padding: 10px 14px; }
label { display: block; margin: 6px 0; }
select, input { background: #121725; color: #d8dde8; border: 1px solid #2a3142; border-radius: 4px; padding: 3px 6px; }
#now, #note { max-width: 460px; opacity: 0.85; margin-bottom: 8px; }
small { opacity: 0.6; font-weight: normal; }
</style>
<h2 style="width:100%; margin: 0">Mood pictures <small>preview on this machine · the stage still uses the old endpoints · <a href="/live" style="color:#00f2fe; text-decoration:none;">Live audio visualizer →</a></small></h2>
<img id="pic" alt="mood picture">
<div>
  <div id="now"></div>
  <div id="note"></div>
  <fieldset>
    <label><input type="checkbox" id="follow" checked> follow the chord and mood on stage</label>
    <label>mood <select id="mood"></select></label>
    <label>base <select id="base"><option value="any">any</option><option value="scene">scenes</option><option value="ring">ring images</option></select></label>
    <label>seed (base choice) <input id="seed" type="number" min="0" step="1" value="0" style="width:110px"></label>
    <label>energy <input id="energy" type="range" min="0" max="1" step="0.05" value="0.5"></label>
    <label>cells <select id="cells"><option>64</option><option>32</option><option>16</option></select></label>
    <label><input type="radio" name="mode" value="mix" checked> mix (default)</label>
    <label><input type="radio" name="mode" value="rings"> rings and dots only</label>
    <label><input type="radio" name="mode" value="mosaic"> mosaic (cover in blocks)</label>
  </fieldset>
  <fieldset>
    <label>chord, when not following <input id="chord" placeholder="e.g. Am7" style="width:110px"></label>
    <label>seconds since the chord began <input id="since" type="range" min="0" max="3" step="0.1" value="0"></label>
  </fieldset>
  <small>The triad and rings come from the chord on stage. Nothing here calls an AI model.</small>
</div>
<script>
const $ = (id) => document.getElementById(id);
let shown = "";
let lastUrl = "";

function manual() {
  return { mood: $("mood").value, seed: $("seed").value || "0", energy: $("energy").value,
           cells: $("cells").value, mode: document.querySelector("input[name=mode]:checked").value,
           base: $("base").value, chord: $("chord").value.trim(), since: $("since").value };
}

function fromStage(s) {
  // the server measured `since` at fetched_at; add the time that has passed since
  const elapsed = Date.now() / 1000 - s.fetched_at;
  const since = s.since === null ? "" : String(Math.max(0, s.since + elapsed).toFixed(1));
  return Object.assign(manual(), { mood: s.mood_feeling || s.mood || "neutral", seed: String(s.seed),
           energy: s.energy === null || s.energy === undefined ? "0.5" : String(s.energy),
           chord: s.chord || "", since: since });
}

async function show(p) {
  const q = new URLSearchParams(p).toString();
  if (q === shown) return;
  shown = q;
  const r = await fetch("/api/mood-image?" + q);
  if (!r.ok) { $("note").textContent = "error " + r.status + " for " + q; return; }
  const old = lastUrl;
  lastUrl = URL.createObjectURL(await r.blob());
  $("pic").src = lastUrl;
  if (old) URL.revokeObjectURL(old);
  $("note").textContent = "base " + r.headers.get("X-Base-File") + " · chord " + (r.headers.get("X-Chord") || "none")
    + (r.headers.get("X-Figure") === "true" ? ", triad on" : "") + " · since " + r.headers.get("X-Since")
    + " · source " + r.headers.get("X-Mood-Source") + " · ring fit " + r.headers.get("X-Ring-Score");
}

async function tick() {
  let p = manual();
  if ($("follow").checked) {
    const s = await (await fetch("/api/live")).json();
    if (s.live) {
      p = fromStage(s);
      $("now").textContent = s.artist + " - " + s.title + " · " + (s.status || "") + " · chord "
        + (s.chord || "none") + " " + (s.chord_roman || "") + " · next " + (s.next_chord || "none")
        + (s.next_chord_in === null ? "" : " in " + s.next_chord_in + " s");
      if ([...$("mood").options].some((o) => o.value === p.mood)) $("mood").value = p.mood;
      $("energy").value = p.energy;
      $("seed").value = p.seed;
    } else {
      $("now").textContent = "stage offline (" + (s.error || "") + "): manual settings";
    }
  }
  return show(p);
}

document.querySelectorAll("#mood,#seed,#energy,#cells,#base,#chord,#since,input[name=mode]").forEach((el) =>
  el.addEventListener("change", () => { $("follow").checked = false; tick(); }));
(async () => {
  const names = Object.keys(await (await fetch("/api/moods")).json());
  for (const n of names) {
    const option = document.createElement("option");
    option.textContent = n;
    $("mood").appendChild(option);
  }
  $("mood").value = "neutral";
  tick();
  setInterval(tick, 1000);
})();
</script>
"""


@app.get("/", response_class=HTMLResponse)
@app.get("/live", response_class=HTMLResponse)
def live_visualizer() -> str:
    """Live audio-reactive visualizer preview (4 switchable concepts)."""
    return LIVE_VIZ_HTML


@app.get("/static", response_class=HTMLResponse)
def viewer() -> str:
    return VIEWER_HTML


@app.get("/api/audio/frame")
async def audio_frame() -> dict:
    """Latest desktop-monitor FFT + oscilloscope frame."""
    return audio_analyser.get_analyser().snapshot(auto_start=True)


@app.websocket("/ws/audio-analyser")
async def ws_audio_analyser(websocket: WebSocket) -> None:
    """Stream live desktop-monitor audio analysis frames at ~30 fps."""
    await websocket.accept()
    analyser = audio_analyser.get_analyser()
    analyser.ensure_running()
    try:
        while True:
            frame = analyser.snapshot(auto_start=True)
            await websocket.send_json(frame)
            await asyncio.sleep(1.0 / 30.0)
    except (WebSocketDisconnect, Exception):
        return


def _proxy_stage_image(path_and_query: str) -> Response:
    url = f"{STAGE_BASE_URL}{path_and_query}"
    try:
        with urllib.request.urlopen(url, timeout=4) as resp:
            if resp.status >= 400:
                raise HTTPException(status_code=502, detail="upstream image error")
            body = resp.read()
            ctype = resp.headers.get("Content-Type", "image/png")
            return Response(content=body, media_type=ctype, headers={"Cache-Control": "public, max-age=60"})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"image unavailable: {exc}")


@app.get("/api/cover-proxy")
def cover_proxy(art_url: str = "") -> Response:
    """Same-origin proxy for the playing song's cover (library=0, never random)."""
    if not art_url:
        raise HTTPException(status_code=404, detail="no art_url")
    qs = urllib.parse.urlencode({"library": "0", "art_url": art_url})
    return _proxy_stage_image(f"/api/mood-cover-image?{qs}")


@app.get("/api/feeling-proxy")
def feeling_proxy(mood: str = "neutral") -> Response:
    """Same-origin proxy for a mood's feeling scene image."""
    qs = urllib.parse.urlencode({"mood": mood or "neutral"})
    return _proxy_stage_image(f"/api/mood-feeling-image?{qs}")


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True, "port": PORT}


@app.get("/api/moods")
def list_moods() -> dict:
    """Every mood folder, with its scene and ring base-image counts."""
    return moodpic.moods()


@app.get("/api/mood-image")
def mood_image(mood: str = "neutral", seed: int = 0, mode: str = "mix", cells: int = 64,
               px: int = 512, energy: float = 0.5, chord: str = "",
               since: Optional[float] = None, base: str = "any") -> Response:
    """A mood picture as PNG, for a chord and the seconds since it began.

    Headers say what was drawn: ``X-Chord``, ``X-Figure``, ``X-Since``, ``X-Base-File``,
    ``X-Mood-Source``, ``X-Ring-Score``, ``X-Cover-Score``, ``X-Seed``, ``X-Mode``.
    """
    if mood not in moodpic.moods():
        raise HTTPException(404, f"unknown mood {mood!r}")
    if mode not in moodpic.MODES:
        raise HTTPException(400, f"mode must be one of {', '.join(moodpic.MODES)}")
    if base not in moodpic.BASES:
        raise HTTPException(400, f"base must be one of {', '.join(moodpic.BASES)}")
    if seed < 0:
        raise HTTPException(400, "seed must be 0 or more")
    if cells not in (16, 32, 64):
        raise HTTPException(400, "cells must be 16, 32 or 64")
    if since is not None and not 0 <= since <= 60:
        raise HTTPException(400, "since must be between 0 and 60 seconds")
    px = min(1024, max(64, px))
    energy = min(1.0, max(0.0, energy))
    since_q = None if since is None else math.floor(since * 5 + 0.5) / 5  # 0.2 s steps, round half up
    chord = chord.strip()
    key = (mood, seed, mode, cells, px, round(energy, 2), chord, since_q, base)
    with _png_lock:
        hit = _png.get(key)
        if hit is not None:
            _png.move_to_end(key)
    if hit is None:
        pic = moodpic.picture(mood, seed=seed, mode=mode, cells=cells, energy=energy,
                              chord=chord, since=since_q, base=base)
        buf = io.BytesIO()
        Image.fromarray(pic.pixels).resize((px, px), Image.NEAREST).save(buf, "PNG")
        headers = {
            "X-Mood": mood,
            "X-Mode": mode,
            "X-Chord": pic.chord or "",
            "X-Figure": "true" if pic.figure else "false",
            "X-Since": "-" if since_q is None else f"{since_q:.1f}",
            "X-Base": base,
            "X-Base-File": pic.base_file or "-",
            "X-Mood-Source": pic.source,
            "X-Ring-Score": f"{pic.ring_score:.3f}",
            "X-Cover-Score": "-" if pic.cover_score is None else f"{pic.cover_score:.3f}",
            "X-Seed": str(seed),
        }
        hit = (buf.getvalue(), headers)
        with _png_lock:
            _png[key] = hit
            while len(_png) > MAX_PNG:
                _png.popitem(last=False)
    body, headers = hit
    return Response(body, media_type="image/png", headers={**headers, "Cache-Control": "no-store"})


@app.post("/api/mood-bases")
def create_bases(mood: str, count: int = Query(2, ge=1, le=10)) -> dict:
    """Write new ring base images into a mood's rings folder as ring-NN.png. Existing files are kept."""
    if mood not in moodpic.moods():
        raise HTTPException(404, f"unknown mood {mood!r}")
    made = moodpic.add_bases(mood, count)
    with _png_lock:
        _png.clear()  # the base choice changed, so cached pictures may be stale
    return {"mood": mood, "created": [p.name for p in made]}


LIVE_TTL = 2.5  # seconds; the stage state takes up to ~5 s under load, so fetch it once per window
_live: dict = {"at": 0.0, "data": None}
_live_lock = threading.Lock()
_chord: dict = {"chord": None, "changed_at": 0.0, "predicted": None}
_chord_lock = threading.Lock()


def _track_chord(state: dict, now: float) -> float:
    """Remember when the chord now on stage began, and return that time.

    The stage says what comes next and in how long. When the chord changes, the change was due at
    the time the previous state predicted, so that is the onset, not the (later) poll time.
    """
    chord = state.get("chord") or None
    stamp = float(state.get("timestamp") or now)
    with _chord_lock:
        if chord != _chord["chord"]:
            onset = now
            predicted = _chord["predicted"]
            if chord and predicted and predicted[0] == chord:
                onset = min(now, predicted[1])
            _chord["chord"], _chord["changed_at"] = chord, onset
        nxt, nxt_in = state.get("next_chord"), state.get("next_chord_in")
        _chord["predicted"] = (nxt, stamp + float(nxt_in)) if nxt and nxt_in is not None else None
        return _chord["changed_at"]


def _stage_state() -> dict:
    """The stage state, fetched at most once per LIVE_TTL. Concurrent callers wait for one fetch."""
    with _live_lock:
        if _live["data"] is not None and time.monotonic() - _live["at"] < LIVE_TTL:
            return _live["data"]
        try:
            with urllib.request.urlopen(STAGE_STATE_URL, timeout=8) as resp:
                state = json.loads(resp.read())
            data = {"live": True, "state": state, "changed_at": _track_chord(state, time.time())}
        except Exception as exc:  # stage down, slow, or not JSON
            data = {"live": False, "error": str(exc)[:120]}
        _live.update(at=time.monotonic(), data=data)
        return data


@app.get("/api/live")
def live() -> dict:
    """What is on stage now: chord, time since it began, mood, energy and seed. Offline if the stage does not answer."""
    fetched = _stage_state()
    if not fetched["live"]:
        return {"live": False, "error": fetched["error"]}
    s = fetched["state"]
    now = time.time()
    chord = s.get("chord") or ""
    since = max(0.0, now - fetched["changed_at"]) if chord else None
    artist, title = s.get("artist") or "", s.get("title") or ""
    return {
        "live": True,
        "artist": artist,
        "title": title,
        "status": s.get("status") or "",
        "mood": s.get("mood") or "neutral",
        "mood_feeling": s.get("mood_feeling") or "",
        "energy": s.get("energy"),
        "bpm": s.get("bpm"),
        "key": s.get("key") or "",
        "chord": chord,
        "chord_roman": s.get("chord_roman") or "",
        "next_chord": s.get("next_chord") or "",
        "next_chord_in": s.get("next_chord_in"),
        "since": None if since is None else round(since, 2),
        "seed": zlib.crc32(f"{artist}|{title}".encode()),
        "art_url": s.get("art_url") or "",
        "position_s": s.get("position_s"),
        "fetched_at": round(now, 2),
    }


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
