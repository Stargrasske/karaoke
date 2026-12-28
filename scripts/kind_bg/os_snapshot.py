#!/usr/bin/env python3
"""OpenSearch filesystem snapshots for the karaoke indices: seconds instead of the logical dump's ~25 minutes.

    os_snapshot.py take    [--url URL]                  snapshot the karaoke indices (the app keeps running)
    os_snapshot.py list    [--url URL]
    os_snapshot.py restore --url URL [--snapshot NAME]  restore into ANOTHER cluster (default: newest snapshot)
    os_snapshot.py nightly                              snapshot, keep the newest 14 nightly ones
    os_snapshot.py writer --url URL --other URL         make URL the one cluster that may write the repository

The repository is ~/karaoke-backups/os-snapshots, mounted on both colours. Only one cluster may write to it, so restore
registers it read-only. No index is ever deleted. `restore --overwrite` (used by switch.sh) closes the indices that are
in the snapshot, on the target only, and restores over them; it refuses on the active cluster.
os_dump.py stays the portable copy (plain NDJSON, any OpenSearch version).
"""
from __future__ import annotations

import argparse
import fnmatch
import logging
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("os_snapshot")
REPO = "shared"
LOCATION = "/snapshots"
INDICES = "karaoke-*,tracks*,.kibana_1"
NIGHTLY = "karaoke-nightly-"
KEEP = 14


def register(client: Any, readonly: bool) -> None:
    client.snapshot.create_repository(repository=REPO, body={"type": "fs", "settings": {"location": LOCATION, "readonly": readonly}})


def repository(client: Any) -> dict | None:
    return client.snapshot.get_repository().get(REPO)


def names(client: Any) -> list[str]:
    snaps = client.snapshot.get(repository=REPO, snapshot="_all")["snapshots"]
    return [s["snapshot"] for s in sorted(snaps, key=lambda s: s["start_time_in_millis"]) if s["state"] == "SUCCESS"]


def is_readonly(repo: dict) -> bool:
    return str(repo.get("settings", {}).get("readonly", "false")).lower() == "true"


def stamp(prefix: str) -> str:
    return prefix + time.strftime("%Y%m%dt%H%M%Sz", time.gmtime())


def writer(client: Any, other: Any) -> int:
    """Hand the repository to `client`. The other cluster is made read-only FIRST, so there are never two writers."""
    try:
        if other is not None and repository(other) is not None:
            register(other, readonly=True)
    except Exception as exc:  # a cluster that is gone cannot write either
        if type(exc).__name__ not in ("ConnectionError", "ConnectionTimeout"):
            raise
        log.warning("other cluster unreachable, continuing: %s", type(exc).__name__)
    register(client, readonly=False)
    return 0


def prune(client: Any, keep: int = KEEP) -> int:
    """Delete old NIGHTLY snapshots only; manual and switch snapshots stay."""
    old = [n for n in names(client) if n.startswith(NIGHTLY)][:-keep]
    for name in old:
        client.snapshot.delete(repository=REPO, snapshot=name, request_timeout=600)
    return len(old)


def take(client: Any, name: str | None = None) -> int:
    repo = repository(client)
    if repo is None:
        register(client, readonly=False)
    elif is_readonly(repo):
        log.error("repository %s is read-only here: this cluster is not the writer (see `writer`)", REPO)
        return 2
    name = name or stamp("karaoke-")
    started = time.monotonic()
    snap = client.snapshot.create(repository=REPO, snapshot=name, wait_for_completion=True, request_timeout=3600,
                                  body={"indices": INDICES, "include_global_state": False, "ignore_unavailable": True})["snapshot"]
    log.info("%s %s indices=%d in %.1fs", name, snap["state"], len(snap["indices"]), time.monotonic() - started)
    return 0 if snap["state"] == "SUCCESS" and not snap.get("failures") else 1


def close_for_overwrite(client: Any, snapshot: str, indices: str) -> None:
    """Close the target's copy of every index the snapshot is about to restore. Nothing is deleted."""
    patterns = indices.split(",")
    for index in client.snapshot.get(repository=REPO, snapshot=snapshot)["snapshots"][0]["indices"]:
        if any(fnmatch.fnmatchcase(index, p) for p in patterns) and client.indices.exists(index=index):
            client.indices.close(index=index)


def restore(client: Any, snapshot: str | None, indices: str, same_cluster: bool, overwrite: bool = False) -> int:
    repo = repository(client)
    if repo is None:
        register(client, readonly=True)
    elif not is_readonly(repo) and not same_cluster:
        log.error("repository %s is writable on this cluster. If this is the cluster that takes the snapshots, pass --same-cluster;"
                  " if not, register it read-only first: two writers corrupt a repository.", REPO)
        return 2
    snapshot = snapshot or next(reversed(names(client)), None)
    if not snapshot:
        log.error("no successful snapshot in %s", REPO)
        return 2
    started = time.monotonic()
    if overwrite:
        close_for_overwrite(client, snapshot, indices)
    shards = client.snapshot.restore(repository=REPO, snapshot=snapshot, wait_for_completion=True, request_timeout=3600,
                                     body={"indices": indices, "include_global_state": False, "include_aliases": True})["snapshot"]["shards"]
    log.info("restored %s shards=%d failed=%d in %.1fs", snapshot, shards["total"], shards["failed"], time.monotonic() - started)
    return 0 if not shards["failed"] else 1


def make_client(url: str) -> Any:
    from opensearchpy import OpenSearch
    here = Path(__file__).resolve().parent
    password = subprocess.run([sys.executable, str(here.parent / "os_login.py"), "admin"],
                              capture_output=True, text=True, check=True).stdout.strip()
    return OpenSearch(hosts=[url], http_auth=("admin", password), timeout=120)


def is_active(url: str) -> bool:
    return socket.gethostbyname(urlsplit(url).hostname) == socket.gethostbyname("os.active.karaoke.internal")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["take", "nightly", "list", "restore", "writer"])
    ap.add_argument("--other", help="writer: the cluster that must become read-only")
    ap.add_argument("--overwrite", action="store_true", help="restore: close and replace indices on a standby cluster")
    ap.add_argument("--url", default="http://os.active.karaoke.internal:30920")
    ap.add_argument("--snapshot")
    ap.add_argument("--indices", default=INDICES)
    ap.add_argument("--same-cluster", action="store_true", help="restore on the cluster that writes the repository")
    args = ap.parse_args(argv)
    if args.command == "restore" and "os.active." in args.url and not args.same_cluster:
        ap.error("restore needs --url of the target cluster (not the active one)")
    if args.overwrite and (args.same_cluster or is_active(args.url)):
        ap.error("--overwrite is only for a standby cluster")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("opensearch").setLevel(logging.WARNING)
    client = make_client(args.url)
    if args.command == "take":
        return take(client, args.snapshot)
    if args.command == "nightly":
        rc = take(client, stamp(NIGHTLY))
        if rc == 0:
            log.info("pruned %d old nightly snapshots", prune(client))
        return rc
    if args.command == "writer":
        return writer(client, make_client(args.other) if args.other else None)
    if args.command == "list":
        print("\n".join(names(client)))
        return 0
    return restore(client, args.snapshot, args.indices, args.same_cluster, args.overwrite)


if __name__ == "__main__":
    sys.exit(main())
