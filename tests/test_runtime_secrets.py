"""src/karaoke/__init__.py loads the rendered OpenBao secrets for shells and CLIs; real env wins; absent file is harmless."""
import os, pathlib, subprocess, sys, tempfile, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def run(env_extra, code="import os,karaoke;print(os.environ.get('KARAOKE_PG_URL','-'),os.environ.get('RABBITMQ_USER','-'))"):
    env = {k: v for k, v in os.environ.items() if k not in ("KARAOKE_PG_URL", "RABBITMQ_USER", "KARAOKE_SECRETS_ENV", "XDG_RUNTIME_DIR")}
    env.update(PYTHONPATH=str(ROOT / "src"), **env_extra)
    p = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout.split()


class LoaderTests(unittest.TestCase):
    def setUp(self):
        self.f = pathlib.Path(tempfile.mkdtemp()) / "secrets.env"
        self.f.write_text('KARAOKE_PG_URL="postgresql://u:p%40w@h:1/d"\nRABBITMQ_USER="karaoke"\n# comment\n\nbroken line\n')

    def test_variables_from_the_file_are_set_unquoted(self):
        self.assertEqual(run({"KARAOKE_SECRETS_ENV": str(self.f)}), ["postgresql://u:p%40w@h:1/d", "karaoke"])

    def test_a_real_environment_variable_wins(self):
        self.assertEqual(run({"KARAOKE_SECRETS_ENV": str(self.f), "KARAOKE_PG_URL": "postgresql://real"}),
                         ["postgresql://real", "karaoke"])

    def test_default_location_is_runtime_dir(self):
        d = self.f.parent / "karaoke"; d.mkdir(); (d / "secrets.env").write_text('RABBITMQ_USER="fromrt"\n')
        self.assertEqual(run({"XDG_RUNTIME_DIR": str(self.f.parent)}), ["-", "fromrt"])

    def test_missing_file_changes_nothing_and_does_not_fail(self):
        self.assertEqual(run({"KARAOKE_SECRETS_ENV": "/nonexistent/x"}), ["-", "-"])

    def test_the_test_suite_is_hermetic(self):
        self.assertEqual(os.environ["KARAOKE_SECRETS_ENV"], "/nonexistent/secrets.env")     # set by tests/conftest.py


if __name__ == "__main__":
    unittest.main()
