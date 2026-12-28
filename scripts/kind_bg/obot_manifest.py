#!/usr/bin/env python3
"""Sanitize captured Obot manifests for a second kind cluster.

Reads the inventory files produced by scripts/kind_bg/inventory.sh (or the
backup directory from a blue/green run) and writes apply-ready copies:
cluster-bound PVC annotations/status are removed, Deployments start scaled to
0 for the PVC restore, and OBOT_SERVER_HOSTNAME is pointed at the target node.
Secret data is copied verbatim but never printed.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import yaml

DROP_ANN_PREFIXES = (
    "pv.kubernetes.io/",
    "volume.kubernetes.io/",
    "volume.beta.kubernetes.io/",
    "meta.helm.sh/",
    "deployment.kubernetes.io/",
    "kubectl.kubernetes.io/",
)
DROP_META = (
    "resourceVersion", "uid", "creationTimestamp", "generation",
    "managedFields", "finalizers", "generateName", "selfLink",
)


OBOT_PUBLIC_URL = "http://obot.karaoke.internal:30080"


def clean(obj: dict, ip: str) -> dict:
    if not isinstance(obj, dict):
        return obj
    kind = obj.get("kind")
    if kind == "List":
        obj["items"] = [clean(item, ip) for item in obj.get("items", [])]
        return obj
    obj.pop("status", None)
    meta = obj.get("metadata", {})
    for key in DROP_META:
        meta.pop(key, None)
    anns = meta.get("annotations", {})
    for key in list(anns):
        if key.startswith(DROP_ANN_PREFIXES):
            anns.pop(key, None)
    if not anns:
        meta.pop("annotations", None)
    spec = obj.get("spec", {})
    if kind == "PersistentVolumeClaim":
        spec.pop("volumeName", None)
        spec["storageClassName"] = "standard"
    elif kind == "Deployment":
        spec["replicas"] = 0
    elif kind == "ConfigMap" and meta.get("name") == "obot-internal-config":
        data = obj.setdefault("data", {})
        # Callback base must be the stable DNS name (dnsmasq -> green node), not a node IP:
        # a bridge IP changes when clusters are rebuilt (see docs/howto-obot.md).
        data["OBOT_SERVER_HOSTNAME"] = OBOT_PUBLIC_URL
    return obj


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backup", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--ip", required=True, help="target kind node IP on karaoke-net/docker")
    args = ap.parse_args()

    for sub, names in (
        ("secrets", ("obot.yaml", "obot-mcp.yaml")),
        ("k8s/obot", None),
        ("k8s/obot-mcp", None),
    ):
        src_dir = args.backup / sub
        dst_dir = args.out / sub
        dst_dir.mkdir(parents=True, exist_ok=True)
        files = [src_dir / n for n in names] if names else sorted(src_dir.glob("*.yaml"))
        for src in files:
            if not src.exists():
                raise SystemExit(f"missing captured manifest: {src}")
            docs = [clean(doc, args.ip) for doc in yaml.safe_load_all(src.read_text()) if doc]
            (dst_dir / src.name).write_text(yaml.safe_dump_all(docs, sort_keys=False))


if __name__ == "__main__":
    main()
