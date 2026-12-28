"""Host-side control API for karaoke playback.

This service is the counterpart to :mod:`karaoke.api`. It runs **on the user's
desktop machine**, not in the cluster, because launching playback requires a
display server and a media player (``xdg-open`` / ``playerctl``) that do not
exist inside a container.

It binds to loopback by default: it can spawn local processes, so it must not
be exposed to the network.
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Any, Optional, List, Dict
from urllib.parse import quote_plus

from fastapi.middleware.cors import CORSMiddleware
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

from . import jobs
from .logger import log
from .player_open import open_song_url

from karaoke import mood_still  # noqa: E402  (needed by the route helpers)
from . import localcache  # noqa: E402
from . import mood_timeline  # noqa: E402
from . import chord_timeline  # noqa: E402
from .player import timeline_from_lyrics  # noqa: E402

CTRL_API_VERSION = "0.5.0"

# Current-song resolution is done against the MCP ``get_now_playing`` endpoint
# (host control API may be offline). The route below falls back to query
# parameters when the endpoint cannot be reached, so the image still renders.
_NOW_PLAYING_URL = os.environ.get("KARAKO_MCP_HOST", "http://127.0.0.1:8888") + "/api/now_playing"


@asynccontextmanager
async def lifespan(app: FastAPI):
    from . import recorder
    try:
        recorder.reconcile_stale()
    except Exception:
        log.debug("reconciling stale recordings on ctrl_api startup failed", exc_info=True)
    try:
        from . import moodframe

        moodframe.start_warming_thumbnails()
    except Exception:
        log.debug("mood art warm-up did not start", exc_info=True)
    yield


app = FastAPI(
    title="Karaoke Control API",
    description=(
        "Host-side playback control for karaoke. Runs on the desktop session "
        "and launches media players; not intended for cluster deployment."
    ),
    version=CTRL_API_VERSION,
    lifespan=lifespan,
)

# The control API binds to loopback, but the Angular dev server (a different
# origin/port) still needs CORS headers to call it from the browser.
_web_origins = [
    origin.strip()
    for origin in os.environ.get("KARAOKE_WEB_ORIGIN", "http://localhost:4200").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_web_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


class PlayRequest(BaseModel):
    url: Optional[str] = None
    kind: Optional[str] = None
    artist: Optional[str] = None
    title: Optional[str] = None
    prefer_audio: bool = True


_PLAY_SESSIONS: dict[str, dict[str, Any]] = {}


def _play_session_view(session: dict[str, Any]) -> dict[str, Any]:
    return dict(session)


class QueueDetails(BaseModel):
    name: str
    messages: int
    messages_ready: int
    messages_unacknowledged: int
    consumers: int


class WorkerUnitDetails(BaseModel):
    unit: str
    active: str
    running: bool


class WorkerStatus(BaseModel):
    orchestrator: str
    available: bool
    dashboard_url: Optional[str] = None
    workers_active: int
    queue_depth: int
    queue_details: QueueDetails
    worker_details: List[WorkerUnitDetails]
    reason: Optional[str] = None


class ScaleRequest(BaseModel):
    target: int


class RecordRequest(BaseModel):
    """Start a capture. Everything is optional; the defaults are the useful ones."""

    source: Optional[str] = None       # PipeWire source; default is the playing sink
    keep_audio: bool = False           # audio is a means to metadata, not a library
    note: Optional[str] = None         # optional note / description for the recording session


class StopRequest(BaseModel):
    recording_id: Optional[int] = None  # omit to stop every session this process owns


class SampleRequest(BaseModel):
    """Analyse what is playing right now by recording a short excerpt."""

    artist: Optional[str] = None
    title: Optional[str] = None
    seconds: Optional[float] = None
    source: Optional[str] = None


class PlayerControlRequest(BaseModel):
    """Target a specific MPRIS player, or let playerctl choose when omitted."""

    player: Optional[str] = None


class SeekRequest(BaseModel):
    """Seek the (targeted) player by a relative offset in seconds."""

    offset_s: float
    player: Optional[str] = None


class AvTogglePayload(BaseModel):
    """Set Audio (Song) vs Video mode on YouTube Music over CDP; omit to blind-toggle."""

    mode: Optional[str] = None  # "audio" | "video" | None (toggle)


class QueueItemRequest(BaseModel):
    """Enqueue a video ID into the web player queue over CDP."""

    video_id: str
    position: Optional[str] = "next"  # "next" (play next) or "end" (append)


class FolderScanRequest(BaseModel):
    """Scan a local music folder and ingest it into the library."""

    dir: str
    use_fingerprint: bool = True
    classify_audio: bool = True
    resolve_streaming: bool = True
    dry_run: bool = False
    limit: Optional[int] = None


class AudioCutRequest(BaseModel):
    """Cut a slice out of an audio file with ffmpeg."""

    file_path: str
    start_s: float = 0.0
    duration_s: float
    output_path: Optional[str] = None


class WindowRequest(BaseModel):
    """Control Chrome CDP window state or bounds."""

    state: Optional[str] = None  # "normal", "minimized", "maximized", "fullscreen", "focus"
    left: Optional[int] = None
    top: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None


@app.get("/health")
@app.get("/api/health")
async def health() -> dict[str, Any]:
    """Liveness probe reporting whether a desktop session is present.

    Async on purpose: it does no blocking work, and as a plain ``def`` it queued behind the
    blocking image endpoints in FastAPI's shared thread pool, so the dashboard saw it as down.
    """
    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return {
        "status": "ok",
        "version": CTRL_API_VERSION,
        "role": "control",
        "display": "available" if has_display else "headless",
    }


@app.get("/api/events/recent")
def recent_task_events(
    since_ts: Optional[float] = Query(default=None, description="Only events newer than this epoch ts"),
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    """Recent Celery task-completion events from the OpenSearch ledger.

    Populated by the Argo Events sensor when a `karaoke.tasks.*` task succeeds.
    A TUI / web-UI poller reads this to refresh a just-finished track in place
    (new key/BPM/lyrics) without a full reload that would kill in-process work.
    Best-effort: returns an empty list when the cluster/index is unavailable.
    """
    from . import events
    items = events.recent_events(since_ts=since_ts, limit=limit)
    return {"events": items, "count": len(items)}


@app.post("/api/play")
def play_track(req: PlayRequest) -> dict[str, Any]:
    """Open/play a song URL and return a durable-ish session handle."""
    url = req.url
    kind = req.kind
    artist = req.artist or ""
    title = req.title or ""

    if not url:
        query = quote_plus(f"{artist} {title}".strip())
        if not query:
            raise HTTPException(
                status_code=400, detail="No URL or artist/title provided"
            )
        url = f"https://music.youtube.com/search?q={query}"
        kind = "youtube_music_search"

    try:
        pid = open_song_url(
            url, kind, artist=artist, title=title, prefer_audio=req.prefer_audio)
    except Exception as exc:
        log.exception("Control API play error for %s", url)
        raise HTTPException(status_code=500, detail=f"Failed to launch player: {exc}")

    session_id = f"play_{uuid.uuid4().hex[:12]}"
    session = {
        "session_id": session_id,
        "status": "launched",
        "url": url,
        "kind": kind,
        "pid": pid,
        "artist": artist,
        "title": title,
        "prefer_audio": req.prefer_audio,
        "launched_at": time.time(),
    }
    _PLAY_SESSIONS[session_id] = session
    return _play_session_view(session)


@app.get("/api/play/sessions")
def list_play_sessions() -> dict[str, Any]:
    sessions = sorted(_PLAY_SESSIONS.values(),
                      key=lambda s: s.get("launched_at", 0), reverse=True)
    return {"sessions": [_play_session_view(s) for s in sessions],
            "count": len(sessions)}


@app.get("/api/play/sessions/{session_id}")
def get_play_session(session_id: str) -> dict[str, Any]:
    session = _PLAY_SESSIONS.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Play session not found")
    return _play_session_view(session)


@app.delete("/api/play/sessions/{session_id}")
def stop_play_session(session_id: str) -> dict[str, Any]:
    session = _PLAY_SESSIONS.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Play session not found")
    # The dedicated player is usually browser/MPRIS-controlled rather than a
    # child process we should kill. Pause it and mark the logical session stopped.
    try:
        from . import playerctl
        playerctl.pause()
    except Exception:
        log.debug("failed to pause player for session %s", session_id, exc_info=True)
    session["status"] = "stopped"
    session["stopped_at"] = time.time()
    return _play_session_view(session)


# -- record mode ----------------------------------------------------------
#
# These live here rather than in karaoke.api because capture needs PipeWire, a
# desktop audio session and a long-lived ffmpeg child -- none of which exist in
# a container. Inspecting recordings is read-only over SQLite and stays there.


@app.get("/api/record/devices")
def record_devices() -> dict[str, Any]:
    """List audio input devices this host can record from.

    Windows only (DirectShow enumeration via ffmpeg) — on Linux the source is
    resolved automatically from PipeWire/PulseAudio instead, so this always
    returns an empty list there.
    """
    from . import audio_backend

    ffmpeg_path = shutil.which("ffmpeg")
    if shutil.which("songrec"):
        identification_backend = "songrec"
    else:
        from . import identify_shazamio
        identification_backend = "shazamio" if identify_shazamio.available() else "unavailable"
    if not audio_backend.IS_WINDOWS:
        return {
            "devices": [],
            "platform": "linux",
            "capture_backend": "PulseAudio / PipeWire",
            "capture_mode": "system output",
            "ffmpeg_path": ffmpeg_path,
            "identification_backend": identification_backend,
        }
    devices = audio_backend.list_windows_audio_devices()
    return {
        "devices": devices,
        "platform": "windows",
        "capture_backend": "DirectShow",
        "capture_mode": "microphone",
        "ffmpeg_path": ffmpeg_path,
        "identification_backend": identification_backend,
    }


@app.post("/api/record/start")
def record_start(req: RecordRequest) -> dict[str, Any]:
    """Begin recording the playing output and marking what is on it."""
    from . import recorder

    active = recorder.active_sessions()
    if active:
        for sid in active:
            src = recorder.session_source(sid)
            if not req.source or req.source == src:
                dir_path = recorder.session_directory(sid)
                return {
                    "status": "recording",
                    "recording_id": sid,
                    "source": src or "",
                    "dir": str(dir_path) if dir_path else "",
                    "reused": True,
                }

    try:
        session = recorder.start(req.source or "", keep_audio=req.keep_audio, note=req.note)
    except recorder.RecorderError as exc:
        # Nothing playing, or no ffmpeg: the caller's problem to fix, not a bug.
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        log.exception("Control API failed to start recording")
        raise HTTPException(status_code=500, detail=f"Could not record: {exc}")

    return {
        "status": "recording",
        "recording_id": session.recording_id,
        "source": session.source,
        "dir": str(session.directory),
    }


@app.post("/api/record/stop")
def record_stop(req: StopRequest) -> dict[str, Any]:
    """Stop one capture, or every one this process owns."""
    from . import recorder

    if req.recording_id is None:
        stopped = recorder.active_sessions()
        recorder.stop_all()
    else:
        if not recorder.is_running(req.recording_id):
            raise HTTPException(status_code=404,
                                detail="No such recording running here")
        stopped = [req.recording_id]
        recorder.stop(req.recording_id)
    return {"status": "stopped", "stopped": stopped}


@app.get("/api/record/status")
def record_status() -> dict[str, Any]:
    """Captures running in this process.

    Only this process: a session lives in the one that started it, so a TUI's
    recording is not visible here and vice versa. ``/api/recordings`` on the
    read-only API is the view across all of them.
    """
    from . import recorder

    sessions = []
    for recording_id in recorder.active_sessions():
        marks = recorder.load_marks(recording_id)
        successful_marks = [mark for mark in marks if mark.ok]
        latest = successful_marks[-1] if successful_marks else None
        directory = recorder.session_directory(recording_id)
        sessions.append({
            "recording_id": recording_id,
            "elapsed_s": recorder.elapsed(recording_id) or 0.0,
            "source": recorder.session_source(recording_id),
            "marks": len(marks),
            "identified": len(successful_marks),
            "audio_bytes": recorder.directory_size(directory) if directory else 0,
            "level_db": recorder.audio_level(recording_id),
            "detected_artist": latest.artist if latest else None,
            "detected_title": latest.title if latest else None,
            "detected_at": latest.at_wall if latest else None,
        })
    return {"recording": sessions, "count": len(sessions)}


@app.post("/api/recordings/{recording_id}/analyse")
def record_analyse(recording_id: int, background: BackgroundTasks,
                   keep: bool = True, prune_after: bool = False) -> dict[str, Any]:
    """Decompile a recording into the database.

    Returns immediately: analysing a couple of hours takes minutes, which no
    HTTP client should be asked to hold open. Poll ``/api/recordings/{id}`` on
    the read-only API for the ``analysed`` status, or poll the returned
    ``job_id`` via ``GET /api/jobs/{job_id}`` for pending/running/done/error.
    """
    from . import recorder, recording_worker

    record = recording_worker.load_recording(recording_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    if recorder.is_running(recording_id):
        raise HTTPException(status_code=409,
                            detail="Recording is still capturing; stop it first")

    # Retention is no longer a side effect of analysing: a caller asking to
    # decompile one session should not silently drop another past the age or
    # size cap, so the sweep only runs on ``prune_after``. ``keep`` is
    # accepted for old clients and ignored; keeping the audio is the default.
    job_id = jobs.create_job()
    background.add_task(jobs.run_job, job_id, recording_worker.analyse, recording_id,
                        prune_after=prune_after)
    return {"status": "accepted", "recording_id": recording_id, "job_id": job_id}


@app.delete("/api/recordings/{recording_id}/audio")
def record_discard(recording_id: int) -> dict[str, Any]:
    """Delete a recording's audio, keeping its markers."""
    from . import recorder, recording_worker

    if recording_worker.load_recording(recording_id) is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    if recorder.is_running(recording_id):
        raise HTTPException(status_code=409,
                            detail="Recording is still capturing; stop it first")
    try:
        freed = recording_worker.discard_audio(recording_id)
    except recording_worker.DiscardError as exc:
        raise HTTPException(status_code=500, detail={
            "recording_id": recording_id,
            "message": str(exc),
            "freed_bytes": exc.freed,
            "remaining": [str(p) for p in exc.remaining],
        })
    return {"status": "discarded", "recording_id": recording_id,
            "freed_bytes": freed}


@app.post("/api/radio/sessions/{session_id}/import")
def radio_session_import(session_id: int, background: BackgroundTasks,
                         save_audio: bool = True, resolve_streaming: bool = True) -> dict[str, Any]:
    """Import tracks from a radio session into the karaoke library."""
    from . import localcache, radio_pipeline
    with localcache.connect() as conn:
        session = localcache.get_radio_session(session_id, conn=conn)
        if session is None:
            raise HTTPException(status_code=404, detail="Radio session not found")

    def _bg():
        try:
            radio_pipeline.import_radio_session(session_id, save_audio=save_audio,
                                                resolve_streaming=resolve_streaming)
        except Exception as exc:
            log.error("Background radio session import failed for %s: %s", session_id, exc)

    background.add_task(_bg)
    return {"status": "accepted", "session_id": session_id}



@app.get("/api/players/window")
def get_player_window() -> dict[str, Any]:
    """Get the current Chrome kiosk window bounds and state over CDP."""
    from . import player_open
    info = player_open.get_window_bounds()
    if not info:
        raise HTTPException(status_code=503, detail="Chrome CDP window is not active (:9222 down)")
    return info


@app.post("/api/players/window")
def set_player_window(req: WindowRequest) -> dict[str, Any]:
    """Control Chrome kiosk window state (fullscreen, normal, focus, etc.) or geometry."""
    from . import player_open

    if req.state == "focus":
        ok = player_open.bring_to_front()
        return {"status": "ok" if ok else "failed", "focused": ok}

    ok = player_open.set_window_bounds(
        state=req.state,
        left=req.left,
        top=req.top,
        width=req.width,
        height=req.height,
    )
    if not ok:
        raise HTTPException(status_code=503, detail="Failed to update Chrome window state/bounds")
    return {"status": "ok", "state": req.state}


@app.post("/api/players/window/restart")
def restart_kiosk_player() -> dict[str, Any]:
    """Restart the Chrome kiosk window service or processes."""
    from .player_open import restart_kiosk_browser
    ok = restart_kiosk_browser()
    return {"status": "ok" if ok else "failed", "restarted": ok}


# Deliberately plain. This page exists to hold one <audio> element and to
# declare what is playing; anything more would be a second UI competing with
# the TUI, which is where browsing actually happens.
_TRACK_PAGE = """<!doctype html>
<meta charset="utf-8">
<title>{artist} - {title}</title>
<style>
  body {{ background:#111; color:#eee; font:16px/1.5 sans-serif;
         display:flex; flex-direction:column; align-items:center;
         justify-content:center; height:100vh; margin:0; gap:1rem; }}
  .artist {{ opacity:.7 }}
  button {{ font-size:1.2rem; padding:.6rem 1.4rem; cursor:pointer }}
  audio {{ width:min(90vw, 40rem) }}
</style>
<div class="artist">{artist}</div>
<h1>{title}</h1>
<audio id="a" src="{src}" controls preload="auto"></audio>
<button id="go" hidden>Play</button>
<script>
  const a = document.getElementById('a'), go = document.getElementById('go');
  // Chromium republishes this over MPRIS, so playerctl reports the real track
  // and the existing detection path needs no special case for recordings.
  if ('mediaSession' in navigator) {{
    navigator.mediaSession.metadata = new MediaMetadata({{
      title: {title_js}, artist: {artist_js}, album: {album_js}
    }});
  }}
  a.play().catch(() => {{ go.hidden = false; }});
  go.addEventListener('click', () => {{ a.play(); go.hidden = true; }});
</script>
"""


@app.get("/api/recordings/{recording_id}/tracks/{index}/audio")
def record_track_audio(recording_id: int, index: int):
    """One track out of a recording, cut on demand and cached.

    Served rather than played here. The browser window already open for
    YouTube Music and Spotify is the project's only audio player, and it
    publishes MPRIS -- which is where position for lyric sync is already read
    from. Handing it a URL costs no second player and no second clock.

    Starlette's FileResponse answers Range requests, so seeking works without
    anything further.
    """
    from fastapi.responses import FileResponse

    from . import recording_audio

    path = recording_audio.track_audio(recording_id, index)
    if path is None:
        raise HTTPException(status_code=404,
                            detail="No audio for that track")
    return FileResponse(path, media_type="audio/flac",
                        filename=path.name)


@app.get("/api/line-looper/media/{track_id}")
def line_looper_media(track_id: int, media_type: str = Query("audio")):
    """Serve the locally cached audio/video file for a track (Backstage's Line Looper).

    Not proxied through the dashboard: the browser's <audio>/<video> element
    loads this directly cross-port (same-origin rules don't apply to media
    elements), so Range requests -- needed for seeking/looping -- go
    straight to Starlette's FileResponse instead of through an extra hop.

    404s with a clear message rather than attempting a download: this tool
    corrects an existing estimate, it does not fetch new audio.
    """
    from fastapi.responses import FileResponse
    from . import localcache
    from .postprocess_worker import _get_cached_audio_path

    with localcache.connect() as conn:
        cur = conn.cursor()
        # Audio mode prefers the youtube_music (audio-oriented) source;
        # video mode prefers the plain youtube (official video-style)
        # source -- the same kind-preference _best_source_url_for_track
        # already uses, just inverted for video, since these are exactly
        # the two source kinds AV-sync treats as separate audio/video
        # counterparts.
        if media_type == "video":
            order_sql = """
                CASE
                    WHEN s.kind = 'youtube' THEN 0
                    WHEN s.kind = 'youtube_video' THEN 0
                    WHEN s.kind = 'youtube_music' THEN 1
                    ELSE 2
                END, s.source_id
            """
        else:
            order_sql = """
                CASE
                    WHEN s.kind = 'youtube_music' THEN 0
                    WHEN s.kind = 'youtube' THEN 1
                    ELSE 2
                END, s.source_id
            """
        cur.execute(
            f"""
            SELECT s.url FROM sources s
            WHERE s.track_id = %s AND (s.kind IN ('youtube', 'youtube_video', 'youtube_music')
                                        OR s.url LIKE '%%youtube.com/watch%%')
            ORDER BY {order_sql}
            LIMIT 1
            """,
            (track_id,),
        )
        row = cur.fetchone()
    if not row or not row["url"]:
        raise HTTPException(status_code=404, detail="No known source URL for this track")

    path = _get_cached_audio_path(row["url"])
    if path is None:
        raise HTTPException(
            status_code=404,
            detail="Not cached locally yet -- process this track first, then retry",
        )
    return FileResponse(path, filename=path.name)


@app.get("/recordings/{recording_id}/tracks/{index}")
def record_track_page(recording_id: int, index: int):
    """A page that plays one recorded track, and names it to the desktop.

    The Media Session metadata is the point. Chromium republishes it over
    MPRIS, so ``playerctl metadata`` reports this track's real artist and
    title -- which means :mod:`karaoke.detect` identifies it exactly as it
    does a stream, and lyrics follow with no special case for recordings.

    Autoplay may be refused without a user gesture, so the page tries and
    falls back to a button rather than sitting silent with no explanation.
    """
    from fastapi.responses import HTMLResponse

    from . import recording_audio

    segment = recording_audio.track_segment(recording_id, index)
    if segment is None:
        raise HTTPException(status_code=404, detail="No such track")

    raw_artist = segment.artist or "Unknown artist"
    raw_title = segment.title or "Unknown track"
    album = f"Recording {recording_id} — track {index}"
    src = f"/api/recordings/{recording_id}/tracks/{index}/audio"
    # Escaped for the context each value lands in: HTML entities in the markup,
    # JSON for the script. A track title is arbitrary text from a third-party
    # identification service, so it is never pasted into either raw.
    return HTMLResponse(_TRACK_PAGE.format(
        artist=html.escape(raw_artist), title=html.escape(raw_title),
        src=html.escape(src),
        artist_js=json.dumps(raw_artist), title_js=json.dumps(raw_title),
        album_js=json.dumps(album)))


@app.post("/api/sample")
def sample_now(req: SampleRequest) -> dict[str, Any]:
    """Detect key/BPM by recording a short excerpt of what is playing.

    Synchronous, unlike analyse: this is bounded by ``seconds`` and the caller
    is waiting on the answer. It is the API form of the TUI's `k`.
    """
    from . import sample_audio

    seconds = req.seconds or sample_audio.DEFAULT_SECONDS
    try:
        result = sample_audio.sample_and_analyse(
            req.artist or "", req.title or "", seconds, source=req.source or "")
    except sample_audio.CaptureError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except sample_audio.AnalysisUnavailable as exc:
        # The audio was captured fine; this host just cannot examine it.
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        log.exception("Control API sample failed")
        raise HTTPException(status_code=500, detail=f"Sample failed: {exc}")

    return {
        "status": "analysed",
        "artist": req.artist,
        "title": req.title,
        "seconds": seconds,
        "key": result.key.name if result.key else None,
        "bpm": result.bpm,
        "stored": bool(req.artist and req.title),
    }


@app.get("/api/sample/stream")
def sample_stream(
    artist: Optional[str] = Query(None),
    title: Optional[str] = Query(None),
    seconds: Optional[float] = Query(None),
    source: Optional[str] = Query(None),
):
    """Stream live sample progress and result as Server-Sent Events.

    This keeps the TUI/web UI off direct callbacks while still reporting the
    real-time capture phase. Event names: start, progress, complete, error.
    """
    import queue
    import threading

    from . import sample_audio

    sec = float(seconds or sample_audio.DEFAULT_SECONDS)
    art = artist or ""
    tit = title or ""
    events: "queue.Queue[tuple[str, dict[str, Any]] | None]" = queue.Queue()

    def worker() -> None:
        started = time.monotonic()
        last_emit = 0.0

        def progress() -> bool:
            nonlocal last_emit
            elapsed = max(0.0, time.monotonic() - started)
            if elapsed - last_emit >= 1.0 or elapsed >= sec:
                last_emit = elapsed
                events.put(("progress", {
                    "status": "capturing",
                    "elapsed_s": round(min(elapsed, sec), 2),
                    "percent": round(min(elapsed / sec, 1.0) * 100, 1),
                    "seconds": sec,
                }))
            return True

        try:
            result = sample_audio.sample_and_analyse(
                art, tit, sec, source=source or "", should_continue=progress)
            events.put(("complete", {"status": "analysed",
                                    "artist": art,
                                    "title": tit,
                                    "seconds": sec,
                                    "key": result.key.name if result.key else None,
                                    "bpm": result.bpm,
                                    "stored": bool(art and tit)}))
        except sample_audio.CaptureError as exc:
            events.put(("error", {"status": "error", "detail": str(exc)}))
        except sample_audio.AnalysisUnavailable as exc:
            events.put(("error", {"status": "unavailable", "detail": str(exc)}))
        except Exception as exc:
            log.exception("Control API streaming sample failed")
            events.put(("error", {"status": "failed", "detail": str(exc)}))
        finally:
            events.put(None)

    def body():
        events.put(("start", {
            "status": "started", "artist": art, "title": tit, "seconds": sec,
        }))
        thread = threading.Thread(target=worker, name="sample-stream", daemon=True)
        thread.start()
        while True:
            item = events.get()
            if item is None:
                break
            event, payload = item
            yield f"event: {event}\ndata: {json.dumps(payload)}\n\n"

    return StreamingResponse(body(), media_type="text/event-stream")


# -- player controls (MPRIS via playerctl) --------------------------------
#
# These live here rather than in karaoke.api because playerctl talks to the
# desktop session's MPRIS bus, which does not exist in a container. Everything
# the TUI does to a player is exposed so a future web UI can do the same.


@app.get("/api/players")
def players_list() -> dict[str, Any]:
    """Every MPRIS player, which are playing, and which one is active."""
    from . import playerctl

    names = playerctl.list_players()
    playing = playerctl.playing_players()
    return {
        "players": names,
        "playing": playing,
        "active": playerctl.playing_player(),
        "count": len(names),
    }


@app.get("/api/players/current")
def player_current(player: str = "") -> dict[str, Any]:
    """Current track metadata + playback state for a player (or the active one)."""
    from . import playerctl

    target = player or playerctl.playing_player()
    meta = playerctl.current_metadata(target)
    return {
        "player": target,
        "status": playerctl.status(target),
        "position_s": playerctl.position(target),
        "art_url": playerctl.art_url(target),
        "metadata": None if meta is None else {
            "artist": meta.artist,
            "title": meta.title,
            "album": meta.album,
            "url": meta.url,
            "player": meta.player,
            "mpris_name": meta.mpris_name,
            "duration": meta.duration,
        },
    }


def _player_action(name: str, fn, req: PlayerControlRequest) -> dict[str, Any]:
    ok = fn((req.player or ""))
    if not ok:
        raise HTTPException(status_code=409,
                            detail=f"No player could handle '{name}'")
    return {"status": "ok", "action": name, "player": req.player or ""}


@app.post("/api/players/play-pause")
def player_play_pause(req: PlayerControlRequest) -> dict[str, Any]:
    """Toggle play/pause on the (targeted) player."""
    from . import playerctl
    return _player_action("play-pause", playerctl.play_pause, req)


@app.post("/api/players/pause")
def player_pause(req: PlayerControlRequest) -> dict[str, Any]:
    """Pause the (targeted) player (never resumes)."""
    from . import playerctl
    return _player_action("pause", playerctl.pause, req)


@app.post("/api/players/next")
def player_next(req: PlayerControlRequest) -> dict[str, Any]:
    """Skip to the next track."""
    from . import playerctl
    return _player_action("next", playerctl.next_track, req)


@app.post("/api/players/previous")
def player_previous(req: PlayerControlRequest) -> dict[str, Any]:
    """Skip to the previous track."""
    from . import playerctl
    return _player_action("previous", playerctl.previous_track, req)


@app.post("/api/players/seek")
def player_seek(req: SeekRequest) -> dict[str, Any]:
    """Seek the (targeted) player by a relative offset in seconds."""
    from . import playerctl

    if not playerctl.seek(req.offset_s, req.player or ""):
        raise HTTPException(status_code=409,
                            detail="No player could handle 'seek'")
    return {"status": "ok", "action": "seek", "offset_s": req.offset_s,
            "player": req.player or ""}


@app.get("/api/players/av")
def get_av_mode() -> dict[str, Any]:
    """Read the active Audio (Song) vs Video mode on YouTube Music over CDP."""
    from . import player_open

    mode = player_open.cdp_get_av()
    if mode not in ("audio", "video"):
        return {"mode": None, "has_counterpart": False, "detail": mode}
    return {"mode": mode, "has_counterpart": True}


@app.post("/api/players/av")
def set_av_mode(req: AvTogglePayload) -> dict[str, Any]:
    """Set (or blind-toggle) Audio (Song) vs Video mode on YouTube Music over CDP."""
    from . import player_open

    if req.mode not in (None, "audio", "video"):
        raise HTTPException(status_code=422, detail="mode must be 'audio', 'video', or omitted")
    result = player_open.cdp_toggle_av(req.mode)
    if result == "no_av_toggle":
        raise HTTPException(status_code=409,
                            detail="This track has no audio/video counterpart to toggle")
    if result == "unsupported":
        raise HTTPException(status_code=503, detail="Could not reach the kiosk player over CDP")
    return {"status": "ok", "mode": result}


@app.get("/api/players/queue")
def get_browser_player_queue() -> dict[str, Any]:
    """Inspect YouTube Music's active in-browser player queue over CDP."""
    from . import player_open
    return player_open.cdp_get_queue_state()


@app.post("/api/players/queue")
def enqueue_browser_player_video(req: QueueItemRequest) -> dict[str, Any]:
    """Enqueue a video ID into YouTube Music's active web player queue via CDP."""
    from . import player_open

    if req.position == "next":
        ok = player_open.cdp_queue_next_video(req.video_id)
    else:
        ok = player_open.cdp_queue_add_video(req.video_id)

    if not ok:
        raise HTTPException(status_code=503, detail="Failed to enqueue video ID via CDP")
    return {"status": "ok", "video_id": req.video_id, "position": req.position or "next"}


# -- library ingestion (folder scan, audio cut) ---------------------------
#
# Folder scanning needs ffmpeg + songrec + the analysis stack, and audio cut
# needs ffmpeg, none of which belong in the slim library container.


@app.post("/api/scan/folder")
def scan_folder(req: FolderScanRequest, background: BackgroundTasks) -> dict[str, Any]:
    """Scan a music folder: tags, fingerprint, classify, source, and ingest.

    A dry run returns the enrichment preview synchronously. A real ingest can
    run long over a big library, so it is dispatched to the background and the
    caller polls the library API for the new tracks.
    """
    from . import folder_scan

    root = Path(req.dir).expanduser()
    if not root.is_dir():
        raise HTTPException(status_code=400, detail=f"Directory not found: {root}")

    if req.dry_run:
        stats = folder_scan.scan_and_ingest_folder(
            root,
            use_fingerprint=req.use_fingerprint,
            classify_audio=req.classify_audio,
            resolve_streaming=req.resolve_streaming,
            dry_run=True,
            limit=req.limit,
        )
        return {"status": "preview", **stats}

    job_id = jobs.create_job()
    background.add_task(
        jobs.run_job,
        job_id,
        folder_scan.scan_and_ingest_folder,
        root,
        use_fingerprint=req.use_fingerprint,
        classify_audio=req.classify_audio,
        resolve_streaming=req.resolve_streaming,
        dry_run=False,
        limit=req.limit,
    )
    return {"status": "accepted", "dir": str(root), "job_id": job_id}


@app.post("/api/audio/cut")
def audio_cut(req: AudioCutRequest) -> dict[str, Any]:
    """Cut a slice out of an audio file with ffmpeg. Returns the output path."""
    import subprocess
    import tempfile

    src = Path(req.file_path).expanduser()
    if not src.is_file():
        raise HTTPException(status_code=400, detail=f"File not found: {src}")
    if req.duration_s <= 0:
        raise HTTPException(status_code=400, detail="duration_s must be positive")
    if not shutil.which("ffmpeg"):
        raise HTTPException(status_code=503, detail="ffmpeg is not installed")

    if req.output_path:
        out = Path(req.output_path).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
    else:
        fd, tmp = tempfile.mkstemp(suffix=src.suffix or ".wav", prefix="karaoke-cut-")
        os.close(fd)
        out = Path(tmp)

    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(src), "-ss", f"{req.start_s:.3f}", "-t", f"{req.duration_s:.3f}",
        "-ac", "2", "-ar", "44100", str(out),
    ]
    try:
        subprocess.run(cmd, capture_output=True, check=True,
                       timeout=max(120.0, req.duration_s * 4))
    except subprocess.CalledProcessError as exc:
        raise HTTPException(status_code=500,
                            detail=f"ffmpeg failed: {exc.stderr.decode(errors='ignore')[:200]}")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Cut failed: {exc}")

    if not out.is_file() or out.stat().st_size == 0:
        raise HTTPException(status_code=500, detail="Cut produced no output")

    return {
        "status": "ok",
        "output_path": str(out),
        "start_s": req.start_s,
        "duration_s": req.duration_s,
        "bytes": out.stat().st_size,
    }


# Celery worker status and scaling
@app.get("/api/workers/status", response_model=WorkerStatus)
def get_workers_status() -> WorkerStatus:
    """Celery worker, queue and Flower dashboard status.

    Allows monitoring the post-processing pipeline without screen-scraping the TUI.
    """
    from . import postprocess_status as ps

    status = ps.get_status()
    return WorkerStatus(
        orchestrator=status.orchestrator,
        available=status.available,
        dashboard_url=status.dashboard_url,
        workers_active=status.workers_active,
        queue_depth=status.queue_depth,
        queue_details=QueueDetails(
            name=status.queue_details.name,
            messages=status.queue_details.messages,
            messages_ready=status.queue_details.messages_ready,
            messages_unacknowledged=status.queue_details.messages_unacknowledged,
            consumers=status.queue_details.consumers
        ),
        worker_details=[
            WorkerUnitDetails(unit=w.unit, active=w.active, running=w.running)
            for w in status.worker_details
        ],
        reason=status.reason,
    )


@app.post("/api/workers/scale")
def scale_workers(req: ScaleRequest) -> dict[str, Any]:
    """Scales the Celery worker pool (starts/stops `karaoke-celery-worker.service`)."""
    from . import postprocess_status as ps

    if req.target == 0:
        ok = ps.stop_worker()
        log.info("control: scaled Celery worker down (stopped)")
    else:
        ok = ps.start_worker()
        log.info("control: scaled Celery worker up (started)")
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to scale worker")
    return {"status": "ok", "target": req.target}


@app.get("/api/logs/errors")
def get_error_logs(lines: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    """Get the latest error log entries from karaoke.log."""
    log_file = Path.home() / ".local/share/karaoke/logs/karaoke.log"
    if not log_file.is_file():
        return {"status": "ok", "logs": []}

    try:
        with log_file.open("r", encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
        errs = [l.rstrip() for l in all_lines if "ERROR" in l or "CRITICAL" in l or "Traceback" in l or "Exception" in l]
        return {"status": "ok", "count": len(errs), "logs": errs[-lines:]}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to read logs: {exc}")


@app.get("/api/admin/clients")
def get_admin_clients() -> dict[str, Any]:
    """Connected clients: Web TUI (textual-serve) tabs and active playback sessions.

    Mirrors admin_tui.py's own _webui_clients/_playback_clients: the web TUI has
    no HTTP status endpoint of its own, so established connections to its port
    are counted via `ss` (best-effort, never fatal when `ss` is missing or the
    server is down). Playback sessions reuse the same /api/play/sessions data
    the TUI itself calls through ApiClient.list_play_sessions().
    """
    import subprocess as _subprocess

    webui_port = int(os.environ.get("KARAOKE_WEBTUI_PORT", "8001"))
    web: list[dict[str, Any]] = []
    try:
        out = _subprocess.run(
            ["ss", "-Htn", "state", "established", f"( sport = :{webui_port} )"],
            capture_output=True, text=True, timeout=2,
        ).stdout
        for i, line in enumerate((out or "").splitlines(), start=1):
            parts = line.split()
            peer = parts[-1] if parts else "?"
            web.append({"kind": "web-ui", "client": f"tab {i}", "detail": peer, "status": "connected"})
    except Exception:
        pass

    play: list[dict[str, Any]] = []
    try:
        for s in list_play_sessions().get("sessions", []):
            title = s.get("title") or s.get("url") or s.get("session_id", "?")
            play.append({
                "kind": "playback",
                "client": str(s.get("session_id", "?"))[:16],
                "detail": str(title)[:40],
                "status": s.get("status", ""),
            })
    except Exception:
        pass

    return {"status": "ok", "webui_port": webui_port, "clients": web + play,
            "webui_count": len(web), "playback_count": len(play)}


# -- stage / tv prompter view --------------------------------------------


@app.get("/stage", response_class=HTMLResponse)
@app.get("/mood", response_class=HTMLResponse)
def stage_mood():
    from karaoke.stage_view import render_mood_html
    return render_mood_html()


@app.get("/api/audio/frame")
async def ctrl_audio_frame() -> dict:
    """Latest desktop-monitor FFT + oscilloscope frame."""
    from . import audio_analyser
    return audio_analyser.get_analyser().snapshot(auto_start=True)


@app.websocket("/ws/audio-analyser")
async def ctrl_ws_audio_analyser(websocket: WebSocket) -> None:
    """Stream live desktop-monitor audio analysis frames at ~30 fps."""
    from . import audio_analyser
    await websocket.accept()
    analyser = audio_analyser.get_analyser()
    analyser.ensure_running()
    try:
        while True:
            await websocket.send_json(analyser.snapshot(auto_start=True))
            await asyncio.sleep(1.0 / 30.0)
    except (WebSocketDisconnect, Exception):
        return

@app.get("/tv", response_class=HTMLResponse)
def stage_page() -> HTMLResponse:
    """Dedicated full-screen stage view for TV/prompter displays."""
    from . import stage_view
    return HTMLResponse(stage_view.render_stage_html())

@app.get("/coverart", response_class=HTMLResponse)
def coverart_page() -> HTMLResponse:
    from . import stage_view
    return HTMLResponse(stage_view.render_coverart_html())

@app.get("/dancers", response_class=HTMLResponse)
def dancers_page() -> HTMLResponse:
    from . import stage_view
    return HTMLResponse(stage_view.render_dancers_html())


class CaptionsConfigRequest(BaseModel):
    model: Optional[str] = None
    language: Optional[str] = None
    api_key: Optional[str] = None


@app.get("/captions", response_class=HTMLResponse)
def captions_page() -> HTMLResponse:
    """Live Dutch auto-captions display page."""
    from . import live_caption
    return HTMLResponse(live_caption.render_captions_html())


@app.get("/api/captions/stream")
async def captions_stream():
    """Real-time SSE stream of live transcribed auto-captions."""
    from . import live_caption
    from fastapi.responses import StreamingResponse
    return StreamingResponse(
        live_caption.caption_event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/captions/config")
def get_captions_config():
    """Get current caption model, language, and API key configuration."""
    from . import live_caption
    return live_caption.get_caption_config()


@app.post("/api/captions/config")
def update_captions_config(cfg: CaptionsConfigRequest):
    """Update current caption model, language, or API key configuration."""
    from . import live_caption
    return live_caption.set_caption_config(model=cfg.model, language=cfg.language, api_key=cfg.api_key)



@app.get("/api/art")
def get_art(url: str):
    from fastapi.responses import FileResponse, Response
    from urllib.parse import urlparse, unquote
    import os, hashlib, requests
    from . import coverart
    
    if not url:
        return {"error": "no url"}
        
    if url.startswith("file://") or (os.path.isabs(url) and os.path.exists(url)):
        path = unquote(urlparse(url).path) if url.startswith("file://") else url
        if os.path.exists(path):
            return FileResponse(path)
        return {"error": "not found"}

    if url.startswith("http://") or url.startswith("https://"):
        cache_dir = coverart.art_cache_dir()
        h = hashlib.sha256(url.encode()).hexdigest()[:16]
        cached_file = cache_dir / f"spotify_{h}.jpg"
        if cached_file.is_file():
            try:
                data = cached_file.read_bytes()
                return Response(data, headers={"Cache-Control": "public, max-age=86400"},
                                media_type="image/jpeg" if data.startswith(b"\xff\xd8") else "image/png")
            except OSError:
                pass
        try:
            r = requests.get(url, timeout=3.5)
            if r.status_code == 200 and r.content:
                cached_file.write_bytes(r.content)
                return Response(r.content, headers={"Cache-Control": "public, max-age=86400"},
                                media_type="image/jpeg" if r.content.startswith(b"\xff\xd8") else "image/png")
        except Exception:
            pass
    
    return {"error": "not found"}


@app.get("/api/dance-library")
def get_dance_library():
    import os
    from fastapi.responses import FileResponse
    path = os.path.join(os.path.dirname(__file__), "dance-library.json")
    if os.path.exists(path):
        return FileResponse(path, media_type="application/json")
    return {"error": "not found"}


@app.get("/api/mood-pixels")
def get_mood_pixels(mood: str = "neutral", energy: float = 0.5, bpm: float = 120.0):
    from karaoke import moodart
    class DummyAnalysis:
        def __init__(self, energy, bpm):
            self.energy = energy
            self.bpm = bpm
            self.brightness = energy
            self.resolved_key = None
            self.detected_key = None
    
    analysis = DummyAnalysis(energy, bpm)
    pixels = moodart.generate(analysis, mood, 32, 32)
    return {"pixels": pixels}


FEELING_FALLBACKS: dict[str, str] = {
    "frustrated": "angry",
    "intense": "angry",
    "dramatic": "angry",
    "tense": "angry",
    "defiant": "angry",
    "aggressive": "angry",
    "cheerful": "happy",
    "energetic": "happy",
    "festive": "happy",
    "uplifting": "happy",
    "romantic": "tender",
    "dreamy": "tender",
    "calm": "tender",
    "hopeful": "tender",
    "melancholic": "sad",
    "blue": "sad",
    "bluesy": "blue",
    "wistful": "sad",
    "longing": "tender",
    "ironic": "cynical",
    "bittersweet": "sad",
}


@app.get("/api/mood-art")
def get_mood_art(mood: str = "neutral", energy: float = 0.5, bpm: float = 120.0):
    import io, random, os
    from fastapi.responses import StreamingResponse, FileResponse, Response
    from PIL import Image
    from karaoke import moodframe
    
    # 50% chance to use our custom AI generated pixel art library
    use_custom = random.choice([True, False])
    if use_custom:
        base_dir = os.path.join(os.path.dirname(__file__), "static", "images", "moods")
        mood_clean = (mood or "neutral").lower().strip()
        mood_dir = os.path.join(base_dir, mood_clean)
        if not os.path.isdir(mood_dir):
            fallback_mood = FEELING_FALLBACKS.get(mood_clean)
            if fallback_mood:
                mood_dir = os.path.join(base_dir, fallback_mood)
        if os.path.isdir(mood_dir):
            files = [f for f in os.listdir(mood_dir) if f.endswith(".png")]
            if files:
                chosen = random.choice(files)
                return FileResponse(os.path.join(mood_dir, chosen))
                
    class DummyAnalysis:
        def __init__(self, energy, bpm):
            self.energy = energy
            self.bpm = bpm
            self.brightness = energy
            self.resolved_key = None
            self.detected_key = None

    analysis = DummyAnalysis(energy, bpm)
    
    # Get pixels from the Python TUI logic (random cover or generated gradient)
    pixels, source = moodframe.image_for(mood, analysis, cols=64, rows=64)
    
    # Fallback if no pixels returned
    if not pixels:
        img = Image.new("RGB", (64, 64), color="black")
    else:
        rows = len(pixels)
        cols = len(pixels[0])
        img = Image.new("RGB", (cols, rows))
        put_data = []
        for r in range(rows):
            for c in range(cols):
                put_data.append(pixels[r][c])
        img.putdata(put_data)
        
    img_io = io.BytesIO()
    img.save(img_io, "PNG")
    return Response(content=img_io.getvalue(), media_type="image/png")


@app.get("/api/mood-feeling-image")
def get_mood_feeling_image(mood: str = "neutral"):
    """Return the generated pixel-art feeling image for the given mood."""
    import os, random
    from fastapi.responses import FileResponse
    base_dir = os.path.join(os.path.dirname(__file__), "static", "images", "moods")
    mood_clean = (mood or "neutral").lower().strip()
    mood_dir = os.path.join(base_dir, mood_clean)
    if os.path.isdir(mood_dir):
        files = [f for f in os.listdir(mood_dir) if f.endswith(".png")]
        if files:
            return FileResponse(os.path.join(mood_dir, random.choice(files)))
    parent = FEELING_FALLBACKS.get(mood_clean)
    if parent:
        parent_dir = os.path.join(base_dir, parent)
        if os.path.isdir(parent_dir):
            files = [f for f in os.listdir(parent_dir) if f.endswith(".png")]
            if files:
                return FileResponse(os.path.join(parent_dir, random.choice(files)))
    fallback = os.path.join(base_dir, "neutral", "1.png")
    if os.path.isfile(fallback):
        return FileResponse(fallback)
    return {"error": "feeling image not found"}


def _resolve_track_features(mood: str, energy: Optional[float] = None,
                            bpm: Optional[float] = None, key: Optional[str] = None,
                            genre: Optional[str] = None,
                            title: Optional[str] = None, artist: Optional[str] = None,
                            form: str = "static", seed: int = 0):
    """Build the analysis AND its PNG-cache key from measured features.

    The *currently playing* track's measured features come from the MCP
    ``get_now_playing`` payload; any query argument overrides the matching
    field. Returns ``(DummyAnalysis, cache_key, track_id)`` so callers can do an
    exact per-track still lookup without re-rendering.

    ``energy`` and ``bpm`` default to *None* so that omitting them resolves
    to the live track's measured values instead of the route's previous
    ad-hoc defaults (0.5 / 120.0), which would have hidden the song's shape.
    """
    import urllib.request as _urlreq

    mood = mood or "neutral"
    match = {}
    payload = {}
    try:
        with _urlreq.urlopen(_NOW_PLAYING_URL, timeout=3) as r:
            payload = json.load(r)
        match = payload.get("library_match") or {}
    except Exception:
        pass  # MCP offline -> query parameters govern the render

    def pick(override, current):
        return override if override is not None else current

    track_id = payload.get("track_id") if isinstance(payload, dict) else None

    # Fallback: if MCP did not populate library_match, check Postgres directly
    # in case analysis/genre landed since the MCP cache or only partial rows exist.
    if not match and track_id is not None:
        try:
            with localcache.connect() as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT a.detected_key, a.bpm, a.energy, g.genre "
                    "FROM tracks t "
                    "LEFT JOIN track_analysis a ON a.track_id = t.track_id "
                    "LEFT JOIN track_genre g ON g.track_id = t.track_id "
                    "WHERE t.track_id = %s",
                    (track_id,),
                )
                row = cur.fetchone()
                if row is not None:
                    row_dict = dict(row)
                    if any(row_dict.get(k) is not None for k in ("detected_key", "bpm", "energy", "genre")):
                        match = {
                            "key": row_dict.get("detected_key"),
                            "bpm": float(row_dict["bpm"]) if row_dict.get("bpm") is not None else None,
                            "energy": float(row_dict["energy"]) if row_dict.get("energy") is not None else None,
                            "genre": row_dict.get("genre") or "",
                        }
        except Exception:
            pass

    has_measured = bool(match) or any(
        x is not None for x in (energy, bpm, key, genre)
    )

    # Resolve each field: query arg wins, else the live track's measurement.
    # energy/bpm default to None so omission resolves to the live track's shape.
    raw_match_energy = match.get("energy")
    raw_match_bpm = match.get("bpm")
    res_energy = float(energy) if energy is not None else float(raw_match_energy if raw_match_energy is not None else 0.5)
    res_bpm = float(bpm) if bpm is not None else float(raw_match_bpm if raw_match_bpm is not None else 120.0)
    resolved_key = key if key is not None else (match.get("key") or "G# minor")
    res_title = pick(title, (payload.get("title") or "").strip())
    res_artist = pick(artist, (payload.get("artist") or "").strip())
    res_genre = pick(genre, (match.get("genre") if match else "") or ("trip hop" if has_measured else ""))
    res_form = pick(form, match.get("form") or "static")

    analysis = mood_still.DummyAnalysis(
        energy=res_energy,
        bpm=res_bpm,
        brightness=res_energy,
        resolved_key=resolved_key,
        detected_key=resolved_key if has_measured else "",
        genre=res_genre,
        form=res_form or "static",
        title=res_title or "",
        artist=res_artist or "",
        has_measured_metadata=has_measured,
    )
    cache_key = (
        mood, res_energy, res_bpm, resolved_key,
        res_genre, res_title or "", res_artist or "",
        res_form or "static", int(seed), has_measured,
    )
    return analysis, cache_key, track_id


def _resolve_timeline_state(elapsed: Optional[float], track_id: Optional[int],
                            bpm: float = 120.0) -> tuple[str, float, str, str, str]:
    """Resolve the v2-timeline state for the currently playing track.

    Given the current playback position (``elapsed`` seconds) this returns
    (1) the *current highlighted word* from the lyrics v2 timeline,
    (2) the active-line progress (0..1) used as the ``phase`` input,
    (3) the *current mood* tag from the mood v2 timeline (``track_moods``),
    and (4) the *current chord* (name + Roman numeral) from the chords v2
    timeline (``track_chords``).

    When ``elapsed`` is omitted, returns the default snapshot phase (0.37) so
    static requests render an active ring composition instead of collapsing to 0.
    When ``elapsed`` is provided for a track without a lyrics timeline, phase
    advances deterministically with the beat period (``bpm``).
    """
    highlighted_word = ""
    phase = 0.37
    current_mood = ""
    chord_name = ""
    current_roman = ""

    if elapsed is None:
        return highlighted_word, phase, current_mood, chord_name, current_roman

    # Default beat-driven phase when elapsed is provided, overridden if lyrics timeline exists
    phase = (0.37 + (float(elapsed) * (float(bpm or 120.0) / 60.0) * 0.25)) % 1.0

    if track_id is None:
        return highlighted_word, phase, current_mood, chord_name, current_roman

    try:
        # Lyrics timeline is served from the local cache.
        with localcache.connect() as conn:
            lyrics = localcache.get_lyrics_by_track_id(track_id, conn)
            if lyrics is not None:
                tl = timeline_from_lyrics(lyrics)
                if tl is not None:
                    word_idx = tl.word_index(elapsed)
                    if 0 <= word_idx < len(tl.lines):
                        highlighted_word = tl.lines[word_idx][1]
                    phase = float(tl.active_fraction(elapsed))

        # Mood + chord v2 timelines live in PostgreSQL.
        pool = localcache.get_pool()
        conn = pool.getconn()
        try:
            stored_mood = mood_timeline.load(track_id, conn)
            if stored_mood is not None:
                seg = mood_timeline.at(stored_mood, elapsed)
                if seg is not None:
                    current_mood = str(seg.get("mood") or "")

            stored_chord = chord_timeline.load(track_id, conn)
            if stored_chord is not None:
                seg = chord_timeline.at(stored_chord, elapsed)
                if seg is not None:
                    chord_name = str(seg.get("chord") or "")
                    chord_roman = str(seg.get("chord_roman") or "")
                    if not chord_name:
                        chord_name = chord_roman
                    current_roman = chord_roman
        finally:
            pool.putconn(conn)
    except Exception:
        log.debug("v2-timeline resolution failed for track %s at %.2f",
                  track_id, elapsed, exc_info=True)

    return highlighted_word, phase, current_mood, chord_name, current_roman


@app.get("/api/mood-still")
def get_mood_still(mood: str = "neutral", energy: Optional[float] = None,
                   bpm: Optional[float] = None, key: Optional[str] = None,
                   genre: Optional[str] = None,
                   title: Optional[str] = None, artist: Optional[str] = None,
                   form: str = "static", seed: int = 0,
                   elapsed: Optional[float] = None):
    """Render the generative mood still for a track's measured features.

    Parameters resolve to the *currently playing* track's measured features
    (``energy``, ``bpm``, ``key``, ``genre``, ``title``, ``artist``) via the
    MCP ``get_now_playing`` payload, unless the caller overrides a single value
    through a query argument. If ``elapsed`` is supplied the route also resolves
    the current highlighted word and current mood from the stored v2 timelines
    (lyrics + ``track_moods``) so the same track renders a different still as it
    progresses; the timeline state is folded into the PNG-cache key so the same
    song yields a fresh image at each position.
    """
    from collections import OrderedDict
    from io import BytesIO
    from fastapi.responses import StreamingResponse, Response
    from karaoke import mood_still

    # Resolve the track's measured features. Query arguments override the
    # currently playing song, so callers can still test ad-hoc shapes.
    analysis, cache_key, track_id = _resolve_track_features(mood, energy, bpm, key,
                                                            genre, title, artist, form,
                                                            seed)

    # Quantize elapsed to 0.1s for deterministic caching and rendering
    q_elapsed = round(float(elapsed), 1) if elapsed is not None else None

    # Resolve the v2-timeline state (current highlighted word + active phase +
    # current mood + current chord) so the same track renders a different still
    # as it progresses. The chord drives the hue; mood shifts it further.
    highlighted_word, phase, current_mood, chord_name, chord_roman = _resolve_timeline_state(
        q_elapsed, track_id, bpm=analysis.bpm
    )
    analysis.highlighted_word = highlighted_word
    analysis.phase = round(phase, 4)
    analysis.current_mood = current_mood
    # chord_roman (Roman numeral, e.g. "bII", "i", "IV") drives the hue offset;
    # chord_name (e.g. "F", "Gm6", "Em") drives the quality -> saturation/value.
    analysis.chord_roman = chord_roman
    analysis.chord = {"chord": chord_name} if chord_name else {}
    # Fold the timeline state into the PNG-cache key so the same song yields a
    # fresh still whenever its lyrics / mood / chord timeline position changes.
    cache_key = cache_key + (q_elapsed, highlighted_word, current_mood, chord_name, chord_roman, analysis.phase)

    _png_cache = getattr(get_mood_still, "_png_cache", None)
    if not isinstance(_png_cache, OrderedDict):
        _png_cache = OrderedDict(_png_cache or {})
        get_mood_still._png_cache = _png_cache
    cached = _png_cache.get(cache_key)
    if cached is not None:
        _png_cache.move_to_end(cache_key)
        return Response(content=cached, media_type="image/png")
    pixels = mood_still.render(analysis, mood or "neutral", int(seed), elapsed=q_elapsed)
    img_io = BytesIO()
    pixels.save(img_io, "PNG", optimize=False)
    data = img_io.getvalue()
    _png_cache[cache_key] = data
    while len(_png_cache) > 32:
        _png_cache.popitem(last=False)
    return Response(content=data, media_type="image/png")

@app.get("/api/mood-cover-image")
def get_mood_cover_image(mood: str = "neutral", art_url: Optional[str] = None, library: bool = True):
    """Return the active song album cover, or a mood-matched cached cover from the library.

    library=0 keeps to the active song: when its art cannot be read this is a 404, never a library cover.
    """
    import os, random
    from fastapi.responses import FileResponse, RedirectResponse
    from urllib.parse import urlparse, unquote
    from fastapi.responses import Response
    from karaoke import moodframe

    def _read_now(path: str):
        # The player's art lives in a short-lived Chrome temp file that can be
        # deleted between an exists() check and FileResponse opening it (which
        # then raised mid-response: a 500 and a broken stage). Read the bytes
        # immediately; None means gone, so fall through to the mood pool.
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            return None
        return Response(data, headers={"Cache-Control": "no-store"},
                        media_type="image/png" if data.startswith(b"\x89PNG") else
                        "image/jpeg" if data.startswith(b"\xff\xd8") else
                        "image/webp" if data[:4] == b"RIFF" else "application/octet-stream")

    if art_url:
        if art_url.startswith("file://") or (os.path.isabs(art_url) and os.path.exists(art_url)):
            local = unquote(urlparse(art_url).path) if art_url.startswith("file://") else art_url
            resp = _read_now(local)
            if resp is not None:
                return resp
        elif art_url.startswith("http://") or art_url.startswith("https://"):
            import hashlib, requests
            from . import coverart
            cache_dir = coverart.art_cache_dir()
            h = hashlib.sha256(art_url.encode()).hexdigest()[:16]
            local_cache = cache_dir / f"spotify_{h}.jpg"
            if local_cache.is_file():
                resp = _read_now(str(local_cache))
                if resp is not None:
                    return resp
            try:
                r = requests.get(art_url, timeout=3.5)
                if r.status_code == 200 and r.content:
                    local_cache.write_bytes(r.content)
                    return Response(r.content, headers={"Cache-Control": "public, max-age=86400"},
                                    media_type="image/jpeg" if r.content.startswith(b"\xff\xd8") else "image/png")
            except Exception:
                pass

    if not library:
        raise HTTPException(status_code=404, detail="No current artwork")
    pool = moodframe.art_pool()
    if pool:
        try:
            scored = moodframe.score_pool(pool, mood or "neutral", limit=12)
            winner = moodframe.choose(scored)
            if winner:
                return FileResponse(str(winner[1]))
            return FileResponse(str(random.choice(pool)))
        except Exception:
            return FileResponse(str(random.choice(pool)))

    base_dir = os.path.join(os.path.dirname(__file__), "static", "images", "moods")
    fallback = os.path.join(base_dir, "neutral", "1.png")
    if os.path.isfile(fallback):
        return FileResponse(fallback)

    # Procedural generation fallback so there is ALWAYS a base image for the mood mosaic:
    try:
        from PIL import Image
        import io
        from karaoke import moodart
        class DummyGen:
            energy = 0.5
            bpm = 120.0
            brightness = 0.5
            resolved_key = None
            detected_key = None
        pixels = moodart.generate(DummyGen(), mood or "neutral", 64, 64)
        img = Image.new("RGB", (64, 64))
        img.putdata([pixels[r][c] for r in range(64) for c in range(64)])
        bio = io.BytesIO()
        img.save(bio, "PNG")
        return Response(content=bio.getvalue(), media_type="image/png")
    except Exception:
        pass
    return {"error": "no cover available"}


@app.get("/api/stage/stream")
async def stage_stream() -> StreamingResponse:
    """Real-time SSE stream of live playback, lyrics, rhythm, and queue for stage view."""
    from . import stage_view

    return StreamingResponse(
        stage_view.stage_event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/stage/state")
def stage_state() -> dict[str, Any]:
    """Single-snapshot REST endpoint for current stage state."""
    from . import stage_view

    return stage_view.get_stage_state()


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    """Poll status for a background job returned by an `accepted`-status endpoint."""
    job = jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


class EnqueueRequest(BaseModel):
    artist: str
    title: str
    url: Optional[str] = None


class QueueReorderRequest(BaseModel):
    from_index: int
    to_index: int


def _queue_rows() -> tuple[str, str, int, List[Dict[str, Any]]]:
    from . import localcache

    saved = localcache.load_active_queue()
    if not saved:
        return "", "", 0, []
    return (
        saved.get("playlist_id", ""),
        saved.get("name", ""),
        saved.get("current_index", 0),
        list(saved.get("rows", [])),
    )


def _queue_item_view(row: Dict[str, Any], index: int) -> dict[str, Any]:
    return {
        "index": index,
        "artist": row.get("artist", ""),
        "title": row.get("title", ""),
        "url": row.get("url") or None,
        "key": row.get("key") or None,
        "note": row.get("genre") or None,
    }


@app.get("/api/queue")
def get_queue() -> dict[str, Any]:
    """The mutable play queue, shared with the TUI via the active_queue_state table."""
    _, _, _, rows = _queue_rows()
    items = [_queue_item_view(row, i) for i, row in enumerate(rows)]
    return {"items": items, "count": len(items)}


@app.post("/api/queue")
def enqueue_track(req: EnqueueRequest) -> dict[str, Any]:
    """Append a track to the end of the active queue."""
    from . import localcache

    playlist_id, name, current_index, rows = _queue_rows()
    rows.append({"artist": req.artist, "title": req.title, "url": req.url or ""})
    localcache.save_active_queue(playlist_id, name, rows, current_index)
    return _queue_item_view(rows[-1], len(rows) - 1)


@app.delete("/api/queue/{index}")
def remove_from_queue(index: int) -> dict[str, Any]:
    """Remove one item from the active queue by its position."""
    from . import localcache

    playlist_id, name, current_index, rows = _queue_rows()
    if index < 0 or index >= len(rows):
        raise HTTPException(status_code=404, detail="Queue index out of range")
    rows.pop(index)
    if current_index > index:
        current_index -= 1
    localcache.save_active_queue(playlist_id, name, rows, current_index)
    return {"status": "removed", "index": index}


@app.patch("/api/queue/reorder")
def reorder_queue(req: QueueReorderRequest) -> dict[str, Any]:
    """Move one queued item from one position to another."""
    from . import localcache

    playlist_id, name, current_index, rows = _queue_rows()
    if not (0 <= req.from_index < len(rows)) or not (0 <= req.to_index < len(rows)):
        raise HTTPException(status_code=404, detail="Queue index out of range")
    item = rows.pop(req.from_index)
    rows.insert(req.to_index, item)
    localcache.save_active_queue(playlist_id, name, rows, current_index)
    return {"items": [_queue_item_view(row, i) for i, row in enumerate(rows)], "count": len(rows)}


def main() -> None:
    """Entrypoint for the host-side control API.

    Binds loopback only by default, since this endpoint spawns local processes.
    """
    import uvicorn

    uvicorn.run(
        "karaoke.ctrl_api:app",
        host=os.environ.get("KARAOKE_CTRL_HOST", "127.0.0.1"),
        port=int(os.environ.get("KARAOKE_CTRL_PORT", "8765")),
        reload=bool(os.environ.get("KARAOKE_CTRL_RELOAD")),
    )


if __name__ == "__main__":
    main()
