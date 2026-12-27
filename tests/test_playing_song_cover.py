"""The dashboard's player card: its state comes from the stage stream a dashboard page already has open, and its
artwork is read from the player's file on this host (or fetched directly), so a slow stage API does not blank it.
library=0 on the stage API never sends a library cover."""
import asyncio
import json
import time

import httpx
import pytest
from fastapi import HTTPException

from karaoke import ctrl_api
from karaoke import dashboard_api as da

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def test_library_off_is_a_404_when_the_song_has_no_readable_art(tmp_path):
    with pytest.raises(HTTPException) as exc:
        ctrl_api.get_mood_cover_image(mood="neutral", art_url=str(tmp_path / "missing.jpg"), library=False)
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        ctrl_api.get_mood_cover_image(mood="neutral", art_url=None, library=False)
    assert exc.value.status_code == 404


class _Resp:
    def __init__(self, status=200, body=None, content=b"", ctype="image/png"):
        self.status_code = status
        self._body = body
        self.content = content
        self.headers = {"content-type": ctype}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPError(f"status {self.status_code}")


class _Client:
    script: list = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None):
        item = _Client.script.pop(0)   # an empty script means an unexpected call to the stage API: fails the test
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def fresh_dashboard(monkeypatch):
    monkeypatch.setattr(da.httpx, "AsyncClient", _Client)
    monkeypatch.setattr(da, "_stage_state_last", {})
    monkeypatch.setattr(da, "_stage_state_at", 0.0)
    monkeypatch.setattr(da, "_artwork_cache", {})
    _Client.script = []
    yield


def _state(art_url, title="T"):
    return {"artist": "A", "title": title, "art_url": art_url}


def test_the_stream_state_answers_without_asking_the_stage_api(fresh_dashboard):
    da._note_stage_line("data: " + json.dumps(dict(_state("file:///x.png"), status="Playing")))
    _Client.script = []
    out = asyncio.run(da.get_stage_state())
    assert out["title"] == "T" and "stale" not in out


def test_a_stream_line_that_is_not_a_state_is_ignored(fresh_dashboard):
    da._note_stage_line('data: {"status": "disconnected", "error": "gone"}')
    assert da._stage_state_last == {}


def test_the_last_state_is_served_marked_stale_when_the_stage_api_is_slow(fresh_dashboard):
    _Client.script = [_Resp(200, body=dict(_state("file:///x.png"), status="Playing")), httpx.ReadTimeout("slow")]
    first = asyncio.run(da.get_stage_state())
    assert first["title"] == "T" and "stale" not in first
    da._stage_state_at = time.time() - 10   # older than the fresh window, inside the keep window
    second = asyncio.run(da.get_stage_state())
    assert second["title"] == "T" and second["art_url"] == "file:///x.png" and second["stale"] is True


def test_the_standby_screen_shows_only_when_no_state_was_ever_received(fresh_dashboard):
    _Client.script = [httpx.ReadTimeout("slow")]
    assert asyncio.run(da.get_stage_state())["title"] == "Waiting for playback..."


def test_artwork_is_read_from_the_players_file_without_asking_the_stage_api(tmp_path, fresh_dashboard):
    art = tmp_path / "cover.png"
    art.write_bytes(PNG)
    da._note_stage_line("data: " + json.dumps(_state(art.as_uri())))
    ok = asyncio.run(da.player_artwork())
    assert ok.body == PNG and ok.media_type == "image/png"


def test_the_kept_bytes_answer_after_the_file_is_gone(tmp_path, fresh_dashboard):
    art = tmp_path / "cover.png"
    art.write_bytes(PNG)
    da._note_stage_line("data: " + json.dumps(_state(art.as_uri())))
    asyncio.run(da.player_artwork())
    art.unlink()
    assert asyncio.run(da.player_artwork()).body == PNG


def test_a_file_that_is_not_an_image_is_not_sent(tmp_path, fresh_dashboard):
    art = tmp_path / "notes.txt"
    art.write_bytes(b"not an image at all")
    da._note_stage_line("data: " + json.dumps(_state(art.as_uri())))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(da.player_artwork())
    assert exc.value.status_code == 404


def test_a_missing_file_is_a_404(tmp_path, fresh_dashboard):
    da._note_stage_line("data: " + json.dumps(_state((tmp_path / "gone.png").as_uri())))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(da.player_artwork())
    assert exc.value.status_code == 404


def test_http_artwork_is_fetched_once_and_kept(fresh_dashboard):
    url = "https://example.test/cover.png"
    da._note_stage_line("data: " + json.dumps(_state(url)))
    _Client.script = [_Resp(200, content=PNG)]
    assert asyncio.run(da.player_artwork()).body == PNG
    _Client.script = []
    assert asyncio.run(da.player_artwork()).body == PNG


def test_no_state_is_a_404(fresh_dashboard):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(da.player_artwork())
    assert exc.value.status_code == 404
