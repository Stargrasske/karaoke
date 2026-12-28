#!/usr/bin/env python3
"""Repair OpenSearch Dashboards after a blue/green switch.

Three fixes that the logical index dump/load does not preserve:
1. data-view aliases such as `karaoke-artists` (the index itself is restored,
   but its alias is not);
2. `.kibana` must be an alias to `.kibana_1`, not a fresh concrete index;
3. saved dashboards must restore a wide time range, otherwise the default
   "Last 15 minutes" shows empty panels for a library with no time field.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))   # works from a checkout, not only an installed package
from karaoke.osclient import auth_header  # noqa: E402


def call(url: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict | list | str]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **auth_header()})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    try:
        return 200, json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return 200, raw


def exists(url: str, path: str) -> bool:
    code, _ = call(f"{url}/{path}")
    return code == 200


def kubectl(ctx: str, *args: str) -> None:
    subprocess.run(["kubectl", "--context", ctx, *args], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, help="source OpenSearch URL")
    ap.add_argument("--target", required=True, help="target OpenSearch URL")
    ap.add_argument("--context", required=True, help="target kube context (for Dashboards rollout)")
    args = ap.parse_args()

    added = []
    _, aliases = call(f"{args.source}/_cat/aliases?format=json")
    for item in aliases if isinstance(aliases, list) else []:
        alias, index = item.get("alias"), item.get("index")
        if not alias or not index or alias == ".kibana":
            continue
        if not exists(args.target, index):
            continue
        if exists(args.target, f"{index}/_alias/{alias}"):
            continue
        code, _ = call(f"{args.target}/{index}/_alias/{alias}", "PUT")
        if code == 200:
            added.append(f"{alias}->{index}")

    kibana_fixed = "already"
    if exists(args.target, ".kibana_1"):
        _, current = call(f"{args.target}/_alias/.kibana")
        keys = list(current) if isinstance(current, dict) else []
        if ".kibana_1" not in keys:
            kubectl(args.context, "-n", "default", "scale", "deploy/opensearch-dashboards", "--replicas=0")
            if keys:
                actions = [{"remove": {"index": k, "alias": ".kibana"}} for k in keys]
                call(f"{args.target}/_aliases", "POST", {"actions": actions})
            else:
                call(f"{args.target}/.kibana", "DELETE")
            call(f"{args.target}/.kibana_1/_alias/.kibana", "PUT")
            kubectl(args.context, "-n", "default", "scale", "deploy/opensearch-dashboards", "--replicas=1")
            kubectl(args.context, "-n", "default", "rollout", "status",
                    "deploy/opensearch-dashboards", "--timeout=180s")
            kibana_fixed = "repaired"

    now = dt.datetime.now(dt.timezone.utc).isoformat()
    script = (
        "if (ctx._source.dashboard != null) {"
        "ctx._source.dashboard.timeRestore = true;"
        "ctx._source.dashboard.timeFrom = 'now-10y';"
        "ctx._source.dashboard.timeTo = 'now';"
        "ctx._source.updated_at = params.now; }"
    )
    _, result = call(f"{args.target}/.kibana_1/_update_by_query?refresh=true", "POST", {
        "query": {"term": {"type": "dashboard"}},
        "script": {"source": script, "params": {"now": now}},
    })
    updated = result.get("updated", 0) if isinstance(result, dict) else 0
    print(f"dashboards: aliases added={added or 'none'}, .kibana={kibana_fixed}, "
          f"dashboard time ranges updated={updated}")


if __name__ == "__main__":
    main()
