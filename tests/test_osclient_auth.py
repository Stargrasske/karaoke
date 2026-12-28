"""The services send their own OpenSearch login when one is rendered, and still work without (transition phase)."""
import base64, os, unittest
from unittest import mock

from karaoke import osclient


class AuthTests(unittest.TestCase):
    def test_login_from_the_environment(self):
        with mock.patch.dict(os.environ, {"OPENSEARCH_USER": "karaoke_app", "OPENSEARCH_PASSWORD": "pw"}):
            self.assertEqual(osclient.auth(), ("karaoke_app", "pw"))

    def test_none_without_a_login_or_with_half_of_one(self):
        for env in ({}, {"OPENSEARCH_USER": "karaoke_app"}, {"OPENSEARCH_PASSWORD": "pw"}):
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertIsNone(osclient.auth())

    def test_client_is_built_with_the_login(self):
        with mock.patch.dict(os.environ, {"OPENSEARCH_USER": "karaoke_app", "OPENSEARCH_PASSWORD": "pw"}), \
                mock.patch.object(osclient, "OpenSearch") as os_cls:
            osclient.client()
        self.assertEqual(os_cls.call_args.kwargs["http_auth"], ("karaoke_app", "pw"))


class PrecedenceAndHeaderTests(unittest.TestCase):
    both = {"OS_USER": "backup", "OS_PASSWORD": "bpw", "OPENSEARCH_USER": "karaoke_app", "OPENSEARCH_PASSWORD": "apw"}

    def test_the_explicit_backup_login_wins_over_the_service_login(self):
        with mock.patch.dict(os.environ, self.both, clear=True):
            self.assertEqual(osclient.auth(), ("backup", "bpw"))

    def test_service_login_is_used_when_no_backup_login_is_sourced(self):
        with mock.patch.dict(os.environ, {k: v for k, v in self.both.items() if k.startswith("OPENSEARCH")}, clear=True):
            self.assertEqual(osclient.auth(), ("karaoke_app", "apw"))

    def test_half_a_backup_login_falls_through_to_the_service_login(self):
        env = dict(self.both); del env["OS_PASSWORD"]
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(osclient.auth(), ("karaoke_app", "apw"))

    def test_header_is_basic_auth_and_empty_without_a_login(self):
        with mock.patch.dict(os.environ, {"OS_USER": "backup", "OS_PASSWORD": "p:w"}, clear=True):
            h = osclient.auth_header()["Authorization"]
        self.assertEqual(base64.b64decode(h.removeprefix("Basic ")).decode(), "backup:p:w")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(osclient.auth_header(), {})


if __name__ == "__main__":
    unittest.main()
