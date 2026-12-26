"""bao-karaoke-env.service must block until OpenBao answers, and no host default may point at the retired localhost:9200."""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
UNIT = (ROOT / "deploy" / "systemd" / "bao-karaoke-env.service").read_text()


def _setting(name):
    m = re.search(rf"^{name}=(.*)$", UNIT, re.M)
    assert m, f"{name} missing"
    return m.group(1)


def test_render_unit_retries_inside_the_unit_so_dependents_wait():
    exec_start = _setting("ExecStart")
    assert "bao_env.py && exit 0" in exec_start and "sleep" in exec_start and "exit 1" in exec_start
    assert _setting("Type") == "oneshot"


def test_start_timeout_is_longer_than_the_retry_loop():
    exec_start = _setting("ExecStart")
    tries = int(re.search(r"seq 1 (\d+)", exec_start).group(1))
    pause = int(re.search(r"sleep (\d+)", exec_start).group(1))
    assert int(_setting("TimeoutStartSec")) > tries * pause


def test_consumers_are_still_ordered_after_the_render_unit():
    dropin = (ROOT / "deploy" / "systemd" / "karaoke-.service.d" / "20-secrets.conf").read_text()
    assert "After=bao-karaoke-env.service" in dropin and "EnvironmentFile=-%t/karaoke/secrets.env" in dropin


def test_opensearch_defaults_use_the_active_name_not_localhost_9200(monkeypatch):
    monkeypatch.delenv("OPENSEARCH_URL", raising=False)
    for rel in ("src/karaoke/config.py", "src/karaoke/dashboard_api.py", ".env.example"):
        text = (ROOT / rel).read_text()
        assert "localhost:9200" not in text and "127.0.0.1:9200" not in text, rel
        assert "os.active.karaoke.internal:30920" in text, rel
