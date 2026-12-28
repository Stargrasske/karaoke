"""ESO wiring: same store name as the platform clusters, scoped, read-only AppRole, nothing secret in git."""
import pathlib, re, unittest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
K = ROOT / "deploy/kustomize"


def load(p):
    return list(yaml.safe_load_all((ROOT / p).read_text()))


class StoreTests(unittest.TestCase):
    store = load("deploy/kustomize/base/external-secrets-store/clustersecretstore.yaml")[0]

    def test_same_name_and_kind_as_the_platform_store(self):
        self.assertEqual((self.store["apiVersion"], self.store["kind"], self.store["metadata"]["name"]),
                         ("external-secrets.io/v1", "ClusterSecretStore", "vault-backend"))

    def test_points_at_the_local_openbao_over_the_docker_bridge_kv_v2(self):
        v = self.store["spec"]["provider"]["vault"]
        self.assertEqual((v["server"], v["path"], v["version"]), ("http://172.30.0.1:8200", "kv-work", "v2"))

    def test_scoped_to_listed_namespaces_unlike_the_unscoped_platform_store(self):
        conds = self.store["spec"]["conditions"]
        self.assertEqual(conds, [{"namespaces": ["argo-events", "default", "karaoke", "obot"]}])

    def test_approle_credentials_are_references_not_values(self):
        a = self.store["spec"]["provider"]["vault"]["auth"]["appRole"]
        self.assertEqual(a["roleRef"]["name"], "vault-approle-eso"); self.assertEqual(a["secretRef"]["name"], "vault-approle-eso")
        self.assertNotIn("roleId", a)          # literal role id would be a value in git


class ExternalSecretTests(unittest.TestCase):
    es = load("deploy/kustomize/base/external-secrets-store/externalsecret-rabbitmq.yaml")[0]

    def test_pulls_the_broker_login_from_the_karaoke_path_via_vault_backend(self):
        s = self.es["spec"]
        self.assertEqual(s["secretStoreRef"], {"name": "vault-backend", "kind": "ClusterSecretStore"})
        self.assertEqual(s["target"]["name"], "rabbitmq-secret")                    # the name the eventsource already uses
        self.assertEqual({d["secretKey"]: (d["remoteRef"]["key"], d["remoteRef"]["property"]) for d in s["data"]},
                         {"username": ("karaoke/rabbitmq", "username"), "password": ("karaoke/rabbitmq", "password")})
        self.assertEqual(self.es["metadata"]["namespace"], "argo-events")          # must be in the store's allowed namespaces

    def test_eventsource_reads_the_same_secret_name(self):
        text = (ROOT / "deploy/k8s/argo-events/amqp-celery-eventsource.yaml").read_text()
        self.assertGreaterEqual(text.count("name: rabbitmq-secret"), 2)


class WiringTests(unittest.TestCase):
    def test_chart_is_pinned_and_from_the_official_repo(self):
        k = load("deploy/kustomize/base/external-secrets/kustomization.yaml")[0]["helmCharts"][0]
        self.assertEqual(k["repo"], "https://charts.external-secrets.io")
        self.assertRegex(k["version"], r"^\d+\.\d+\.\d+$")

    def test_green_overlay_and_argo_apps_exist_and_chart_comes_before_store(self):
        ov = load("deploy/kustomize/overlays/green/kustomization.yaml")[0]["resources"]
        self.assertLess(ov.index("external-secrets"), ov.index("external-secrets-store"))
        apps = {d["metadata"]["name"]: d["spec"]["source"]["path"] for d in load("deploy/argocd/apps/green/apps.yaml")}
        self.assertEqual(apps["external-secrets-green"], "deploy/kustomize/overlays/green/external-secrets")
        self.assertEqual(apps["external-secrets-store-green"], "deploy/kustomize/overlays/green/external-secrets-store")
        for d in ("external-secrets", "external-secrets-store"):
            self.assertTrue((K / "overlays/green" / d / "kustomization.yaml").exists())

    def test_no_credential_values_in_the_new_manifests(self):
        files = [f for d in ("base/external-secrets", "base/external-secrets-store") for f in (K / d).rglob("*.yaml")
                 if "charts" not in f.relative_to(K).parts]                 # ./charts is the gitignored helm download
        self.assertGreaterEqual(len(files), 5)
        for f in files:
            text = f.read_text()
            self.assertNotRegex(text, r"\b(hvs|hvb)\.[A-Za-z0-9_-]{20,}", f.name)            # OpenBao token shapes
            self.assertNotRegex(text, r"(?i)^\s*(password|secret[-_]?id|role[-_]?id|token)\s*:\s*\S+", f.name)

    def test_bootstrap_target_reads_files_outside_git_and_is_phony(self):
        mk = (ROOT / "Makefile").read_text()
        self.assertIn("eso-bootstrap: ##", mk); self.assertRegex(mk, r"(?s)\.PHONY:.*?eso-bootstrap")
        self.assertIn("--from-file=role-id=", mk); self.assertNotRegex(mk, r"--from-literal=(role|secret)-id")



class OpenSearchAuthTests(unittest.TestCase):
    es = {d["metadata"]["name"]: d for d in load("deploy/kustomize/base/external-secrets-store/externalsecret-opensearch.yaml")}
    users = ["admin", "kibanaserver", "karaoke_app", "a2a_writer", "a2a_reader", "backup", "sensor"]

    def test_values_have_security_on_and_no_demo_certs(self):
        v = (K / "base/opensearch/values.yaml").read_text()
        self.assertNotIn("DISABLE_SECURITY_PLUGIN", v); self.assertNotIn("security.disabled", v)
        self.assertIn("allow_unsafe_democertificates: false", v)
        self.assertNotIn("DISABLE_SECURITY_DASHBOARDS_PLUGIN", (K / "base/opensearch-dashboards/values.yaml").read_text())

    def test_every_user_has_a_hash_in_the_template_and_a_password_in_the_seed_script(self):
        tpl = self.es["opensearch-securityconfig"]["spec"]["target"]["template"]["data"]["internal_users.yml"]
        seed = (ROOT / "scripts/os_security_seed.py").read_text()
        for u in self.users:
            self.assertIn("{{ ." + u + "_hash }}", tpl); self.assertIn('"' + u + '"', seed)

    def test_a2a_writer_is_limited_to_the_two_fleet_prefixes(self):
        roles = yaml.safe_load(self.es["opensearch-securityconfig"]["spec"]["target"]["template"]["data"]["roles.yml"])
        pats = [p for ip in roles["a2a_writer"]["index_permissions"] for p in ip["index_patterns"]]
        self.assertEqual(sorted(pats), ["a2a-fleet-*", "watch-fleet-*"])

    def test_no_anonymous_access_is_configured(self):
        data = self.es["opensearch-securityconfig"]["spec"]["target"]["template"]["data"]
        cfg = yaml.safe_load(data["config.yml"])
        self.assertFalse(cfg["config"]["dynamic"]["http"]["anonymous_auth_enabled"])
        self.assertNotIn("anon_transition", yaml.safe_load(data["roles.yml"]))
        mapping = yaml.safe_load(data["roles_mapping.yml"])
        self.assertNotIn("anon_transition", mapping)
        self.assertFalse([k for k, v in mapping.items() if "opendistro_security_anonymous_backendrole" in (v.get("backend_roles") or [])])

    def test_clients_have_their_own_secret_and_role_in_the_right_namespace(self):
        for name, ns, user, key in (("opensearch-credentials", "karaoke", "karaoke_app", "karaoke_app"),
                                    ("opensearch-sensor", "argo-events", "sensor", "sensor")):
            es = self.es[name]
            self.assertEqual(es["metadata"]["namespace"], ns)
            d = es["spec"]["target"]["template"]["data"]
            self.assertEqual((d["username"], d["password"]), (user, "{{ ." + key + " }}"))

    def test_api_pod_and_sensor_read_those_secrets(self):
        dep = [d for d in load("deploy/k8s/deployment.yaml") if d and d["kind"] == "Deployment"][0]
        env = {e["name"]: e for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertEqual(env["OPENSEARCH_USER"]["valueFrom"]["secretKeyRef"], {"name": "opensearch-credentials", "key": "username"})
        self.assertEqual(env["OPENSEARCH_PASSWORD"]["valueFrom"]["secretKeyRef"], {"name": "opensearch-credentials", "key": "password"})
        sensor = load("deploy/k8s/argo-events/celery-postprocess-sensor.yaml")[0]
        trig = [t for t in sensor["spec"]["triggers"] if "opensearch" in t["template"]["http"]["url"]][0]["template"]["http"]
        self.assertEqual(trig["basicAuth"]["username"], {"name": "opensearch-sensor", "key": "username"})
        self.assertEqual(trig["basicAuth"]["password"], {"name": "opensearch-sensor", "key": "password"})

    def test_backup_role_can_read_metadata_but_never_write(self):
        roles = yaml.safe_load(self.es["opensearch-securityconfig"]["spec"]["target"]["template"]["data"]["roles.yml"])
        actions = [a for ip in roles["backup"]["index_permissions"] for a in ip["allowed_actions"]]
        for needed in ("read", "indices:admin/mappings/get", "indices:admin/aliases/get"):
            self.assertIn(needed, actions)
        for write in ("crud", "write", "create_index", "delete", "manage", "indices_all", "*"):
            self.assertNotIn(write, actions)

    def test_no_secret_value_in_git(self):
        txt = (K / "base/external-secrets-store/externalsecret-opensearch.yaml").read_text()
        self.assertNotRegex(txt, r"\$2[aby]\$\d\d\$[./A-Za-z0-9]{20,}"); self.assertNotIn("BEGIN", txt)

if __name__ == "__main__":
    unittest.main()
