#!/usr/bin/env python3
"""Prove the OpenSearch auth matrix against a URL. Logins come from OpenBao (kv-work/karaoke/opensearch), never printed.

  scripts/os_auth_check.py --url http://127.0.0.1:19200 --anonymous yes     # transition phase
  scripts/os_auth_check.py --url http://os.active.karaoke.internal:30920 --anonymous no

Writes only to throw-away indices it names itself (a2a-fleet-authcheck, watch-fleet-authcheck, karaoke-authcheck-denied)
and deletes them with the admin login at the end. Against a live cluster it never writes to a real karaoke index; the one
check that needs to (sensor -> karaoke-events) runs only with --touch-karaoke-events, meant for a scratch container.
Exit 0 only if every check behaved as expected.
"""
from __future__ import annotations

import argparse
import base64
import json
import pathlib
import sys
import urllib.error
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from os_security_seed import PATH, call, login  # noqa: E402  (same vault helpers as the seed script)


def req(url: str, method: str, path: str, user: str | None, pw: str | None, body=None, ndjson: bool = False) -> int:
    data = None if body is None else (body.encode() if ndjson else json.dumps(body).encode())
    headers = {"Content-Type": "application/x-ndjson" if ndjson else "application/json"}
    if user:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url + path, data=data, method=method, headers=headers), timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--touch-karaoke-events", action="store_true", help="scratch containers only: also test the sensor write")
    ap.add_argument("--anonymous", choices=["yes", "no"], required=True, help="is anonymous access expected to work?")
    a = ap.parse_args()
    pw = call("GET", PATH, login())["data"]["data"]
    u = a.url.rstrip("/")
    fails: list[str] = []

    def check(name: str, got: int, want: set[int]) -> None:
        ok = got in want
        print(f"  {'PASS' if ok else 'FAIL'}  {name:58s} HTTP {got}" + ("" if ok else f"  (wanted {sorted(want)})"))
        if not ok:
            fails.append(name)

    bulk = lambda idx: json.dumps({"index": {"_index": idx}}) + "\n" + json.dumps({"msg": "authcheck"}) + "\n"
    OK, DENIED = {200, 201}, {403}

    print("anonymous")
    # closed = denied: 401 when anonymous auth is disabled in config.yml (fresh install), 403 when it is enabled but the
    # anonymous user has no role (the live cluster after the transition role was removed)
    closed = {401, 403}
    check("anonymous GET /", req(u, "GET", "/", None, None), OK if a.anonymous == "yes" else closed)
    check("anonymous GET /_cat/indices", req(u, "GET", "/_cat/indices", None, None), OK if a.anonymous == "yes" else closed)
    check("anonymous write is denied", req(u, "POST", "/a2a-fleet-authcheck/_doc", None, None, {"x": 1}), {200, 201} if a.anonymous == "yes" else closed)
    print("credentials")
    check("wrong password is refused", req(u, "GET", "/", "admin", "not-the-password"), {401})
    for name in ("admin", "kibanaserver", "karaoke_app", "a2a_writer", "a2a_reader", "backup", "sensor"):
        check(f"{name} can log in", req(u, "GET", "/_plugins/_security/authinfo", name, pw[name]), OK)
    print("a2a_writer: its two prefixes only")
    check("a2a_writer bulk -> a2a-fleet-authcheck", req(u, "POST", "/_bulk", "a2a_writer", pw["a2a_writer"], bulk("a2a-fleet-authcheck"), True), OK)
    check("a2a_writer bulk -> watch-fleet-authcheck", req(u, "POST", "/_bulk", "a2a_writer", pw["a2a_writer"], bulk("watch-fleet-authcheck"), True), OK)
    # a bulk call returns 200 even when items are denied: look at the item status instead
    try:
        r = urllib.request.Request(u + "/_bulk", data=bulk("karaoke-authcheck-denied").encode(), method="POST", headers={
            "Content-Type": "application/x-ndjson", "Authorization": "Basic " + base64.b64encode(f"a2a_writer:{pw['a2a_writer']}".encode()).decode()})
        with urllib.request.urlopen(r, timeout=20) as resp:
            body = json.loads(resp.read())
        item = body["items"][0]["index"]["status"]
        check("a2a_writer bulk -> karaoke-* is denied (item status)", item, DENIED)
    except urllib.error.HTTPError as e:
        check("a2a_writer bulk -> karaoke-* is denied", e.code, DENIED)
    check("a2a_writer cannot read karaoke-events", req(u, "GET", "/karaoke-events/_search", "a2a_writer", pw["a2a_writer"]), DENIED)
    check("a2a_writer cannot list all indices", req(u, "GET", "/_cat/indices", "a2a_writer", pw["a2a_writer"]), DENIED)
    print("a2a_reader: read only, only its prefixes")
    check("a2a_reader search a2a-fleet-*", req(u, "POST", "/a2a-fleet-*/_search", "a2a_reader", pw["a2a_reader"], {"size": 1}), OK)
    check("a2a_reader cannot write", req(u, "POST", "/a2a-fleet-authcheck/_doc", "a2a_reader", pw["a2a_reader"], {"x": 1}), DENIED)
    check("a2a_reader cannot search karaoke-events", req(u, "POST", "/karaoke-events/_search", "a2a_reader", pw["a2a_reader"], {"size": 1}), DENIED)
    print("sensor / karaoke_app / backup")
    if a.touch_karaoke_events:
        check("sensor writes karaoke-events", req(u, "POST", "/karaoke-events/_doc", "sensor", pw["sensor"], {"authcheck": True}), OK)
    check("sensor cannot write tracks", req(u, "POST", "/tracks/_doc", "sensor", pw["sensor"], {"x": 1}), DENIED)
    check("karaoke_app reads tracks", req(u, "POST", "/tracks/_search", "karaoke_app", pw["karaoke_app"], {"size": 0}), OK | {404})
    check("karaoke_app cannot touch a2a-fleet", req(u, "POST", "/a2a-fleet-*/_search", "karaoke_app", pw["karaoke_app"], {"size": 1}), DENIED)
    check("backup reads everything", req(u, "POST", "/_search", "backup", pw["backup"], {"size": 0}), OK)
    check("backup cannot write", req(u, "POST", "/a2a-fleet-authcheck/_doc", "backup", pw["backup"], {"x": 1}), DENIED)
    print("cleanup (admin, my own throw-away indices only)")
    for idx in ("a2a-fleet-authcheck", "watch-fleet-authcheck", "karaoke-authcheck-denied"):
        s = req(u, "DELETE", f"/{idx}", "admin", pw["admin"])
        print(f"  delete {idx}: HTTP {s}")
    print("RESULT:", "ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
