"""The host-side services must find the cluster-hosted backends by the dnsmasq *.active names, never localhost."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
DROPIN = ROOT / "deploy" / "systemd" / "karaoke-.service.d" / "10-endpoints.conf"


def _env() -> dict:
    return dict(re.findall(r"^Environment=(\w+)=(\S+)$", DROPIN.read_text(), re.M))


def test_dropin_points_at_active_names():
    env = _env()
    assert env["OPENSEARCH_URL"] == "http://os.active.karaoke.internal:30920"
    assert not any("localhost" in v or "127.0.0.1" in v for v in env.values())


def test_makefile_links_the_dropin_dir():
    mk = (ROOT / "Makefile").read_text()
    assert "ln -sfn $(CURDIR)/deploy/systemd/karaoke-.service.d" in mk


def test_dropin_has_no_secret():
    assert not re.search(r"://[^:/\s]+:[^@\s]+@", DROPIN.read_text())
