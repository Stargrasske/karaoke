#!/usr/bin/env python3
"""Create the OpenSearch security material in OpenBao (kv-work/karaoke/opensearch). Run once; never overwrites.

Generates, locally and only in memory/tmp (nothing is printed, nothing lands in git):
  * our own CA + a node cert + an admin cert (OpenSearch's security plugin needs transport TLS even on one node)
  * one random password per client role, plus its bcrypt hash (what internal_users.yml carries)

Logs in with the host AppRole (~/.config/karaoke/bao-*), which may write kv-work/karaoke/*.
The cluster side reads the entry through ExternalSecrets (deploy/kustomize/base/external-secrets-store).
"""
from __future__ import annotations

import json
import pathlib
import secrets
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

ADDR = "http://127.0.0.1:8200"
PATH = "kv-work/data/karaoke/opensearch"
USERS = ["admin", "kibanaserver", "karaoke_app", "a2a_writer", "a2a_reader", "backup", "sensor"]
ORG = "karaoke"
NODE_CN = "opensearch-cluster-master"
NODE_SANS = ["opensearch-cluster-master", "opensearch-cluster-master.default", "opensearch-cluster-master.default.svc",
             "opensearch-cluster-master-headless", "karaoke-os-master-0", "localhost"]


def call(method: str, path: str, token: str | None = None, body: dict | None = None) -> dict:
    req = urllib.request.Request(f"{ADDR}/v1/{path}", method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json", **({"X-Vault-Token": token} if token else {})})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read() or b"{}")


def login() -> str:
    d = pathlib.Path.home() / ".config/karaoke"
    return call("POST", "auth/approle/login", body={"role_id": (d / "bao-role-id").read_text().strip(),
                                                    "secret_id": (d / "bao-secret-id").read_text().strip()})["auth"]["client_token"]


def sh(*args: str, cwd: pathlib.Path | None = None, stdin: str | None = None) -> str:
    return subprocess.run(args, cwd=cwd, input=stdin, capture_output=True, text=True, check=True).stdout


def bcrypt(pw: str) -> str:
    # mkpasswd emits $2b$; OpenSearch's security plugin documents $2a$ -- the algorithm is the same.
    return "$2a$" + sh("mkpasswd", "-m", "bcrypt", "-R", "12", "--stdin", stdin=pw).strip()[4:]


def certs(tmp: pathlib.Path) -> dict[str, str]:
    sh("openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "3650", "-subj", f"/O={ORG}/CN=karaoke-os-ca",
       "-keyout", "ca-key.pem", "-out", "root-ca.pem", cwd=tmp)
    out = {"root-ca.pem": (tmp / "root-ca.pem").read_text()}
    for name, cn, san in (("node", NODE_CN, NODE_SANS), ("admin", "admin", [])):
        sh("openssl", "req", "-newkey", "rsa:3072", "-nodes", "-subj", f"/O={ORG}/CN={cn}", "-keyout", f"{name}-key.tmp",
           "-out", f"{name}.csr", cwd=tmp)
        ext = tmp / f"{name}.ext"
        lines = ["extendedKeyUsage=serverAuth,clientAuth"]
        if san:
            lines.append("subjectAltName=" + ",".join([f"DNS:{s}" for s in san] + ["RID:1.2.3.4.5.5"]))
        ext.write_text("\n".join(lines) + "\n")
        sh("openssl", "x509", "-req", "-in", f"{name}.csr", "-CA", "root-ca.pem", "-CAkey", "ca-key.pem", "-CAcreateserial",
           "-days", "825", "-extfile", str(ext), "-out", f"{name}.pem", cwd=tmp)
        sh("openssl", "pkcs8", "-topk8", "-nocrypt", "-in", f"{name}-key.tmp", "-out", f"{name}-key.pem", cwd=tmp)
        out[f"{name}.pem"] = (tmp / f"{name}.pem").read_text()
        out[f"{name}-key.pem"] = (tmp / f"{name}-key.pem").read_text()
    return out          # the CA key is deliberately dropped with the tmp dir: re-issuing means a new run + a rotation


def main() -> int:
    token = login()
    try:
        have = call("GET", PATH, token)["data"]["data"]
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        have = {}
    if have:
        # Never overwrite or rotate what exists; only add a key a later version of this script introduced.
        if "dashboards_cookie" in have:
            print("kv-work/karaoke/opensearch already complete: nothing to do (delete it deliberately to rotate).")
            return 0
        have["dashboards_cookie"] = secrets.token_urlsafe(48)
        call("POST", PATH, token, {"data": have})
        print("added missing key: dashboards_cookie")
        return 0
    data: dict[str, str] = {"dashboards_cookie": secrets.token_urlsafe(48)}   # signs Dashboards session cookies (>=32 chars)
    with tempfile.TemporaryDirectory(dir=pathlib.Path.home() / ".hermes/cache/scratch") as t:
        data.update(certs(pathlib.Path(t)))
    for u in USERS:
        pw = secrets.token_urlsafe(24)
        data[u] = pw
        data[f"{u}_hash"] = bcrypt(pw)
    call("POST", PATH, token, {"data": data})
    print("written kv-work/karaoke/opensearch, keys:", sorted(k for k in data if not k.endswith("_hash")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
