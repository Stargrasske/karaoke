"""The port-forward units must not be pinned to the deleted blue cluster (they were: kind-karaoke, gone since 2026-12-11)."""
from pathlib import Path
import re

SYSTEMD = Path(__file__).resolve().parent.parent / "deploy" / "systemd"


def _units():
    return [SYSTEMD / "karaoke-mq-forward.service", SYSTEMD / "karaoke-dashboards-forward.service"]


def test_forward_units_follow_the_active_cluster():
    for u in _units():
        text = u.read_text()
        assert "active-cluster" in text, f"{u.name} must read the active context"
        assert "kubectl --context kind-karaoke " not in text, f"{u.name} hard-codes the blue context"
        assert 'kubectl --context "$ctx"' in text


def test_no_unit_hardcodes_the_blue_context():
    for u in SYSTEMD.glob("*.service"):
        for line in u.read_text().splitlines():
            if line.lstrip().startswith("ExecStart"):
                assert not re.search(r"--context kind-karaoke(\s|$)", line), f"{u.name}: {line[:80]}"


def test_forward_units_avoid_systemd_braced_expansion():
    for u in _units():
        exec_line = next(l for l in u.read_text().splitlines() if l.startswith("ExecStart"))
        assert "${" not in exec_line      # systemd expands ${VAR} itself; keep plain $ctx for the shell
