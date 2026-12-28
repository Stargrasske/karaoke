"""OpenSearch client + index bootstrap for karaoke-000."""
from __future__ import annotations

import base64
import os
from typing import Any

from opensearchpy import OpenSearch

from .config import settings


def auth() -> tuple[str, str] | None:
    """The OpenSearch login this process should use, or None (works while the cluster still allows anonymous access).

    An explicit ``OS_USER``/``OS_PASSWORD`` pair wins: that is the read-everything ``backup`` login the backup and ops scripts
    source from ``$XDG_RUNTIME_DIR/karaoke/backup.env``. Otherwise the service's own login (role ``karaoke_app``,
    ``OPENSEARCH_USER``/``OPENSEARCH_PASSWORD``), rendered from OpenBao by scripts/bao_env.py.
    """
    for user_var, pass_var in (("OS_USER", "OS_PASSWORD"), ("OPENSEARCH_USER", "OPENSEARCH_PASSWORD")):
        user, password = os.environ.get(user_var), os.environ.get(pass_var)
        if user and password:
            return (user, password)
    return None


def auth_header() -> dict[str, str]:
    """:func:`auth` as an HTTP ``Authorization`` header, for stdlib ``urllib`` callers (which cannot take a login in the URL)."""
    creds = auth()
    if not creds:
        return {}
    return {"Authorization": "Basic " + base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()}


def client() -> OpenSearch:
    """Return an OpenSearch client for the configured endpoint."""
    return OpenSearch(
        hosts=[settings.opensearch_url],
        http_auth=auth(),
        http_compress=True,
        use_ssl=settings.opensearch_url.startswith("https"),
        verify_certs=False,
        ssl_show_warn=False,
        timeout=30,
    )


def synonym_settings() -> dict[str, Any]:
    """Reusable analysis settings for OpenSearch synonym expansion."""
    return {
        "analysis": {
            "analyzer": {
                "synonym_analyzer": {
                    "tokenizer": "standard",
                    "filter": ["lowercase", "synonym_filter"]
                }
            },
            "filter": {
                "synonym_filter": {
                    "type": "synonym",
                    "synonyms": [
                        "rock, stoner rock, psychedelic rock, punk rock, post-punk, grunge, hard rock, heavy metal, metal",
                        "sad, depressed, melancholy, blue, sorrow, gloom, tearful, crying, weeping, lonely, dark, tender",
                        "happy, glad, joyful, upbeat, cheerful, bright, high energy, energetic",
                        "chill, mellow, relax, relaxing, calm, slow, down, ambient",
                        "hip hop, rap, trap, r and b, rnb, soul, funk",
                        "techno, electronic, electronica, electro, synth, synthesizer, beats, drum and bass, dnb, dance, house, rave, club, party, EDM"
                    ]
                }
            }
        }
    }


def index_body() -> dict[str, Any]:
    """Mapping for the `tracks` index: metadata + lyrics + kNN lyric vector."""
    return {
        "settings": {
            "index": {"knn": True, "number_of_replicas": 0},
            "analysis": synonym_settings()["analysis"],
        },
        "mappings": {
            "properties": {
                "path": {"type": "keyword"},
                "title": {
                    "type": "text",
                    "analyzer": "synonym_analyzer",
                    "search_analyzer": "synonym_analyzer",
                    "fields": {"raw": {"type": "keyword"}}
                },
                "artist": {
                    "type": "text",
                    "analyzer": "synonym_analyzer",
                    "search_analyzer": "synonym_analyzer",
                    "fields": {"raw": {"type": "keyword"}}
                },
                "album": {
                    "type": "text",
                    "analyzer": "synonym_analyzer",
                    "search_analyzer": "synonym_analyzer"
                },
                "year": {"type": "integer"},
                "duration": {"type": "float"},
                "source": {"type": "keyword"},          # local | spotify
                "has_synced": {"type": "boolean"},
                "lyrics_source": {"type": "keyword"},    # lrclib | whisper | none
                "plain_lyrics": {
                    "type": "text",
                    "analyzer": "synonym_analyzer",
                    "search_analyzer": "synonym_analyzer"
                },
                "synced_lyrics": {"type": "text", "index": False},  # raw LRC, retrieved not searched
                "lyrics_vector": {
                    "type": "knn_vector",
                    "dimension": settings.embed_dim,
                    "method": {
                        "name": "hnsw",
                        "space_type": "cosinesimil",
                        "engine": "lucene",
                    },
                },
                "dominant_mood": {
                    "type": "keyword",
                    "fields": {"keyword": {"type": "keyword"}},
                },
                "artist_genres": {"type": "keyword"},
                "broad_genres": {"type": "keyword"},
                "audio_genre": {"type": "keyword"},
                "audio_genre_runner_up": {"type": "keyword"},
                "genre_score": {"type": "float"},
                "genre_runner_up_score": {"type": "float"},
                # Audio-derived Mood v2 (track_moods) and Chords v2 (track_chords).
                # ``dominant_mood`` above is lyric sentiment; these come from the
                # sound. Only current-version rows are indexed.
                "audio_mood": {"type": "keyword"},
                "audio_feeling": {"type": "keyword"},
                "mood_arc": {"type": "keyword"},
                "feeling_arc": {"type": "keyword"},
                "mood_version": {"type": "integer"},
                "mood_swing_count": {"type": "integer"},
                "mood_swings_per_minute": {"type": "float"},
                "mood_borderline_share": {"type": "float"},
                "mood_share_happy": {"type": "float"},
                "mood_share_angry": {"type": "float"},
                "mood_share_tender": {"type": "float"},
                "mood_share_sad": {"type": "float"},
                "chords_version": {"type": "integer"},
                "harmony_style": {"type": "keyword"},
                "key_mode": {"type": "keyword"},
                "key_tonic": {"type": "integer"},
                "blues_score": {"type": "float"},
                "dominant_share": {"type": "float"},
                "cadences_per_minute": {"type": "float"},
                "fifth_chains_per_minute": {"type": "float"},
                "ii_v_i": {"type": "integer"},
                "tritone_subs": {"type": "integer"},
                "secondary_dominants": {"type": "integer"},
                "backdoor": {"type": "integer"},
                "andalusian": {"type": "integer"},
                "sentiment_hits": {"type": "integer"},
                "sentiment_vector": {
                    "type": "knn_vector",
                    "dimension": 4,
                    "method": {
                        "name": "hnsw",
                        "space_type": "cosinesimil",
                        "engine": "lucene",
                    },
                },
                "indexed_at": {"type": "date"},
            }
        },
    }


def ensure_index(os_client: OpenSearch | None = None) -> bool:
    """Create the tracks index if absent. Returns True if it created it."""
    c = os_client or client()
    if c.indices.exists(index=settings.index_name):
        return False
    c.indices.create(index=settings.index_name, body=index_body())
    return True


def _cli() -> int:  # pragma: no cover - manual bootstrap
    import argparse

    ap = argparse.ArgumentParser(description="OpenSearch index bootstrap")
    ap.add_argument("--ensure-index", action="store_true")
    ap.add_argument("--info", action="store_true")
    a = ap.parse_args()
    c = client()
    if a.ensure_index:
        created = ensure_index(c)
        print(f"index '{settings.index_name}': {'created' if created else 'already exists'}")
    if a.info or not a.ensure_index:
        health = c.cluster.health()
        print(f"cluster={health.get('cluster_name')} status={health.get('status')}")
        if c.indices.exists(index=settings.index_name):
            count = c.count(index=settings.index_name).get("count", 0)
            print(f"index '{settings.index_name}' docs={count}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_cli())
