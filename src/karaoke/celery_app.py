"""Celery application for karaoke background workflows.

Celery is the new orchestration layer for heavy, retryable background work. It
uses the existing RabbitMQ broker exposed on localhost by `karaoke-mq-forward` /
`make mq-port-forward`, but keeps Celery messages on their own queue so the
legacy pika worker cannot consume an incompatible protocol body.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from urllib.parse import quote

from celery import Celery
from celery.signals import task_success

from .config import settings
from .logger import log

POSTPROCESS_QUEUE = os.environ.get(
    "KARAOKE_CELERY_POSTPROCESS_QUEUE", "karaoke-postprocess-celery")
#: CLAP embedding gets its own queue and a one-process worker
#: (karaoke-celery-clap.service): the model is ~1 GB per process.
CLAP_QUEUE = os.environ.get("KARAOKE_CELERY_CLAP_QUEUE", "karaoke-clap")
#: Whisper lyric sync gets its own queue and worker (karaoke-celery-sync.service).
#: One sync is 10-40 minutes of CPU; sharing the FIFO with the fast steps put a
#: wall of them in front of every new song and kept all six slots busy.
SYNC_QUEUE = os.environ.get("KARAOKE_CELERY_SYNC_QUEUE", "karaoke-sync")


def broker_url() -> str:
    """Return the Celery broker URL, defaulting to the existing RabbitMQ env."""
    if os.environ.get("CELERY_BROKER_URL"):
        return os.environ["CELERY_BROKER_URL"]
    host = os.environ.get("RABBITMQ_HOST", "localhost")
    port = os.environ.get("RABBITMQ_PORT", "5672")
    user = quote(os.environ.get("RABBITMQ_USER", "guest"), safe="")
    password = quote(os.environ.get("RABBITMQ_PASS", "guest"), safe="")
    vhost = quote(os.environ.get("RABBITMQ_VHOST", "/"), safe="")
    return f"amqp://{user}:{password}@{host}:{port}/{vhost}"


def result_backend_url() -> str | None:
    """Return the Celery result backend URL.

    Results are persisted by default in a local SQLite database under the
    karaoke data directory. That gives Flower/task debugging durable state
    without adding Redis just for phase 1. Override with CELERY_RESULT_BACKEND
    for another backend, or KARAOKE_CELERY_RESULT_DB for a different SQLite file.
    """
    if os.environ.get("CELERY_RESULT_BACKEND"):
        return os.environ["CELERY_RESULT_BACKEND"]
    path = Path(os.environ.get(
        "KARAOKE_CELERY_RESULT_DB",
        str(settings.data_dir / "celery-results.sqlite"),
    )).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"db+sqlite:///{path}"


from kombu import Queue

app = Celery("karaoke", broker=broker_url(), backend=result_backend_url())
app.conf.update(
    task_default_queue=POSTPROCESS_QUEUE,
    task_queues=(
        Queue(POSTPROCESS_QUEUE, queue_arguments={'x-max-priority': 10}),
        # Its own routing key. Without one kombu bound this queue to the
        # default exchange with the *postprocess* key, so every postprocess
        # message was also copied here and the CLAP worker ran it too.
        Queue(CLAP_QUEUE, routing_key=CLAP_QUEUE),
        Queue(SYNC_QUEUE, routing_key=SYNC_QUEUE),
    ),
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_track_started=True,
    worker_send_task_events=True,
    task_send_sent_event=True,
    task_ignore_result=False,
    result_extended=True,
    result_expires=int(os.environ.get("KARAOKE_CELERY_RESULT_EXPIRES", "604800")),
    worker_prefetch_multiplier=1,
    task_routes={
        "karaoke.tasks.postprocess_track": {"queue": POSTPROCESS_QUEUE},
        "karaoke.tasks.embed_clap": {"queue": CLAP_QUEUE},
        "karaoke.tasks.sync_lyrics": {"queue": SYNC_QUEUE},
    },
    timezone="UTC",
)

# Import task module after app creation so decorators bind to this app.
app.autodiscover_tasks(["karaoke"])


#: Routing key of the flat success event below. The Argo Events EventSource binds ``task.#`` on the ``celeryev`` exchange.
SUCCESS_EVENT_KEY = "task.succeeded"


def success_event(task_name: str, task_id: str, now: float | None = None) -> dict:
    """The flat event the Argo Events sensor and ``karaoke.events`` expect: name / uuid / state / timestamp.

    Celery's own task events cannot feed the sensor: ``task-received``/``-started``/``-succeeded`` arrive batched in a JSON
    array on ``task.multi`` and only ``task-received`` carries the task name, so the sensor's ``body.name`` filter never
    matched a real succeeded task. This is the one event it was designed around.
    """
    return {"name": task_name, "uuid": task_id, "state": "SUCCESS", "timestamp": time.time() if now is None else now,
            "type": "task-succeeded"}


@task_success.connect
def announce_success(sender=None, **_kwargs) -> None:
    """On every successful task, publish :func:`success_event` to the ``celeryev`` exchange (best effort: a broker hiccup
    must never fail or retry the task that just succeeded)."""
    try:
        event = success_event(sender.name, sender.request.id)
        with app.producer_or_acquire() as producer:
            producer.publish(event, exchange="celeryev", routing_key=SUCCESS_EVENT_KEY, serializer="json", retry=False)
    except Exception:  # noqa: BLE001
        log.debug("success event not published", exc_info=True)
