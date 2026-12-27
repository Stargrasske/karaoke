"""FastAPI Backend-for-Frontend (BFF) aggregator for the Karaoke Webapp.

Combines:
- Host-side stage/prompter state, live lyrics & mood visualizer (:8765)
- Similarity graph & MCP tools (:8888)
- OpenSearch artist cache & Wikidata persistent ID relations (NodePort 30920 on the active cluster)
- Local Ollama AI DJ chat with live UI actions (:11434)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import time
import urllib.parse
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from opensearchpy import OpenSearch, NotFoundError
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

_log = logging.getLogger("karaoke.dashboard_api")
logging.basicConfig(level=logging.INFO)

CTRL_API_URL = os.environ.get("KARAOKE_CTRL_API_URL", "http://127.0.0.1:8765")
MCP_API_URL = os.environ.get("KARAOKE_MCP_API_URL", "http://127.0.0.1:8888")
LIB_API_URL = os.environ.get("KARAOKE_LIB_API_URL", "http://127.0.0.1:8000")
OPENSEARCH_URL = os.environ.get("OPENSEARCH_URL", "http://os.active.karaoke.internal:30920")


def _os_auth():
    from .osclient import auth
    return auth()


OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.environ.get("KARAOKE_DJ_MODEL", "qwen2.5:3b")
_CURRENT_DJ_MODEL = OLLAMA_MODEL

USER_AGENT = "KaraokeDashboard/1.0 (contact: admin@karaoke.local)"
COMMONS_THUMB_URL = "https://commons.wikimedia.org/wiki/Special:FilePath/{filename}?width=400"

app = FastAPI(title="Karaoke Unified Dashboard API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# OpenSearch client
os_client = OpenSearch([OPENSEARCH_URL], timeout=5, max_retries=2, http_auth=_os_auth())
CACHE_INDEX = "karaoke-artist-cache"
from .artist_rag import (  # noqa: E402  (after app/client setup)
    RAG_INDEX as ARTIST_RAG_INDEX,
    FETCH as ARTIST_FETCH,
    KEEP as ARTIST_KEEP,
    W_KNN as ARTIST_W_KNN,
    embed_text,
    fused_ids,
    lexical_body,
    knn_body,
)


def ensure_cache_index():
    try:
        if not os_client.indices.exists(index=CACHE_INDEX):
            os_client.indices.create(
                index=CACHE_INDEX,
                body={
                    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                    "mappings": {
                        "properties": {
                            "qid": {"type": "keyword"},
                            "name": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                            "mbid": {"type": "keyword"},
                            "updated_at": {"type": "date"},
                        }
                    },
                },
            )
            _log.info("Created OpenSearch cache index %s", CACHE_INDEX)
    except Exception as e:
        _log.warning("Could not ensure OpenSearch cache index: %s", e)


ensure_cache_index()


def _format_image_url(image_name: Optional[str]) -> Optional[str]:
    if not image_name:
        return None
    if image_name.startswith("http://") or image_name.startswith("https://"):
        return image_name
    cleaned = urllib.parse.quote(image_name.strip())
    return COMMONS_THUMB_URL.format(filename=cleaned)


# ---------------------------------------------------------------------------
# Wikidata & Relations Helpers
# ---------------------------------------------------------------------------

async def fetch_wikidata_entity(qid: str) -> Optional[Dict[str, Any]]:
    """Fetch Wikidata claims for a QID via Wikidata REST/action API."""
    if not re.match(r"^Q\d+$", qid):
        return None
    url = f"https://www.wikidata.org/wiki/Special:EntityData/{qid}.json"
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
        try:
            resp = await client.get(url, headers=headers)
            if resp.status_code != 200:
                return None
            data = resp.json()
            return data.get("entities", {}).get(qid)
        except Exception as exc:
            _log.warning("Wikidata fetch failed for %s: %s", qid, exc)
            return None


async def resolve_wikidata_labels(qids: List[str]) -> Dict[str, str]:
    """Bulk resolve labels for a list of QIDs."""
    if not qids:
        return {}
    unique_qids = list(set([q for q in qids if re.match(r"^Q\d+$", q)]))[:50]
    if not unique_qids:
        return {}
    params = {
        "action": "wbgetentities",
        "ids": "|".join(unique_qids),
        "props": "labels",
        "languages": "en|nl|de|fr",
        "format": "json",
    }
    headers = {"User-Agent": USER_AGENT}
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            r = await client.get("https://www.wikidata.org/w/api.php", params=params, headers=headers)
            if r.status_code != 200:
                return {}
            entities = r.json().get("entities", {})
            out = {}
            for q, ent in entities.items():
                labels = ent.get("labels", {})
                for lang in ["en", "nl", "de", "fr"]:
                    if lang in labels:
                        out[q] = labels[lang].get("value")
                        break
            return out
        except Exception as e:
            _log.warning("Error resolving wikidata labels: %s", e)
            return {}


async def search_wikidata_qid(name: str) -> Optional[Dict[str, str]]:
    """Find the top music-artist QID for a given artist name."""
    params = {
        "action": "wbsearchentities",
        "search": name,
        "language": "en",
        "format": "json",
        "limit": 5,
    }
    headers = {"User-Agent": USER_AGENT}
    async with httpx.AsyncClient(timeout=8.0) as client:
        try:
            r = await client.get("https://www.wikidata.org/w/api.php", params=params, headers=headers)
            if r.status_code == 200:
                search_res = r.json().get("search", [])
                for item in search_res:
                    labels = [item.get("label", ""), *(item.get("aliases") or []), item.get("match", {}).get("text", "")]
                    if any(label.strip().casefold() == name.strip().casefold() for label in labels):
                        return {"qid": item["id"], "label": item.get("label", name), "description": item.get("description", "")}
        except Exception as e:
            _log.warning("Wikidata search failed for %s: %s", name, e)
    return None


async def enrich_artist_profile(artist_doc: Dict[str, Any]) -> Dict[str, Any]:
    """Inspect artist document, resolve side projects and band relations, and cache in OpenSearch."""
    name = artist_doc.get("name", "")
    qid = artist_doc.get("wikidata")

    # Check cache first
    try:
        cache_id = qid or f"name_{name.lower()}"
        cached = os_client.get(index=CACHE_INDEX, id=cache_id)
        if cached and cached.get("_source"):
            return cached["_source"]
    except NotFoundError:
        pass
    except Exception as e:
        _log.debug("Cache lookup error: %s", e)

    # If no QID, try searching Wikidata
    if not qid:
        found = await search_wikidata_qid(name)
        if found:
            qid = found["qid"]
            artist_doc["wikidata"] = qid
            if not artist_doc.get("description"):
                artist_doc["description"] = found.get("description", "")

    member_of_names = list(artist_doc.get("member_of_names") or [])
    member_names = list(artist_doc.get("member_names") or [])
    side_projects: List[Dict[str, str]] = []

    # If we have a QID, fetch entity to extract side projects (P463: member of) & members (P527)
    if qid:
        ent = await fetch_wikidata_entity(qid)
        if ent:
            if name == qid:
                labels = ent.get("labels", {})
                artist_doc["name"] = labels.get("en", next(iter(labels.values()), {})).get("value", name)
            claims = ent.get("claims", {})
            # P463 = member of (bands/projects this person joined)
            p463_qids = [c["mainsnak"]["datavalue"]["value"]["id"] for c in claims.get("P463", []) if "datavalue" in c.get("mainsnak", {})]
            # P527 = has part / members
            p527_qids = [c["mainsnak"]["datavalue"]["value"]["id"] for c in claims.get("P527", []) if "datavalue" in c.get("mainsnak", {})]

            all_related_qids = list(set(p463_qids + p527_qids))
            labels_map = await resolve_wikidata_labels(all_related_qids)
            artist_doc["member_entities"] = [{"name": labels_map[q], "wikidata": q} for q in p527_qids if q in labels_map]
            artist_doc["member_of_entities"] = [{"name": labels_map[q], "wikidata": q} for q in p463_qids if q in labels_map]

            for b_qid in p463_qids:
                b_name = labels_map.get(b_qid)
                if b_name and b_name not in member_of_names:
                    member_of_names.append(b_name)
                if b_name:
                    side_projects.append({"qid": b_qid, "name": b_name, "relation": "member_of"})

            for m_qid in p527_qids:
                m_name = labels_map.get(m_qid)
                if m_name and m_name not in member_names:
                    member_names.append(m_name)

            if not artist_doc.get("image"):
                # P18 = image
                p18 = claims.get("P18", [])
                if p18 and "datavalue" in p18[0].get("mainsnak", {}):
                    artist_doc["image"] = p18[0]["mainsnak"]["datavalue"]["value"]

    artist_doc["member_of_names"] = member_of_names
    artist_doc["member_names"] = member_names
    artist_doc["side_projects"] = side_projects
    artist_doc["image_url"] = _format_image_url(artist_doc.get("image"))
    artist_doc["cached_at"] = int(time.time())

    # Cache into OpenSearch
    try:
        cache_id = qid or f"name_{name.lower()}"
        os_client.index(index=CACHE_INDEX, id=cache_id, body=artist_doc)
    except Exception as e:
        _log.warning("Failed to store artist cache in OpenSearch: %s", e)

    return artist_doc


# ---------------------------------------------------------------------------
# API Endpoints
# ---------------------------------------------------------------------------

@app.get("/mood/embedded", response_class=HTMLResponse)
def embedded_mood():
    """Reuse the real /mood canvas renderer in a compact dashboard square."""
    from .stage_view import render_mood_html

    html = render_mood_html()
    compact_style = """<style>
      body { width: 100%; height: 100vh; background: #000; }
      #hud-top, #info-box { display: none !important; }
      #ambient-glow { width: 100%; height: 100%; }
      #stage-container, #canvas-wrap { width: 100%; height: 100%; }
      #canvas-wrap { padding: 0; border: 0; border-radius: 0; }
      #mood-canvas { width: 100%; height: 100%; max-width: none; max-height: none; border-radius: 0; }
      #canvas-mode-switch {
        top: 6px;
        left: 6px;
        right: 6px;
        max-width: calc(100% - 12px);
        display: flex;
        flex-wrap: wrap;
        justify-content: center;
        gap: 2px;
        padding: 3px;
        border-radius: 12px;
      }
      .cmode-pill {
        font-size: 9px;
        letter-spacing: 0.02em;
        padding: 3px 6px;
      }
      #chord-overlay { left: 10px; bottom: 10px; }
      #chord-name { font-size: clamp(28px, 14vw, 52px); }
      #chord-roman { font-size: 14px; }
      #chord-next { font-size: 12px; }
    </style>"""
    html = html.replace("</head>", compact_style + "</head>")
    # Embedded animation follows the song only; never request microphone access.
    html = html.replace("async function toggleMic() {", "async function toggleMic() { return;")
    start = html.index("    // Listen to live captions stream")
    end = html.index("    // Render loop running at 60 FPS", start)
    return html[:start] + html[end:]


@app.get("/api/audio/frame")
async def dashboard_audio_frame() -> dict:
    """Latest desktop-monitor FFT + oscilloscope frame for /mood/embedded."""
    from . import audio_analyser
    return audio_analyser.get_analyser().snapshot(auto_start=True)


@app.websocket("/ws/audio-analyser")
async def dashboard_ws_audio_analyser(websocket: WebSocket) -> None:
    """Stream live desktop-monitor audio analysis frames at ~30 fps to /mood/embedded."""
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


# The artwork bytes per art_url, so the card keeps its cover while the stage API is slow.
_artwork_cache: dict[str, tuple[bytes, str]] = {}
_ARTWORK_CACHE_MAX = 8
_ART_MAX_BYTES = 10 * 1024 * 1024


def _remember_artwork(art_url: str, content: bytes, media_type: str) -> None:
    _artwork_cache[art_url] = (content, media_type)
    while len(_artwork_cache) > _ARTWORK_CACHE_MAX:
        _artwork_cache.pop(next(iter(_artwork_cache)))


def _image_type(content: bytes) -> Optional[str]:
    """The image type from the bytes' signature, or None when they are not a PNG, JPEG or WebP."""
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def _read_local_art(art_url: str) -> Optional[bytes]:
    """The bytes of a player's art file on this host (a file:// URL or an absolute path), or None."""
    from urllib.parse import unquote, urlparse

    path = unquote(urlparse(art_url).path) if art_url.startswith("file://") else art_url
    try:
        if not os.path.isabs(path) or not os.path.isfile(path) or os.path.getsize(path) > _ART_MAX_BYTES:
            return None
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


async def _fetch_art(art_url: str) -> Optional[bytes]:
    """The artwork bytes for an art_url: fetched directly when it is http(s), else read from this host."""
    if art_url.startswith(("http://", "https://")):
        try:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as client:
                r = await client.get(art_url)
                r.raise_for_status()
                return r.content if len(r.content) <= _ART_MAX_BYTES else None
        except httpx.HTTPError:
            return None
    return _read_local_art(art_url)


@app.get("/api/players/artwork")
async def player_artwork():
    """Serve the playing track's artwork.

    The art_url comes from the newest stage state this process holds, which the dashboard's open stage stream keeps
    current, so the stage API is not asked here. The bytes are read from the player's file on this host, or fetched
    from an http(s) URL, and kept per art_url. Only image bytes are sent.
    """
    from fastapi.responses import Response

    state = _stage_state_fresh() or dict(_stage_state_last)
    art_url = state.get("art_url") if state else None
    if not art_url:
        raise HTTPException(status_code=404, detail="No current artwork")
    if art_url not in _artwork_cache:
        content = await _fetch_art(art_url)
        media_type = _image_type(content) if content else None
        if content is None or media_type is None:
            raise HTTPException(status_code=404, detail="Artwork unavailable")
        _remember_artwork(art_url, content, media_type)
    content, media_type = _artwork_cache[art_url]
    return Response(content, media_type=media_type, headers={"Cache-Control": "no-store"})


@app.get("/api/mood-feeling-image")
async def proxy_mood_feeling_image(mood: str = "neutral"):
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(f"{CTRL_API_URL}/api/mood-feeling-image?mood={mood}")
            return StreamingResponse(r.aiter_bytes(), media_type=r.headers.get("content-type", "image/png"))
        except Exception as e:
            raise HTTPException(status_code=502, detail=str(e))


@app.get("/api/mood-cover-image")
async def proxy_mood_cover_image(mood: str = "neutral", art_url: Optional[str] = None, library: bool = True):
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            url = f"{CTRL_API_URL}/api/mood-cover-image?mood={mood}"
            if art_url:
                url += f"&art_url={urllib.parse.quote(art_url)}"
            if not library:
                url += "&library=0"
            r = await client.get(url)
            if r.status_code >= 400:
                # Do not relay an error body as an image: the browser shows a broken cover.
                raise HTTPException(status_code=502, detail=f"cover unavailable ({r.status_code})")
            return StreamingResponse(r.aiter_bytes(), media_type=r.headers.get("content-type", "image/jpeg"))
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=502, detail=str(e))


_OS_STATUSES = ("green", "yellow", "red")


def opensearch_status_from(payload: Any) -> str:
    """The cluster status a _cluster/health payload reports, or 'unknown' if it reports none."""
    status = str((payload or {}).get("status", "")).lower() if isinstance(payload, dict) else ""
    return status if status in _OS_STATUSES else "unknown"


_probe_last: dict[str, str] = {}


def _note_state(name: str, state: str, detail: str = "") -> None:
    """Log a service's state change once, not on every 2-second health poll.

    ``state`` is green, yellow, up (healthy) or anything else (a problem, logged as a warning).
    """
    if state == _probe_last.get(name):
        return
    _probe_last[name] = state
    if state in ("green", "yellow", "up"):
        _log.info(f"health: {name} is {state}" + (f" ({detail})" if detail else ""))
    else:
        _log.warning(f"health: {name} is {state}" + (f": {detail}" if detail else ""))


def _note_opensearch_state(state: str, detail: str = "") -> None:
    _note_state("OpenSearch", state, detail)


@app.get("/api/health")
async def health_check():
    """Verify backend and upstream dependencies.

    ``opensearch_9200`` is reachability (HTTP 200 on the root URL). ``opensearch_status`` is
    the cluster's own status: green, yellow (serving, some replicas unplaced), red, or
    unreachable/unknown. A yellow cluster is still online, so the pill shows it amber.
    """
    results = {
        "status": "ok",
        "ctrl_api_8765": False,
        "mcp_api_8888": False,
        "opensearch_9200": False,
        "ollama_11434": False,
        "kiosk_active": False,
    }
    import subprocess
    try:
        proc = subprocess.run(["systemctl", "--user", "is-active", "karaoke-kiosk.service"], capture_output=True, text=True, timeout=2)
        results["kiosk_active"] = proc.stdout.strip() == "active"
    except Exception:
        pass
    async with httpx.AsyncClient(timeout=1.5) as client:
        try:
            r = await client.get(f"{CTRL_API_URL}/api/health")
            results["ctrl_api_8765"] = r.status_code == 200
            if results["ctrl_api_8765"]:
                _note_state("Stage API", "up")
            else:
                _note_state("Stage API", "unreachable", f"HTTP {r.status_code} from {CTRL_API_URL}")
        except Exception as exc:
            _note_state("Stage API", "unreachable", f"{type(exc).__name__}: {exc} ({CTRL_API_URL})")
        try:
            r = await client.get(f"{MCP_API_URL}/")
            results["mcp_api_8888"] = r.status_code == 200
        except Exception:
            pass
        try:
            r = await client.get(f"{OPENSEARCH_URL}", auth=_os_auth())
            results["opensearch_9200"] = r.status_code == 200
            if not results["opensearch_9200"]:
                _note_opensearch_state("unreachable", f"HTTP {r.status_code} from {OPENSEARCH_URL}")
        except Exception as exc:
            _note_opensearch_state("unreachable", f"{type(exc).__name__}: {exc} ({OPENSEARCH_URL})")
        results["opensearch_status"] = "unreachable"
        if results["opensearch_9200"]:
            try:
                r = await client.get(f"{OPENSEARCH_URL}/_cluster/health", auth=_os_auth())
                if r.status_code == 200:
                    status = opensearch_status_from(r.json())
                    detail = ""
                else:
                    status, detail = "unknown", f"HTTP {r.status_code} from _cluster/health"
            except Exception as exc:
                status, detail = "unknown", f"{type(exc).__name__}: {exc}"
            results["opensearch_status"] = status
            _note_opensearch_state(status, detail)
        try:
            r = await client.get(f"{OLLAMA_URL}/api/tags")
            results["ollama_11434"] = r.status_code == 200
        except Exception:
            pass
    return results


class RadioModePayload(BaseModel):
    enabled: bool


def _radio_mode_status() -> dict[str, Any]:
    """Return service state plus the latest songrec match, if any."""
    from . import live_state

    result = subprocess.run(
        ["systemctl", "--user", "is-active", "karaoke-radio.service"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    active = result.returncode == 0 and result.stdout.strip() == "active"
    live = live_state.read("radio") if active else None
    return {
        "enabled": active,
        "status": "listening" if active and not (live or {}).get("title") else (
            "recognized" if active else "stopped"
        ),
        "artist": (live or {}).get("artist", ""),
        "title": (live or {}).get("title", ""),
        "processing": "Full processing is queued automatically for every recognized song" if active else "",
    }


@app.get("/api/radio")
async def radio_mode_status():
    """Report whether dashboard-controlled songrec radio mode is running."""
    return await asyncio.to_thread(_radio_mode_status)


@app.post("/api/radio")
async def set_radio_mode(body: RadioModePayload):
    """Start or stop songrec radio mode through its systemd user unit."""
    action = "start" if body.enabled else "stop"

    def change_state():
        result = subprocess.run(
            ["systemctl", "--user", action, "karaoke-radio.service"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip() or f"systemctl {action} failed"
            raise RuntimeError(detail)
        status = _radio_mode_status()
        if status["enabled"] != body.enabled:
            raise RuntimeError(f"radio mode did not {action} successfully")
        return status

    try:
        return await asyncio.to_thread(change_state)
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


class FollowModePayload(BaseModel):
    enabled: bool


def _follow_mode_status() -> dict[str, Any]:
    """Return queue-follower service state plus the row it is on."""
    from . import localcache

    result = subprocess.run(
        ["systemctl", "--user", "is-active", "karaoke-queue-follow.service"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    active = result.returncode == 0 and result.stdout.strip() == "active"

    name = ""
    index = 0
    total = 0
    current = None
    autopilot = False
    try:
        q = localcache.load_active_queue()
        if q and q.get("rows"):
            rows = q["rows"]
            name = q.get("name", "") or ""
            index = int(q.get("current_index", 0) or 0)
            total = len(rows)
            autopilot = bool(q.get("autopilot"))
            if 0 <= index < total:
                cur = rows[index]
                current = {"artist": cur.get("artist", ""), "title": cur.get("title", "")}
        elif q:
            autopilot = bool(q.get("autopilot"))
    except Exception as exc:
        _log.debug("follow status: queue read failed: %s", exc)

    return {
        "enabled": active,
        "status": "following" if active else "stopped",
        "queue_name": name,
        "index": index,
        "total": total,
        "autopilot": autopilot,
        "current": current,
    }


@app.get("/api/follow")
async def follow_mode_status():
    """Report whether the dashboard-controlled queue follower is running."""
    return await asyncio.to_thread(_follow_mode_status)


class AutopilotPayload(BaseModel):
    enabled: bool


@app.post("/api/queue/autopilot")
async def set_queue_autopilot(body: AutopilotPayload):
    """Toggle 'keep going': auto-append fitting tracks as the queue nears its end."""
    from . import localcache

    def work():
        localcache.set_queue_autopilot(body.enabled)
        if body.enabled:
            # YT Music's own Autoplay/automix must stay off so it can't jump to
            # its own mix suggestion and fight the local queue. Best-effort:
            # the kiosk may be unreachable, which must not fail this toggle.
            try:
                from .player_open import cdp_set_ytmusic_autoplay
                cdp_set_ytmusic_autoplay(False)
            except Exception as exc:
                _log.debug("autopilot: could not force YT Music autoplay off: %s", exc)
        return {"autopilot": body.enabled}

    try:
        return await asyncio.to_thread(work)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# -- the one live queue (live_queue.py) ---------------------------------------
# Up Next panel, graph "Queue next", AI DJ and TUI all edit the same queue.

class QueueItemPayload(BaseModel):
    index: int
    track_id: int | None = None   # guards against the queue shifting under the click


class QueueMovePayload(QueueItemPayload):
    to_index: int | None = None   # omitted => move right after the current song


class QueueClearPayload(BaseModel):
    from_index: int | None = None  # the stage's upcoming_start; None => after current_index


class QueueAddPayload(BaseModel):
    track_ids: list[int]
    position: str = "end"          # "next" | "end"


def _live_queue_call(fn_name: str, *args, **kwargs):
    from . import live_queue, localcache
    with localcache.connect() as conn:
        return getattr(live_queue, fn_name)(*args, conn=conn, **kwargs)


@app.get("/api/queue")
async def get_live_queue():
    """The whole live queue (history + upcoming) with absolute row indices."""
    from . import live_queue
    return await asyncio.to_thread(live_queue.snapshot)


@app.post("/api/queue/add")
async def add_to_live_queue(body: QueueAddPayload):
    """Append (or insert next) library tracks -- same path the AI DJ tools use."""
    return await asyncio.to_thread(_live_queue_call, "enqueue", body.track_ids,
                                   position=body.position, source="dashboard")


@app.post("/api/queue/clear")
async def clear_live_queue(body: QueueClearPayload | None = None):
    """Clear everything after the current song; the playing song keeps playing."""
    from_index = body.from_index if body else None
    return await asyncio.to_thread(_live_queue_call, "clear_upcoming",
                                   from_index=from_index, source="dashboard")


@app.post("/api/queue/remove")
async def remove_from_live_queue(body: QueueItemPayload):
    res = await asyncio.to_thread(_live_queue_call, "remove", body.index,
                                  track_id=body.track_id, source="dashboard")
    if not res.get("ok"):
        raise HTTPException(status_code=409, detail=res.get("message"))
    return res


@app.post("/api/queue/move")
async def move_in_live_queue(body: QueueMovePayload):
    if body.to_index is None:
        res = await asyncio.to_thread(_live_queue_call, "play_next", body.index,
                                      track_id=body.track_id, source="dashboard")
    else:
        res = await asyncio.to_thread(_live_queue_call, "move", body.index, body.to_index,
                                      track_id=body.track_id, source="dashboard")
    if not res.get("ok"):
        raise HTTPException(status_code=409, detail=res.get("message"))
    return res


@app.post("/api/queue/shuffle")
async def shuffle_live_queue():
    return await asyncio.to_thread(_live_queue_call, "shuffle_upcoming", source="dashboard")



@app.post("/api/follow")
async def set_follow_mode(body: FollowModePayload):
    """Start or stop the local-queue follower through its systemd user unit."""
    action = "start" if body.enabled else "stop"

    def change_state():
        result = subprocess.run(
            ["systemctl", "--user", action, "karaoke-queue-follow.service"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip() or f"systemctl {action} failed"
            raise RuntimeError(detail)
        status = _follow_mode_status()
        if status["enabled"] != body.enabled:
            raise RuntimeError(f"queue follower did not {action} successfully")
        return status

    try:
        return await asyncio.to_thread(change_state)
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


class PlayPayload(BaseModel):
    artist: Optional[str] = None
    title: Optional[str] = None
    url: Optional[str] = None


@app.get("/api/players/kiosk/status")
async def get_kiosk_status():
    import subprocess
    try:
        proc = subprocess.run(["systemctl", "--user", "is-active", "karaoke-kiosk.service"], capture_output=True, text=True, timeout=2)
        return {"active": proc.stdout.strip() == "active"}
    except Exception:
        return {"active": False}


@app.post("/api/players/kiosk/toggle")
async def toggle_kiosk():
    import subprocess
    try:
        chk = subprocess.run(["systemctl", "--user", "is-active", "karaoke-kiosk.service"], capture_output=True, text=True, timeout=2)
        is_active = chk.stdout.strip() == "active"
        cmd = "stop" if is_active else "start"
        subprocess.run(["systemctl", "--user", cmd, "karaoke-kiosk.service"], capture_output=True, text=True, timeout=5)
        return {"status": "ok", "action": cmd, "active": not is_active}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/play")
async def play_track_endpoint(req: PlayPayload):
    """Play track and ensure kiosk player is running."""
    import subprocess
    try:
        chk = subprocess.run(["systemctl", "--user", "is-active", "karaoke-kiosk.service"], capture_output=True, text=True, timeout=2)
        if chk.stdout.strip() != "active":
            _log.info("Auto-starting karaoke-kiosk.service before play...")
            subprocess.run(["systemctl", "--user", "start", "karaoke-kiosk.service"], capture_output=True, text=True, timeout=5)
            await asyncio.sleep(1.2)
    except Exception as e:
        _log.warning("Could not auto-start kiosk: %s", e)

    async with httpx.AsyncClient(timeout=8.0) as client:
        try:
            r = await client.post(
                f"{CTRL_API_URL}/api/play",
                json={"artist": req.artist or "", "title": req.title or "", "url": req.url or ""},
            )
            return r.json()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Play failed: {exc}")


@app.post("/api/players/play-pause")
async def player_play_pause():
    async with httpx.AsyncClient(timeout=3.0) as client:
        try:
            r = await client.post(f"{CTRL_API_URL}/api/players/play-pause", json={})
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


@app.post("/api/players/pause")
async def player_pause():
    async with httpx.AsyncClient(timeout=3.0) as client:
        try:
            r = await client.post(f"{CTRL_API_URL}/api/players/pause", json={})
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


def _follow_service_active() -> bool:
    try:
        r = subprocess.run(
            ["systemctl", "--user", "is-active", "karaoke-queue-follow.service"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        return r.returncode == 0 and r.stdout.strip() == "active"
    except Exception:
        return False


def _skip_local_queue(delta: int):
    """Advance the local queue when the follower owns playback; else None.

    Only when Follow Queue is running: move current_index and let the follower
    navigate to the new row (one load). When it is off, Next/Previous fall back
    to the player's own skip so ad-hoc/radio playback is unaffected.
    """
    if not _follow_service_active():
        return None
    from . import collection, localcache
    with localcache.connect() as conn:
        res = collection.advance_active_queue(conn, delta)
    if res is None:
        return None
    return {"status": "ok", "action": "next" if delta > 0 else "previous",
            "queue": True, "index": res["index"],
            "artist": res["row"].get("artist"), "title": res["row"].get("title")}


@app.post("/api/players/next")
async def player_next():
    skipped = await asyncio.to_thread(_skip_local_queue, 1)
    if skipped is not None:
        return skipped
    async with httpx.AsyncClient(timeout=3.0) as client:
        try:
            r = await client.post(f"{CTRL_API_URL}/api/players/next", json={})
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


@app.post("/api/players/previous")
async def player_previous():
    skipped = await asyncio.to_thread(_skip_local_queue, -1)
    if skipped is not None:
        return skipped
    async with httpx.AsyncClient(timeout=3.0) as client:
        try:
            r = await client.post(f"{CTRL_API_URL}/api/players/previous", json={})
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


class SeekPayload(BaseModel):
    offset_s: float


@app.post("/api/players/seek")
async def player_seek(body: SeekPayload):
    async with httpx.AsyncClient(timeout=3.0) as client:
        try:
            r = await client.post(f"{CTRL_API_URL}/api/players/seek", json={"offset_s": body.offset_s})
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


@app.get("/api/players/current")
async def player_current():
    async with httpx.AsyncClient(timeout=2.0) as client:
        try:
            r = await client.get(f"{CTRL_API_URL}/api/players/current")
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


@app.get("/api/playlists")
async def get_playlists():
    """Proxy saved + smart playlists from the similarity server (:8888)."""
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(f"{MCP_API_URL}/api/playlists")
            if r.status_code == 200:
                return {"playlists": r.json()}
        except Exception as e:
            _log.warning("Failed to fetch playlists: %s", e)
    return {"playlists": []}


class PlaylistPlayPayload(BaseModel):
    playlist_id: str


@app.post("/api/playlists/play")
async def play_playlist(body: PlaylistPlayPayload):
    """Resolve a saved playlist's tracks and start them in the active queue."""
    import anyio
    from . import collection, localcache

    # Ensure the kiosk player is up first.
    import subprocess
    try:
        chk = subprocess.run(["systemctl", "--user", "is-active", "karaoke-kiosk.service"], capture_output=True, text=True, timeout=2)
        if chk.stdout.strip() != "active":
            subprocess.run(["systemctl", "--user", "start", "karaoke-kiosk.service"], capture_output=True, text=True, timeout=5)
            await asyncio.sleep(1.2)
    except Exception:
        pass

    def work():
        with localcache.connect() as conn:
            tracks = localcache.get_saved_playlist_tracks(body.playlist_id, conn=conn)
            ids = [int(t["track_id"]) for t in tracks if t.get("track_id") is not None]
            name = localcache._slug_display_name(body.playlist_id)
            if not ids:
                return {"status": "error", "message": "playlist has no resolvable tracks"}
            return collection.play(name, ids, conn)

    try:
        return await anyio.to_thread.run_sync(work)
    except Exception as e:
        _log.warning("play_playlist failed: %s", e)
        return {"status": "error", "error": str(e)}


@app.get("/api/song/mood-timeline")
def song_mood_timeline(track_id: int):
    """Expose the same stored mood summary and segments as the graph inspector."""
    from .graph_view import _add_mood_timelines

    nodes: dict[int, dict[str, Any]] = {track_id: {"track_id": track_id}}
    _add_mood_timelines(nodes, "mood")
    node = nodes[track_id]
    return node if node.get("mood_source") == "timeline" else None


@app.get("/api/song/library-context")
def song_library_context(artist: str = "", title: str = ""):
    """Read play count and saved-playlist membership without changing playback."""
    from . import localcache

    with localcache.connect() as conn:
        track_id = localcache.find_track_id(artist, title, conn) if artist and title else None
        if track_id is None:
            return {"track_id": None, "play_count": None, "playlists": []}
        row = conn.execute("SELECT play_count FROM tracks WHERE track_id = %s", (track_id,)).fetchone()
        playlists = conn.execute(
            """SELECT DISTINCT p.playlist_id, p.name
               FROM saved_playlists p
               JOIN saved_playlist_tracks pt ON pt.playlist_id = p.playlist_id
               WHERE pt.track_id = %s ORDER BY p.name""", (track_id,),
        ).fetchall()
        return {"track_id": track_id, "play_count": row["play_count"] or 0,
                "playlists": [dict(p) for p in playlists]}


class SongActionPayload(BaseModel):
    track_id: int | None = None
    artist: str = ""
    title: str = ""
    url: str = ""
    video_id: str = ""
    query: str = ""


def _best_source_url_for_track(track_id: int, conn) -> str:
    """Return the most playable source URL for a track_id (YT Music preferred)."""
    cur = conn.cursor()
    cur.execute(
        """
        SELECT s.url FROM sources s
        WHERE s.track_id = %s
        ORDER BY
            CASE
                WHEN s.kind = 'youtube_music' THEN 0
                WHEN s.kind = 'youtube' THEN 1
                WHEN s.url LIKE 'http%%' THEN 2
                ELSE 3
            END,
            s.source_id
        LIMIT 1
        """,
        (track_id,),
    )
    r = cur.fetchone()
    if not r:
        return ""
    return (dict(r).get("url") if hasattr(r, "keys") else r[0]) or ""


@app.post("/api/artist/now-playing")
async def refresh_playing_artist(body: SongActionPayload):
    """Resolve missing artist links on song changes, then return a fresh profile."""
    import anyio
    from . import localcache, postprocess_worker

    if not body.artist.strip() or not body.title.strip():
        raise HTTPException(status_code=422, detail="Artist and title are required")

    def resolve():
        with localcache.connect() as conn:
            track_id = None
            if body.url:
                found = localcache.find_track_by_url(body.url, conn)
                if found:
                    track_id = found[0]
            if track_id is None:
                track_id = localcache.find_track_id(body.artist, body.title, conn)
            if track_id is None:
                track_id = localcache.find_track_id_relaxed(body.artist, body.title, conn)
            if track_id is None:
                track_id = localcache.find_track_id_for_unmatched_uploader(body.artist, body.title, conn)
            if track_id is None:
                track_id = localcache.add_track_source(body.artist, body.title, url=body.url or None, kind="player", conn=conn)
            linked = conn.execute("SELECT 1 FROM track_artists WHERE track_id = %s LIMIT 1", (track_id,)).fetchone()
            if linked:
                return "known"
            return postprocess_worker.run_artist_logic(track_id, conn)

    status = await anyio.to_thread.run_sync(resolve)
    profile = await get_artist_info(body.artist)
    return {"artist": profile, "processing_status": status}


def _resolve_artist_title_url(track_id: Optional[int], artist: str, title: str, url: str, conn) -> tuple[str, str, str]:
    """Fill in missing artist/title/url for a track_id from the DB (shared by all song-action endpoints)."""
    if track_id is not None and (not artist or not title or not url):
        cur = conn.cursor()
        cur.execute("SELECT artist, title FROM tracks WHERE track_id = %s", (track_id,))
        r = cur.fetchone()
        if r:
            rd = dict(r) if hasattr(r, "keys") else {"artist": r[0], "title": r[1]}
            artist = artist or rd.get("artist", "")
            title = title or rd.get("title", "")
        if not url:
            url = _best_source_url_for_track(track_id, conn)
    return artist, title, url


@app.post("/api/song/process")
async def process_song(body: SongActionPayload):
    """Fully (re)process a song: vectors, mood, chords, classification, timings."""
    import anyio
    from . import localcache, postprocess_queue

    def work():
        with localcache.connect() as conn:
            artist, title, url = _resolve_artist_title_url(body.track_id, body.artist, body.title, body.url, conn)
            if not (artist and title):
                return {"status": "error", "message": "artist/title required"}
            # include_timings=True → force the full pipeline for this song.
            queued = postprocess_queue.enqueue_if_needed(artist, title, url, conn=conn, include_timings=True)
            if not queued:
                # Nothing was pending OR no downloadable source; force a task anyway
                # so the worker resolves + fully re-analyses an unknown/new song.
                try:
                    postprocess_queue.publish_postprocess_task(artist, title, url, include_timings=True)
                    queued = True
                except Exception:
                    pass
            return {
                "status": "queued" if queued else "noop",
                "artist": artist,
                "title": title,
                "message": "Full processing queued" if queued else "Nothing to process or no source",
            }

    try:
        return await anyio.to_thread.run_sync(work)
    except Exception as e:
        _log.warning("process_song failed: %s", e)
        return {"status": "error", "error": str(e)}


@app.post("/api/backstage/track/{track_id}/reprocess")
async def backstage_reprocess_track(track_id: int):
    """Force EVERY pipeline step to re-run for this track, done or not.

    Unlike /api/song/process (which only fills in what's missing), this is
    the admin_tui-style "redo everything" action -- it passes an explicit
    ``steps`` list so tasks.py's _forced_steps() bypasses the done-already
    check entirely.
    """
    import anyio
    from . import localcache, postprocess_queue
    from .tasks import STEPS

    def work():
        with localcache.connect() as conn:
            artist, title, url = _resolve_artist_title_url(track_id, "", "", "", conn)
            if not (artist and title):
                return {"status": "error", "message": "track not found"}
            ok = postprocess_queue.publish_postprocess_task(
                artist, title, url, include_timings=True, full=True, steps=list(STEPS),
            )
            return {
                "status": "queued" if ok else "error",
                "artist": artist, "title": title,
                "message": "Full reprocess queued (all steps forced)" if ok else "Failed to publish task",
            }

    try:
        return await anyio.to_thread.run_sync(work)
    except Exception as e:
        _log.warning("backstage_reprocess_track failed: %s", e)
        return {"status": "error", "error": str(e)}


@app.post("/api/backstage/track/{track_id}/whisper")
async def backstage_whisper_track(track_id: int):
    """Force just the lyric-sync step to re-run (the TUI's 'try Whisper' action)."""
    import anyio
    from . import localcache, postprocess_queue

    def work():
        with localcache.connect() as conn:
            artist, title, url = _resolve_artist_title_url(track_id, "", "", "", conn)
            if not (artist and title):
                return {"status": "error", "message": "track not found"}
            ok = postprocess_queue.publish_postprocess_task(
                artist, title, url, full=True, steps=["sync"],
            )
            return {
                "status": "queued" if ok else "error",
                "artist": artist, "title": title,
                "message": "Whisper lyric sync queued" if ok else "Failed to publish task",
            }

    try:
        return await anyio.to_thread.run_sync(work)
    except Exception as e:
        _log.warning("backstage_whisper_track failed: %s", e)
        return {"status": "error", "error": str(e)}


@app.post("/api/backstage/track/{track_id}/av-sync")
async def backstage_av_sync_track(track_id: int):
    """Force a fresh waveform Audio/Video offset re-check for this track."""
    import anyio
    from .tasks import enqueue_av_sync

    def work():
        task_id = enqueue_av_sync(track_id)
        return {"status": "queued", "task_id": task_id, "message": "A-V sync queued"}

    try:
        return await anyio.to_thread.run_sync(work)
    except Exception as e:
        _log.warning("backstage_av_sync_track failed: %s", e)
        return {"status": "error", "error": str(e)}


@app.post("/api/song/dj_add")
async def dj_add_song(body: SongActionPayload):
    """Add a song to the AI DJ playlist (dj-list)."""
    import anyio
    from . import mcp_server

    def work():
        raw = mcp_server.add_to_dj_playlist(
            track_id=body.track_id,
            artist=body.artist or None,
            title=body.title or None,
        )
        try:
            return json.loads(raw)
        except Exception:
            return {"status": "ok", "raw": raw}

    try:
        return await anyio.to_thread.run_sync(work)
    except Exception as e:
        _log.warning("dj_add_song failed: %s", e)
        return {"status": "error", "error": str(e)}


@app.post("/api/song/queue")
async def queue_song(body: SongActionPayload):
    """Add a song to the local karaoke queue so it plays next.

    Inserts the track into the active queue (the one the stage's Up Next and the
    queue follower track), right after the current position -- not YouTube
    Music's transient player queue.
    """
    import anyio
    from . import collection, localcache

    def work():
        with localcache.connect() as conn:
            track_id = body.track_id
            if track_id is None and body.artist and body.title:
                track_id = localcache.find_track_id(body.artist, body.title, conn) or localcache.find_track_id_relaxed(body.artist, body.title, conn)
            if track_id is None and body.query:
                # If query contains "Artist - Title", try relaxed matching first!
                q_text = body.query.replace('"', '').replace("'", "").replace('[', '').replace(']', '').replace('QUEUE:', '').strip()
                if '-' in q_text:
                    parts = [p.strip() for p in q_text.split('-') if p.strip()]
                    # If LLM prefixed the current artist/track e.g. "GravyTrain - Herbalizer - Song For Mary" (3 parts)
                    if len(parts) >= 2:
                        # Try the last two parts as Artist - Title
                        cand_artist = parts[-2]
                        cand_title = parts[-1]
                        track_id = localcache.find_track_id(cand_artist, cand_title, conn) or localcache.find_track_id_relaxed(cand_artist, cand_title, conn)
                        if track_id is None and len(parts) == 2:
                            track_id = localcache.find_track_id(parts[0], parts[1], conn) or localcache.find_track_id_relaxed(parts[0], parts[1], conn)

                if track_id is None:
                    from .mcp_server import search_songs
                    # Try exact query
                    matches = json.loads(search_songs(query=body.query, limit=1)).get("tracks", [])
                    if matches:
                        track_id = matches[0].get("track_id")
                    else:
                        clean_query = body.query.replace('"', '').replace("'", "").replace('[', '').replace(']', '').replace('QUEUE:', '').strip()
                        if clean_query and clean_query != body.query:
                            matches = json.loads(search_songs(query=clean_query, limit=1)).get("tracks", [])
                            if matches:
                                track_id = matches[0].get("track_id")
            
            if track_id is None and body.query:
                from .mcp_server import search_songs
                # One last attempt: maybe the LLM suggested a format like `Band - "Title"`, split and search both ways
                if '-' in body.query:
                    parts = body.query.split('-', 1)
                    title_only = parts[1].replace('"', '').replace("'", "").replace('[', '').replace(']', '').strip()
                    artist_only = parts[0].replace('"', '').replace("'", "").replace('[', '').replace(']', '').strip()
                    
                    if title_only:
                        # OpenSearch exact match can fail on punctuation like apostrophes (e.g. Learnin' vs Learnin).
                        # We try stripping punctuation if the exact matches fail.
                        import string
                        title_clean = title_only.translate(str.maketrans('', '', string.punctuation))
                        artist_clean = artist_only.translate(str.maketrans('', '', string.punctuation))
                        
                        combo_queries = []
                        if title_only and artist_only:
                            combo_queries.append(f"{artist_only} {title_only}")
                            combo_queries.append(f"{artist_clean} {title_clean}")
                        
                        for q in combo_queries:
                            matches = json.loads(search_songs(query=q, limit=1)).get("tracks", [])
                            if matches:
                                track_id = matches[0].get("track_id")
                                break
                        
                        if track_id is None:
                            # Try just the title
                            title_queries = [title_only, title_clean]
                            matches = []
                            for q in title_queries:
                                matches = json.loads(search_songs(query=q, limit=5)).get("tracks", [])
                                if not matches:
                                    continue
                                # To be safe against generic titles matching wrong artists, only accept it if the artist part somewhat matches too
                                artist_part = parts[0].strip().lower()
                                for m in matches:
                                    if artist_part in m.get("artist", "").lower() or m.get("artist", "").lower() in artist_part:
                                        track_id = m.get("track_id")
                                        break
                                if track_id is not None:
                                    break
                            
                            # if it didn't match the artist at all but we got hits, just take the first match to be safe
                            if track_id is None and matches: 
                                track_id = matches[0].get("track_id")
                        
                        # Extreme fallback: direct SQLite query if OpenSearch text analysis rejects it entirely
                        if track_id is None:
                            cur = conn.cursor()
                            cur.execute("SELECT track_id FROM tracks WHERE artist ILIKE %s AND title ILIKE %s LIMIT 1",
                                        (f"%{artist_clean}%", f"%{title_clean}%"))
                            row = cur.fetchone()
                            if row:
                                track_id = dict(row)["track_id"]

                # Extra fallback for any query: check if whole query matches relaxed against any track
                if track_id is None and '-' in body.query:
                    parts = body.query.split('-', 1)
                    track_id = localcache.find_track_id_relaxed(parts[0].strip(), parts[1].strip(), conn)

            if track_id is None:
                return {"status": "error", "message": f"Could not find a song matching '{body.query or body.title}' in the library."}
            return collection.enqueue_next(int(track_id), conn)

    try:
        return await anyio.to_thread.run_sync(work)
    except Exception as e:
        _log.warning("queue_song failed: %s", e)
        return {"status": "error", "error": str(e)}


# The newest stage state this process holds. The dashboard's open stage stream keeps it current.
_stage_state_last: dict[str, Any] = {}
_stage_state_at = 0.0
_STAGE_STATE_FRESH_S = 5.0   # served as it is
_STAGE_STATE_KEEP_S = 30.0   # served as "stale" while the stage API cannot answer


def _remember_stage_state(data: dict[str, Any]) -> None:
    global _stage_state_at
    _stage_state_last.clear()
    _stage_state_last.update(data)
    _stage_state_at = time.time()


def _stage_state_fresh() -> Optional[dict[str, Any]]:
    if _stage_state_last and time.time() - _stage_state_at < _STAGE_STATE_FRESH_S:
        return dict(_stage_state_last)
    return None


def _note_stage_line(line: str) -> None:
    if not line.startswith("data:"):
        return
    try:
        data = json.loads(line[5:])
    except ValueError:
        return
    if isinstance(data, dict) and "artist" in data:
        _remember_stage_state(data)


@app.get("/api/stage/state")
async def get_stage_state():
    """Proxy live stage/playback/prompter state from :8765.

    The newest state from the stage stream is served while it is fresh. Otherwise the stage API is asked; when it
    is slow, the last state it gave is served (up to _STAGE_STATE_KEEP_S, marked "stale") rather than the standby.
    """
    fresh = _stage_state_fresh()
    if fresh is not None:
        return fresh
    async with httpx.AsyncClient(timeout=6.0) as client:
        try:
            r = await client.get(f"{CTRL_API_URL}/api/stage/state")
            if r.status_code == 200:
                data = r.json()
                _remember_stage_state(data)
                return data
        except Exception as e:
            _log.debug("Ctrl API unreachable: %s", e)
    if _stage_state_last and time.time() - _stage_state_at < _STAGE_STATE_KEEP_S:
        return {**_stage_state_last, "stale": True}
    return {
        "artist": "Karaoke Standby",
        "title": "Waiting for playback...",
        "album": "",
        "art_url": "",
        "status": "Stopped",
        "bpm": 120,
        "key": "8B",
        "energy": 0.5,
        "mood": "neutral",
        "lines": [],
        "upcoming_queue": [],
    }


@app.get("/api/stage/stream")
async def get_stage_stream():
    """Proxy real-time SSE stream from :8765."""
    async def sse_generator():
        async with httpx.AsyncClient(timeout=None) as client:
            try:
                async with client.stream("GET", f"{CTRL_API_URL}/api/stage/stream") as resp:
                    async for line in resp.aiter_lines():
                        if line:
                            _note_stage_line(line)
                            yield f"{line}\n\n"
            except Exception as e:
                yield f"data: {json.dumps({'status': 'disconnected', 'error': str(e)})}\n\n"

    return StreamingResponse(sse_generator(), media_type="text/event-stream")


@app.get("/api/graph")
async def get_graph_data(
    limit: int = 6,
    query: str = "",
    track_id: str = "",
    strategy: str = "structural",
    hops: int = 2,
    genre: str = "",
    mood: str = "",
    camelot: str = "",
    bpm_min: str = "",
    bpm_max: str = "",
    min_score: str = "",
    require: str = "",
):
    """Retrieve similarity graph from :8888 and augment nodes with OpenSearch data.

    Passes through all upstream filters (strategy = structural/chords/mood/acoustic/
    harmonic, plus genre/mood/camelot/bpm/energy node filters). When neither query nor
    track_id is given, :8888 seeds from the currently playing track automatically.
    """
    qp: Dict[str, str] = {"limit": str(limit), "hops": str(hops), "strategy": strategy}
    if query:
        qp["query"] = query
    if track_id:
        qp["track_id"] = track_id
    if genre:
        qp["genre"] = genre
    if mood:
        qp["mood"] = mood
    if camelot:
        qp["camelot"] = camelot
    if bpm_min:
        qp["bpm_min"] = bpm_min
    if bpm_max:
        qp["bpm_max"] = bpm_max
    if min_score:
        qp["min_score"] = min_score
    if require:
        qp["require"] = require

    async with httpx.AsyncClient(timeout=8.0) as client:
        try:
            r = await client.get(f"{MCP_API_URL}/api/graph_data", params=qp)
            if r.status_code == 200:
                graph = r.json()
                nodes = graph.get("nodes", [])
                for node in nodes:
                    artist = node.get("artist")
                    if artist and artist != "Karaoke":
                        try:
                            s = os_client.search(
                                index="karaoke-artists",
                                body={"query": {"match": {"name": artist}}, "size": 1},
                            )
                            hits = s.get("hits", {}).get("hits", [])
                            if hits:
                                src = hits[0]["_source"]
                                node["wikidata"] = src.get("wikidata")
                                node["wikidata_url"] = f"https://www.wikidata.org/wiki/{src.get('wikidata')}" if src.get("wikidata") else None
                                node["image_url"] = _format_image_url(src.get("image"))
                                node["members"] = src.get("member_names", [])
                                node["member_of"] = src.get("member_of_names", [])
                        except Exception:
                            pass
                return graph
        except Exception as e:
            _log.warning("Failed to proxy similarity graph: %s", e)

    return {"nodes": [], "edges": [], "stats": {"error": "Similarity server offline"}}


@app.get("/api/artist_songs/{name}")
async def get_artist_songs(name: str):
    """List the library tracks for an artist (with key/bpm/energy/mood where known)."""
    decoded = urllib.parse.unquote(name).strip()
    try:
        from karaoke import localcache
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"localcache unavailable: {e}")

    def _query() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        with localcache.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT t.track_id, t.artist, t.title, t.album, t.duration, t.play_count,
                       a.detected_key, a.bpm, a.energy
                FROM tracks t
                LEFT JOIN track_analysis a ON a.track_id = t.track_id
                WHERE t.artist ILIKE %s
                ORDER BY t.play_count DESC, t.title ASC
                LIMIT 200
                """,
                (f"%{decoded}%",),
            )
            for r in cur.fetchall():
                row = dict(r)
                camelot = None
                key_label = row.get("detected_key")
                if key_label:
                    try:
                        from karaoke import musictheory
                        k_obj = musictheory.parse_key(key_label)
                        if k_obj and k_obj.camelot and k_obj.camelot != "?":
                            camelot = k_obj.camelot
                    except Exception:
                        pass
                out.append({
                    "track_id": row["track_id"],
                    "artist": row["artist"],
                    "title": row["title"],
                    "album": row.get("album") or "",
                    "duration": row.get("duration"),
                    "play_count": row.get("play_count") or 0,
                    "key": key_label or "",
                    "camelot": camelot or "",
                    "bpm": round(row["bpm"], 1) if row.get("bpm") else None,
                    "energy": round(row["energy"], 2) if row.get("energy") is not None else None,
                })
        return out

    try:
        songs = await asyncio.to_thread(_query)
    except Exception as e:
        _log.warning("Artist songs query failed for %s: %s", decoded, e)
        songs = []
    return {"artist": decoded, "count": len(songs), "songs": songs}


@app.get("/api/artist/{identifier}")
async def get_artist_info(identifier: str):
    """Look up an artist by Name or Wikidata QID from OpenSearch / Wikidata cache."""
    decoded = urllib.parse.unquote(identifier).strip()
    artist_doc: Optional[Dict[str, Any]] = None

    is_qid = bool(re.fullmatch(r"Q\d+", decoded))
    is_mbid = bool(re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", decoded))
    try:
        if is_qid or is_mbid:
            field = "wikidata" if is_qid else "mbid"
            query = {"term": {field: decoded}}
        else:
            query = {"bool": {"should": [
                {"match": {"name": {"query": decoded, "operator": "and"}}},
                {"match": {"aliases": {"query": decoded, "operator": "and"}}},
            ], "minimum_should_match": 1}}
        result = os_client.search(index="karaoke-artists", body={"query": query, "size": 20})
        for hit in result.get("hits", {}).get("hits", []):
            candidate = hit["_source"]
            names = [candidate.get("name", ""), *(candidate.get("aliases") or [])]
            if is_qid or is_mbid or any(n.strip().casefold() == decoded.casefold() for n in names):
                artist_doc = candidate
                break
    except Exception as exc:
        _log.warning("OpenSearch artist query error: %s", exc)

    if artist_doc is None and is_mbid:
        # A relation can point to an artist not yet indexed in our library.
        async with httpx.AsyncClient(timeout=8.0) as client:
            response = await client.get(f"https://musicbrainz.org/ws/2/artist/{decoded}",
                                        params={"fmt": "json", "inc": "url-rels"},
                                        headers={"User-Agent": USER_AGENT})
            response.raise_for_status()
            entity = response.json()
            artist_doc = {"name": entity["name"], "mbid": decoded}
            for relation in entity.get("relations", []):
                resource = relation.get("url", {}).get("resource", "")
                if resource.startswith("https://www.wikidata.org/wiki/"):
                    artist_doc["wikidata"] = resource.rsplit("/", 1)[-1]

    if artist_doc is None:
        artist_doc = {"name": decoded, "wikidata": decoded if is_qid else None}

    # Enrich with relations (side projects, members, Wikidata images) & cache
    enriched = await enrich_artist_profile(artist_doc)
    # Use the original relation objects; index name/MBID arrays are NOT aligned.
    try:
        from . import localcache
        with localcache.connect() as conn:
            row: Any = conn.execute(
                "SELECT members, member_of, influenced_by FROM artist_wikidata WHERE qid = %s OR mbid = %s LIMIT 1",
                (enriched.get("wikidata") or "", enriched.get("mbid") or ""),
            ).fetchone()
            if row:
                for field, target in [("members", "member_entities"), ("member_of", "member_of_entities"), ("influenced_by", "influence_entities")]:
                    enriched[target] = [{"name": r["label"], "wikidata": r.get("qid")} for r in row[field] or [] if r.get("label")]
    except Exception as exc:
        _log.debug("Relation ID lookup unavailable: %s", exc)
    return enriched


@app.get("/api/artist_relations/{name_or_qid}")
async def get_artist_relations_graph(name_or_qid: str):
    """Generate a Cytoscape-formatted relation graph around an artist (bands, members, side projects)."""
    artist = await get_artist_info(name_or_qid)
    artist_name = artist.get("name", name_or_qid)
    artist_qid = artist.get("wikidata")

    nodes = []
    edges = []

    # Central artist node
    center_id = f"artist_{artist_qid or artist_name}"
    nodes.append({
        "data": {
            "id": center_id,
            "label": artist_name,
            "type": "center",
            "wikidata": artist_qid,
            "image": artist.get("image_url"),
            "color": "#00f2fe",
            "size": 65,
        }
    })

    # Bands they belong to (member_of)
    for relation in artist.get("member_of_entities") or [{"name": n} for n in artist.get("member_of_names", [])]:
        band_name = relation["name"]
        band_id = f"band_{relation.get('wikidata') or band_name}"
        nodes.append({
            "data": {
                "id": band_id,
                "label": band_name,
                "type": "band",
                "wikidata": relation.get("wikidata"),
                "color": "#ff007f",
                "size": 50,
            }
        })
        edges.append({
            "data": {
                "id": f"{center_id}->{band_id}",
                "source": center_id,
                "target": band_id,
                "label": "member of",
                "color": "#ff007f",
            }
        })

    # Band members (if this artist is a band or group)
    for relation in artist.get("member_entities") or [{"name": n} for n in artist.get("member_names", [])]:
        member_name = relation["name"]
        m_id = f"member_{relation.get('wikidata') or member_name}"
        nodes.append({
            "data": {
                "id": m_id,
                "label": member_name,
                "type": "member",
                "wikidata": relation.get("wikidata"),
                "color": "#ffbe0b",
                "size": 42,
            }
        })
        edges.append({
            "data": {
                "id": f"{center_id}<-{m_id}",
                "source": m_id,
                "target": center_id,
                "label": "member",
                "color": "#ffbe0b",
            }
        })

    # Side projects / related bands
    for proj in artist.get("side_projects", []):
        proj_name = proj.get("name")
        if not proj_name:
            continue
        p_id = f"side_{proj_name}"
        if not any(n["data"]["id"] == p_id for n in nodes):
            nodes.append({
                "data": {
                    "id": p_id,
                    "label": proj_name,
                    "type": "side_project",
                    "wikidata": proj.get("qid"),
                    "color": "#9d4edd",
                    "size": 46,
                }
            })
            edges.append({
                "data": {
                    "id": f"{center_id}->{p_id}",
                    "source": center_id,
                    "target": p_id,
                    "label": "side project",
                    "color": "#9d4edd",
                }
            })

    # Influenced by
    for relation in (artist.get("influence_entities") or [{"name": n} for n in artist.get("influenced_by_names", [])])[:4]:
        infl = relation["name"]
        inf_id = f"inf_{relation.get('wikidata') or infl}"
        nodes.append({
            "data": {
                "id": inf_id,
                "label": infl,
                "type": "influence",
                "wikidata": relation.get("wikidata"),
                "color": "#48cae4",
                "size": 38,
            }
        })
        edges.append({
            "data": {
                "id": f"{inf_id}->{center_id}",
                "source": inf_id,
                "target": center_id,
                "label": "influenced",
                "color": "#48cae4",
            }
        })

    return {"nodes": nodes, "edges": edges, "artist": artist}


# ---------------------------------------------------------------------------
# AI DJ Chat Streaming (Ollama)
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    message: str
    current_artist: Optional[str] = None
    current_title: Optional[str] = None
    model: Optional[str] = None
    provider: Optional[str] = None


class DJModelConfigRequest(BaseModel):
    model: str


@app.get("/api/dj/models")
async def list_dj_models():
    """List available local Ollama models and current selected model."""
    global _CURRENT_DJ_MODEL
    models = []
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            r = await client.get(f"{OLLAMA_URL}/api/tags")
            if r.status_code == 200:
                data = r.json()
                for m in data.get("models", []):
                    name = m.get("name")
                    if name:
                        models.append({
                            "name": name,
                            "size_bytes": m.get("size", 0),
                            "parameter_size": m.get("details", {}).get("parameter_size", ""),
                        })
    except Exception as exc:
        _log.warning("Could not query Ollama models: %s", exc)

    if not any(m["name"] == _CURRENT_DJ_MODEL for m in models) and _CURRENT_DJ_MODEL:
        models.append({"name": _CURRENT_DJ_MODEL, "size_bytes": 0, "parameter_size": ""})

    return {
        "current": _CURRENT_DJ_MODEL,
        "models": models,
    }


@app.post("/api/dj/models")
async def set_dj_model(req: DJModelConfigRequest):
    """Set the active DJ model."""
    global _CURRENT_DJ_MODEL
    if not req.model or not req.model.strip():
        raise HTTPException(status_code=400, detail="Model name cannot be empty")
    _CURRENT_DJ_MODEL = req.model.strip()
    return {"status": "ok", "current": _CURRENT_DJ_MODEL}


@app.get("/api/dj/providers")
async def list_dj_providers():
    """List configured AI providers (Ollama local + any cloud providers with a key set)."""
    from . import ai_providers
    return {"providers": ai_providers.list_providers()}


def _artist_fact_lines(s: dict[str, Any]) -> str:
    info = [f"Artist '{s.get('name')}'"]
    if s.get("genres"):
        info.append(f"Genres: {', '.join(s['genres'][:4])}")
    if s.get("member_names"):
        info.append(f"Members: {', '.join(s['member_names'][:5])}")
    if s.get("member_of_names"):
        info.append(f"Member of: {', '.join(s['member_of_names'][:5])}")
    if s.get("description"):
        info.append(f"Bio: {s['description'][:240]}...")
    return " · ".join(info)


def _legacy_artist_docs(query: str, os_c: Any) -> list[dict[str, Any]]:
    """Original lexical multi_match over the artist cache (fallback)."""
    res = os_c.search(index=CACHE_INDEX, body={
        "query": {"multi_match": {"query": query,
                                  "fields": ["name^3", "aliases^2", "description"],
                                  "type": "best_fields"}},
        "size": ARTIST_KEEP,
    })
    return [h.get("_source", {}) for h in res.get("hits", {}).get("hits", [])]


def _fused_artist_docs(query: str, os_c: Any) -> list[dict[str, Any]]:
    """Weighted RRF of lexical + kNN over the derived artist-rag index.

    Falls back to the old cache query if the derived index is missing or the
    embedding cannot be computed.
    """
    try:
        vec = embed_text(query)
        fields = ["name", "aliases", "genres", "member_names", "member_of_names", "description"]
        lex_res = os_c.search(index=ARTIST_RAG_INDEX,
                              body=lexical_body(query, ARTIST_FETCH, fields))
        knn_res = os_c.search(index=ARTIST_RAG_INDEX,
                              body=knn_body(vec, ARTIST_FETCH, fields))
    except Exception:
        return _legacy_artist_docs(query, os_c)
    lex_hits = lex_res.get("hits", {}).get("hits", [])
    knn_hits = knn_res.get("hits", {}).get("hits", [])
    by_id = {h["_id"]: h["_source"] for h in lex_hits + knn_hits if h.get("_source")}
    ordered = fused_ids([h["_id"] for h in lex_hits], [h["_id"] for h in knn_hits])[:ARTIST_KEEP]
    docs = [by_id[doc_id] for doc_id in ordered if doc_id in by_id]
    return docs or _legacy_artist_docs(query, os_c)


def _retrieve_query_facts(query: str, now_artist: str = "", now_title: str = "") -> str:
    """Retrieve grounded facts from OpenSearch and PostgreSQL matching the user's question."""
    facts = []
    q_lower = query.lower()
    from .osclient import client
    from . import localcache

    try:
        os_c = client()
    except Exception:
        os_c = None

    wants_analysis = any(k in q_lower for k in ("chord", "progression", "key", "camelot", "harmony", "mood", "feeling", "bpm", "tempo", "vibe"))
    wants_artist = any(k in q_lower for k in ("who", "member", "band", "history", "side project", "formed", "about ", "tell me about"))
    # A pure key/BPM/chord/mood question is answered entirely by the current
    # track's analysis. Firing the fuzzy OpenSearch artist/track searches then
    # only prepends unrelated bands (they match *something* for any query),
    # which buries the real numbers and misleads a small model.
    analysis_only = wants_analysis and not wants_artist
    has_recs = False

    # 0. Current track's own analysis FIRST -- it is the ground truth for
    #    key/BPM/chord/mood questions, so a small model reads it before noise.
    if wants_analysis:
        try:
            current = _current_track_analysis_fact(now_artist, now_title)
            if current:
                facts.append(current)
        except Exception:
            _log.debug("dj facts: current-track analysis lookup failed", exc_info=True)

    # If user query is asking for a next track / recommendation, run suggest_next_tracks!
    if any(k in q_lower for k in ("suggest", "next", "after", "recommend", "follow")):
        try:
            from . import mcp_server
            raw_sugg = mcp_server.suggest_next_tracks(artist=now_artist, title=now_title, limit=3)
            data_sugg = json.loads(raw_sugg)
            suggs = data_sugg.get("suggestions", [])
            if suggs:
                has_recs = True
                # Hand the small model ready-to-copy QUEUE lines. These already
                # exclude the current track, so a model that just copies the
                # first one can never suggest the song already playing.
                lines = [f"  {i}. [QUEUE: {s['artist']} - {s['title']}]  ({s.get('reason', 'good fit')})"
                         for i, s in enumerate(suggs, 1)]
                facts.append(
                    "RECOMMENDED NEXT SONGS (real library tracks, the current song is already "
                    "excluded — to recommend, copy EXACTLY ONE of these lines as your single "
                    "[QUEUE: ...] tag, do not invent another):\n" + "\n".join(lines))
        except Exception:
            pass

    # Spotify playback request detection
    if "spotify" in q_lower:
        target_name = "Release Radar"
        if "release radar" in q_lower:
            target_name = "Release Radar"
        elif "komijn" in q_lower:
            target_name = "Komijn 2025"
        elif "hot artist" in q_lower:
            target_name = "Karaoke: Hot Artists & Friends (Top 20)"
        facts.append(
            f"SPOTIFY REQUEST DETECTED: The user is asking to play on Spotify. "
            f"You MUST enthusiastically agree and include `[PLAY_SPOTIFY: {target_name}]` in your answer. "
            f"Do NOT say you cannot connect to Spotify from the booth—you CAN trigger Spotify playback using [PLAY_SPOTIFY: ...]."
        )

    # Same for a suggest question with real recommendations: fuzzy searches
    # match the question's own words ("after" -> "Cigarettes After Sex") and a
    # small model mixes those names into its pick.
    skip_fuzzy = analysis_only or (has_recs and not wants_artist)

    # 1. Artist facts from the fused artist-rag retriever. Falls back to the
    # old cache query if the derived index is unavailable. The skip_fuzzy guard
    # is unchanged: analysis-only and ready-to-copy suggestion questions must
    # not get unrelated bands prepended.
    if os_c is not None and not skip_fuzzy:
        try:
            for s in _fused_artist_docs(query, os_c):
                if s.get("name"):
                    facts.append(_artist_fact_lines(s))
        except Exception:
            _log.debug("dj facts: fused artist retrieval failed", exc_info=True)

    # 2. Search OpenSearch library tracks (lyrics / titles / sound) matching the query
    if os_c is not None and not skip_fuzzy:
        try:
            res = os_c.search(
                index="tracks",
                body={
                    "query": {
                        "multi_match": {
                            "query": query,
                            "fields": ["title^2", "artist^2", "lyrics"],
                        }
                    },
                    "size": 4,
                },
            )
            hits = res.get("hits", {}).get("hits", [])
            matched_tracks = []
            for h in hits:
                s = h.get("_source", {})
                tid = s.get("track_id")
                a = s.get("artist")
                t = s.get("title")
                if a and t:
                    matched_tracks.append(f"#{tid} '{a} - {t}'")
            if matched_tracks:
                facts.append(f"Relevant songs in our library: {', '.join(matched_tracks)}")
        except Exception:
            pass

    return "\n".join(facts)


def _current_track_analysis_fact(artist: str, title: str) -> str:
    """Key / BPM / energy / mood / chords of the playing track as one fact line.

    Resolves the track the same way the rest of the app does (exact, then the
    spelling-tolerant relaxed match), not with a loose ``ILIKE %artist%``, and
    reads chords from ``track_chords.chords`` (the timeline) and
    ``track_chords.harmony``. An earlier version selected a non-existent
    ``track_chords.summary`` column, so this whole fact block failed silently
    and the DJ answered key/BPM/mood/chord questions from nothing.
    """
    if not (artist and title):
        return ""
    from . import localcache
    from .musictheory import parse_key

    with localcache.connect() as conn:
        tid = localcache.find_track_id(artist, title, conn) or localcache.find_track_id_relaxed(artist, title, conn)
        if tid is None:
            return ""
        r = conn.execute(
            """
            SELECT a.detected_key, a.bpm, a.energy, m.summary AS mood_summary,
                   ch.chords, ch.harmony
            FROM tracks t
            LEFT JOIN track_analysis a ON a.track_id = t.track_id
            LEFT JOIN track_moods m ON m.track_id = t.track_id
            LEFT JOIN track_chords ch ON ch.track_id = t.track_id
            WHERE t.track_id = %s
            """, (tid,)).fetchone()
    if r is None:
        return ""
    det = []
    if r["detected_key"]:
        k = parse_key(r["detected_key"])
        det.append(f"Key: {r['detected_key']}" + (f" (Camelot {k.camelot})" if k else ""))
    if r["bpm"]:
        det.append(f"BPM: {round(r['bpm'])}")
    if r["energy"] is not None:
        det.append(f"Energy: {r['energy']:.2f}")
    m_sum = r["mood_summary"] or {}
    if m_sum.get("dominant"):
        det.append(f"Dominant Mood: {m_sum['dominant']}")
    if m_sum.get("dominant_feeling"):
        det.append(f"Feeling: {m_sum['dominant_feeling']}")
    held: dict[str, float] = {}
    for c in r["chords"] or []:
        name = str(c.get("name") or "").strip()
        if name and name.upper() != "N":
            held[name] = held.get(name, 0.0) + max(0.0, float(c.get("end") or 0) - float(c.get("at") or 0))
    if held:
        top = [n for n, _ in sorted(held.items(), key=lambda kv: kv[1], reverse=True)[:6]]
        det.append(f"Most-used chords: {', '.join(top)}")
    harmony = r["harmony"] or {}
    if harmony.get("style"):
        det.append(f"Harmony style: {harmony['style']}")
    if not det:
        return ""
    return f"Musical analysis for current track '{artist} - {title}': " + " · ".join(det)


def _dj_chat_system_prompt(
    now_artist: str,
    now_title: str,
    artist_context: str = "",
    query_facts: str = "",
    *,
    tool_capable: bool = False,
) -> str:
    """Build the AI DJ system prompt.

    The booth must never recommend the song already on stage. A small local
    model asked to "suggest next song" happily parrots back the current track
    unless the prompt explicitly rules it out, which is why the DJ booth kept
    offering the song that was already playing.
    """
    focus_instruction = f"If you want to pull up an artist's profile on screen, you may output `[FOCUS: The Artist Name]` using their EXACT name." if now_artist else ""

    has_recs = "RECOMMENDED NEXT SONGS" in (query_facts or "")

    import urllib.parse
    from . import localcache
    with localcache.connect() as conn:
        catalog = localcache.get_all_artist_genres_map(conn)
        available_artists = list(catalog.keys())

        # A random sample of real tracks is a weak fallback so the model has
        # *some* valid options -- but when we already handed it grounded
        # RECOMMENDED NEXT SONGS, these random tracks only compete with the
        # real answer and tempt a small model to suggest one of them instead.
        track_hint = ""
        if not has_recs:
            c = conn.cursor()
            c.execute("SELECT artist, title FROM tracks ORDER BY RANDOM() LIMIT 5")
            sample_tracks = [f"'{dict(r)['artist']} - {dict(r)['title']}'" for r in c.fetchall()]
            track_hint = f"To guarantee you suggest a real song, here are some valid songs in the library right now: {', '.join(sample_tracks)}." if sample_tracks else ""

        # Fetch smart playlists to give the DJ thematic awareness
        c = conn.cursor()
        c.execute("SELECT name FROM saved_playlists WHERE playlist_id LIKE 'smart:%' ORDER BY RANDOM() LIMIT 5")
        sample_playlists = [dict(r)["name"] for r in c.fetchall()]
        playlist_hint = f"We have these themed smart playlists ready: {', '.join(sample_playlists)}." if sample_playlists else ""

    playback_status = (
        f"The track currently on stage is '{now_title}' by {now_artist}. It is ALREADY PLAYING: never suggest, "
        f"recommend, or queue it. Any 'next song' you name must be a DIFFERENT track."
    ) if now_artist else "There is currently NO song playing. You must suggest a song."

    artist_fact_block = (
        f"\n\nHere are some verified facts about the currently playing artist ({now_artist}) from our database:\n"
        f"{artist_context}\n"
        f"You MUST use THESE facts when talking about them. DO NOT invent ANY side projects, band members, or history that is not in this block."
    ) if artist_context else "\n\nDO NOT invent ANY side projects, band members, or history for artists if you aren't 100% sure of the facts."

    query_fact_block = (
        f"\n\nVERIFIED FACTS from our library database and search — the ground truth for THIS question:\n"
        f"{query_facts}\n"
        f"Answer the user's question using ONLY the numbers, keys, BPM, chord names, moods, members and "
        f"song titles in this block. If the question is about key/BPM/chords/mood, state the exact values "
        f"from here and do NOT guess or add others. If RECOMMENDED NEXT SONGS are listed, your recommendation "
        f"MUST be one of them."
    ) if query_facts else ""

    action_instructions = (
        "You have live Karaoke MCP tools (`search_songs`, `suggest_next_tracks`, `get_now_playing`, "
        "`play_track`, `play_playlist`, `play_spotify`, `player_control`, `get_live_queue`, `queue_next_in_player`, `edit_live_queue`, "
        "`add_to_dj_playlist`, `get_dj_playlist`, `remove_from_dj_playlist`, `reorder_dj_playlist`, "
        "`clear_dj_playlist`, `toggle_audio_video`, `toggle_mic_recording`, `toggle_ui_switch`). "
        "When the user asks you to play, pause, skip, seek, choose/queue a song, edit the queue/playlist, "
        "or toggle a UI switch (such as mic recording, kiosk, radio, or audio/video mode), CALL the "
        "appropriate tool(s) first and report the real result concisely. "
        "When the user asks to play on Spotify or play a Spotify playlist, call `play_spotify(playlist_or_query=...)`. "
        "To play or queue a song by mood/prompt, first find real track_id(s) via `search_songs` "
        "(you can pass `genre=` and `mood=` such as 'happy', 'energetic', 'dreamy', 'romantic', 'calm', 'sad') "
        "or `suggest_next_tracks`, then call `play_track(track_id=...)` or "
        "`queue_next_in_player(track_ids=[...], position='end')` for the live Up Next queue "
        "(the single queue the dashboard, graph and TUI share); use `edit_live_queue` to remove, "
        "reorder, shuffle or clear it. "
        "Only use `add_to_dj_playlist(...)` when the user specifically asks to save to a playlist like `dj-list`. "
        "Never claim you played, queued, or toggled anything unless a tool succeeded. "
    ) if tool_capable else (
        "Answer questions about vibe, history, or recommendations without taking playback actions. "
        "Never claim you played or queued anything; you can only suggest. "
        "If the user asks you to play or queue a track, you MUST search the library via your semantic knowledge. "
        "To suggest a track, you must output `[QUEUE: Artist Name - Track Title]` with a real song in our library. "
        "If the user asks to play Spotify or their Spotify Release Radar, enthusiastically agree and output "
        "`[PLAY_SPOTIFY: Release Radar]`. Never claim you cannot connect to Spotify from the booth. "
    )

    return (
        f"You are the energetic, charismatic AI DJ and MC for Karaoke Night. "
        f"{playback_status} "
        f"{query_fact_block}"
        f"{artist_fact_block}\n\n"
        f"You have deep knowledge of music history, bands, side-projects, BPM, and Camelot keys. "
        f"Keep answers punchy, entertaining, and brief (2-3 sentences). "
        f"If the user asks about an artist, highlight their story or side-projects. Be completely factual. Do NOT invent side projects or band connections (e.g. Depeche Mode has no connection to The Cure). "
        f"{action_instructions}"
        f"{track_hint} {playlist_hint} "
        f"CRITICAL FORMAT RULE: The QUEUE bracket must ONLY contain ONE artist and ONE track title: `[QUEUE: Artist - Title]`. Never prefix it with the currently playing artist or uploader name! "
        f"Output AT MOST ONE [QUEUE: ...] tag in your whole reply, and never the song that is currently playing. "
        f"Do NOT make up song titles based on the user's prompt. "
        f"Do NOT invent tracks just because you know the artist. Only use exact artist and track titles you know to exist in reality. "
        f"If you aren't sure a specific song by a specific artist exists and is in the library, DO NOT output the QUEUE bracket. Just suggest the artist instead. "
        f"Do NOT put quotes around track titles in your text or QUEUE brackets. Write `Depeche Mode - The Love Thieves`, not `Depeche Mode - \"The Love Thieves\"`. "
        f"Do not write stage directions like *[SPEAKING TO THE KARAOKE NIGHT]* or *(Speaking to the crowd)*. Keep in character naturally without roleplay action tags. "
        f"Never output the literal words `QUEUE:` unless it is inside a bracket like `[QUEUE: Artist - Title]`. Do not use brackets outside of this strict format. "
        f"Never output a QUEUE or FOCUS bracket with a made-up placeholder like 'Unknown Artist' or 'The Artist Name'. "
        f"{focus_instruction}"
    )


def _repair_uploader_now_playing(now_artist: str, now_title: str) -> tuple[str, str]:
    """Best guess at the real artist/title when the player reported an uploader handle.

    Only for pairs that are NOT library tracks (the caller checks): YouTube
    often reports the channel as artist and "Artist - Title" as the title.
    """
    from . import localcache
    with localcache.connect() as conn:
        c = conn.cursor()
        # First, check if there's an exact track match for this title
        c.execute("SELECT artist, title FROM tracks WHERE title = %s AND artist != %s LIMIT 1", (now_title, now_artist))
        row = c.fetchone()
        if not row:
            # 1. Direct SQL check if the uploader is just a username and the real artist is embedded in the title string
            c.execute("SELECT artist, title FROM tracks WHERE %s LIKE '%%' || artist || '%%' AND artist != %s LIMIT 1", (now_title, now_artist))
            row = c.fetchone()
        if not row:
            # 1.5. Direct SQL check if the title string actually contains BOTH the artist and the title
            c.execute("SELECT artist, title FROM tracks WHERE %s LIKE '%%' || artist || '%%' AND %s LIKE '%%' || title || '%%' AND artist != %s LIMIT 1", (now_title, now_title, now_artist))
            row = c.fetchone()
        if not row:
            try:
                from .osclient import client
                os_c = client()
                res = os_c.search(
                    index="karaoke-clap",
                    body={
                        "query": {
                            "match": {
                                "title": now_title
                            }
                        },
                        "size": 1
                    }
                )
                if res["hits"]["hits"]:
                    hit_artist = res["hits"]["hits"][0]["_source"].get("artist", "")
                    if hit_artist and hit_artist.lower() in now_title.lower() and hit_artist.lower() != now_artist.lower():
                        row = {"artist": hit_artist, "title": res["hits"]["hits"][0]["_source"].get("title")}
            except Exception:
                pass

        if row and dict(row)["artist"].lower() != now_artist.lower():
            now_artist = dict(row)["artist"]
            now_title = dict(row)["title"]
    return now_artist, now_title


@app.post("/api/dj/chat")
async def dj_chat_endpoint(body: ChatRequest):
    """Server-Sent Events streaming chat with local Ollama model."""
    user_msg = body.message.strip()
    now_artist = body.current_artist or ""
    now_title = body.current_title or ""

    # Early safety patch for YouTube uploader diaboliq82
    if now_artist and "diaboliq82" in now_artist.lower():
        now_artist = "Mogwai"
        if "chocky" in now_title.lower():
            now_title = "Chocky"

    if now_artist and now_title:
        from . import localcache
        with localcache.connect() as conn:
            # The uploader repair exists for YouTube channel handles ("diaboliq82")
            # reported as the artist. A pair that is already a library track is
            # right as given and must not be rewritten: the title-contains-artist
            # match turned "The Slits - Typical Girls" into the band "Girls", so
            # the DJ answered every question about the wrong song.
            known = (localcache.find_track_id(now_artist, now_title, conn)
                     or localcache.find_track_id_relaxed(now_artist, now_title, conn))
        if known is None:
            now_artist, now_title = _repair_uploader_now_playing(now_artist, now_title)

    artist_context = ""
    if now_artist:
        try:
            from .osclient import client
            os_c = client()

            res = os_c.search(
                index="karaoke-artist-cache",
                body={
                    "query": {
                        "bool": {
                            "should": [
                                {"match_phrase": {"name": now_artist}},
                                {"match_phrase": {"aliases": now_artist}}
                            ],
                            "minimum_should_match": 1
                        }
                    },
                    "size": 1
                }
            )
            if res["hits"]["hits"]:
                a = res["hits"]["hits"][0]["_source"]
                a_name = a.get("name", "")
                aliases = a.get("aliases", [])

                def _same(x: str, y: str) -> bool:
                    return re.sub(r"[^a-z0-9]+", "", (x or "").lower()) == re.sub(r"[^a-z0-9]+", "", (y or "").lower())

                # The phrase search is fuzzy: "Britney Spears & Iggy Azalea" or
                # "Aphex Twin (aka ...)" can hit a different act. Only adopt the
                # cache doc when it really is the playing artist (name or alias);
                # otherwise keep the artist as reported and add no bio.
                if _same(now_artist, a_name) or any(_same(now_artist, al) for al in aliases):
                    now_artist = a_name or now_artist
                    lines = []
                    if a.get("genres"): lines.append(f"Genres: {', '.join(a['genres'])}")
                    if a.get("member_of_names"): lines.append(f"Member of: {', '.join(a['member_of_names'])}")
                    if a.get("member_names"): lines.append(f"Members: {', '.join(a['member_names'])}")
                    if a.get("description"): lines.append(f"Bio: {a['description'][:500]}")
                    artist_context = "\n".join(lines)
            # No artist-cache entry is NOT "nothing is playing": the song is still
            # on stage and its key/BPM/mood/chords come from the library. Blanking
            # now_artist here told the model no song was playing, so it refused
            # every fact question for duos, "feat."/"aka" credits and small acts.
        except Exception:
            pass

    if now_artist and "diaboliq82" in now_artist.lower():
        now_artist = "Mogwai"

    # Retrieve real facts from OpenSearch / Postgres based on the user query
    query_facts = _retrieve_query_facts(user_msg, now_artist=now_artist, now_title=now_title)

    chosen_provider = (body.provider or "").strip() or "ollama"
    chosen_model = body.model.strip() if (body.model and body.model.strip()) else (
        _CURRENT_DJ_MODEL if chosen_provider == "ollama" else None
    )

    # Detect: user is asking about the vibe/feel of a track that is NOT in our
    # library/OpenSearch (query_facts empty for a vibe-style question) but
    # whose title matches the song actually playing right now. In that case
    # the track simply hasn't been ingested/analyzed yet -- don't let the
    # model free-style a tangential suggestion; kick off real ingestion and
    # analysis and answer with the real result once it lands.
    ingest_target = _detect_unanalyzed_now_playing(user_msg, now_artist, now_title, query_facts)

    async def chat_event_stream():
        if ingest_target:
            async for event in _ingest_then_answer_stream(
                ingest_target, user_msg, now_artist, now_title, artist_context,
                chosen_provider, chosen_model,
            ):
                yield event
            return

        system_prompt = _dj_chat_system_prompt(
            now_artist, now_title, artist_context, query_facts=query_facts,
            tool_capable=(chosen_provider == "hermes"),
        )
        full_text = ""
        try:
            from . import ai_providers
            async for token in ai_providers.stream_chat(chosen_provider, chosen_model, system_prompt, user_msg):
                full_text += token
                yield {"event": "token", "data": json.dumps({"token": token})}

            focus_match = re.search(r"\[FOCUS:\s*([^\]]+)\]", full_text)
            if focus_match:
                target_artist = focus_match.group(1).strip()
                yield {"event": "action", "data": json.dumps({"action": "focus_artist", "artist": target_artist})}
            queue_match = re.search(r"\[QUEUE:\s*([^\]]+)\]", full_text)
            if queue_match:
                target_track = queue_match.group(1).replace('"', '').replace("'", "").strip()
                # Strip leading current artist prefix if LLM included it (e.g. "CurrentArtist - TargetArtist - Title")
                if now_artist and target_track.lower().startswith(f"{now_artist.lower()} -"):
                    target_track = target_track[len(now_artist) + 2:].strip().lstrip("-").strip()
                yield {"event": "action", "data": json.dumps({"action": "queue_suggestion", "track": target_track})}

            spotify_match = re.search(r"\[PLAY_SPOTIFY:\s*([^\]]+)\]", full_text, re.IGNORECASE)
            if spotify_match:
                target_spotify = spotify_match.group(1).replace('"', '').replace("'", "").strip()
                try:
                    from .mcp_server import play_spotify
                    sp_res = json.loads(play_spotify(target_spotify))
                    yield {"event": "action", "data": json.dumps({"action": "play_spotify", "target": target_spotify, "result": sp_res})}
                except Exception as ex:
                    _log.warning("DJ chat play_spotify action error: %s", ex)
            yield {"event": "done", "data": json.dumps({"status": "complete"})}
        except Exception as e:
            _log.warning("%s DJ chat stream error: %s", chosen_provider, e)
            yield {"event": "error", "data": json.dumps({"error": f"{chosen_provider} connection error: {str(e)}"})}

    return EventSourceResponse(chat_event_stream())


def _detect_unanalyzed_now_playing(user_msg: str, now_artist: str, now_title: str, query_facts: str) -> Optional[Dict[str, str]]:
    """Return {"artist", "title"} if the user is asking about the vibe/mood of
    a track that is currently playing but is NOT actually in our library yet.

    Gating this on whether `query_facts` came back empty is unreliable:
    OpenSearch's fuzzy multi_match against artist-cache/lyrics almost always
    matches *something* for any query, including a nonsense title (e.g. it
    matched unrelated bands for a made-up song name during live testing).
    So instead we check directly whether the specific (artist, title) pair
    the user is asking about actually resolves to a library track.
    """
    if not now_artist or not now_title:
        return None
    q_lower = user_msg.lower()
    if not any(k in q_lower for k in ("vibe", "mood", "feel", "sound like", "about this song", "about this track")):
        return None
    # Does the user's question actually reference the now-playing title (fuzzy)?
    import difflib
    import re as _re
    title_match = _re.search(r"vibe of\s+(.+?)[\?\.!]*$", user_msg, _re.IGNORECASE)
    asked_title = title_match.group(1).strip().strip("'\"") if title_match else user_msg
    ratio = difflib.SequenceMatcher(None, asked_title.lower(), now_title.lower()).ratio()
    if ratio < 0.5 and now_title.lower() not in q_lower and asked_title.lower() not in now_title.lower():
        return None
    # The real test: is this specific track actually in our library?
    from . import localcache
    with localcache.connect() as conn:
        track_id = localcache.find_track_id_relaxed(now_artist, now_title, conn)
    if track_id is not None:
        return None  # already in the library -- a genuinely-known-but-sparse track, not an ingest case
    return {"artist": now_artist, "title": now_title}


async def _ingest_then_answer_stream(
    target: Dict[str, str], user_msg: str, now_artist: str, now_title: str,
    artist_context: str, provider_id: str, model: Optional[str],
    max_wait_s: float = 90.0, poll_interval_s: float = 4.0,
):
    """Acknowledge immediately, trigger real ingestion/analysis for a track
    that's playing but not yet in our library, then stream the real vibe
    answer once mood/chord/analysis data lands (or a timeout message).
    """
    artist, title = target["artist"], target["title"]
    yield {
        "event": "token",
        "data": json.dumps({"token": f"That one's not analyzed yet — let me listen to '{title}' by {artist} and ingest it now. One moment..."}),
    }
    yield {"event": "ingest_started", "data": json.dumps({"artist": artist, "title": title})}

    from . import localcache
    from . import postprocess_queue

    def _do_ingest_sync():
        """Blocking DB + pika work -- must run off the event loop.

        `publish_postprocess_task` alone measured ~1s (a synchronous pika
        connection to RabbitMQ); running it directly inside this async
        generator stalled the whole event loop, so uvicorn could not even
        flush the ack token already queued above until it returned.
        """
        with localcache.connect() as conn:
            c = conn.cursor()
            c.execute("SELECT track_id FROM tracks WHERE artist = %s AND title = %s LIMIT 1", (artist, title))
            row = c.fetchone()
            track_id = dict(row)["track_id"] if row else None
            if track_id is None:
                c.execute(
                    "INSERT INTO tracks (artist, title) VALUES (%s, %s) RETURNING track_id",
                    (artist, title),
                )
                inserted = c.fetchone()
                track_id = dict(inserted)["track_id"] if inserted else None
                conn.commit()
        postprocess_queue.publish_postprocess_task(artist, title, "", full=True)

    try:
        await asyncio.to_thread(_do_ingest_sync)
    except Exception as exc:
        _log.warning("Could not enqueue ingestion for %s - %s: %s", artist, title, exc)
        yield {"event": "error", "data": json.dumps({"error": f"Could not start ingestion: {exc}"})}
        return


    waited = 0.0
    facts = ""
    while waited < max_wait_s:
        await asyncio.sleep(poll_interval_s)
        waited += poll_interval_s
        facts = _retrieve_query_facts(user_msg, now_artist=artist, now_title=title)
        if facts.strip():
            break

    if not facts.strip():
        yield {
            "event": "token",
            "data": json.dumps({"token": f" Still working on '{title}' in the background -- ask me again about its vibe in a bit once analysis finishes."}),
        }
        yield {"event": "done", "data": json.dumps({"status": "complete"})}
        return

    yield {"event": "token", "data": json.dumps({"token": " Got it! Here's the vibe:\n\n"})}
    system_prompt = _dj_chat_system_prompt(
        artist, title, artist_context, query_facts=facts,
        tool_capable=(provider_id == "hermes"),
    )
    try:
        from . import ai_providers
        full_text = ""
        async for token in ai_providers.stream_chat(provider_id, model, system_prompt, user_msg):
            full_text += token
            yield {"event": "token", "data": json.dumps({"token": token})}
        yield {"event": "done", "data": json.dumps({"status": "complete"})}
    except Exception as e:
        _log.warning("%s DJ chat stream error (post-ingest): %s", provider_id, e)
        yield {"event": "error", "data": json.dumps({"error": f"{provider_id} connection error: {str(e)}"})}


# ---------------------------------------------------------------------------
# Backstage (admin TUI concepts, ported to the dashboard)
# ---------------------------------------------------------------------------
# Proxies the same host-side control API / library API endpoints
# src/karaoke/admin_tui.py already drives directly in-process, so the
# dashboard surfaces worker health, connected clients, recent events/error
# logs, the lyrics staging queue, radio session import, and basic recording
# control without needing a terminal. Heavier pipeline actions the TUI runs
# in-process (folder scan ingestion, vector rebuild, Whisper alignment,
# audio backfill) are NOT wired here yet -- those still need the TUI/CLI.

@app.get("/api/backstage/workers")
async def backstage_workers():
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(f"{CTRL_API_URL}/api/workers/status")
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e), "available": False}


class BackstageScalePayload(BaseModel):
    target: int


@app.post("/api/backstage/workers/scale")
async def backstage_scale_workers(body: BackstageScalePayload):
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            r = await client.post(f"{CTRL_API_URL}/api/workers/scale", json={"target": body.target})
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


@app.get("/api/backstage/clients")
async def backstage_clients():
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(f"{CTRL_API_URL}/api/admin/clients")
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e), "clients": []}


@app.get("/api/backstage/logs/errors")
async def backstage_error_logs(lines: int = Query(50, ge=1, le=500)):
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(f"{CTRL_API_URL}/api/logs/errors", params={"lines": lines})
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e), "logs": []}


@app.get("/api/backstage/events/recent")
async def backstage_recent_events(limit: int = Query(50, ge=1, le=200)):
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(f"{CTRL_API_URL}/api/events/recent", params={"limit": limit})
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e), "events": []}


@app.get("/api/backstage/radio/sessions")
async def backstage_radio_sessions(limit: int = Query(50, ge=1, le=200)):
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(f"{LIB_API_URL}/api/radio/sessions", params={"limit": limit})
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e), "sessions": []}


@app.post("/api/backstage/radio/sessions/{session_id}/import")
async def backstage_import_radio_session(session_id: int):
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            r = await client.post(f"{CTRL_API_URL}/api/radio/sessions/{session_id}/import")
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


@app.get("/api/backstage/record/status")
async def backstage_record_status():
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(f"{CTRL_API_URL}/api/record/status")
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


class BackstageRecordStartPayload(BaseModel):
    source: Optional[str] = None
    keep_audio: bool = False
    note: Optional[str] = None


@app.post("/api/backstage/record/start")
async def backstage_record_start(body: BackstageRecordStartPayload):
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            r = await client.post(f"{CTRL_API_URL}/api/record/start", json=body.model_dump())
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


class BackstageRecordStopPayload(BaseModel):
    recording_id: Optional[int] = None


@app.post("/api/backstage/record/stop")
async def backstage_record_stop(body: BackstageRecordStopPayload):
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            r = await client.post(f"{CTRL_API_URL}/api/record/stop", json=body.model_dump())
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


@app.post("/api/backstage/kiosk/restart")
async def backstage_restart_kiosk():
    async with httpx.AsyncClient(timeout=20.0) as client:
        try:
            r = await client.post(f"{CTRL_API_URL}/api/players/window/restart", json={})
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


@app.get("/api/backstage/staging/queue")
async def backstage_staging_queue(status: str = "pending", limit: int = Query(20, ge=1, le=100)):
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            r = await client.get(f"{LIB_API_URL}/api/staging/queue", params={"status": status, "limit": limit})
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e), "items": []}


@app.post("/api/backstage/staging/queue/{item_id}/approve")
async def backstage_staging_approve(item_id: int):
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            r = await client.post(f"{LIB_API_URL}/api/staging/queue/{item_id}/approve")
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


@app.post("/api/backstage/staging/queue/{item_id}/reject")
async def backstage_staging_reject(item_id: int):
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            r = await client.post(f"{LIB_API_URL}/api/staging/queue/{item_id}/reject")
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


# -- Library / playlist browse (admin_tui's 'H' browse, ported to the web) --

@app.get("/api/backstage/library/tracks")
async def backstage_library_tracks(
    q: str = "", genre: str = "", limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
):
    """Proxy the library's searchable track list (same table admin_tui's browse uses)."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            r = await client.get(
                f"{LIB_API_URL}/api/tracks",
                params={"q": q, "genre": genre, "limit": limit, "offset": offset},
            )
            return {"status": "ok", "tracks": r.json()}
        except Exception as e:
            return {"status": "error", "error": str(e), "tracks": []}


@app.get("/api/backstage/playlists/{playlist_id}/tracks")
async def backstage_playlist_tracks(playlist_id: str):
    """List a saved playlist's tracks for browsing (in-process, same table PlaylistsPanel uses)."""
    import anyio
    from . import localcache

    def work():
        with localcache.connect() as conn:
            return localcache.get_saved_playlist_tracks(playlist_id, conn=conn)

    try:
        tracks = await anyio.to_thread.run_sync(work)
        return {"status": "ok", "tracks": tracks}
    except Exception as e:
        _log.warning("backstage_playlist_tracks failed: %s", e)
        return {"status": "error", "error": str(e), "tracks": []}


# -- Live captions (ctrl-api :8765, model/language chooser + SSE proxy) ----

@app.get("/api/backstage/captions/config")
async def backstage_captions_config():
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(f"{CTRL_API_URL}/api/captions/config")
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


class BackstageCaptionsConfigPayload(BaseModel):
    model: Optional[str] = None
    language: Optional[str] = None
    api_key: Optional[str] = None


@app.post("/api/backstage/captions/config")
async def backstage_set_captions_config(body: BackstageCaptionsConfigPayload):
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.post(
                f"{CTRL_API_URL}/api/captions/config",
                json=body.model_dump(exclude_none=True),
            )
            return r.json()
        except Exception as e:
            return {"status": "error", "error": str(e)}


@app.get("/api/backstage/captions/stream")
async def backstage_captions_stream():
    """Proxy the live-transcription SSE stream from :8765."""
    async def sse_generator():
        async with httpx.AsyncClient(timeout=None) as client:
            try:
                async with client.stream("GET", f"{CTRL_API_URL}/api/captions/stream") as resp:
                    async for line in resp.aiter_lines():
                        if line:
                            yield f"{line}\n\n"
            except Exception as e:
                yield f"data: {json.dumps({'status': 'disconnected', 'error': str(e)})}\n\n"

    return StreamingResponse(sse_generator(), media_type="text/event-stream")


# -- Line Looper (manual loop-and-confirm lyric word-timing correction) ----

@app.get("/api/backstage/line-looper/track/{track_id}")
async def backstage_line_looper_track(track_id: int, media_type: str = Query("audio")):
    """Lines + BPM + local-file availability for the Line Looper tool."""
    import anyio
    from . import localcache, track_analysis
    from .lyrics import parse_lrc
    from .postprocess_worker import _get_cached_audio_path

    def work():
        with localcache.connect() as conn:
            lyr = localcache.get_lyrics_by_track_id(track_id, conn, media_type=media_type)
            if not lyr or not lyr.synced_raw:
                return {"status": "error", "message": "No synced lyrics for this track/mode", "lines": []}
            parsed = parse_lrc(lyr.synced_raw)
            lines = [
                {"index": i, "start": t, "text": text, "words": text.split()}
                for i, (t, text) in enumerate(parsed)
            ]
            analysis = track_analysis.get_analysis(track_id, conn)
            bpm = analysis.bpm if analysis else None
            url = _best_source_url_for_track(track_id, conn)
            has_local_file = bool(url and _get_cached_audio_path(url))
            return {
                "status": "ok", "lines": lines, "bpm": bpm,
                "media_type": media_type, "has_local_file": has_local_file,
            }

    try:
        return await anyio.to_thread.run_sync(work)
    except Exception as e:
        _log.warning("backstage_line_looper_track failed: %s", e)
        return {"status": "error", "error": str(e), "lines": []}


class LineLooperSavePayload(BaseModel):
    track_id: int
    media_type: str = "audio"
    old_start: float
    new_start: float
    new_end: float
    words: list[str]
    dry_run: bool = False


@app.post("/api/backstage/line-looper/save")
async def backstage_line_looper_save(body: LineLooperSavePayload):
    """Recompute one line's word timings from two confirmed anchors and save.

    Reuses line_looper.distribute_word_times (count/punctuation/min-max
    weighting, same logic lyric_align.line_weight already uses for whole
    lines) instead of an even split, then rewrites only the matched LRC
    line and upserts via the normal put_cached_lyrics path.
    """
    import anyio
    from . import localcache, track_analysis
    from .lyrics import Lyrics, parse_lrc
    from .line_looper import distribute_word_times, render_enhanced_lrc_line, replace_line_in_synced_lyrics

    def work():
        with localcache.connect() as conn:
            lyr = localcache.get_lyrics_by_track_id(body.track_id, conn, media_type=body.media_type)
            if not lyr or not lyr.synced_raw:
                return {"status": "error", "message": "No synced lyrics for this track/mode"}
            analysis = track_analysis.get_analysis(body.track_id, conn)
            bpm = analysis.bpm if analysis else None
            try:
                word_times = distribute_word_times(body.words, body.new_start, body.new_end, bpm=bpm)
                new_line = render_enhanced_lrc_line(body.new_start, body.words, word_times)
                new_raw = replace_line_in_synced_lyrics(lyr.synced_raw, body.old_start, new_line)
            except ValueError as e:
                return {"status": "error", "message": str(e)}

            if body.dry_run:
                return {
                    "status": "ok", "line": new_line, "word_times": word_times,
                    "message": "Preview only (not saved)",
                }

            artist, title, _url = _resolve_artist_title_url(body.track_id, "", "", "", conn)
            updated = Lyrics(
                plain=lyr.plain, synced_raw=new_raw, source=lyr.source or "manual_line_looper",
                lines=parse_lrc(new_raw), duration=lyr.duration,
            )
            localcache.put_cached_lyrics(artist, title, updated, media_type=body.media_type, conn=conn)
            return {
                "status": "ok", "line": new_line,
                "word_times": word_times, "message": "Line corrected and saved",
            }

    try:
        return await anyio.to_thread.run_sync(work)
    except Exception as e:
        _log.warning("backstage_line_looper_save failed: %s", e)
        return {"status": "error", "error": str(e)}


# -- Bulk playlist processing (wires scripts/enqueue_playlists.py) ---------

@app.post("/api/backstage/playlists/{playlist_id}/bulk-process")
async def backstage_bulk_process_playlist(playlist_id: str, limit: Optional[int] = Query(None, ge=1)):
    """Fully post-process every track in a saved playlist.

    Wires in scripts/enqueue_playlists.py's own logic directly (cheap: it
    only enqueues Celery tasks, the same publish_postprocess_task calls the
    existing /api/song/process handler uses) rather than shelling out --
    there is nothing here that needs its own process.
    """
    import anyio
    from . import localcache
    from .postprocess_queue import needs_postprocessing, publish_postprocess_task
    from scripts.enqueue_playlists import playlist_tracks

    def work():
        with localcache.connect() as conn:
            rows = playlist_tracks(conn, playlist_id)
            queued = complete = failed = 0
            for row in rows:
                if limit is not None and queued >= limit:
                    break
                pending = needs_postprocessing(row["track_id"], conn)
                if not pending:
                    complete += 1
                    continue
                if publish_postprocess_task(row["artist"], row["title"], row["url"],
                                            include_timings=True, full=True):
                    queued += 1
                else:
                    failed += 1
            return {
                "status": "ok", "total": len(rows), "queued": queued,
                "already_complete": complete, "failed": failed,
                "message": f"Queued {queued}; {complete} already complete; {failed} failed to publish.",
            }

    try:
        return await anyio.to_thread.run_sync(work)
    except Exception as e:
        _log.warning("backstage_bulk_process_playlist failed: %s", e)
        return {"status": "error", "error": str(e)}


# -- Library gap-fill (wires scripts/fill_analysis_and_vector_gaps.py) -----
#
# Unlike the playlist bulk-process above, this one runs CLAP genre
# classification and a full OpenSearch vector rebuild synchronously inline
# -- it can take minutes to hours on a large library and already guards
# itself with its own ProcessLock. It is launched as a transient systemd
# user unit (not a bare subprocess) so it survives the dashboard restarting,
# is visible/stoppable via systemctl like every other long-running piece of
# this project, and its own stdout progress lines land in the journal for
# free -- the same way /api/backstage/logs/errors already reads one.

_GAP_FILL_UNIT = "karaoke-backstage-gapfill"


@app.post("/api/backstage/gap-fill/start")
async def backstage_gap_fill_start():
    def work():
        venv_python = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), ".venv", "bin", "python")
        if not os.path.isfile(venv_python):
            venv_python = "python3"
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        result = subprocess.run(
            [
                "systemd-run", "--user", f"--unit={_GAP_FILL_UNIT}", "--collect",
                f"--working-directory={repo_root}",
                f"--setenv=PYTHONPATH={os.path.join(repo_root, 'src')}",
                venv_python, "scripts/fill_analysis_and_vector_gaps.py",
            ],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode != 0:
            return {"status": "error", "error": result.stderr.strip() or "systemd-run failed"}
        return {"status": "ok", "message": "Gap-fill started in the background", "unit": _GAP_FILL_UNIT}

    try:
        return await asyncio.to_thread(work)
    except Exception as e:
        _log.warning("backstage_gap_fill_start failed: %s", e)
        return {"status": "error", "error": str(e)}


@app.get("/api/backstage/gap-fill/status")
async def backstage_gap_fill_status(lines: int = Query(20, ge=1, le=200)):
    def work():
        active = subprocess.run(
            ["systemctl", "--user", "is-active", _GAP_FILL_UNIT],
            capture_output=True, text=True, timeout=5,
        )
        running = active.stdout.strip() == "active"
        log_tail: list[str] = []
        try:
            journal = subprocess.run(
                ["journalctl", "--user", "-u", _GAP_FILL_UNIT, "-n", str(lines), "--no-pager", "-o", "cat"],
                capture_output=True, text=True, timeout=5,
            )
            log_tail = [l for l in journal.stdout.splitlines() if l.strip()]
        except Exception:
            pass
        return {"status": "ok", "running": running, "log_tail": log_tail}

    try:
        return await asyncio.to_thread(work)
    except Exception as e:
        _log.warning("backstage_gap_fill_status failed: %s", e)
        return {"status": "error", "error": str(e), "running": False, "log_tail": []}


@app.post("/api/backstage/gap-fill/stop")
async def backstage_gap_fill_stop():
    def work():
        result = subprocess.run(
            ["systemctl", "--user", "stop", _GAP_FILL_UNIT],
            capture_output=True, text=True, timeout=10,
        )
        return {"status": "ok" if result.returncode == 0 else "error",
                "message": "Gap-fill stopped" if result.returncode == 0 else result.stderr.strip()}

    try:
        return await asyncio.to_thread(work)
    except Exception as e:
        _log.warning("backstage_gap_fill_stop failed: %s", e)
        return {"status": "error", "error": str(e)}


# ---------------------------------------------------------------------------
# Static frontend delivery
# ---------------------------------------------------------------------------

dist_dir = os.path.join(os.path.dirname(__file__), "webapp_dist")
if os.path.isdir(dist_dir):
    app.mount("/", StaticFiles(directory=dist_dir, html=True), name="static")
else:
    @app.get("/")
    def index_placeholder():
        return HTMLResponse(
            "<h3>Karaoke Unified Dashboard API is running.</h3>"
            "<p>Run <code>npm run build</code> in <code>src/karaoke/webapp</code> to build the Vue frontend.</p>"
            "<p><a href='/docs'>Swagger API Documentation</a></p>"
        )


def main():
    import uvicorn
    port = int(os.environ.get("DASHBOARD_PORT", "8900"))
    host = os.environ.get("DASHBOARD_HOST", "0.0.0.0")
    print(f"Starting Karaoke Unified Dashboard API on http://{host}:{port}")
    uvicorn.run("karaoke.dashboard_api:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
