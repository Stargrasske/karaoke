"""Incremental text-vector indexing for the DJ's artist cache.

The postprocess ``artist`` step writes structured documents to
``karaoke-artists``. New artists also need a cache document (used by the DJ
profile) and a derived ``karaoke-artist-rag`` document with an embedding, so the
fused retriever can find them before the next full rebuild.
"""
from __future__ import annotations

import time
from typing import Any

from .logger import log

CACHE_INDEX = "karaoke-artist-cache"
RAG_INDEX = "karaoke-artist-rag"
VECTOR_FIELD = "artist_vector"
MODEL = "all-MiniLM-L6-v2"

# Shared with the DJ's fused retriever.
FETCH = 20
KEEP = 2
W_KNN = 12.0
RRF = 60


def embed_dim() -> int:
    from .embed import embed_dim as _embed_dim

    return _embed_dim()


def embed_text(text: str) -> list[float]:
    from .embed import embed_text as _embed_text

    return _embed_text(text)


def embedding_text(src: dict[str, Any], *, limit: int = 1400) -> str:
    """Natural-language text describing an artist beyond just its name."""
    def values(key: str, n: int) -> list[str]:
        return [str(x).strip() for x in (src.get(key) or [])[:n] if str(x).strip()]

    side = [str(x.get("name") or "").strip() for x in (src.get("side_projects") or [])[:5]]
    parts = [
        str(src.get("name") or ""),
        *values("aliases", 6),
        str(src.get("description") or "")[:300],
        "Genres: " + ", ".join(values("genres", 6)) if src.get("genres") else "",
        "Main genre: " + str(src.get("main_genre")) if src.get("main_genre") else "",
        "Members: " + ", ".join(values("member_names", 8)) if src.get("member_names") else "",
        "Member of: " + ", ".join(values("member_of_names", 8)) if src.get("member_of_names") else "",
        "Influenced by: " + ", ".join(values("influenced_by_names", 5)) if src.get("influenced_by_names") else "",
        "Side projects: " + ", ".join(side) if side else "",
        "Instruments: " + ", ".join(values("instruments", 5)) if src.get("instruments") else "",
        "Country: " + str(src.get("country")) if src.get("country") else "",
        "Formed/born: " + str(src.get("began_decade")) if src.get("began_decade") else "",
    ]
    seen: set[str] = set()
    kept = []
    for part in parts:
        part = " ".join(part.split())
        if part and part.casefold() not in seen:
            seen.add(part.casefold())
            kept.append(part)
    return ". ".join(kept)[:limit]


def lexical_body(query: str, size: int, source: list[str] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "size": size,
        "query": {"multi_match": {"query": query,
                                  "fields": ["name^3", "aliases^2", "description"],
                                  "type": "best_fields"}},
    }
    if source is not None:
        body["_source"] = source
    return body


def knn_body(vec: list[float], size: int, source: list[str] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "size": size,
        "query": {"knn": {VECTOR_FIELD: {"vector": vec, "k": size}}},
    }
    if source is not None:
        body["_source"] = source
    return body


def hybrid_body(query: str, vec: list[float], size: int,
                source: list[str] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "size": size,
        "query": {"hybrid": {
            "queries": [lexical_body(query, size)["query"], knn_body(vec, size)["query"]],
            "rank_constant": RRF,
        }},
    }
    if source is not None:
        body["_source"] = source
    return body


def rank_of(hits: list[dict[str, Any]], expected: str) -> int | None:
    for i, hit in enumerate(hits, 1):
        if hit.get("_id") == expected:
            return i
    return None


def fused_ids(lex_ids: list[str], knn_ids: list[str], *,
              w_lex: float = 1.0, w_knn: float = W_KNN) -> list[str]:
    """Weighted reciprocal-rank fusion of two ranked id lists."""
    scores: dict[str, float] = {}
    for rank, doc_id in enumerate(lex_ids, 1):
        scores[doc_id] = scores.get(doc_id, 0.0) + w_lex / (RRF + rank)
    for rank, doc_id in enumerate(knn_ids, 1):
        scores[doc_id] = scores.get(doc_id, 0.0) + w_knn / (RRF + rank)
    return sorted(scores, key=lambda doc_id: -scores[doc_id])


def fused_rank(lex_ids: list[str], knn_ids: list[str], expected: str, *,
               k: int = KEEP, w_lex: float = 1.0, w_knn: float = W_KNN) -> int | None:
    """Rank of ``expected`` in the fused list, or None outside the top k."""
    ordered = fused_ids(lex_ids, knn_ids, w_lex=w_lex, w_knn=w_knn)[:k]
    return ordered.index(expected) + 1 if expected in ordered else None


def ensure_index(os_client: Any) -> None:
    """Create the derived kNN index if it does not exist yet."""
    if os_client.indices.exists(index=RAG_INDEX):
        return
    mapping = os_client.indices.get_mapping(index=CACHE_INDEX)
    props = dict(mapping[CACHE_INDEX]["mappings"].get("properties", {}))
    props[VECTOR_FIELD] = {
        "type": "knn_vector", "dimension": embed_dim(),
        "method": {"name": "hnsw", "space_type": "cosinesimil", "engine": "lucene"},
    }
    props["embedding_model"] = {"type": "keyword"}
    props["embedded_at"] = {"type": "date"}
    os_client.indices.create(index=RAG_INDEX, body={
        "settings": {"index": {
            "knn": True, "number_of_shards": 1, "number_of_replicas": 0,
        }},
        "mappings": {"properties": props},
    })


def doc_id(doc: dict[str, Any]) -> str:
    """Stable id matching the dashboard's artist-cache convention."""
    qid = str(doc.get("wikidata") or "").strip()
    if qid:
        return qid
    return f"name_{str(doc.get('name') or '').strip().lower()}"


def upsert_artists(conn: Any, os_client: Any, mbids: list[str]) -> int:
    """Write new artists to the cache and the derived RAG index.

    Best effort: a missing OpenSearch cluster or model never holds up the
    postprocess chain. Returns how many artists got both documents.
    """
    if not mbids:
        return 0
    from . import artist_index

    try:
        docs = artist_index.build_documents(conn, mbids=mbids)
        ensure_index(os_client)
    except Exception:
        log.warning("artist rag: could not prepare index for %s", mbids, exc_info=True)
        return 0

    written = 0
    now = int(time.time())
    for doc in docs:
        identifier = doc_id(doc)
        cache_doc = dict(doc)
        cache_doc.setdefault("cached_at", now)
        cache_doc["updated_at"] = now
        try:
            os_client.index(index=CACHE_INDEX, id=identifier, body=cache_doc)
            rag_doc = dict(cache_doc)
            rag_doc[VECTOR_FIELD] = embed_text(embedding_text(doc))
            rag_doc["embedding_model"] = MODEL
            rag_doc["embedded_at"] = now
            os_client.index(index=RAG_INDEX, id=identifier, body=rag_doc)
            written += 1
        except Exception:
            log.warning("artist rag: upsert failed for %s", identifier, exc_info=True)
    return written
