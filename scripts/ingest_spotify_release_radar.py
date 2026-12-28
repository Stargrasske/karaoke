#!/usr/bin/env python3
"""Ingest new songs from a Spotify Release Radar playlist into the karaoke library.

Fetches tracks from the configured Spotify Release Radar playlist, checks against
local PostgreSQL tracks and lyrics, and queues missing songs into `lyric_gaps`
for automated nightly lyric and CLAP vector indexing.
"""
from __future__ import annotations

import argparse
import sys
from typing import Any, Optional
import requests

from karaoke import localcache
from karaoke.logger import log
from karaoke.spotify_client import SpotifyClient, _API


def fetch_playlist_items(playlist_id: str, sp: SpotifyClient) -> list[dict[str, Any]]:
    """Return track objects from a Spotify playlist."""
    tracks: list[dict[str, Any]] = []
    url: Optional[str] = f"{_API}/playlists/{playlist_id}/items?limit=100"

    while url:
        r = requests.get(url, headers=sp._headers(), timeout=15)
        if r.status_code == 404:
            url = f"{_API}/playlists/{playlist_id}/tracks?limit=100"
            r = requests.get(url, headers=sp._headers(), timeout=15)
        if r.status_code != 200:
            print(f"[spotify-ingest] Warning: playlist fetch failed with status {r.status_code}")
            break
        data = r.json()
        for it in data.get("items") or []:
            t = it.get("item") or it.get("track")
            if not t:
                continue
            artists = [str(a.get("name", "")).strip() for a in (t.get("artists") or []) if a.get("name")]
            artist = ", ".join(artists)
            title = str(t.get("name") or "").strip()
            uri = str(t.get("uri") or "").strip()
            if artist and title and uri:
                tracks.append({
                    "artist": artist,
                    "title": title,
                    "uri": uri,
                    "duration_ms": int(t.get("duration_ms") or 0)
                })
        url = data.get("next")
    return tracks


def ingest_playlist(playlist_id: str, *, dry_run: bool = False) -> int:
    sp = SpotifyClient()
    conn = localcache.connect()

    print(f"[spotify-ingest] Fetching tracks from playlist {playlist_id}...")
    tracks = fetch_playlist_items(playlist_id, sp)
    if not tracks:
        print(f"[spotify-ingest] No tracks found in playlist {playlist_id}.")
        return 0

    print(f"[spotify-ingest] Found {len(tracks)} tracks. Checking against local library...")

    already_in_library = 0
    gaps_queued = 0

    with conn.cursor() as cur:
        for t in tracks:
            artist = t["artist"]
            title = t["title"]
            uri = t["uri"]

            tid = localcache.find_track_id(artist, title, conn)
            if tid:
                already_in_library += 1
                if not dry_run and localcache.table_exists(conn, "spotify_lookups"):
                    localcache.record_spotify_lookup(tid, uri, conn)
                continue

            # Check if already logged in lyric_gaps
            cur.execute(
                "SELECT 1 FROM lyric_gaps WHERE lower(trim(artist)) = lower(trim(%s)) AND lower(trim(title)) = lower(trim(%s))",
                (artist, title)
            )
            if cur.fetchone():
                continue

            print(f"  + Queuing missing track: {artist} - {title} ({uri})")
            if not dry_run:
                localcache.log_lyric_gap(artist, title, conn)
            gaps_queued += 1

    conn.commit()
    print(f"\n[spotify-ingest] Ingest summary:")
    print(f"  Total scanned:       {len(tracks)}")
    print(f"  Already in library:  {already_in_library}")
    print(f"  New gaps queued:     {gaps_queued}")
    return gaps_queued


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest Spotify Release Radar playlist into karaoke library")
    parser.add_argument("--playlist", default="1vgmAVtf8Ey87lDp7fvkg4", help="Spotify playlist ID (default: Release Radar summer)")
    parser.add_argument("--dry-run", action="store_true", help="Preview without writing to database")
    args = parser.parse_args()

    ingest_playlist(args.playlist, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
