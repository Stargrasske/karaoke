"""Pure-logic tests for the artist-retrieval prototype."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_artist_retrieval.py"
spec = importlib.util.spec_from_file_location("bench_artist_retrieval", SCRIPT)
assert spec and spec.loader
bar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bar)


def test_embedding_text_includes_facts_beyond_name() -> None:
    text = bar.embedding_text({
        "name": "Motorpsycho",
        "aliases": ["Motorpsyco", "Motorphycho"],
        "description": "Norwegian rock band from Trondheim",
        "genres": ["progressive rock", "psychedelic rock"],
        "member_names": ["Bent Sæther", "Hans Magnus Ryan"],
        "member_of_names": [],
        "side_projects": [{"name": "The International Tussler Society"}],
        "country": "NO",
        "began_decade": "1980s",
    })
    assert "Motorpsycho" in text
    assert "Bent Sæther" in text
    assert "Norwegian rock band" in text
    assert "The International Tussler Society" in text
    assert "1980s" in text


def test_embedding_text_dedupes_and_caps() -> None:
    text = bar.embedding_text({"name": "X", "aliases": ["X", "Y"], "description": "z" * 3000},
                              limit=120)
    assert len(text) <= 120
    assert text.count("X") == 1


def test_metrics_recall_and_mrr() -> None:
    import pytest

    result = bar.metrics([1, None, 3], k=5)
    assert result["recall"] == pytest.approx(2 / 3, abs=0.001)
    assert result["mrr"] == pytest.approx((1 + 1 / 3) / 3, abs=0.001)
    assert result["n"] == 3
    assert bar.metrics([None, None], k=5)["recall"] == 0.0
    assert bar.metrics([], k=5) == {"recall": 0.0, "mrr": 0.0, "n": 0}


def test_query_bodies_match_the_dj_lexical_query() -> None:
    lex = bar.lexical_body("who is Stucco Holmes?", 5)
    assert lex["size"] == 5
    assert lex["query"]["multi_match"]["fields"] == ["name^3", "aliases^2", "description"]
    knn = bar.knn_body([0.1, 0.2], 3)
    assert knn["query"]["knn"]["artist_vector"]["k"] == 3
    hybrid = bar.hybrid_body("q", [0.1, 0.2], 4)
    assert len(hybrid["query"]["hybrid"]["queries"]) == 2


def test_fused_rank_prefers_vector_when_lexical_has_no_hit() -> None:
    lex = ["wrong1", "wrong2", "target"]
    knn = ["target", "wrong1", "wrong3"]
    assert bar.fused_rank(lex, knn, "target", k=5, w_knn=12.0) == 1
    assert bar.fused_rank(lex, knn, "missing", k=5) is None
    assert bar.fused_rank(lex, knn, "wrong2", k=1, w_knn=12.0) is None


def test_rank_of_and_load_questions(tmp_path: Path) -> None:
    hits = [{"_id": "a"}, {"_id": "b"}]
    assert bar.rank_of(hits, "b") == 2
    assert bar.rank_of(hits, "z") is None
    path = tmp_path / "q.jsonl"
    path.write_text(json.dumps({"question": "q", "expected_id": "a"}) + "\n", encoding="utf-8")
    assert bar.load_questions(path) == [{"question": "q", "expected_id": "a"}]
