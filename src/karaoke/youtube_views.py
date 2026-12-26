"""YouTube view counts for the videos in the saved smart playlists.

YouTube Music's playlist data carries no view counts, and there is no YouTube Data API key
in this setup, so counts come from yt-dlp's metadata for each video (no download). One
video is one request, roughly three seconds, so the scan runs in a few threads and skips
videos it already has a count for. Failed scans are stored with an error and retried on
the next run.

    python -m karaoke.youtube_views --dry-run      # how many videos would be scanned
    python -m karaoke.youtube_views --workers 4    # scan them (background this)

A count belongs to the video the playlist actually holds. That can be a cover, a live
take or a remaster, so it measures the recording, not the artist.
"""
from __future__ import annotations

import argparse
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Optional

from .localcache import connect, ensure_yt_video_views_schema, save_yt_video_views
from .logger import log

# Only the generated Genre/Smart/Decade lists are scanned; DJ lists are personal.
PLAYLIST_PREFIX = "smart-"
BATCH = 50


def pending_video_ids(conn: Any, limit: Optional[int] = None) -> list[str]:
    """Video IDs in the generated playlists with no successful count yet."""
    ensure_yt_video_views_schema(conn)
    rows = conn.execute(
        """
        SELECT DISTINCT spt.video_id
        FROM saved_playlist_tracks spt
        JOIN saved_playlists sp ON sp.playlist_id = spt.playlist_id
        LEFT JOIN yt_video_views v ON v.video_id = spt.video_id
        WHERE sp.playlist_id LIKE %s
          AND spt.video_id IS NOT NULL AND spt.video_id <> ''
          AND (v.video_id IS NULL OR v.views IS NULL)
        ORDER BY spt.video_id
        """,
        (PLAYLIST_PREFIX + "%",),
    ).fetchall()
    ids = [r["video_id"] for r in rows]
    return ids[:limit] if limit else ids


def scan_one(video_id: str) -> tuple[Optional[int], str, str]:
    """(views, title, error) for one video. views is None when the lookup fails."""
    import yt_dlp

    opts = {"skip_download": True, "quiet": True, "no_warnings": True, "noplaylist": True}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    except Exception as exc:  # unavailable, private, age-gated or network: recorded, not fatal
        return None, "", f"{type(exc).__name__}: {str(exc)[:160]}"
    views = info.get("view_count") if info else None
    if views is None:
        return None, (info or {}).get("title") or "", "no view_count in metadata"
    return int(views), info.get("title") or "", ""


def run(workers: int = 4, limit: Optional[int] = None, conn: Any = None) -> dict[str, int]:
    """Scan the pending videos; returns counts of ok and failed lookups."""
    own = conn is None
    c = conn or connect()
    try:
        ids = pending_video_ids(c, limit)
        log.info("youtube views: %d video(s) to scan with %d worker(s)", len(ids), workers)
        ok = failed = 0
        batch: list[tuple[str, Optional[int], str, str, float]] = []
        done = 0
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(scan_one, v): v for v in ids}
            for fut in as_completed(futures):
                video_id = futures[fut]
                views, title, error = fut.result()
                batch.append((video_id, views, title, error, time.time()))
                ok += views is not None
                failed += views is None
                done += 1
                if len(batch) >= BATCH:
                    save_yt_video_views(batch, c)
                    batch = []
                if done % 100 == 0:
                    log.info("youtube views: %d/%d scanned (%d failed so far)", done, len(ids), failed)
        save_yt_video_views(batch, c)
        return {"scanned": done, "ok": ok, "failed": failed}
    finally:
        if own:
            c.close()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--limit", type=int, default=None, help="scan at most this many videos")
    parser.add_argument("--dry-run", action="store_true", help="count the pending videos and stop")
    args = parser.parse_args(argv)
    if args.dry_run:
        conn = connect()
        try:
            print(f"{len(pending_video_ids(conn, args.limit))} video(s) pending")
        finally:
            conn.close()
        return 0
    res = run(workers=args.workers, limit=args.limit)
    print(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
