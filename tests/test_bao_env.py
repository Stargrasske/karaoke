"""Secrets come from OpenBao into a tmpfs env file; no default broker login is left in the scripts."""
import base64, http.server, importlib.util, json, os, pathlib, re, stat, subprocess, tempfile, threading, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("bao_env", ROOT / "scripts" / "bao_env.py")
bao_env = importlib.util.module_from_spec(spec); spec.loader.exec_module(bao_env)

PW = 'pa55-w0rd_X'          # fake


class FakeBao(http.server.BaseHTTPRequestHandler):
    secret = {"username": "karaoke", "password": PW}
    login_ok = True

    def _send(self, code, obj):
        body = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); req = json.loads(self.rfile.read(n))
        if self.path == "/v1/auth/approle/login" and self.login_ok and req == {"role_id": "rid", "secret_id": "sid"}:
            return self._send(200, {"auth": {"client_token": "T"}})
        self._send(403, {"errors": ["denied"]})

    others = {"postgres": {"username": "karaoke", "password": "p/w:@?#x"},          # reserved URL characters on purpose
              "ai-providers": {"gemini_api_key": "gk-1", "openai_api_key": "ok-2"},
              "opensearch": {"karaoke_app": "os-app-pw", "backup": "os-backup-pw", "admin": "os-admin-pw",
                             "node.pem": "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"}}

    def do_GET(self):
        if self.headers.get("X-Vault-Token") != "T":
            return self._send(403, {"errors": ["denied"]})
        name = self.path.rsplit("/", 1)[-1]
        if self.path == "/v1/kv-work/data/karaoke/rabbitmq":
            return self._send(200, {"data": {"data": self.secret}})
        if self.path.startswith("/v1/kv-work/data/karaoke/") and name in self.others:
            return self._send(200, {"data": {"data": self.others[name]}})
        self._send(404, {})

    def log_message(self, *a):
        pass


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.HTTPServer(("127.0.0.1", 0), FakeBao)
        cls.addr = f"http://127.0.0.1:{cls.srv.server_port}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        FakeBao.login_ok = True; FakeBao.secret = {"username": "karaoke", "password": PW}
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        (self.tmp / "bao-role-id").write_text("rid\n"); (self.tmp / "bao-secret-id").write_text("sid\n")
        self.out = self.tmp / "run" / "karaoke" / "secrets.env"

    def test_writes_env_file_mode_600_and_returns_only_names(self):
        names = bao_env.render(self.addr, self.tmp, self.out)
        self.assertEqual(names, ["RABBITMQ_USER", "RABBITMQ_PASS", "GEMINI_API_KEY", "OPENAI_API_KEY", "OPENSEARCH_PASSWORD", "OPENSEARCH_USER",
                                 "KARAOKE_PG_URL", "CELERY_RESULT_BACKEND"])
        env = dict(l.split("=", 1) for l in self.out.read_text().splitlines())
        self.assertEqual(env["RABBITMQ_USER"], '"karaoke"'); self.assertEqual(env["RABBITMQ_PASS"], f'"{PW}"')
        self.assertEqual((env["GEMINI_API_KEY"], env["OPENAI_API_KEY"]), ('"gk-1"', '"ok-2"'))
        # templates: password URL-quoted, host from the script, database per variable
        self.assertEqual(env["KARAOKE_PG_URL"], '"postgresql://karaoke:p%2Fw%3A%40%3F%23x@active.karaoke.internal:30432/karaoke"')
        self.assertEqual(env["CELERY_RESULT_BACKEND"], '"db+postgresql+psycopg://karaoke:p%2Fw%3A%40%3F%23x@active.karaoke.internal:30432/celery_results"')
        self.assertEqual((env["OPENSEARCH_USER"], env["OPENSEARCH_PASSWORD"]), ('"karaoke_app"', '"os-app-pw"'))
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.out.parent.stat().st_mode), 0o700)
        self.assertFalse(list(self.out.parent.glob("*.tmp")))

    def test_services_file_never_holds_the_admin_or_backup_login_or_the_certs(self):
        bao_env.render(self.addr, self.tmp, self.out)
        text = self.out.read_text()
        for secret in ("os-admin-pw", "os-backup-pw", "BEGIN CERTIFICATE"):
            self.assertNotIn(secret, text)

    def test_backup_login_goes_to_its_own_file_that_no_service_loads(self):
        names = bao_env.render(self.addr, self.tmp, self.out.with_name(bao_env.BACKUP_FILE), bao_env.BACKUP_MAP, {}, bao_env.BACKUP_CONSTANTS)
        self.assertEqual(names, ["OS_PASSWORD", "OS_USER"])
        env = dict(l.split("=", 1) for l in self.out.with_name("backup.env").read_text().splitlines())
        self.assertEqual((env["OS_USER"], env["OS_PASSWORD"]), ('"backup"', '"os-backup-pw"'))
        self.assertNotIn("backup.env", (ROOT / "deploy/systemd/karaoke-.service.d/20-secrets.conf").read_text())

    def test_failed_login_leaves_the_existing_file_untouched(self):
        bao_env.render(self.addr, self.tmp, self.out); before = self.out.read_text()
        FakeBao.login_ok = False
        with self.assertRaises(Exception):
            bao_env.render(self.addr, self.tmp, self.out)
        self.assertEqual(self.out.read_text(), before)

    def test_missing_key_or_unrepresentable_value_is_rejected(self):
        FakeBao.secret = {"username": "karaoke"}
        with self.assertRaises(KeyError):
            bao_env.render(self.addr, self.tmp, self.out)
        FakeBao.secret = {"username": "karaoke", "password": 'a"b'}
        with self.assertRaises(ValueError):
            bao_env.render(self.addr, self.tmp, self.out)
        self.assertFalse(self.out.exists())

    def test_main_never_prints_the_value_and_fails_cleanly_when_bao_is_down(self):
        env = dict(os.environ, BAO_ADDR=self.addr, KARAOKE_BAO_DIR=str(self.tmp), KARAOKE_SECRETS_ENV=str(self.out))
        p = subprocess.run([str(ROOT / "scripts/bao_env.py")], env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn(PW, p.stdout + p.stderr)
        self.assertIn("RABBITMQ_PASS", p.stdout)
        env["BAO_ADDR"] = "http://127.0.0.1:1"
        p = subprocess.run([str(ROOT / "scripts/bao_env.py")], env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 1); self.assertIn("left untouched", p.stderr); self.assertNotIn(PW, p.stderr)


class Broker(http.server.BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):
        Broker.seen.append(self.headers.get("Authorization"))
        ok = self.headers.get("Authorization") == "Basic " + base64.b64encode(f"karaoke:{PW}".encode()).decode()
        self.send_response(200 if ok else 401); self.end_headers(); self.wfile.write(b"[]")

    def log_message(self, *a):
        pass


class ScriptTests(unittest.TestCase):
    def test_no_default_guest_login_left_in_the_kind_scripts(self):
        for f in ("backup.sh", "switch.sh"):
            text = (ROOT / "scripts/kind_bg" / f).read_text()
            self.assertNotRegex(text, r"-u\s+guest", f)
            self.assertNotIn("guest:guest", text, f)

    def test_mq_curl_sends_the_login_without_putting_it_in_argv(self):
        srv = http.server.HTTPServer(("127.0.0.1", 0), Broker); threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            text = (ROOT / "scripts/kind_bg/backup.sh").read_text()
            helper = re.search(r"(# RabbitMQ management login.*?\nmq_curl\(\) \{.*?\n\})\n", text, re.S).group(1)
            code = f'{helper}\nmq_curl -fsS http://127.0.0.1:{srv.server_port}/api/queues'
            ok = subprocess.run(["bash", "-c", code], env=dict(os.environ, RABBITMQ_USER="karaoke", RABBITMQ_PASS=PW),
                                capture_output=True, text=True)
            self.assertEqual((ok.returncode, ok.stdout), (0, "[]"), ok.stderr)
            argv_view = subprocess.run(["bash", "-c", helper + '\nset -x; mq_curl --version >/dev/null 2>&1; true'],
                                       env=dict(os.environ, RABBITMQ_USER="karaoke", RABBITMQ_PASS=PW), capture_output=True, text=True)
            self.assertNotIn(PW, argv_view.stdout)                   # nothing but the config-stream path is an argument
            noenv = subprocess.run(["bash", "-c", helper + f'\nmq_curl -fsS http://127.0.0.1:{srv.server_port}/'],
                                   env={k: v for k, v in os.environ.items() if not k.startswith("RABBITMQ_") and k != "XDG_RUNTIME_DIR"}
                                   | {"XDG_RUNTIME_DIR": tempfile.mkdtemp()}, capture_output=True, text=True)
            self.assertNotEqual(noenv.returncode, 0)                 # no env, no file: it refuses, it does not fall back to guest
            self.assertIn("RABBITMQ_USER not set", noenv.stderr)
        finally:
            srv.shutdown()


class UnitTests(unittest.TestCase):
    def test_dropin_reads_the_tmpfs_file_and_orders_after_the_renderer(self):
        t = (ROOT / "deploy/systemd/karaoke-.service.d/20-secrets.conf").read_text()
        self.assertIn("EnvironmentFile=-%t/karaoke/secrets.env", t)
        self.assertIn("After=bao-karaoke-env.service", t)

    def test_renderer_unit_is_outside_the_karaoke_prefix_so_the_dropin_does_not_apply_to_itself(self):
        u = ROOT / "deploy/systemd/bao-karaoke-env.service"
        self.assertTrue(u.exists()); self.assertFalse(u.name.startswith("karaoke-"))
        self.assertIn("Restart=on-failure", u.read_text())

    def test_makefile_installs_and_enables_the_renderer(self):
        mk = (ROOT / "Makefile").read_text()
        self.assertIn("bao-karaoke-env.service $(HOME)/.config/systemd/user/", mk)
        self.assertRegex(mk, r"systemctl --user enable karaoke\.target .* bao-karaoke-env\.service")


if __name__ == "__main__":
    unittest.main()
