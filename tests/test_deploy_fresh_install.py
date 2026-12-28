"""A fresh install from deploy/ must not recreate the default guest login or an undersized Postgres."""
import pathlib, unittest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent


def docs(p):
    return list(yaml.safe_load_all((ROOT / p).read_text()))


def container(p, deploy):
    d = next(x for x in docs(p) if x and x["kind"] == "Deployment" and x["metadata"]["name"] == deploy)
    return d["spec"]["template"]["spec"]["containers"][0]


class RabbitTests(unittest.TestCase):
    c = container("deploy/k8s/rabbitmq.yaml", "rabbitmq")

    def test_default_user_comes_from_the_secret_not_literals(self):
        env = {e["name"]: e for e in self.c["env"]}
        for var, key in (("RABBITMQ_DEFAULT_USER", "username"), ("RABBITMQ_DEFAULT_PASS", "password")):
            self.assertNotIn("value", env[var], var)
            self.assertEqual(env[var]["valueFrom"]["secretKeyRef"], {"name": "rabbitmq-credentials", "key": key})

    def test_no_guest_anywhere_in_the_deploy_tree(self):
        for f in (ROOT / "deploy").rglob("*.yaml"):
            if "charts" in f.relative_to(ROOT / "deploy").parts:
                continue                                                  # gitignored helm download
            code = "\n".join(l.split("#", 1)[0] for l in f.read_text().lower().splitlines())   # comments may mention it
            self.assertNotRegex(code, r"\bguest\b", str(f))

    def test_the_secret_is_made_by_an_externalsecret_from_the_same_openbao_path(self):
        es = docs("deploy/kustomize/base/external-secrets-store/externalsecret-rabbitmq-broker.yaml")[0]
        self.assertEqual((es["metadata"]["name"], es["metadata"]["namespace"]), ("rabbitmq-credentials", "karaoke"))
        self.assertEqual({d["remoteRef"]["key"] for d in es["spec"]["data"]}, {"karaoke/rabbitmq"})
        self.assertEqual(es["spec"]["secretStoreRef"]["name"], "vault-backend")
        kust = docs("deploy/kustomize/base/external-secrets-store/kustomization.yaml")[0]["resources"]
        self.assertIn("externalsecret-rabbitmq-broker.yaml", kust)


class PostgresTests(unittest.TestCase):
    c = container("deploy/k8s/postgres.yaml", "postgres")

    def test_same_major_version_as_the_live_cluster_and_the_host(self):
        self.assertEqual(self.c["image"], "postgres:18-alpine")           # a 16 server cannot restore the 18 dumps

    def test_max_connections_is_raised_and_memory_fits_it(self):
        args = self.c["args"]
        self.assertEqual(args[:1], ["-c"])
        n = int(next(a for a in args if a.startswith("max_connections=")).split("=")[1])
        self.assertGreaterEqual(n, 200)
        mem = self.c["resources"]["limits"]["memory"]
        self.assertEqual(mem, "2Gi")                                       # ~3-8 MB per backend + shared buffers

    def test_overlay_pin_agrees_with_the_base_image(self):
        k = docs("deploy/kustomize/base/karaoke/kustomization.yaml")[0]
        pin = next(i for i in k["images"] if i["name"] == "postgres")["newTag"]
        self.assertEqual("postgres:" + pin, self.c["image"])


class PasswordTests(unittest.TestCase):
    def env(self, p, deploy):
        return {e["name"]: e for e in container(p, deploy)["env"]}

    def test_postgres_role_comes_from_secret(self):
        e = self.env("deploy/k8s/postgres.yaml", "postgres")
        for var, key in (("POSTGRES_USER", "username"), ("POSTGRES_PASSWORD", "password")):
            self.assertNotIn("value", e[var], var)
            self.assertEqual(e[var]["valueFrom"]["secretKeyRef"], {"name": "postgres-credentials", "key": key})

    def test_api_url_is_composed_from_the_secret_with_the_vars_defined_first(self):
        c = container("deploy/k8s/deployment.yaml", "karaoke-api")
        names = [e["name"] for e in c["env"]]
        e = {x["name"]: x for x in c["env"]}
        self.assertEqual(e["PG_PASSWORD"]["valueFrom"]["secretKeyRef"], {"name": "postgres-credentials", "key": "password"})
        url = e["KARAOKE_PG_URL"]["value"]
        self.assertIn("$(PG_USER)", url); self.assertIn("$(PG_PASSWORD)", url)
        self.assertNotRegex(url, r"karaoke:[^$]")                           # no literal password after the user
        self.assertLess(names.index("PG_PASSWORD"), names.index("KARAOKE_PG_URL"))     # k8s expands only earlier entries

    def test_no_literal_database_password_left_in_the_cluster_manifests(self):
        for f in ("deploy/k8s/postgres.yaml", "deploy/k8s/deployment.yaml"):
            code = "\n".join(l.split("#", 1)[0] for l in (ROOT / f).read_text().splitlines())
            self.assertNotRegex(code, r"postgresql://[^:\s]+:(?!\$\()[^@\s]+@", f)

    def test_externalsecrets_for_postgres_and_obot_use_the_karaoke_vault_paths(self):
        for f, ns, key in (("externalsecret-postgres.yaml", "karaoke", "karaoke/postgres"), ("externalsecret-obot.yaml", "obot", "karaoke/obot")):
            es = docs("deploy/kustomize/base/external-secrets-store/" + f)[0]
            self.assertEqual(es["metadata"]["namespace"], ns)
            self.assertEqual({d["remoteRef"]["key"] for d in es["spec"]["data"]}, {key})
            self.assertIn(f, docs("deploy/kustomize/base/external-secrets-store/kustomization.yaml")[0]["resources"])
        obot = docs("deploy/kustomize/base/external-secrets-store/externalsecret-obot.yaml")[0]
        self.assertEqual({d["secretKey"] for d in obot["spec"]["data"]}, {"OBOT_SERVER_DSN", "OBOT_BOOTSTRAP_TOKEN"})   # what the obot deployment reads


if __name__ == "__main__":
    unittest.main()
