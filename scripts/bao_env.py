#!/usr/bin/env python3
"""Render the karaoke services' secrets from the local OpenBao into a tmpfs env file.

Why: passwords must not sit in the repo or in files on disk. The only thing stored on disk is an AppRole
(role-id + secret-id, mode 600) that can read kv-work/karaoke/* and nothing else. This script logs in with it,
reads the secrets listed in MAP and writes $XDG_RUNTIME_DIR/karaoke/secrets.env (tmpfs, mode 600, gone on reboot;
bao-karaoke-env.service renders it again at login). Services read it through EnvironmentFile (see the drop-in
deploy/systemd/karaoke-.service.d/20-secrets.conf).

Add a secret = add a line to MAP (key -> variable) or TEMPLATES (variable built from several keys, e.g. a URL), and store
it at kv-work/karaoke/<name>. Values are never printed. Everything in MAP/TEMPLATES must exist in OpenBao: a missing key
fails the whole render and leaves the old file untouched.
Env: BAO_ADDR (default http://127.0.0.1:8200), KARAOKE_BAO_DIR (default ~/.config/karaoke), KARAOKE_SECRETS_ENV.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

# kv-work/karaoke/<name>  ->  {key in the secret: environment variable}
MAP: dict[str, dict[str, str]] = {
    "rabbitmq": {"username": "RABBITMQ_USER", "password": "RABBITMQ_PASS"},
    "ai-providers": {"gemini_api_key": "GEMINI_API_KEY", "openai_api_key": "OPENAI_API_KEY"},
    "opensearch": {"karaoke_app": "OPENSEARCH_PASSWORD"},     # the services' own OpenSearch login (role karaoke_app)
}
# Fixed (non-secret) values written next to the secrets. The OpenSearch URL itself stays plain: deploy/systemd/.../10-endpoints.conf.
CONSTANTS: dict[str, str] = {"OPENSEARCH_USER": "karaoke_app"}
# The read-everything `backup` login goes in a SEPARATE tmpfs file that no service loads (only the backup/ops scripts source it),
# so a service never holds a credential that can read the A2A logs.
BACKUP_FILE = "backup.env"
BACKUP_MAP: dict[str, dict[str, str]] = {"opensearch": {"backup": "OS_PASSWORD"}}
BACKUP_CONSTANTS: dict[str, str] = {"OS_USER": "backup"}
# kv-work/karaoke/<name>  ->  {environment variable: template over that secret's keys}. Values are URL-quoted, so a
# password with reserved characters stays a valid URL. Hosts are not secret: they live here, not in OpenBao.
PG_HOST = "active.karaoke.internal:30432"          # the in-cluster Postgres NodePort, follows the blue/green rotation
TEMPLATES: dict[str, dict[str, str]] = {
    "postgres": {
        "KARAOKE_PG_URL": "postgresql://{username}:{password}@" + PG_HOST + "/karaoke",
        "CELERY_RESULT_BACKEND": "db+postgresql+psycopg://{username}:{password}@" + PG_HOST + "/celery_results",
    },
}
MOUNT = "kv-work"


def _call(addr: str, method: str, path: str, token: str | None = None, body: dict | None = None) -> dict:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Vault-Token"] = token
    req = urllib.request.Request(f"{addr}/v1/{path}", method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"{}")


def render(addr: str, bao_dir: pathlib.Path, out: pathlib.Path, mapping: dict | None = None, templates: dict | None = None,
           constants: dict | None = None) -> list[str]:
    """Log in, read every secret in MAP, write `out` atomically with mode 600. Returns the variable NAMES written.
    Raises on any failure and leaves an existing `out` untouched (a half-rendered file would break every service)."""
    role_id = (bao_dir / "bao-role-id").read_text().strip()
    secret_id = (bao_dir / "bao-secret-id").read_text().strip()
    token = _call(addr, "POST", "auth/approle/login", body={"role_id": role_id, "secret_id": secret_id})["auth"]["client_token"]
    lines: list[str] = []
    cache: dict[str, dict] = {}

    def secret(name: str) -> dict:
        if name not in cache:
            cache[name] = _call(addr, "GET", f"{MOUNT}/data/karaoke/{name}", token)["data"]["data"]
        return cache[name]

    def check(name: str, key: str) -> str:
        data = secret(name)
        if key not in data:
            raise KeyError(f"{MOUNT}/karaoke/{name} has no key {key!r}")
        value = str(data[key])
        if "\n" in value or '"' in value:
            raise ValueError(f"{MOUNT}/karaoke/{name}:{key} contains a newline or quote; not representable in an EnvironmentFile")
        return value

    mapping = MAP if mapping is None else mapping
    templates = TEMPLATES if templates is None else templates
    constants = CONSTANTS if constants is None else constants
    for name, keys in mapping.items():
        for key, var in keys.items():
            lines.append(f'{var}="{check(name, key)}"')
    for var, value in constants.items():
        lines.append(f'{var}="{value}"')
    for name, variables in templates.items():
        quoted = {k: urllib.parse.quote(check(name, k), safe="") for k in secret(name)}
        for var, template in variables.items():
            used = [k for k in quoted if "{" + k + "}" in template]
            for k in used:
                check(name, k)
            lines.append(f'{var}="{template.format(**quoted)}"')
    out.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(out.parent, 0o700)
    tmp = out.with_name(out.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, out)
    return [ln.split("=", 1)[0] for ln in lines]


def main() -> int:
    addr = os.environ.get("BAO_ADDR", "http://127.0.0.1:8200")
    bao_dir = pathlib.Path(os.environ.get("KARAOKE_BAO_DIR", pathlib.Path.home() / ".config/karaoke"))
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    out = pathlib.Path(os.environ.get("KARAOKE_SECRETS_ENV", f"{runtime}/karaoke/secrets.env"))
    try:
        names = render(addr, bao_dir, out)
        render(addr, bao_dir, out.with_name(BACKUP_FILE), BACKUP_MAP, {}, BACKUP_CONSTANTS)
    except (OSError, ValueError, KeyError, urllib.error.URLError) as e:
        print(f"bao_env: FAILED ({type(e).__name__}: {e}); existing env file left untouched", file=sys.stderr)
        return 1
    print(f"bao_env: wrote {out} ({len(names)} variables: {', '.join(names)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
