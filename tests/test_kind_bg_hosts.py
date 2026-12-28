"""Tests for scripts/kind_bg/hosts.py -- addn-hosts rendering + atomic write."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "kbg_hosts", Path(__file__).resolve().parent.parent / "scripts" / "kind_bg" / "hosts.py"
)
hosts = importlib.util.module_from_spec(_SPEC)
sys.modules["kbg_hosts"] = hosts
_SPEC.loader.exec_module(hosts)


def test_active_green_points_role_names_at_green():
    out = hosts.render_hosts("green")
    lines = {l.split()[0]: l for l in out.strip().splitlines()}
    # role 'active' line must carry the green IP; standby the blue IP
    active_line = [l for l in out.splitlines() if "active.karaoke.internal" in l and "os.active" in l][0]
    standby_line = [l for l in out.splitlines() if "standby.karaoke.internal" in l][0]
    assert active_line.startswith("172.30.0.12")
    assert standby_line.startswith("172.30.0.11")
    # stable colour names never move
    assert any(l.startswith("172.30.0.11") and "os.blue.karaoke.internal" in l for l in out.splitlines())
    assert any(l.startswith("172.30.0.12") and "os.green.karaoke.internal" in l for l in out.splitlines())


def test_active_blue_is_mirror():
    out = hosts.render_hosts("blue")
    active_line = [l for l in out.splitlines() if "os.active.karaoke.internal" in l][0]
    assert active_line.startswith("172.30.0.11")


def test_invalid_colour_raises():
    with pytest.raises(ValueError):
        hosts.render_hosts("purple")


def test_write_atomic_replaces(tmp_path):
    p = tmp_path / "hosts"
    p.write_text("old\n")
    hosts.write_atomic(str(p), hosts.render_hosts("green"))
    assert "os.active.karaoke.internal" in p.read_text()
    # dnsmasq runs unprivileged; an mkstemp-default 0600 file would be unreadable
    assert p.stat().st_mode & 0o777 == 0o644
    # no leftover temp files
    assert list(tmp_path.iterdir()) == [p]
