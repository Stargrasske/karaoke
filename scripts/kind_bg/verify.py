#!/usr/bin/env python3
"""verify.py -- compare two OpenSearch endpoints (restore parity) + API health.

Checks, per restored index: doc count equal, mapping equal (so knn/dense_vector
fields survive), and that a match_all top-10 by _id agrees. Writes a pass/fail
markdown table. Exit non-zero if any check fails.

  verify.py --a-os URL --b-os URL [--a-api URL --b-api URL] [--out FILE]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))   # works from a checkout, not only an installed package
from karaoke.osclient import auth_header  # noqa: E402

INDEX_PREFIXES = ("karaoke-", "tracks")


def _get(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers=auth_header()), timeout=30) as r:
        return json.load(r)


def indices(os_url: str) -> list[str]:
    data = _get(f"{os_url}/_cat/indices?format=json")
    return sorted(d["index"] for d in data
                  if d["index"].startswith(INDEX_PREFIXES) and not d["index"].startswith("."))


def count(os_url: str, idx: str) -> int:
    return _get(f"{os_url}/{idx}/_count")["count"]


def kibana_alias(os_url: str) -> bool:
    """Dashboards reads saved objects through .kibana -> .kibana_1."""
    try:
        return any(k == ".kibana_1" for k in _get(f"{os_url}/_alias/.kibana"))
    except Exception:
        return False


def mapping(os_url: str, idx: str) -> dict:
    return _get(f"{os_url}/{idx}/_mapping")[idx]["mappings"]


def top_ids(os_url: str, idx: str, n: int = 10) -> list[str]:
    body = json.dumps({"size": n, "sort": ["_id"], "_source": False}).encode()
    req = urllib.request.Request(f"{os_url}/{idx}/_search", data=body,
                                 headers={"Content-Type": "application/json", **auth_header()})
    with urllib.request.urlopen(req, timeout=30) as r:
        hits = json.load(r)["hits"]["hits"]
    return [h["_id"] for h in hits]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--a-os", required=True)
    ap.add_argument("--b-os", required=True)
    ap.add_argument("--a-api")
    ap.add_argument("--b-api")
    ap.add_argument("--out")
    args = ap.parse_args(argv)

    rows: list[tuple[str, str, str]] = []  # (check, status, detail)
    a_idx, b_idx = set(indices(args.a_os)), set(indices(args.b_os))
    if a_idx != b_idx:
        rows.append(("index set", "FAIL", f"only-a={sorted(a_idx-b_idx)} only-b={sorted(b_idx-a_idx)}"))
    for label, url in (("a", args.a_os), ("b", args.b_os)):
        ok = kibana_alias(url)
        rows.append((f"kibana alias {label}", "ok" if ok else "FAIL",
                     ".kibana -> .kibana_1" if ok else "missing or concrete index"))
    for idx in sorted(a_idx & b_idx):
        ca, cb = count(args.a_os, idx), count(args.b_os, idx)
        rows.append((f"count {idx}", "ok" if ca == cb else "FAIL", f"a={ca} b={cb}"))
        ma, mb = mapping(args.a_os, idx), mapping(args.b_os, idx)
        rows.append((f"mapping {idx}", "ok" if ma == mb else "FAIL", "equal" if ma == mb else "differs"))
        ta, tb = top_ids(args.a_os, idx), top_ids(args.b_os, idx)
        rows.append((f"top10 {idx}", "ok" if ta == tb else "FAIL", "same ids" if ta == tb else "differ"))
    if args.a_api and args.b_api:
        for name, url in (("api-a", args.a_api), ("api-b", args.b_api)):
            try:
                h = _get(f"{url}/health")
                ok = h.get("status") == "ok" and h.get("database") == "ok"
                rows.append((f"health {name}", "ok" if ok else "FAIL", json.dumps(h)))
            except Exception as e:  # noqa: BLE001
                rows.append((f"health {name}", "FAIL", str(e)))

    fails = [r for r in rows if r[1] == "FAIL"]
    ts = dt.datetime.now(dt.timezone.utc).isoformat()
    lines = [f"# restore-test {ts}", "", f"A={args.a_os}  B={args.b_os}", "",
             "| check | status | detail |", "| --- | --- | --- |"]
    lines += [f"| {c} | {s} | {d} |" for c, s, d in rows]
    lines += ["", f"**{'PASS' if not fails else f'FAIL ({len(fails)})'}** — {len(rows)} checks"]
    report = "\n".join(lines) + "\n"
    if args.out:
        open(args.out, "w").write(report)
    print(report)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
