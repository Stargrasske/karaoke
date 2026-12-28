"""The worker publishes the one flat event the Argo Events sensor and karaoke.events were designed around."""
import pathlib, unittest
from types import SimpleNamespace
from unittest import mock

import yaml

from karaoke import celery_app

ROOT = pathlib.Path(__file__).resolve().parent.parent
SENSOR = yaml.safe_load((ROOT / "deploy/k8s/argo-events/celery-postprocess-sensor.yaml").read_text())


class EmitterTests(unittest.TestCase):
    def test_event_is_flat_with_name_uuid_state_timestamp(self):
        ev = celery_app.success_event("karaoke.tasks.embed_clap", "abc-123", now=1797079100.5)
        self.assertEqual(ev, {"name": "karaoke.tasks.embed_clap", "uuid": "abc-123", "state": "SUCCESS",
                              "timestamp": 1797079100.5, "type": "task-succeeded"})

    def test_handler_publishes_to_celeryev_with_the_success_routing_key(self):
        producer = mock.MagicMock()
        with mock.patch.object(celery_app.app, "producer_or_acquire") as acquire:
            acquire.return_value.__enter__.return_value = producer
            celery_app.announce_success(sender=SimpleNamespace(name="karaoke.tasks.sync_lyrics", request=SimpleNamespace(id="u-1")))
        (body,), kw = producer.publish.call_args
        self.assertEqual((body["name"], body["uuid"], body["state"]), ("karaoke.tasks.sync_lyrics", "u-1", "SUCCESS"))
        self.assertEqual((kw["exchange"], kw["routing_key"], kw["serializer"]), ("celeryev", "task.succeeded", "json"))

    def test_a_broker_failure_never_breaks_the_task(self):
        with mock.patch.object(celery_app.app, "producer_or_acquire", side_effect=OSError("broker down")):
            celery_app.announce_success(sender=SimpleNamespace(name="karaoke.tasks.x", request=SimpleNamespace(id="u")))   # must not raise

    def test_routing_key_is_covered_by_the_eventsource_binding(self):
        es = yaml.safe_load((ROOT / "deploy/k8s/argo-events/amqp-celery-eventsource.yaml").read_text())
        self.assertEqual(es["spec"]["amqp"]["taskEvents"]["routingKey"], "task.#")
        self.assertTrue(celery_app.SUCCESS_EVENT_KEY.startswith("task."))


class SensorMatchesTheEventTests(unittest.TestCase):
    event = celery_app.success_event("karaoke.tasks.postprocess_track", "u-2", now=1.0)
    http = SENSOR["spec"]["triggers"][0]["template"]["http"]

    def test_every_field_the_sensor_reads_exists_in_the_event(self):
        paths = [f["path"] for f in SENSOR["spec"]["dependencies"][0]["filters"]["data"]]
        paths += [p["src"]["dataKey"] for p in self.http["payload"]]
        for path in paths:
            self.assertTrue(path == "body" or (path.startswith("body.") and path[5:] in self.event), path)

    def test_sensor_keeps_only_successful_karaoke_tasks(self):
        by_path = {f["path"]: f["value"] for f in SENSOR["spec"]["dependencies"][0]["filters"]["data"]}
        self.assertEqual(by_path["body.name"], ["karaoke.tasks.*"]); self.assertEqual(by_path["body.state"], ["SUCCESS"])

    def test_document_fields_are_the_ones_events_py_reads(self):
        dests = {p["dest"] for p in self.http["payload"]}
        self.assertTrue({"task_id", "task_name", "state", "ts"} <= dests)


if __name__ == "__main__":
    unittest.main()
