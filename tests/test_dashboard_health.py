"""OpenSearch health: the cluster status is read, and a state change is logged once."""
import logging

from karaoke import dashboard_api as da


def test_cluster_status_is_read_and_unknown_values_are_unknown():
    assert da.opensearch_status_from({"status": "yellow", "number_of_nodes": 1}) == "yellow"
    assert da.opensearch_status_from({"status": "GREEN"}) == "green"
    assert da.opensearch_status_from({"status": "purple"}) == "unknown"
    assert da.opensearch_status_from({}) == "unknown"
    assert da.opensearch_status_from(None) == "unknown"


def test_a_state_change_is_logged_once_not_every_poll(caplog, monkeypatch):
    monkeypatch.setitem(da._os_state, "last", None)
    with caplog.at_level(logging.INFO, logger="karaoke.dashboard_api"):
        da._note_opensearch_state("yellow", "1 replica unplaced")
        da._note_opensearch_state("yellow", "1 replica unplaced")  # same state: no line
        da._note_opensearch_state("unreachable", "ConnectError: refused")
        da._note_opensearch_state("unreachable", "ConnectError: refused")
        da._note_opensearch_state("green")
    messages = [r.getMessage() for r in caplog.records if r.name == "karaoke.dashboard_api"]
    assert messages == [
        "health: OpenSearch is yellow (1 replica unplaced)",
        "health: OpenSearch is unreachable: ConnectError: refused",
        "health: OpenSearch is green",
    ]
    assert [r.levelno for r in caplog.records if "unreachable" in r.getMessage()] == [logging.WARNING]
