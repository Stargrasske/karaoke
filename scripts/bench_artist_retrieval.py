#!/usr/bin/env python3
"""Prototype: embedding-based retrieval for the DJ artist cache.

Three commands:

    build              create karaoke-artist-rag from the cache, with artist vectors
    generate-questions derive a grounded retrieval test set from the source cache
    bench              compare lexical / kNN / hybrid retrieval on that set

The lexical query is the one the DJ actually uses in
``dashboard_api._retrieve_query_facts``. No LlamaIndex is involved.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from karaoke.artist_rag import (  # noqa: E402
    CACHE_INDEX as SOURCE_INDEX,
    RAG_INDEX,
    VECTOR_FIELD,
    MODEL,
    embedding_text,
    lexical_body,
    knn_body,
    hybrid_body,
    rank_of,
    fused_rank,
)

DEFAULT_URL = os.environ.get("OPENSEARCH_URL", "http://os.active.karaoke.internal:30920")
QUESTIONS = REPO / "tests" / "data" / "artist_retrieval_questions.jsonl"


def _request(url: str, method: str, path: str, body: Any = None,
             raw: str | None = None) -> dict[str, Any]:
    import urllib.error
    import urllib.request

    from karaoke.osclient import auth_header

    data = raw.encode() if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(
        f"{url.rstrip('/')}{path}", data=data, method=method,
        headers={"Content-Type": "application/x-ndjson" if raw is not None else "application/json", **auth_header()},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            text = resp.read().decode()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()[:600]
        raise RuntimeError(f"OpenSearch {method} {path} -> {exc.code}: {detail}") from exc
    return json.loads(text) if text else {}


def _search(url: str, body: dict[str, Any], size: int = 2000,
            index: str = RAG_INDEX) -> list[dict[str, Any]]:
    return _request(url, "POST", f"/{index}/_search?size={size}", body).get("hits", {}).get("hits", [])


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested)
# ---------------------------------------------------------------------------

def metrics(ranks: list[int | None], k: int = 5) -> dict[str, float]:
    """Recall@k and MRR@k from 1-based ranks (None = not retrieved)."""
    if not ranks:
        return {"recall": 0.0, "mrr": 0.0, "n": 0}
    hits = [r for r in ranks if r is not None and r <= k]
    return {
        "recall": round(len(hits) / len(ranks), 3),
        "mrr": round(sum(1.0 / r for r in hits) / len(ranks), 3),
        "n": len(ranks),
    }


def load_questions(path: Path) -> list[dict[str, str]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# Cluster commands
# ---------------------------------------------------------------------------

def cmd_build(args: argparse.Namespace) -> None:
    from karaoke.embed import embed_batch, embed_dim

    dim = embed_dim()
    if dim <= 0:
        raise SystemExit("embedding model did not produce a vector")

    exists = True
    try:
        _request(args.url, "GET", f"/{RAG_INDEX}/_settings")
    except RuntimeError:
        exists = False
    if exists:
        if not args.recreate:
            raise SystemExit(f"{RAG_INDEX} already exists; pass --recreate to rebuild it")
        _request(args.url, "DELETE", f"/{RAG_INDEX}")
        print(f"removed previous derived index {RAG_INDEX}")

    mapping = _request(args.url, "GET", f"/{SOURCE_INDEX}/_mapping")
    props = dict(mapping[SOURCE_INDEX]["mappings"].get("properties", {}))
    props[VECTOR_FIELD] = {
        "type": "knn_vector", "dimension": dim,
        "method": {"name": "hnsw", "space_type": "cosinesimil", "engine": "lucene"},
    }
    props["embedding_model"] = {"type": "keyword"}
    props["embedded_at"] = {"type": "date"}
    _request(args.url, "PUT", f"/{RAG_INDEX}", {
        "settings": {"index": {"knn": True, "number_of_shards": 1, "number_of_replicas": 0}},
        "mappings": {"properties": props},
    })
    print(f"created {RAG_INDEX}: {VECTOR_FIELD} dimension={dim}")

    hits = _search(args.url, {"query": {"match_all": {}},
                              "sort": [{"track_count": {"order": "desc", "missing": -1}}]},
                   size=args.pool, index=SOURCE_INDEX)
    print(f"backfilling {len(hits)} artist docs...")
    done = 0
    for start in range(0, len(hits), args.batch):
        batch = hits[start:start + args.batch]
        texts = [embedding_text(h["_source"]) for h in batch]
        vectors = embed_batch(texts)
        lines = []
        now = datetime.now(timezone.utc).isoformat()
        for hit, vector in zip(batch, vectors):
            doc = dict(hit["_source"])
            doc.update({VECTOR_FIELD: vector, "embedding_model": MODEL, "embedded_at": now})
            lines.append(json.dumps({"index": {"_index": RAG_INDEX, "_id": hit["_id"]}}))
            lines.append(json.dumps(doc, ensure_ascii=False))
        _request(args.url, "POST", "/_bulk?refresh=true", raw="\n".join(lines) + "\n")
        done += len(batch)
        print(f"  {done}/{len(hits)}", flush=True)
    print(f"done: {done} vectors written to {RAG_INDEX}")


def _unique_hook(url: str, hook: str, expected: str) -> bool:
    body = {
        "size": 5,
        "_source": False,
        "query": {"bool": {"should": [
            {"term": {"name.keyword": hook}},
            {"term": {"aliases.keyword": hook}},
            {"term": {"member_names.keyword": hook}},
            {"term": {"member_of_names.keyword": hook}},
            {"term": {"side_projects.name.keyword": hook}},
        ], "minimum_should_match": 1}},
    }
    hits = _search(url, body, size=5, index=SOURCE_INDEX)
    return len(hits) == 1 and hits[0]["_id"] == expected


def cmd_generate_questions(args: argparse.Namespace) -> None:
    hits = _search(args.url, {
        "_source": ["name", "aliases", "description", "genres", "member_names",
                    "member_of_names", "side_projects", "track_count"],
        "query": {"match_all": {}},
        "sort": [{"track_count": "desc"}],
    }, size=args.pool, index=SOURCE_INDEX)
    rows: list[dict[str, str]] = []
    per_artist: dict[str, int] = {}
    for hit in hits:
        if len(rows) >= args.limit:
            break
        src = hit["_source"]
        expected = hit["_id"]
        name = (src.get("name") or "").strip()
        candidates: list[tuple[str, str, str]] = []
        for hook in (src.get("member_names") or [])[:3]:
            candidates.append(("member", str(hook), f"Which act has {hook} as a member?"))
        for hook in (src.get("member_of_names") or [])[:3]:
            candidates.append(("member_of", str(hook), f"Which artist was a member of {hook}?"))
        for item in (src.get("side_projects") or [])[:3]:
            hook = str(item.get("name") or "").strip()
            if hook:
                candidates.append(("side_project", hook, f"Tell me about the side project {hook}."))
        for hook in (src.get("aliases") or [])[:8]:
            hook = str(hook).strip()
            if hook and hook.casefold() != name.casefold() and len(hook) > 5:
                candidates.append(("alias", hook, f"Who is also known as {hook}?"))

        for kind, hook, question in candidates:
            if len(rows) >= args.limit:
                break
            if per_artist.get(expected, 0) >= args.per_artist:
                break
            if hook.casefold() in name.casefold() or name.casefold() in hook.casefold():
                continue
            if not _unique_hook(args.url, hook, expected):
                continue
            rows.append({"question": question, "type": kind, "hook": hook,
                         "expected_id": expected, "expected_name": name})
            per_artist[expected] = per_artist.get(expected, 0) + 1
    if len(rows) < args.limit:
        raise SystemExit(f"only generated {len(rows)} unique questions (wanted {args.limit})")
    QUESTIONS.parent.mkdir(parents=True, exist_ok=True)
    QUESTIONS.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                         encoding="utf-8")
    from collections import Counter
    print(f"wrote {len(rows)} questions to {QUESTIONS}")
    print(dict(Counter(r["type"] for r in rows)))


def cmd_bench(args: argparse.Namespace) -> None:
    from karaoke.embed import embed_text

    rows = load_questions(args.questions)
    fetch = max(args.k, args.fetch)
    names = ("lexical", "knn", "hybrid", "fused")
    print(f"benchmarking {len(rows)} questions, k={args.k}, fetch={fetch}, w_knn={args.knn_weight}")
    results: dict[str, list[dict[str, Any]]] = {name: [] for name in names}
    for row in rows:
        vec = embed_text(row["question"])
        t0 = time.perf_counter()
        lex_hits = _search(args.url, lexical_body(row["question"], fetch), size=fetch)
        lex_ms = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        knn_hits = _search(args.url, knn_body(vec, fetch), size=fetch)
        knn_ms = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        try:
            hybrid_hits = _search(args.url, hybrid_body(row["question"], vec, args.k), size=args.k)
        except RuntimeError as exc:
            if "hybrid" not in str(exc):
                raise
            hybrid_hits = _search(args.url, {"size": args.k, "_source": False,
                                             "query": {"bool": {"should": [
                                                 lexical_body(row["question"], args.k)["query"],
                                                 knn_body(vec, args.k)["query"],
                                             ]}}}, size=args.k)
        hybrid_ms = (time.perf_counter() - t0) * 1000

        expected = row["expected_id"]
        ranks = {
            "lexical": rank_of(lex_hits[:args.k], expected),
            "knn": rank_of(knn_hits[:args.k], expected),
            "hybrid": rank_of(hybrid_hits, expected),
            "fused": fused_rank([h["_id"] for h in lex_hits], [h["_id"] for h in knn_hits],
                                expected, k=args.k, w_knn=args.knn_weight),
        }
        timings = {"lexical": lex_ms, "knn": knn_ms, "hybrid": hybrid_ms,
                   "fused": lex_ms + knn_ms}
        for name in names:
            results[name].append({
                "rank": ranks[name], "ms": timings[name], "type": row["type"],
                "question": row["question"], "expected": row["expected_name"],
            })
        print(f"  {row['question']} -> " +
              " ".join(f"{n}={ranks[n]}" for n in names))

    summary = {}
    for name, items in results.items():
        ranks = [i["rank"] for i in items]
        latencies = [i["ms"] for i in items]
        summary[name] = {
            **metrics(ranks, args.k),
            "recall@2": metrics(ranks, 2)["recall"],
            "median_ms": round(statistics.median(latencies), 1),
            "p95_ms": round(sorted(latencies)[int(0.95 * (len(latencies) - 1))], 1),
            "by_type": {
                typ: metrics([i["rank"] for i in items if i["type"] == typ], args.k)
                for typ in sorted({i["type"] for i in items})
            },
        }
    report = {"generated": datetime.now(timezone.utc).isoformat(),
              "source_index": SOURCE_INDEX, "index": RAG_INDEX, "model": MODEL,
              "k": args.k, "fetch": fetch, "w_knn": args.knn_weight,
              "questions": rows, "summary": summary, "details": results}
    out = Path(args.out) if args.out else REPO / "tests" / "data" / "artist-retrieval-benchmark-latest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== summary ===")
    print(f"{'retriever':10} {'R@2':>6} {'R@5':>6} {'MRR@5':>7} {'median ms':>10} {'p95 ms':>8}")
    for name, s in summary.items():
        print(f"{name:10} {s['recall@2']:6.3f} {s['recall']:6.3f} {s['mrr']:7.3f} "
              f"{s['median_ms']:10.1f} {s['p95_ms']:8.1f}")
    print(f"\nreport: {out}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", default=DEFAULT_URL, help="OpenSearch base URL")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("build", help="create the derived vector index from the artist cache")
    p.add_argument("--batch", type=int, default=100)
    p.add_argument("--pool", type=int, default=2000)
    p.add_argument("--recreate", action="store_true", help="delete and rebuild the derived index")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("generate-questions", help="derive grounded questions from the live index")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--per-artist", type=int, default=2)
    p.add_argument("--pool", type=int, default=300)
    p.set_defaults(func=cmd_generate_questions)

    p = sub.add_parser("bench", help="compare lexical / kNN / hybrid / fused retrieval")
    p.add_argument("--questions", type=Path, default=QUESTIONS)
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--fetch", type=int, default=20, help="candidates fetched for fusion")
    p.add_argument("--knn-weight", type=float, default=12.0, help="RRF weight on the kNN list")
    p.add_argument("--out", type=Path, default=None)
    p.set_defaults(func=cmd_bench)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
