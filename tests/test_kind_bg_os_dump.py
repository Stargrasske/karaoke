"""Tests for scripts/kind_bg/os_dump.py -- sanitiser, round-trip, count mismatch.

Uses an in-memory fake OpenSearch client so no cluster is required.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "os_dump", Path(__file__).resolve().parent.parent / "scripts" / "kind_bg" / "os_dump.py"
)
os_dump = importlib.util.module_from_spec(_SPEC)
sys.modules["os_dump"] = os_dump
_SPEC.loader.exec_module(os_dump)


def test_sanitise_drops_volatile_keeps_knn():
    raw = {"index": {"uuid": "abc", "creation_date": "1", "provided_name": "x",
                     "version": {"created": "1"}, "knn": "true",
                     "number_of_shards": "1", "analysis": {"analyzer": {}}}}
    out = os_dump.sanitise_settings(raw)["index"]
    assert "uuid" not in out and "creation_date" not in out
    assert "provided_name" not in out and "version" not in out
    assert out["knn"] == "true"
    assert out["number_of_shards"] == "1"
    assert out["analysis"] == {"analyzer": {}}


class FakeIndices:
    def __init__(self, store):
        self.store = store

    def get(self, index="*", expand_wildcards="open"):
        return {k: {} for k in self.store}

    def get_settings(self, index):
        return {index: {"settings": {"index": {"uuid": "u", "number_of_shards": "1"}}}}

    def get_mapping(self, index):
        return {index: {"mappings": {"properties": {"f": {"type": "keyword"}}}}}

    def get_alias(self, index):
        return {index: {"aliases": {}}}

    def exists(self, index):
        return index in self.store

    def create(self, index, body):
        self.store.setdefault(index, {})

    def delete(self, index):
        self.store.pop(index, None)

    def refresh(self, index):
        pass


class FakeClient:
    """Minimal stand-in supporting scan()/bulk() via a dict-of-dicts store."""

    def __init__(self, store):
        self.store = store  # {index: {id: source}}
        self.indices = FakeIndices(store)

    def count(self, index):
        return {"count": len(self.store.get(index, {}))}


def _patch_helpers(monkeypatch, store):
    def fake_scan(client, index, query=None, size=1000, preserve_order=False, _source=True):
        for _id, src in store.get(index, {}).items():
            yield {"_id": _id, "_source": src}

    def fake_bulk(client, actions, chunk_size=1000, raise_on_error=False, refresh=False):
        n = 0
        for a in actions:
            store.setdefault(a["_index"], {})[a["_id"]] = a["_source"]
            n += 1
        return n, []

    import types
    helpers = types.ModuleType("opensearchpy.helpers")
    helpers.scan = fake_scan
    helpers.bulk = fake_bulk
    monkeypatch.setitem(sys.modules, "opensearchpy.helpers", helpers)


def test_round_trip_reproduces_docs(tmp_path, monkeypatch):
    src_store = {
        "tracks": {"1": {"t": "a"}, "2": {"t": "b"}},
        "clap": {"x": {"v": [0.1, 0.2]}},
        ".kibana_1": {"k": {"ok": True}},
    }
    _patch_helpers(monkeypatch, src_store)
    rc = os_dump.dump(FakeClient(src_store), tmp_path, include=[".kibana_1", "tracks", "clap"], exclude=[])
    assert rc == 0
    dst_store: dict = {}
    _patch_helpers(monkeypatch, dst_store)
    rc = os_dump.load(FakeClient(dst_store), tmp_path, indices=None, recreate=True)
    assert rc == 0
    assert dst_store["tracks"] == src_store["tracks"]
    assert dst_store["clap"] == src_store["clap"]
    assert dst_store[".kibana_1"] == src_store[".kibana_1"]


def test_count_mismatch_exits_nonzero(tmp_path, monkeypatch):
    src_store = {"tracks": {"1": {"t": "a"}, "2": {"t": "b"}}}
    _patch_helpers(monkeypatch, src_store)
    assert os_dump.dump(FakeClient(src_store), tmp_path, include=["tracks"], exclude=[]) == 0

    # bulk that silently drops one doc -> loaded count < wanted -> rc 1
    def lossy_bulk(client, actions, chunk_size=1000, raise_on_error=False, refresh=False):
        acts = list(actions)[:-1]
        for a in acts:
            client.store.setdefault(a["_index"], {})[a["_id"]] = a["_source"]
        return len(acts), []

    import types
    helpers = sys.modules["opensearchpy.helpers"]
    helpers.bulk = lossy_bulk
    dst_store: dict = {}
    assert os_dump.load(FakeClient(dst_store), tmp_path, indices=None, recreate=True) == 1
