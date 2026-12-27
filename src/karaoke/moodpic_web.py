"""Preview of the mood-picture API on its own port. The stage (:8765) keeps its own endpoints.

Run with ``python -m karaoke.moodpic_web``. The port comes from ``KARAOKE_MOODPIC_PORT`` (default
8770) and the server listens on 127.0.0.1 only, like the other karaoke control APIs: no auth.
``GET /`` is a viewer that follows the song on stage when the stage API answers.
"""
from __future__ import annotations

import io
import json
import os
import threading
import time
import urllib.request
import zlib
from collections import OrderedDict
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import HTMLResponse
from PIL import Image

from . import moodpic

PORT = int(os.environ.get("KARAOKE_MOODPIC_PORT", "8770"))
STAGE_STATE_URL = os.environ.get("KARAOKE_STAGE_STATE_URL", "http://127.0.0.1:8765/api/stage/state")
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
#now, #note { max-width: 440px; opacity: 0.85; margin-bottom: 8px; }
small { opacity: 0.6; font-weight: normal; }
</style>
<h2 style="width:100%; margin: 0">Mood pictures <small>preview on this machine · the stage still uses the old endpoints</small></h2>
<img id="pic" alt="mood picture">
<div>
  <div id="now"></div>
  <div id="note"></div>
  <fieldset>
    <label><input type="checkbox" id="follow" checked> follow the song on stage</label>
    <label>mood <select id="mood"></select></label>
    <label>seed <input id="seed" type="number" min="0" step="1" value="0" style="width:110px"></label>
    <label>energy <input id="energy" type="range" min="0" max="1" step="0.05" value="0.5"></label>
    <label>cells <select id="cells"><option>64</option><option>32</option><option>16</option></select></label>
    <label><input type="radio" name="mode" value="mix" checked> mix (default)</label>
    <label><input type="radio" name="mode" value="rings"> rings only</label>
    <label><input type="radio" name="mode" value="mosaic"> mosaic (base only)</label>
  </fieldset>
  <small>Rings come from the mood's colour target. The base is a feeling image with a cached cover on some cells. No AI model is used.</small>
</div>
<script>
const $ = (id) => document.getElementById(id);
let shown = "";
async function show(p) {
  const q = new URLSearchParams(p).toString();
  if (q === shown) return;
  shown = q;
  const r = await fetch("/api/mood-image?" + q);
  if (!r.ok) { $("note").textContent = "error " + r.status + " for " + q; return; }
  $("pic").src = URL.createObjectURL(await r.blob());
  $("note").textContent = "source: " + r.headers.get("X-Mood-Source") + " · ring fit: " + r.headers.get("X-Ring-Score")
    + " · cover fit: " + r.headers.get("X-Cover-Score") + " · seed: " + r.headers.get("X-Seed");
}
function manual() {
  return { mood: $("mood").value, seed: $("seed").value || "0", energy: $("energy").value,
           cells: $("cells").value, mode: document.querySelector("input[name=mode]:checked").value };
}
async function tick() {
  if ($("follow").checked) {
    const s = await (await fetch("/api/live")).json();
    if (s.live) {
      const mood = s.mood_feeling || s.mood;
      $("now").textContent = "on stage: " + s.artist + " - " + s.title + " (mood " + mood + ")";
      if ([...$("mood").options].some((o) => o.value === mood)) $("mood").value = mood;
      $("seed").value = s.seed;
      if (s.energy !== null && s.energy !== undefined) $("energy").value = s.energy;
    } else {
      $("now").textContent = "stage offline (" + (s.error || "") + "): manual settings";
    }
  }
  return show(manual());
}
document.querySelectorAll("#mood,#seed,#energy,#cells,input[name=mode]").forEach((el) =>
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
  setInterval(tick, 3000);
})();
</script>
"""


@app.get("/", response_class=HTMLResponse)
def viewer() -> str:
    return VIEWER_HTML


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True, "port": PORT}


@app.get("/api/moods")
def list_moods() -> dict:
    """Every mood folder, with its scene and ring base-image counts."""
    return moodpic.moods()


@app.get("/api/mood-image")
def mood_image(mood: str = "neutral", seed: int = 0, mode: str = "mix", cells: int = 64,
               px: int = 512, energy: float = 0.5) -> Response:
    """A mood picture as PNG. Headers say where it came from and how close its colours are."""
    if mood not in moodpic.moods():
        raise HTTPException(404, f"unknown mood {mood!r}")
    if mode not in moodpic.MODES:
        raise HTTPException(400, f"mode must be one of {', '.join(moodpic.MODES)}")
    if seed < 0:
        raise HTTPException(400, "seed must be 0 or more")
    if cells not in (16, 32, 64):
        raise HTTPException(400, "cells must be 16, 32 or 64")
    px = min(1024, max(64, px))
    energy = min(1.0, max(0.0, energy))
    key = (mood, seed, mode, cells, px, round(energy, 2))
    with _png_lock:
        hit = _png.get(key)
        if hit is not None:
            _png.move_to_end(key)
    if hit is None:
        pic = moodpic.picture(mood, seed=seed, mode=mode, cells=cells, energy=energy)
        buf = io.BytesIO()
        Image.fromarray(pic.pixels).resize((px, px), Image.NEAREST).save(buf, "PNG")
        headers = {
            "X-Mood": mood,
            "X-Mood-Source": pic.source,
            "X-Ring-Score": f"{pic.ring_score:.3f}",
            "X-Cover-Score": "-" if pic.cover_score is None else f"{pic.cover_score:.3f}",
            "X-Seed": str(seed),
            "X-Mode": mode,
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
    """Write new ring base images into a mood's folder as ring-NN.png. Existing files are kept."""
    if mood not in moodpic.moods():
        raise HTTPException(404, f"unknown mood {mood!r}")
    made = moodpic.add_bases(mood, count)
    with _png_lock:
        _png.clear()  # the feeling choice changed, so cached pictures may be stale
    return {"mood": mood, "created": [p.name for p in made]}


LIVE_TTL = 2.5  # seconds; the stage state takes up to ~5 s under load, so fetch it once per window
_live: dict = {"at": 0.0, "data": None}
_live_lock = threading.Lock()


def _stage_state() -> dict:
    """The stage state, fetched at most once per LIVE_TTL. Concurrent callers wait for one fetch."""
    with _live_lock:
        if _live["data"] is not None and time.monotonic() - _live["at"] < LIVE_TTL:
            return _live["data"]
        try:
            with urllib.request.urlopen(STAGE_STATE_URL, timeout=8) as resp:
                data = {"live": True, "state": json.loads(resp.read())}
        except Exception as exc:  # stage down, slow, or not JSON
            data = {"live": False, "error": str(exc)[:120]}
        _live.update(at=time.monotonic(), data=data)
        return data


@app.get("/api/live")
def live() -> dict:
    """The song on stage now, with the seed and mood the picture should use. Offline if the stage does not answer."""
    fetched = _stage_state()
    if not fetched["live"]:
        return {"live": False, "error": fetched["error"]}
    state = fetched["state"]
    artist, title = state.get("artist") or "", state.get("title") or ""
    return {
        "live": True,
        "artist": artist,
        "title": title,
        "mood": state.get("mood") or "neutral",
        "mood_feeling": state.get("mood_feeling") or "",
        "energy": state.get("energy"),
        "key": state.get("key") or "",
        "bpm": state.get("bpm"),
        "seed": zlib.crc32(f"{artist}|{title}".encode()),
    }


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
