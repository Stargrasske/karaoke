from __future__ import annotations

from typing import Any, cast
from celery import chain # For Pyright
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .celery_app import app
from .logger import log


@app.task(
    bind=True,
    name="karaoke.tasks.postprocess_track",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=2,
    # postprocess_track is the orchestrator; its return is for Flower status
    # and not used for chaining.
    ignore_result=True,
)
def postprocess_track(self, payload: dict[str, Any]) -> None:
    """Orchestrate one post-processing job from payload `{artist, title, url}`.

    Payload shape is the same as the legacy queue body: `{artist, title, url}`.
    The task is deliberately small: all DB idempotency, download decisions,
    analysis, lyric sync, timing upgrades and failure classification stay in
    `postprocess_worker.process_task()` for phase 1.
    """
    artist = (payload.get("artist") or "").strip()
    title = (payload.get("title") or "").strip()
    log.info("celery postprocess: received %s - %s", artist, title)

    # One chain per song at a time (postprocess_queue.claim): producers re-queue
    # a playing song while it still looks incomplete. ``force`` bypasses it, and
    # ``claimed`` means the producer already took it (publish_postprocess_task).
    if not payload.get("force") and not payload.get("claimed"):
        try:
            from . import localcache
            from .postprocess_queue import claim

            with localcache.connect() as conn:
                if not claim(artist, title, conn):
                    log.info("celery postprocess: %s - %s already in progress; skipped",
                             artist, title)
                    return
        except Exception:
            log.debug("postprocess: claim check failed; running anyway", exc_info=True)

    # This is the orchestrator: it resolves the track, determines pending tasks,
    # then chains the sub-tasks in sequence. If a sub-task fails, Celery's
    # retry/backoff takes over.
    # This does not catch RuntimeErrors because it wants them to propagate so
    # Celery can retry the whole task chain. Only malformed payloads should be
    # ignored here.
    try:
        context = resolve_track_id.s(payload).set(immutable=True)
        tasks = [
            context,
            download_audio.s(),
            analyze_audio.s(),
            analyze_harmony.s(),
        ]
        # Word-timing upgrade is opt-in, never part of normal processing: it is
        # rate-limited to 15/m and would otherwise hold the whole chain (and the
        # worker's prefetch window) hostage behind YouTube caption fetches.
        # Callers ask for it explicitly -- the TUI's "A" key, or a targeted
        # re-run for a track whose timings are missing.
        if payload.get("include_timings"):
            tasks.append(upgrade_timings.s())
        tasks += [
            sync_lyrics.s(),
            # Before the search document, which carries the artist's genres.
            resolve_artist.s(),
            # Also before it: the document carries the release year.
            resolve_year.s(),
            rebuild_vectors.s(),
            # Last, on its own queue and worker: if that worker is down, only
            # the timbre vector waits -- lyrics, chords and search are done.
            embed_clap.s(),
            # Frees the song for the next chain. A chain that dies earlier
            # leaves its claim to expire (CLAIM_TTL_S).
            finish_postprocess.s(),
        ]
        # The final task in the chain returns the status to the orchestrator,
        # but the orchestrator itself returns None (ignore_result=True).
        # Individual sub-tasks in the chain may return metadata to Flower if
        # they set ignore_result=False, but for phase 1 we keep them lean.
        chain(*tasks).apply_async()
    except Exception:
        log.exception("postprocess: orchestration failed for %s - %s", artist, title)


@dataclass
class PostprocessContext:
    """Context passed between chained Celery tasks."""
    artist: str
    title: str
    url: Optional[str]
    track_id: Optional[int] = None
    audio_path: Optional[Path] = None
    cookies_from_browser: Optional[str] = None
    pending: list[str] = field(default_factory=list)
    # Set only for an explicitly requested full run (playlist import). It lets
    # download_audio fetch audio that only harmony needs -- normally forbidden,
    # because the library is built from disk and a library-wide chord backfill
    # would re-download files that are already on the drive.
    full: bool = False

    # Methods for easy serialization/deserialization to/from dict for Celery
    def to_dict(self) -> dict[str, Any]:
        d = dict(self.__dict__)
        d["audio_path"] = self.audio_path.as_posix() if self.audio_path else None
        d["pending"] = list(self.pending) if self.pending else []
        # Convert Path objects to strings for serialization
        return d

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "PostprocessContext":
        # Make a copy so we do not mutate Celery task arguments in-place
        data = dict(d)
        raw_path = data.get("audio_path")
        data["audio_path"] = Path(raw_path) if raw_path else None
        data["pending"] = list(data.get("pending") or []) # Ensure pending is always a list
        return PostprocessContext(**data)


#: Every step a chain knows, in the order needs_postprocessing reports them.
STEPS = ("analysis", "timings", "sync", "vectors", "chords", "clap", "mood", "artist", "year")


def _forced_steps(payload: dict[str, Any]) -> list[str]:
    """Steps asked for by name: they run even when already done."""
    return [s for s in (payload.get("steps") or []) if s in STEPS]


@app.task(
    bind=True,
    name="karaoke.tasks.resolve_track_id",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=1,
    ignore_result=False,
)
def resolve_track_id(self, payload: dict[str, Any]) -> dict[str, Any]:
    """Resolve track_id and URL from payload; determine pending tasks."""
    import os # Redundant import for Pyright
    from . import localcache
    from .postprocess_queue import needs_postprocessing

    artist = (payload.get("artist") or "").strip()
    title = (payload.get("title") or "").strip()
    url = (payload.get("url") or "").strip()
    cookies = os.environ.get("KARAOKE_COOKIES_FROM_BROWSER")

    context = PostprocessContext(
        artist=artist, title=title, url=url, cookies_from_browser=cookies,
        full=bool(payload.get("full")),
    )

    with localcache.connect() as conn:
        track_id = localcache.find_track_id(artist, title, conn)
        if track_id is None and context.full:
            # A full run comes from song_finder, which located the track with
            # the relaxed match. Resolving strictly here missed it ("Incubus -
            # Drive"), searched YouTube for a song already in the library, and
            # processed whatever that search returned instead.
            track_id = localcache.find_track_id_relaxed(artist, title, conn)
        if track_id is None and url:
            found = localcache.find_track_by_url(url, conn)
            if found:
                track_id = found[0]
        if track_id is None:
            if url and localcache.extract_youtube_id(url):
                kind = "youtube" if "youtube.com" in url or "youtu.be" in url else "player"
                track_id = localcache.add_track_source(artist, title, url=url, kind=kind, conn=conn)
                log.info("postprocess: created unknown track %s - %s with source %s", artist, title, url)
        if track_id is None:
            if (not artist.strip()
                    or (artist.lower() == "unknown" and title.lower() == "unknown")
                    or (artist.lower() == "karaoke" and title.lower() == "idle")
                    or "het archief voor onderwijs" in title.lower()):
                log.warning("postprocess: refusing to search YouTube for non-song %r - %r", artist, title)
            else:
                # Let's search YouTube for a source and create the track!
                try:
                    from . import youtube
                    log.info("postprocess: track not found, searching youtube for %s - %s", artist, title)
                    results = youtube.search(f"{artist} - {title}", limit=3)
                    if results:
                        best_url = results[0]["url"]
                        # Create the track and source!
                        track_id = localcache.add_track_source(
                            artist,
                            title,
                            url=best_url,
                            kind="youtube",
                            conn=conn,
                        )
                        url = best_url
                        log.info("postprocess: created missing track %s - %s with resolved source %s",
                                 artist, title, best_url)
                except Exception as e:
                    log.debug("postprocess: automatic track creation failed: %s", e)
        if track_id is None:
            log.warning("postprocess: track not found for %s - %s; skipping", artist, title)
            # This is a terminal failure, no need to retry or continue.
            raise ValueError(f"Track not found: {artist} - {title}")
        context.track_id = track_id

        # Check if payload URL or stored sources point to a local audio file
        local_file_path: Optional[Path] = None
        if url and Path(url).is_file():
            local_file_path = Path(url)
        else:
            local_row = conn.execute(
                "SELECT url FROM sources WHERE track_id = %s AND kind = 'local' LIMIT 1",
                (track_id,),
            ).fetchone()
            url_val = local_row.get("url") if isinstance(local_row, dict) else (local_row[0] if local_row else None)
            if url_val and Path(url_val).is_file():
                local_file_path = Path(url_val)

        if local_file_path:
            context.audio_path = local_file_path
            context.url = str(local_file_path)
            log.info("postprocess: resolved local audio source for %s - %s -> %s",
                     artist, title, local_file_path)
        else:
            # Prefer a real watch source from the DB over a non-watchable payload URL
            if not localcache.extract_youtube_id(url):
                url = ""
            if url:
                # Payload URL, or the source just found for a new track: the
                # download step reads context.url, and leaving it at the
                # payload's empty string made every new track "succeed"
                # without audio -- no key, no chords.
                context.url = url
            if not url:
                row = conn.execute(
                    """
                    SELECT url FROM sources
                    WHERE track_id = %s AND kind IN ('youtube', 'youtube_music')
                    ORDER BY CASE WHEN kind = 'youtube_music' THEN 0 ELSE 1 END
                    LIMIT 1
                    """,
                    (track_id,),
                ).fetchone()
                if row:
                    context.url = row["url"]   # rows are dicts: row[0] raised KeyError
                else:
                    # No youtube source found! Let's do an automatic search to find one.
                    # Only if this track actually needs postprocessing (sync or analysis).
                    pending_temp = _forced_steps(payload) or needs_postprocessing(track_id, conn)
                    # Chords need audio too, but only a full run may fetch it
                    # for them -- the same rule download_audio applies.
                    wants_audio = {"analysis", "sync"} | ({"chords", "clap", "mood"} if context.full else set())
                    if wants_audio.intersection(pending_temp):
                        try:
                            from . import youtube
                            log.info("postprocess: searching youtube for %s - %s", artist, title)
                            results = youtube.search(f"{artist} - {title}", limit=3)
                            if results:
                                best_url = results[0]["url"]
                                # Add this source to the database so it's cached for future use!
                                localcache.add_track_source(
                                    artist,
                                    title,
                                    url=best_url,
                                    kind="youtube",
                                    conn=conn,
                                )
                                context.url = best_url
                                log.info("postprocess: resolved youtube source for %s - %s -> %s",
                                         artist, title, best_url)
                        except Exception as e:
                            log.debug("postprocess: youtube search failed: %s", e)
        context.pending = _forced_steps(payload) or needs_postprocessing(track_id, conn)

    result = context.to_dict()
    if context.audio_path:
        # Keep the public task result in the host-native form expected by
        # callers; chained task serialization remains path-separator stable.
        result["audio_path"] = str(context.audio_path)
    return result


@app.task(bind=True, name="karaoke.tasks.download_audio", autoretry_for=(Exception,), retry_backoff=True, retry_jitter=True, max_retries=2)
def download_audio(self, context_dict: dict[str, Any]) -> dict[str, Any]:
    context = PostprocessContext.from_dict(context_dict)
    if context.audio_path and context.audio_path.is_file():
        return context.to_dict()
    # Chords are deliberately NOT in this set. The library is built from disk,
    # so harmony rides along on audio that is already here -- a local source, or
    # a file fetched because analysis or sync needed it. Letting "chords" pull a
    # download would mean re-fetching the whole library to analyse files that
    # are already on the drive; folder_scan covers those without the network.
    needs_audio = {"analysis", "sync"}
    if context.full:
        # An explicit full run (playlist import) is a bounded set the caller
        # has chosen to pay the downloads for, so harmony and CLAP may pull
        # audio too.
        needs_audio = needs_audio | {"chords", "clap", "mood"}
    if (context.track_id is None or context.url is None
            or not needs_audio.intersection(context.pending)):
        return context.to_dict()
    log.info("celery download_audio: %s - %s", context.artist, context.title)
    from . import postprocess_worker
    downloaded_audio = postprocess_worker.run_download_logic(context.url, context.cookies_from_browser)
    if downloaded_audio:
        context.audio_path = downloaded_audio
    else:
        log.warning("postprocess: audio unavailable for track %s (%s)",
                    context.track_id, context.url)
        # If download fails, drop every step that needs the audio. Vectors are
        # built from database rows, so they stay pending and still run.
        for step in ("analysis", "sync", "chords", "clap", "mood"):
            if step in context.pending:
                context.pending.remove(step)
    return context.to_dict()


def _audio_ready(context: "PostprocessContext") -> bool:
    """Whether the chain's audio is on disk, fetching it again if it vanished.

    The YouTube cache is capped (KARAOKE_YT_CACHE_MAX_MB, 500 by default) and
    every download prunes the oldest files, protecting only its own. With six
    workers downloading in parallel, a file can be pruned before a later step
    of its own chain reads it -- CLAP runs last, on one worker, minutes later.
    That stranded 37 of 124 radio songs without CLAP or a mood timeline, and
    docs/disk_chord_backfill_plan.md had asked for exactly this re-fetch.
    """
    if context.audio_path is None:
        return False
    if context.audio_path.is_file():
        return True
    from . import localcache

    if not context.url or not localcache.extract_youtube_id(context.url):
        log.warning("postprocess: audio for %s - %s is gone and has no URL to refetch (%s)",
                    context.artist, context.title, context.audio_path)
        return False
    log.info("postprocess: audio for %s - %s was pruned from the cache; fetching it again",
             context.artist, context.title)
    from . import postprocess_worker

    path = postprocess_worker.run_download_logic(context.url, context.cookies_from_browser)
    if path is None or not Path(path).is_file():
        log.warning("postprocess: could not refetch audio for %s - %s", context.artist, context.title)
        return False
    context.audio_path = Path(path)
    return True


@app.task(bind=True, name="karaoke.tasks.analyze_audio", autoretry_for=(Exception,), retry_backoff=True, retry_jitter=True, max_retries=2)
def analyze_audio(self, context_dict: dict[str, Any]) -> dict[str, Any]:
    context = PostprocessContext.from_dict(context_dict)
    if (context.track_id is None or "analysis" not in context.pending
            or not _audio_ready(context)):
        return context.to_dict()
    log.info("celery analyze_audio: %s - %s", context.artist, context.title)
    from . import postprocess_worker, localcache # Import localcache for database connection
    with localcache.connect() as conn:
        if not postprocess_worker.run_analysis_logic(context.track_id, context.audio_path, conn):
            log.warning("postprocess: analysis failed for track %s (%s)",
                        context.track_id, context.url)
    return context.to_dict()


@app.task(bind=True, name="karaoke.tasks.analyze_harmony", autoretry_for=(Exception,),
          retry_backoff=True, retry_jitter=True, max_retries=2)
def analyze_harmony(self, context_dict: dict[str, Any]) -> dict[str, Any]:
    """Key movement and chord motion, stored in the progression index.

    Runs only when the audio is already available -- a local source resolved
    from disk, or a file another step had to fetch anyway. It never triggers a
    download of its own: a whole-library chord backfill belongs to folder_scan,
    which reads the drive, not to the playback path.
    """
    context = PostprocessContext.from_dict(context_dict)
    if (context.track_id is None or "chords" not in context.pending
            or not _audio_ready(context)):
        return context.to_dict()
    log.info("celery analyze_harmony: %s - %s", context.artist, context.title)
    from . import postprocess_worker, localcache
    with localcache.connect() as conn:
        if not postprocess_worker.run_harmony_logic(
                context.track_id, context.audio_path, conn,
                artist=context.artist, title=context.title):
            log.warning("postprocess: harmony analysis failed for track %s (%s)",
                        context.track_id, context.url)
    return context.to_dict()


@app.task(
    bind=True,
    name="karaoke.tasks.upgrade_timings",
    rate_limit="15/m",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=2,
)
def upgrade_timings(self, context_dict: dict[str, Any]) -> dict[str, Any]:
    context = PostprocessContext.from_dict(context_dict)
    if context.track_id is None or "timings" not in context.pending:
        return context.to_dict()
    log.info("celery upgrade_timings: %s - %s", context.artist, context.title)
    from . import postprocess_worker, localcache
    with localcache.connect() as conn:
        status = postprocess_worker.run_timings_logic(context.track_id, conn, context.cookies_from_browser)
        if status == "error":
            log.warning("postprocess: timings upgrade failed for track %s (%s)",
                        context.track_id, context.url)
            raise RuntimeError(f"Timings upgrade failed for track {context.track_id}") # Retryable error
        if status == "rate-limited":
            log.warning("postprocess: timings upgrade rate-limited for track %s (%s); pausing 30s",
                        context.track_id, context.url)
            import time
            time.sleep(30.0)
    return context.to_dict()


# Acknowledged on receipt, unlike the rest of the chain (task_acks_late).
# Whisper on a long track under load can outrun RabbitMQ's 30-minute ack
# timeout: the broker then closes the channel, the worker dies, and the
# message is redelivered -- to run Whisper from the start again, forever.
# Observed: six copies of one 5-minute instrumental and a dead worker. A sync
# lost to a crash is re-queued by the next playback or backfill instead.
@app.task(bind=True, name="karaoke.tasks.sync_lyrics", autoretry_for=(Exception,), retry_backoff=True, retry_jitter=True, max_retries=2,
          acks_late=False)
def sync_lyrics(self, context_dict: dict[str, Any]) -> dict[str, Any]:
    context = PostprocessContext.from_dict(context_dict)
    if context.track_id is None or "sync" not in context.pending or not _audio_ready(context):
        return context.to_dict()
    from . import postprocess_worker, localcache
    with localcache.connect() as conn:
        # "sync" was decided when the chain started, which on this queue can be
        # hours ago. A duplicate chain for the same song, or a sync that landed
        # meanwhile, must not cost another Whisper run.
        row = conn.execute("SELECT synced_lyrics FROM lyrics WHERE track_id = %s"
                           " AND kind = 'approved'", (context.track_id,)).fetchone()
        if row and row["synced_lyrics"]:
            log.info("celery sync_lyrics: %s - %s already synced; skipped",
                     context.artist, context.title)
            context.pending = [p for p in context.pending if p != "sync"]
            return context.to_dict()
        log.info("celery sync_lyrics: %s - %s", context.artist, context.title)
        if not postprocess_worker.run_sync_logic(context.track_id, context.audio_path, conn):
            from .postprocess_queue import sync_gave_up

            row = conn.execute("SELECT plain_lyrics FROM lyrics WHERE track_id = %s"
                               " AND kind = 'approved'", (context.track_id,)).fetchone()
            if row and sync_gave_up(context.track_id, row["plain_lyrics"] or "", conn):
                # Deterministic and remembered: retrying runs Whisper twice
                # more for the same result, and raising stops the rest of the
                # chain -- search document, CLAP and mood never ran.
                log.warning("postprocess: lyrics sync for track %s cannot succeed; "
                            "continuing the chain without it", context.track_id)
                context.pending = [p for p in context.pending if p != "sync"]
                return context.to_dict()
            log.warning("postprocess: lyrics sync failed for track %s (%s)",
                        context.track_id, context.url)
            raise RuntimeError(f"Lyrics sync failed for track {context.track_id}") # Retryable error
    return context.to_dict()


@app.task(bind=True, name="karaoke.tasks.resolve_artist")
def resolve_artist(self, context_dict: dict[str, Any]) -> dict[str, Any]:
    """Link the track to its MusicBrainz artists, resolving a new artist string.

    No automatic retry: when MusicBrainz is busy the string is recorded as
    failed and ``make artists`` picks it up, rather than the chain waiting.
    Requests are paced machine-wide (:func:`karaoke.musicbrainz.wait_turn`),
    so several workers resolving at once stay within MusicBrainz's limit.
    """
    context = PostprocessContext.from_dict(context_dict)
    if context.track_id is None or "artist" not in context.pending:
        return context.to_dict()
    log.info("celery resolve_artist: %s - %s", context.artist, context.title)
    from . import postprocess_worker, localcache
    with localcache.connect() as conn:
        postprocess_worker.run_artist_logic(context.track_id, conn)
    return context.to_dict()


@app.task(bind=True, name="karaoke.tasks.resolve_year")
def resolve_year(self, context_dict: dict[str, Any]) -> dict[str, Any]:
    """Release year of the track's album (one MusicBrainz request per new album).

    Best effort, no retry: an unreachable MusicBrainz stores nothing, so the
    album is tried again on the next run.
    """
    context = PostprocessContext.from_dict(context_dict)
    if context.track_id is None or "year" not in context.pending:
        return context.to_dict()
    log.info("celery resolve_year: %s - %s", context.artist, context.title)
    from . import localcache, release_year
    try:
        with localcache.connect() as conn:
            release_year.resolve_track(context.track_id, conn)
    except Exception:
        log.warning("postprocess: release year failed for track %s", context.track_id,
                    exc_info=True)
    return context.to_dict()


@app.task(bind=True, name="karaoke.tasks.rebuild_vectors", autoretry_for=(Exception,), retry_backoff=True, retry_jitter=True, max_retries=2)
def rebuild_vectors(self, context_dict: dict[str, Any]) -> dict[str, Any]:
    context = PostprocessContext.from_dict(context_dict)
    if context.track_id is None or "vectors" not in context.pending:
        return context.to_dict()
    log.info("celery rebuild_vectors: %s - %s", context.artist, context.title)
    from . import postprocess_worker, localcache
    with localcache.connect() as conn:
        if not postprocess_worker.run_vectors_logic(context.track_id, conn):
            log.warning("postprocess: vectors rebuild failed for track %s (%s)",
                        context.track_id, context.url)
            raise RuntimeError(f"Vectors rebuild failed for track {context.track_id}") # Retryable error
    return context.to_dict()


@app.task(bind=True, name="karaoke.tasks.embed_clap", autoretry_for=(Exception,),
          retry_backoff=True, retry_jitter=True, max_retries=2)
def embed_clap(self, context_dict: dict[str, Any]) -> dict[str, Any]:
    """CLAP timbre embedding and mood timeline, on the single-process ``karaoke-clap`` worker."""
    context = PostprocessContext.from_dict(context_dict)
    wanted = {"clap", "mood"}.intersection(context.pending)
    if context.track_id is None or not wanted or not _audio_ready(context):
        return context.to_dict()
    log.info("celery embed_clap: %s - %s (%s)", context.artist, context.title,
             ", ".join(sorted(wanted)))
    from . import postprocess_worker, localcache
    with localcache.connect() as conn:
        if "clap" in wanted:
            postprocess_worker.run_clap_logic(context.track_id, context.audio_path, conn,
                                              artist=context.artist, title=context.title)
        # The mood timeline uses the same CLAP model, already loaded here.
        if "mood" in wanted:
            postprocess_worker.run_mood_logic(context.track_id, context.audio_path, conn)
        # The search document was written before this step; add the mood and the
        # CLAP genre verdict (stored only in PostgreSQL until now).
        from . import vector_index
        vector_index.update_audio_fields(context.track_id, conn=conn)
    return context.to_dict()


@app.task(bind=True, name="karaoke.tasks.finish_postprocess")
def finish_postprocess(self, context_dict: dict[str, Any]) -> dict[str, Any]:
    """Last in every chain: release the song's in-flight claim."""
    context = PostprocessContext.from_dict(context_dict)
    try:
        from . import localcache
        from .postprocess_queue import release

        with localcache.connect() as conn:
            release(context.artist, context.title, conn)
    except Exception:
        log.debug("postprocess: could not release claim for %s - %s",
                  context.artist, context.title, exc_info=True)
    return context.to_dict()


def enqueue_postprocess(payload: dict[str, Any]) -> str:
    """Publish a Celery post-processing task and return its task id."""
    result = postprocess_track.delay(payload)
    return str(result.id)


@app.task(
    bind=True,
    name="karaoke.tasks.sync_av",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=1,
)
def sync_av(self, payload: dict[str, Any]) -> dict[str, Any]:
    """Force a fresh Audio/Video waveform offset for one track.

    Not part of the normal postprocess_track chain: caption_sync's existing
    waveform-first integration only even ATTEMPTS this when a track's
    'timings' step (a real YouTube caption upgrade) succeeds, which per
    PLAN-av-sync.md's own data read happens for roughly 1 of ~11,000
    tracks -- so routing through the main chain would essentially never
    actually run it. This is the explicit "A-V Sync" action instead
    (admin_tui-style per-track operation, not a pipeline stage), using
    force_waveform=True so it re-attempts even if a (possibly stale,
    pre-waveform-method) offset is already stored.
    """
    track_id = payload.get("track_id")
    log.info("celery sync_av: track %s", track_id)
    try:
        from . import localcache
        from .caption_sync import record_av_sync_result, sync_audio_video_counterparts
        from .ytmusic_client import YTMusicClient

        with localcache.connect() as conn:
            result = sync_audio_video_counterparts(
                int(track_id), conn, client=YTMusicClient(), force_waveform=True,
            )
            record_av_sync_result(conn, int(track_id), result)
        log.info("celery sync_av: track %s -> method=%s offset=%s",
                 track_id, result.get("method"), result.get("offset"))
        return result
    except Exception:
        log.exception("celery sync_av: failed for track %s", track_id)
        raise


def enqueue_av_sync(track_id: int) -> str:
    """Publish a Celery A-V sync task for one track and return its task id."""
    result = sync_av.delay({"track_id": track_id})
    return str(result.id)


@app.task(
    bind=True,
    name="karaoke.tasks.sync_ytmusic_playlist",
    ignore_result=False,
)
def sync_ytmusic_playlist(self, payload: dict[str, Any]) -> dict[str, Any]:
    """Background task to sync queue tracks to YouTube Music and persist in SQLite."""
    from . import ytmusic_playlist, localcache
    from .ytmusic_client import YTMusicAuthError

    name = payload.get("name")
    query = payload.get("query", "")
    rows = payload.get("rows", [])
    max_tracks = int(payload.get("max_tracks", 50))

    try:
        result = ytmusic_playlist.create_temp_queue_playlist(
            rows,
            name=name,
            search_query=query,
            max_tracks=max_tracks,
        )
        localcache.record_queue_event(
            "ytmusic_sync",
            metadata={
                "playlist_id": result.playlist_id,
                "name": result.name,
                "count": result.added,
                "query": query,
            },
        )
        return {
            "playlist_id": result.playlist_id,
            "name": result.name,
            "added": result.added,
            "resolved": result.resolved,
            "query": query,
        }
    except YTMusicAuthError:
        log.warning("YouTube Music sync aborted: authentication missing or invalid")
        raise
    except Exception as exc:
        log.exception("YouTube Music sync failed: %s", exc)
        if self.request.retries < 1:
            raise self.retry(exc=exc, countdown=5)
        raise


@app.task(
    bind=True,
    name="karaoke.tasks.add_to_ytmusic_playlist_task",
    autoretry_for=(Exception,),
    retry_backoff=True,
    max_retries=2,
    ignore_result=False,
)
def add_to_ytmusic_playlist_task(self, payload: dict[str, Any]) -> dict[str, Any]:
    """Append a single track to a YouTube Music playlist in the background."""
    from . import ytmusic_playlist

    playlist_id = str(payload.get("playlist_id") or "")
    artist = str(payload.get("artist") or "")
    title = str(payload.get("title") or "")
    video_id = str(payload.get("video_id") or "")

    ok, res = ytmusic_playlist.add_track_to_ytmusic_playlist(
        playlist_id, artist, title, video_id=video_id
    )
    return {"ok": ok, "video_id": res if ok else "", "error": "" if ok else res}

