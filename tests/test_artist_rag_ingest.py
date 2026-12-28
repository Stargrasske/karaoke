"""Incremental artist-rag indexing for the postprocess ingest flow."""
from __future__ import annotations

import importlib
from typing import Any

import pytest

from karaoke import artist_index, artist_rag, postprocess_worker


class FakeIndices:
    def __init__(self, existing: set[str] | None = None):
        self.existing = set(existing or ())
        self.created: list[tuple[str, dict[str, Any]]] = []

    def exists(self, index: str) -> bool:
        return index in self.existing

    def create(self, index: str, body: dict[str, Any]) -> None:
        self.created.append((index, body))
        self.existing.add(index)

    def get_mapping(self, index: str) -> dict[str, Any]:
        return {index: {"mappings": {"properties": {"name": {"type": "text"}}}}}


class FakeOS:
    def __init__(self, existing: set[str] | None = None):
        self.indices = FakeIndices(existing)
        self.indexed: list[tuple[str, str, dict[str, Any]]] = []

    def index(self, index: str, id: str, body: dict[str, Any]) -> None:
        self.indexed.append((index, id, body))


def test_ensure_rag_index_creates_knn_index(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOS()
    monkeypatch.setattr(artist_rag, "embed_dim", lambda: 384)
    artist_rag.ensure_index(fake)
    assert fake.indices.created
    index, body = fake.indices.created[0]
    assert index == artist_rag.RAG_INDEX
    assert body["settings"]["index"]["knn"] is True
    vector = body["mappings"]["properties"][artist_rag.VECTOR_FIELD]
    assert vector["dimension"] == 384
    assert vector["method"]["space_type"] == "cosinesimil"


def test_upsert_artists_writes_cache_and_vector_docs(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOS({artist_rag.RAG_INDEX, artist_rag.CACHE_INDEX})
    doc = {
        "mbid": "mbid-1", "name": "Test Artist", "wikidata": "Q42",
        "aliases": ["Testy"], "description": "A test band", "genres": ["rock"],
        "member_names": ["Member One"], "member_of_names": [], "side_projects": [],
    }
    monkeypatch.setattr(artist_index, "build_documents",
                        lambda conn, mbids=None: [doc] if mbids == ["mbid-1"] else [])
    monkeypatch.setattr(artist_rag, "embed_text", lambda text: [0.25] * 384)

    written = artist_rag.upsert_artists(object(), fake, ["mbid-1"])

    assert written == 1
    assert [(idx, doc_id) for idx, doc_id, _ in fake.indexed] == [
        (artist_rag.CACHE_INDEX, "Q42"), (artist_rag.RAG_INDEX, "Q42")]
    assert fake.indexed[-1][2]["artist_vector"] == [0.25] * 384


def test_run_artist_logic_upserts_rag_for_new_artists(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[list[str]] = []

    monkeypatch.setattr("karaoke.artist_identity.resolve_track",
                        lambda track_id, conn, musicbrainz: ("resolved", ["mbid-1"]))
    monkeypatch.setattr("karaoke.artist_wikidata.run",
                        lambda conn, wikidata, mbids, out: None)
    monkeypatch.setattr("karaoke.artist_identity.derive_artist_genres",
                        lambda conn, artists: None)
    monkeypatch.setattr("karaoke.artist_index.upsert",
                        lambda conn, os_client, mbids: 1)
    monkeypatch.setattr("karaoke.osclient.client", lambda: object())
    monkeypatch.setattr(artist_rag, "upsert_artists",
                        lambda conn, os_client, mbids: captured.append(mbids) or len(mbids))

    status = postprocess_worker.run_artist_logic(7, object())

    assert status == "resolved"
    assert captured == [["mbid-1"]]
