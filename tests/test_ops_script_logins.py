"""The backup/ops scripts log in to OpenSearch (backup role for reads, admin only for the dashboards repair)."""
import base64, http.server, importlib.util, json, os, pathlib, re, subprocess, threading, unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load(rel, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


class Fake(http.server.BaseHTTPRequestHandler):
    seen: list = []
    accept = "backup:bpw"            # the only login this fake OpenSearch accepts

    def _go(self):
        auth = self.headers.get("Authorization", "")
        Fake.seen.append(auth)
        ok = auth == "Basic " + base64.b64encode(self.accept.encode()).decode()
        body = json.dumps({"hits": {"hits": []}, "version": {"number": "3"}} if ok else {"error": "no"}).encode()
        self.send_response(200 if ok else 401); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    do_GET = do_POST = do_PUT = _go

    def log_message(self, *a):
        pass


def creds(user, pw):
    return {"OS_USER": user, "OS_PASSWORD": pw}


class ScriptLoginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.HTTPServer(("127.0.0.1", 0), Fake)
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        Fake.seen = []; Fake.accept = "backup:bpw"
        p = mock.patch.dict(os.environ, creds("backup", "bpw"), clear=False); p.start(); self.addCleanup(p.stop)

    def test_verify_sends_the_backup_login(self):
        v = load("scripts/kind_bg/verify.py", "verify_t")
        self.assertEqual(v.top_ids(self.url, "tracks"), [])
        v._get(self.url + "/_cat/indices")
        self.assertTrue(all(a.startswith("Basic ") for a in Fake.seen) and len(Fake.seen) == 2)

    def test_verify_fails_loudly_with_a_wrong_login(self):
        v = load("scripts/kind_bg/verify.py", "verify_t2")
        with mock.patch.dict(os.environ, creds("backup", "wrong")), self.assertRaises(Exception) as cm:
            v._get(self.url + "/x")
        self.assertIn("401", str(cm.exception))

    def test_os_dump_client_is_built_with_the_login(self):
        d = load("scripts/kind_bg/os_dump.py", "os_dump_t")
        with mock.patch("opensearchpy.OpenSearch") as cls:
            d.make_client(self.url)
        self.assertEqual(cls.call_args.kwargs["http_auth"], ("backup", "bpw"))

    def test_vector_backup_and_bench_and_backfill_send_the_login(self):
        Fake.accept = "karaoke_app:apw"
        with mock.patch.dict(os.environ, creds("karaoke_app", "apw")):
            vb = load("scripts/vector_backup.py", "vb_t")
            with mock.patch.object(vb, "OPENSEARCH_URL", self.url):
                vb._os_request("/x")
            bench = load("scripts/bench_artist_retrieval.py", "bench_t")
            bench._request(self.url, "GET", "/x")
        self.assertEqual(len(Fake.seen), 2); self.assertTrue(all(a.startswith("Basic ") for a in Fake.seen))

    def test_repair_dashboards_uses_whatever_login_switch_sh_passes_in(self):
        Fake.accept = "admin:apw"
        r = load("scripts/kind_bg/repair_dashboards.py", "repair_t")
        with mock.patch.dict(os.environ, creds("admin", "apw")):
            code, _ = r.call(self.url + "/x")
        self.assertEqual(code, 200)

    def test_health_check_reports_ok_with_the_login_and_rejected_without_it(self):
        h = load("scripts/healthcheck.py", "health_t")
        with mock.patch.object(h, "OPENSEARCH_URL", self.url):
            self.assertEqual(h.check_opensearch()[0], h.OK)
            with mock.patch.dict(os.environ, creds("backup", "wrong")):
                status, msg = h.check_opensearch()
        self.assertEqual(status, h.FAIL); self.assertIn("rejected the login", msg); self.assertNotIn("unreachable", msg)


class BashWiringTests(unittest.TestCase):
    sw = (ROOT / "scripts/kind_bg/switch.sh").read_text()
    bk = (ROOT / "scripts/kind_bg/backup.sh").read_text()

    def test_scripts_parse(self):
        for f in ("switch.sh", "backup.sh"):
            self.assertEqual(subprocess.run(["bash", "-n", str(ROOT / "scripts/kind_bg" / f)]).returncode, 0, f)

    def test_each_switch_step_uses_its_own_role(self):
        self.assertIn('snap restore --url $(os_url "$TO") --snapshot $SNAP --overwrite', self.sw)                    # sync = snapshot
        self.assertNotIn("os_dump.py", self.sw)
        self.assertRegex(self.sw, r'repair_dashboards\(\) \{\n  as_admin ')                                              # repair = admin

    def test_no_password_can_reach_a_dry_run_echo(self):
        self.assertNotRegex(self.sw, r'run "[^"\n]*\$OPENSEARCH_PASSWORD')      # expanded only when the wrapper runs, never in the echoed string

    def test_backup_sh_sources_the_separate_backup_file_before_the_dump(self):
        self.assertLess(self.bk.index('. "$BACKUP_ENV"'), self.bk.index('os_dump.py" dump'))
        self.assertIn('. "$BACKUP_ENV"', self.bk)

    def test_os_login_only_knows_the_seeded_roles(self):
        src = (ROOT / "scripts/os_login.py").read_text()
        self.assertIn("from os_security_seed import PATH, USERS", src)
        self.assertNotRegex(src, r"print\([^)]*(admin|backup)[^)]*['\"]\)")     # never prints a literal secret


if __name__ == "__main__":
    unittest.main()
