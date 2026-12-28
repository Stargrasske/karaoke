"""os_snapshot.py: restore must never write to the shared repository from a second cluster, or delete anything."""
import importlib.util
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("os_snapshot", ROOT / "scripts/kind_bg/os_snapshot.py")
snap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(snap)


def client(repo=None):
    c = MagicMock()
    c.snapshot.get_repository.return_value = {"shared": repo} if repo else {}
    c.snapshot.get.return_value = {"snapshots": [
        {"snapshot": "new", "state": "SUCCESS", "start_time_in_millis": 2},
        {"snapshot": "broken", "state": "PARTIAL", "start_time_in_millis": 3},
        {"snapshot": "old", "state": "SUCCESS", "start_time_in_millis": 1}]}
    c.snapshot.restore.return_value = {"snapshot": {"shards": {"total": 1, "failed": 0}}}
    return c


def test_restore_registers_read_only_and_takes_the_newest_good_snapshot():
    c = client()
    assert snap.restore(c, None, "tracks", same_cluster=False) == 0
    assert c.snapshot.create_repository.call_args.kwargs["body"]["settings"]["readonly"] is True
    assert c.snapshot.restore.call_args.kwargs["snapshot"] == "new"
    assert not c.indices.method_calls


def test_restore_refuses_a_writable_repository_on_a_second_cluster():
    c = client({"type": "fs", "settings": {"location": "/snapshots"}})
    assert snap.restore(c, None, "tracks", same_cluster=False) == 2
    c.snapshot.restore.assert_not_called()


def test_restore_needs_an_explicit_target():
    with pytest.raises(SystemExit):
        snap.main(["restore"])


def test_overwrite_closes_only_snapshot_indices_that_exist_and_deletes_nothing():
    c = client()
    c.snapshot.get.side_effect = lambda **kw: {"snapshots": [{"indices": ["tracks", "tracks-new", ".kibana_1", ".opendistro_security"]}]}
    c.indices.exists.side_effect = lambda index: index != "tracks-new"
    assert snap.restore(c, "s", snap.INDICES, same_cluster=False, overwrite=True) == 0
    assert [k.kwargs["index"] for k in c.indices.close.call_args_list] == ["tracks", ".kibana_1"]
    c.indices.delete.assert_not_called()


def test_writer_makes_the_other_cluster_read_only_first():
    order = []
    new, old = client({"settings": {}}), client({"settings": {}})
    new.snapshot.create_repository.side_effect = lambda **kw: order.append(("new", kw["body"]["settings"]["readonly"]))
    old.snapshot.create_repository.side_effect = lambda **kw: order.append(("old", kw["body"]["settings"]["readonly"]))
    assert snap.writer(new, old) == 0
    assert order == [("old", True), ("new", False)]


def test_take_refuses_a_read_only_repository_case():
    c = client({"settings": {"readonly": "true"}})
    assert snap.take(c) == 2
    c.snapshot.create.assert_not_called()


def test_prune_removes_only_old_nightly_snapshots():
    c = client()
    c.snapshot.get.return_value = {"snapshots": [
        {"snapshot": n, "state": "SUCCESS", "start_time_in_millis": i}
        for i, n in enumerate(["switch-a", "karaoke-nightly-1", "karaoke-manual", "karaoke-nightly-2", "karaoke-nightly-3"])]}
    assert snap.prune(c, keep=2) == 1
    assert c.snapshot.delete.call_args.kwargs["snapshot"] == "karaoke-nightly-1"


def test_switch_refuses_to_sync_onto_the_active_colour(tmp_path):
    state = tmp_path / ".config/karaoke"
    state.mkdir(parents=True)
    (state / "active-cluster").write_text("color=green\ncontext=kind-karaoke-green\n")
    r = subprocess.run(["bash", str(ROOT / "scripts/kind_bg/switch.sh"), "--to", "green", "--dry-run"],
                       env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
    assert r.returncode == 2 and "already the active colour" in r.stderr
