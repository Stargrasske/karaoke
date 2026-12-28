# RAG grounding for small LLMs

How karaoke's AI DJ makes 0.6B-3B local models answer factual questions about the playing song correctly. Instead of fine-tuning, it retrieves facts from the library (Postgres analysis, mood and chord timelines, the OpenSearch artist cache, CLAP-based next-song candidates) and injects them into the system prompt. The measured effect is in [Choosing the AI DJ model (benchmark)](../dj-model-benchmark.md).

## What made the difference

Prompt and retrieval shape mattered more than model size:

- **Facts first.** The verified facts block sits right after the playback status, with a rule to answer key/BPM/chord/mood questions using only those values. Buried at the end of a long prompt, small models ignored them.
- **Ready-to-copy actions.** Next-song candidates (from CLAP-embedding similarity, current song excluded) are listed as literal `[QUEUE: Artist - Title]` lines with "copy exactly one". The model only has to choose, not compose, so "suggesting" the song already playing disappears.
- **No distractors.** Random sample tracks are dropped once real recommendations exist. Fuzzy full-text searches on the question are skipped for analysis and suggestion questions: they match the question's own words ("after" → "Cigarettes After Sex", "song" → "Feel This Song"), and a 3B model blends those names into invented picks.
- **Fused artist retrieval.** The cache is also embedded into a derived `karaoke-artist-rag` index. `dashboard_api._fused_artist_docs` runs lexical `multi_match` and kNN over `artist_vector`, fuses them with weighted RRF (kNN 12x), keeps the `skip_fuzzy` guard and falls back to the old cache query. On 20 grounded questions this raised recall@2 from 0.50 to 0.75 and MRR@5 from 0.475 to 0.685; native equal-weight OpenSearch `hybrid` was no better than lexical. Mechanism, schema, cost and failure modes: [Artist-cache vector retrieval](../artist-retrieval-benchmark.md).

Result: qwen3:0.6b went from 1/5 to 5/5 on the reference song.

## Failure signature: same songs fail across models

If several unrelated models all fail the same songs, suspect the retrieval, not the models. The 58-song run found two such bugs:

- The playing artist was blanked when the artist cache had no exact entry (duos, "feat."/"aka" credits), so the prompt said nothing was playing.
- An earlier bug selected a non-existent DB column, so the analysis fact silently came back empty.

## Open questions

- How far down in size the pattern holds (screen 1B models fully).
- Whether to dedup true duplicate library rows, which can still surface as "next".

## Related

- [APU LLM inference performance](./apu-llm-inference-performance.md)
- [Choosing the AI DJ model (benchmark)](../dj-model-benchmark.md)
- [Artist-cache vector retrieval](../artist-retrieval-benchmark.md)
