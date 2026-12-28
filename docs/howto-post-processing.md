# How-To: Post-Processing (word timing + key/BPM analysis)

This guide covers the karaoke **post-processing pipeline** — the background system
that fills in two derived assets so lyrics *follow the music word-by-word* and the
visuals know each song's key and tempo:

1. **Word-level timing** — upgrades line-level synced lyrics (`[00:12.30] whole line`)
   to **Enhanced LRC** with per-word tags (`[00:12.30]<00:12.30>whole <00:12.80>line`).
   This is what makes the highlight track each word instead of jumping line-to-line.
2. **Audio analysis** — musical **key + tempo (BPM) + energy/brightness**, stored in
   the `track_analysis` table and shown in the TUI (Camelot wheel, rhythm bar, cartwheel).

The work is dispatched through **Celery**, using the existing **RabbitMQ broker**
running in the local kind cluster, and executed by a **host-side Celery worker**.
Flower provides the dashboard at http://127.0.0.1:5555. The old pika consumer is
still available as a rollback/manual path via `KARAOKE_ORCHESTRATOR=legacy`.

---

## TL;DR

```bash
# One-time / whenever the cluster is fresh
kubectl --context kind-karaoke apply -k deploy/k8s   # deploy the RabbitMQ broker

# Each working session (manual)
make mq-port-forward         # terminal A: expose broker to host (localhost:5672)
make celery-worker           # terminal B: run Celery worker
make celery-flower           # terminal C: dashboard on http://127.0.0.1:5555
make postprocess-enqueue-all # terminal C (optional): queue every track that needs work

# Preferred long-running setup
make systemd-install
make systemd-up              # starts mq-forward + Celery worker + Flower
```

The TUI also **auto-enqueues** whatever song you play, so in normal use you only need
the broker + worker running; the queue fills itself.

---

## Why lyrics sometimes don't "follow"

When lyrics come from **LRCLIB** (or plain text), they're usually **line-level only**:
each line has one timestamp for its start, and the player interpolates word positions.
That's why the highlight can drift or jump. Post-processing looks for **YouTube json3
captions** on the track's source video and, when present, rewrites the cached lyrics as
Enhanced LRC with real per-word timings.

Check any track from the repo root:

```bash
PYTHONPATH=src .venv/bin/python -c "
from karaoke import localcache
from karaoke.postprocess_queue import needs_postprocessing
conn = localcache.connect()
tid = localcache.find_track_id('Ian Asher & Phantogram', 'Black Out Days (Stay Away)', conn)
print('track_id:', tid, 'needs:', needs_postprocessing(tid, conn))
"
# -> needs: ['analysis', 'timings']   (empty list == already complete)
```

> **Note:** word-timing needs the video to actually *have* captions. If the source has
> none, the upgrade returns `no-captions` and the line-level timing is kept as the best
> available. To force word timing on a caption-less track, transcribe it with Whisper
> instead (see `karaoke --youtube <url> --download --force-transcribe`).

The chain also computes the music video's lyrics offset against the audio upload; see
[Audio vs video lyrics sync](av-sync.md).

---

## Architecture

```
 TUI plays a song ─┐
                   ├─► enqueue_if_needed() ──► RabbitMQ (kind cluster)
 make …-enqueue-all┘        (only if gaps)         │  queue: karaoke-postprocess-celery
                                                   ▼
                                   karaoke-celery-worker (HOST)
                                     • download audio (yt-dlp)
                                     • analyze key/BPM/energy  ─► track_analysis
                                     • upgrade word timings     ─► lyrics (Enhanced LRC)
                                                   │
                                                   ▼
                                            PostgreSQL (KARAOKE_PG_URL)
```

**Why the worker runs on the host (not in the slim API container):** it needs
access to the downloaded audio cache and the heavy analysis stack
(essentia/librosa/Whisper/yt-dlp), plus a PostgreSQL connection through
`KARAOKE_PG_URL`. Database connectivity is not tied to a SQLite file. RabbitMQ
runs in kind; other cluster services are documented in the
[platform topology](platform-services.md).

Key modules:
- `src/karaoke/postprocess_queue.py` — `needs_postprocessing()` (gap detection),
  `enqueue_if_needed()` / `publish_postprocess_task()` (publish to Celery by default;
  `KARAOKE_ORCHESTRATOR=legacy` keeps the old pika path available).
- `src/karaoke/celery_app.py` — Celery app configuration (RabbitMQ broker, queue
  name `karaoke-postprocess-celery`).
- `src/karaoke/tasks.py` — **Celery orchestrator task** (`postprocess_track`), which
  chains together the granular sub-tasks for downloading audio, analyzing, syncing
  lyrics, and rebuilding vectors. Also includes the individual sub-tasks.
- `src/karaoke/postprocess_worker.py` — Reusable **core logic functions** (`run_download_logic`,
  `run_analysis_logic`, `run_timings_logic`, `run_sync_logic`, `run_vectors_logic`)
  called by the Celery tasks. The legacy pika consumer has been removed.
- `scripts/enqueue_postprocess.py` — bulk backfill from PostgreSQL.
- `deploy/k8s/rabbitmq.yaml` — broker Deployment + NodePort Service.

---

## Step-by-step

### 1. Deploy the broker (idempotent)
```bash
kubectl --context kind-karaoke apply -k deploy/k8s
kubectl --context kind-karaoke -n karaoke get pods   # rabbitmq-… should be Running
```

### 2. Expose the broker to the host
The pre-existing kind cluster has no AMQP port mapping (adding one needs a cluster
recreate, which would destroy OpenSearch), so we port-forward instead:
```bash
make mq-port-forward     # localhost:5672 (AMQP) + 15672 (management UI)
```
Leave this running. Management UI: http://mq.active.karaoke.internal:30156/ (login `karaoke`, password in OpenBao `kv-work/karaoke/rabbitmq`; there is no `guest` user).

### 3. Run the worker
```bash
make celery-worker
```
It starts a Celery worker on queue `karaoke-postprocess-celery` and processes tasks
as they arrive. Keep it running while you use the app. For real use, prefer
`make systemd-up`: it starts `karaoke-celery-worker.service`, capped by
`karaoke-postprocess.slice` so analysis does not starve playback.

Two steps run on their own queues and workers, so a slow one never sits in
front of the fast steps of the next song:

| Queue | Worker | Runs |
|---|---|---|
| `karaoke-postprocess-celery` | `karaoke-celery-worker` (4 processes) | resolve, download, analysis, harmony, artist, year, vectors, finish |
| `karaoke-sync` | `karaoke-celery-sync` (2 processes, 3 threads each) | Whisper lyric sync (`make celery-sync-worker`) |
| `karaoke-clap` | `karaoke-celery-clap` (4 processes, each with its own model copy) | CLAP timbre embedding, CLAP genre label, and mood |

If `karaoke-celery-sync` is down, lyric sync waits in its queue and the rest of
the chain waits behind it; nothing else is held up.

The **artist** step (`resolve_artist`, before vectors so the search document
carries the artist's genres) links the song to its MusicBrainz artists:

- An artist string resolved before is linked instantly, with no request.
- A new string is resolved through this very song, and its genres are
  rewritten from MusicBrainz votes. Artists stored for the first time also get
  their Wikidata facts and a `karaoke-artists` document.
- A string MusicBrainz had nothing for (`unmatched`) or was too busy to answer
  (`failed`) is left to `make artists`, and is not pending. That way a
  library-wide enqueue can never turn into thousands of lookups.
- The step never retries and never fails the chain. MusicBrainz requests are
  paced machine-wide through a lock file, so four workers and a running
  `make artists` together stay within one request a second.

The **year** step (`resolve_year`, right after `resolve_artist` so the search document carries
`year`) finds the track's release year, one MusicBrainz request per *album*:

- An album already in `album_release` costs nothing; its tracks get the stored year.
- Live and compilation albums are ruled out by name (no request) or by MusicBrainz secondary
  type, and get no album year. A year written in the title (`(2004)`) is used instead; a
  remaster or remix year (`(2021 Remaster)`) is kept only as a last-resort fallback.
- A year written in the *album name* ("Intégrale #3 (1947)", "Beatport Top 100 June 2015";
  a range like "1949-1966" gives its first year; live albums excluded) is used as a hint when
  nothing better exists.
- An unreachable MusicBrainz stores nothing, so the album is tried again next time.
- `scripts/backfill_release_years.py` fills the existing library (resumable, about 1.05 s per
  album; run it as a transient `systemd-run --user` unit).
- `scripts/backfill_release_years.py --recordings` is an opt-in second pass for tracks still
  without a year (compilation, no-match or no album): one recording search per track, taking the
  earliest first-release-date of the song's non-live recordings. Outcomes are stored in
  `recording_year_lookup` and never repeated. The chain does not do this per track, so a
  library-wide enqueue can never turn into thousands of lookups.

Source priority when several exist: `album` > `recording` > `title` > `album-name` >
`title-remaster`; a better source always replaces a worse one, never the reverse.

### 3b. Run the dashboard

```bash
make celery-flower
```

Open http://127.0.0.1:5555 to watch tasks, worker status and failures. Under
systemd, `karaoke-celery-flower.service` is started by `karaoke.target`. Task
results are persisted in `~/.local/share/karaoke/celery-results.sqlite` by default,
so completed/failed task metadata survives worker restarts, and detailed logs for
each sub-task are visible.

### 4. Fill the queue
Either **play songs in the TUI** (auto-enqueues anything missing assets), or backfill
everything at once:
```bash
make postprocess-enqueue-all
```

### 5. Verify results
```bash
# queue drained?
kubectl --context kind-karaoke -n karaoke exec deploy/rabbitmq -- \
  rabbitmqctl list_queues name messages

# analysis written?
PYTHONPATH=src .venv/bin/python -c "
from karaoke import localcache, track_analysis
conn = localcache.connect()
tid = localcache.find_track_id('Ian Asher & Phantogram', 'Black Out Days (Stay Away)', conn)
print(track_analysis.get_analysis(tid, conn))
"
```

### Monitoring from the TUI

The TUI settings panel shows a live `worker-load:` line, refreshed every 3s:

```
worker-load: [████░░░░░░]  38% cpu · queue 0 · idle
worker-load: [█████████░] 92% cpu · queue 3 (1 busy) · working
worker-load: worker down · broker unreachable
```

- The ASCII bar is the worker process CPU% (of one core), read from `/proc`.
- `queue N` is ready messages; `(M busy)` is in-flight (unacked) tasks.
- `idle` / `working` reflects whether anything is queued or in flight.

Programmatic probe (same data the TUI uses):
```bash
PYTHONPATH=src .venv/bin/python -c "
from karaoke import postprocess_status as ps
print(ps.worker_load_line(ps.get_status()))
"
```
It reads the RabbitMQ **management API** (default `http://localhost:15672`,
forwarded alongside AMQP by `make mq-port-forward` / `karaoke-mq-forward.service`).

---

## Configuration (env vars)

| Variable | Default | Purpose |
|---|---|---|
| `RABBITMQ_HOST` | `localhost` | Broker host for publisher + worker. |
| `RABBITMQ_USER` / `RABBITMQ_PASS` | *(from OpenBao)* | Broker credentials. The systemd services get them from `kv-work/karaoke/rabbitmq` via `bao-karaoke-env.service` (see [Secrets](platform-services.md#secrets-openbao)). The code still falls back to `guest` when unset, which the broker no longer accepts. |
| `KARAOKE_ORCHESTRATOR` | `celery` | `celery` (default) publishes Celery tasks; `legacy` uses the old pika queue. |
| `KARAOKE_CELERY_POSTPROCESS_QUEUE` | `karaoke-postprocess-celery` | Celery queue name for post-processing tasks. |
| `CELERY_BROKER_URL` | *(derived from RabbitMQ env)* | Full Celery broker URL override. |
| `CELERY_RESULT_BACKEND` | `db+sqlite:///$XDG_DATA_HOME/karaoke/celery-results.sqlite` | Persistent task result backend. Override for Redis/etc. |
| `KARAOKE_CELERY_RESULT_DB` | `~/.local/share/karaoke/celery-results.sqlite` | SQLite result DB path when `CELERY_RESULT_BACKEND` is not set. |
| `KARAOKE_CELERY_RESULT_EXPIRES` | `604800` | Result retention in seconds (default 7 days). |
| `KARAOKE_COOKIES_FROM_BROWSER` | *(unset)* | Browser to pull YouTube cookies from (e.g. `firefox`) for Premium/age-restricted access. |
| `KARAOKE_YTDLP_REMOTE_COMPONENTS` | `ejs:github` | yt-dlp EJS challenge-solver components (see below). Set empty to disable. |

---

## Pitfalls & fixes

### "Requested format is not available" / only storyboards download
Modern YouTube requires solving JS **signature / `n` challenges** to expose real
audio/video formats. yt-dlp does this via **EJS remote components**, which need a JS
runtime (`deno` or `node`) installed on the host **and** the solver scripts enabled.
This project enables them by default (`KARAOKE_YTDLP_REMOTE_COMPONENTS=ejs:github`), so
downloads and caption probing work out of the box. If you see this error again:
- Ensure `deno` (or `node`) is installed and on `PATH`.
- Keep yt-dlp current: `.venv/bin/pip install -U yt-dlp`.
- To debug manually: `yt-dlp --list-formats <url> --remote-components ejs:github`.

### `timings upgrade → no-captions`
The source video has no usable captions. Word-timing can't be sourced; line-level timing
is retained. Use Whisper (`--force-transcribe`) if you need word timing anyway.

### `enqueue` silently does nothing
If the broker is unreachable, `enqueue_if_needed()` is a deliberate no-op (so the TUI
never blocks/crashes). Start `make mq-port-forward` first. Confirm reachability:
`(echo > /dev/tcp/localhost/5672) && echo ok`.

### Whisper sync redelivered in a loop / worker dies with `PRECONDITION_FAILED`
RabbitMQ closes a channel whose message stays unacknowledged longer than its
consumer timeout (30 min). With `task_acks_late=True`, a Whisper sync on a long
track under load outran it: the worker died and the message was redelivered —
to run Whisper from the start again (six copies of one instrumental, 2026-10-18).
`sync_lyrics` is therefore acknowledged on receipt (`acks_late=False`); the rest
of the chain keeps late acks. A sync lost to a crash is re-queued by the next
playback or backfill.

### A song whose sync can't succeed keeps being re-synced
It shouldn't any more: a sync that gives up deterministically (duration cap, no
timings, no line anchored on a heard word) is remembered in `sync_failures`
with a hash of the lyrics, and `needs_postprocessing` stops reporting `sync`
for that track until its lyrics change. Typical case: instrumentals with
mis-attached lyrics.

### Redoing a step that is already done
`needs_postprocessing` only reports what is *missing*. To redo something, pass
named steps — they run even when done:
`publish_postprocess_task(artist, title, full=True, steps=["chords", "mood"])`.
The TUI's `P` does exactly that for the playing song (chords, and the mood
timeline that reads them).

### Mood timeline backfill
`scripts/backfill_moods.py --limit 0` re-analyses every track without a current
`MOOD_VERSION` timeline (resumable: done rows are skipped). One process uses
about 2.5 cores; to go faster run shards — split the remaining ids into N lists
and give each process its own `--track-id` list (two copies of the plain
command would work through the same songs). Run them in
`karaoke-postprocess.slice`, and mind its caps (`CPUQuota=600%`,
`MemoryHigh=8G`): shards beyond the quota only share the same six cores, and
over `MemoryHigh` they swap. Raise it for the session only:
`systemctl --user set-property --runtime karaoke-postprocess.slice CPUQuota=1200% MemoryHigh=14G MemoryMax=18G`
(reverts at reboot). Re-run `make smart-playlists PUSH=1` afterwards.

### Queue lost after a broker restart
Expected — it's non-durable by design. Rebuild it: `make postprocess-enqueue-all`.
