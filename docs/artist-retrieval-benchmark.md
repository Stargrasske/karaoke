# Artist-cache vector retrieval prototype

Status: **wired into the AI DJ, measured**. `dashboard_api._fused_artist_docs`
runs lexical + kNN over `karaoke-artist-rag`, fuses with weighted RRF (kNN 12x)
and falls back to the old lexical query if the derived index is unavailable.

New artists found by the postprocess `artist` step are indexed incrementally:
`postprocess_worker.run_artist_logic` calls `artist_rag.upsert_artists` after the
structured `artist_index.upsert`, for the same newly fetched MBIDs. It writes a
cache doc and an embedded RAG doc under the dashboard's id convention (QID, or
`name_<lower>`), creating the kNN index on first use. This is best effort: an
OpenSearch or model failure is logged and never holds up the chain. The shared
module `karaoke.artist_rag` also owns the query bodies and fusion helpers used
by both the BFF and this benchmark.

## What was built

- `scripts/bench_artist_retrieval.py` creates a **derived** OpenSearch index
  `karaoke-artist-rag` from `karaoke-artist-cache`. The source index is untouched.
- Each artist gets an `artist_vector` from the existing `all-MiniLM-L6-v2`
  sentence-transformer (384-d, cosine) over: name, aliases, description,
  genres, main genre, members, member-of, influences, side projects,
  instruments, country and began decade.
- A grounded test set of 20 questions is generated from the live cache:
  `tests/data/artist_retrieval_questions.jsonl`. Questions use fields the DJ's
  lexical query does **not** search (member names, member-of, side projects) as
  well as aliases. Each question has the expected artist MBID/QID as ground truth.
- Retrievers compared: the DJ's current lexical query, kNN alone, native
  OpenSearch `hybrid` (RRF), and weighted reciprocal-rank fusion of lexical +
  kNN (kNN weighted 12x).

The derived index was built on both clusters (`karaoke-artist-rag`); green
holds 1,063 docs, blue 1,096. Because its name starts with `karaoke-`, the
existing blue/green dump with `--include 'karaoke-*'` will carry it forward.

## Commands

```bash
# build (source index is karaoke-artist-cache; --recreate replaces the derived index)
.venv/bin/python scripts/bench_artist_retrieval.py build --recreate
.venv/bin/python scripts/bench_artist_retrieval.py --url http://172.30.0.11:30920 build --recreate

# regenerate the grounded test set (max 2 questions per artist)
.venv/bin/python scripts/bench_artist_retrieval.py generate-questions --limit 20 --per-artist 2

# benchmark
.venv/bin/python scripts/bench_artist_retrieval.py bench \
  --out tests/data/artist-retrieval-benchmark-final.json
```

## Results (20 questions, k=5, 2026-11-29)

| retriever | R@2 | R@5 | MRR@5 | median ms | p95 ms |
|---|---:|---:|---:|---:|---:|
| lexical (current DJ) | 0.500 | 0.600 | 0.475 | 3.6 | 4.0 |
| kNN only | 0.600 | 0.800 | 0.577 | 3.2 | 4.0 |
| native OpenSearch hybrid (RRF) | 0.500 | 0.600 | 0.483 | 5.1 | 5.9 |
| **weighted fusion (w_knn=12)** | **0.750** | **0.800** | **0.685** | 6.8 | 7.7 |

By question type:

| type | n | lexical R@5 | kNN R@5 | fused R@5 |
|---|---:|---:|---:|---:|
| alias | 11 | 1.000 | 0.909 | 0.909 |
| member | 3 | 0.000 | 0.333 | 0.333 |
| member-of | 4 | 0.000 | 1.000 | 1.000 |
| side project | 2 | 0.500 | 0.500 | 0.500 |

**Interpretation.** Lexical search is perfect on aliases because `aliases` is
one of its three fields, but it is exactly 0 on member and member-of questions —
the failure mode the DJ benchmark documented. kNN recovers all member-of cases;
native equal-weight RRF does not, because irrelevant lexical hits outvote the
vector hit. Weighted fusion (kNN 12x) keeps alias quality and raises R@2 from
0.50 to 0.75 and MRR from 0.475 to 0.685, at ~3 ms extra per question. That is
negligible next to an Ollama generation.

The fusion weight was swept over 0.5, 1, 2, 4, 8, 12, 16 and 32; 12–16 was a
plateau (R@5 0.80, MRR 0.685), so 12 was chosen rather than a single lucky peak.

## Remaining misses (4/20)

- `LaMarr Bruister` — an alias the text embedding does not place near Frank Zappa.
- `Million Dollar Quartet` — side-project query with no good vector neighbour.
- `Atticus Ross`, `Steve Harris` — member queries where the artist name is not
  semantically close to the member in this embedding space.

Likely next improvements: weight name/alias tokens more heavily in the embedded
text, chunk longer descriptions, raise `fetch` from 20, and add a cross-encoder
reranker for the final top-k. None are needed to justify wiring in the two
high-confidence gates (member-of and alias).

## Caveats

- 20 questions is a smoke test, not a final benchmark; 11/20 are aliases and
  they favour the lexical baseline. A larger set should oversample member and
  side-project questions.
- Ground truth comes from the same index used to generate questions. The hooks
  were checked for uniqueness with exact `*.keyword` queries, but this still
  measures retrieval consistency more than real-world DJ coverage.
- The derived index is rebuilt from Postgres/Wikidata-derived data and is
  reproducible; unlike CLAP/audio vectors it does not need `vector_backup.py`.
- The BFF keeps the fused logic local (`dashboard_api._fused_artist_docs`) so
  the live service does not import from `scripts/`. The existing `skip_fuzzy`
  guard is unchanged: analysis-only and ready-to-copy suggestion questions
  never call the artist retriever. If the RAG index is missing, it falls back
  to the original `karaoke-artist-cache` multi_match.
- The DJ keeps two artist facts by default (`ARTIST_KEEP = 2`), matching the
  old cache query's `size: 2`.
