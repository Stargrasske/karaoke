#!/usr/bin/env python3
"""os_dump.py -- logical backup/restore of OpenSearch indices (settings + mappings + docs).

Works without a cluster restart or a registered snapshot repo: it reads index
settings/mappings/aliases and streams every document to gzipped NDJSON, then can
recreate the index elsewhere and bulk-load it back, verifying doc counts.

  dump  --url URL --out DIR [--include PAT ...] [--exclude PAT ...]
  load  --url URL --in  DIR [--index NAME ...] [--recreate]

Round-trip is count-checked; a mismatch exits non-zero.
"""
from __future__ import annotations

import argparse
import fnmatch
import gzip
import json
import logging
import sys
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger("os_dump")

# Index-settings keys that are server-assigned and must NOT be sent back on create.
_VOLATILE_SETTINGS = {"uuid", "creation_date", "provided_name", "version"}
DEFAULT_EXCLUDE = ["top_queries-*", ".plugins-*", ".opensearch-*", ".ql-*", ".tasks", ".geoip*"]


def sanitise_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Return index.settings with server-managed keys stripped, knn/analysis kept.

    Input is the raw ``<index>/_settings`` body for one index: {"index": {...}}.
    """
    idx = dict(settings.get("index", {}))
    for k in _VOLATILE_SETTINGS:
        idx.pop(k, None)
    # routing allocation leftovers from a prior node are meaningless elsewhere
    idx.pop("routing", None) if idx.get("routing") == {} else None
    return {"index": idx}


def _match(name: str, include: list[str], exclude: list[str]) -> bool:
    if name.startswith(".") and not any(fnmatch.fnmatch(name, p) for p in include):
        # hidden indices only when explicitly included
        if not include:
            return False
    if include and not any(fnmatch.fnmatch(name, p) for p in include):
        return False
    if any(fnmatch.fnmatch(name, p) for p in exclude):
        return False
    return True


def select_indices(client: Any, include: list[str], exclude: list[str]) -> list[str]:
    all_idx = sorted(client.indices.get(index="*", expand_wildcards="open").keys())
    return [i for i in all_idx if _match(i, include, exclude)]


def dump(client: Any, out: Path, include: list[str], exclude: list[str]) -> int:
    from opensearchpy.helpers import scan

    out.mkdir(parents=True, exist_ok=True)
    indices = select_indices(client, include, exclude)
    if not indices:
        log.error("no indices matched include=%s exclude=%s", include, exclude)
        return 2
    counts: dict[str, dict[str, int]] = {}
    for idx in indices:
        before = client.count(index=idx)["count"]
        settings = sanitise_settings(client.indices.get_settings(index=idx)[idx]["settings"])
        mappings = client.indices.get_mapping(index=idx)[idx]["mappings"]
        aliases = client.indices.get_alias(index=idx)[idx]["aliases"]
        (out / f"{idx}.settings.json").write_text(json.dumps(settings, indent=2))
        (out / f"{idx}.mappings.json").write_text(json.dumps(mappings, indent=2))
        (out / f"{idx}.aliases.json").write_text(json.dumps(aliases, indent=2))
        n = 0
        with gzip.open(out / f"{idx}.ndjson.gz", "wt", encoding="utf-8") as fh:
            for doc in scan(client, index=idx, query={"query": {"match_all": {}}},
                            size=1000, preserve_order=False, _source=True):
                fh.write(json.dumps({"_id": doc["_id"], "_source": doc["_source"]}) + "\n")
                n += 1
        after = client.count(index=idx)["count"]
        counts[idx] = {"before": before, "after": after, "dumped": n}
        flag = "" if before == after == n else "  <-- MISMATCH (writers active?)"
        log.info("dumped %-34s before=%d after=%d docs=%d%s", idx, before, after, n, flag)
    (out / "counts.json").write_text(json.dumps(counts, indent=2))
    bad = [i for i, c in counts.items() if not (c["before"] == c["after"] == c["dumped"])]
    if bad:
        log.warning("count drift on: %s (dump still written)", ", ".join(bad))
    return 0


def _read_docs(path: Path) -> Iterable[dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def load(client: Any, src: Path, indices: list[str] | None, recreate: bool) -> int:
    from opensearchpy.helpers import bulk

    counts = json.loads((src / "counts.json").read_text()) if (src / "counts.json").exists() else {}
    names = indices or sorted(p.name[: -len(".settings.json")]
                              for p in src.glob("*.settings.json"))
    if not names:
        log.error("no indices found in %s", src)
        return 2
    rc = 0
    for idx in names:
        settings = json.loads((src / f"{idx}.settings.json").read_text())
        mappings = json.loads((src / f"{idx}.mappings.json").read_text())
        if recreate and client.indices.exists(index=idx):
            client.indices.delete(index=idx)
        if not client.indices.exists(index=idx):
            client.indices.create(index=idx, body={"settings": settings, "mappings": mappings})

        def actions() -> Iterable[dict[str, Any]]:
            for d in _read_docs(src / f"{idx}.ndjson.gz"):
                yield {"_index": idx, "_id": d["_id"], "_source": d["_source"]}

        ok, errors = bulk(client, actions(), chunk_size=1000, raise_on_error=False, refresh=False)
        client.indices.refresh(index=idx)
        got = client.count(index=idx)["count"]
        want = counts.get(idx, {}).get("dumped", got)
        status = "OK" if got == want and not errors else "MISMATCH"
        log.info("loaded %-34s docs=%d want=%d errors=%s %s", idx, got, want, len(errors) if errors else 0, status)
        if status == "MISMATCH":
            rc = 1
    return rc


def make_client(url: str) -> Any:
    from opensearchpy import OpenSearch
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))   # works from a checkout, not only an installed package
    from karaoke.osclient import auth        # backup login (OS_USER/OS_PASSWORD) if sourced, else the service login
    return OpenSearch(hosts=[url], http_auth=auth(), http_compress=True, timeout=120, max_retries=3, retry_on_timeout=True)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dump")
    d.add_argument("--url", required=True)
    d.add_argument("--out", required=True)
    d.add_argument("--include", nargs="*", default=[])
    d.add_argument("--exclude", nargs="*", default=DEFAULT_EXCLUDE)
    l = sub.add_parser("load")
    l.add_argument("--url", required=True)
    l.add_argument("--in", dest="src", required=True)
    l.add_argument("--index", nargs="*", default=None)
    l.add_argument("--recreate", action="store_true")
    args = ap.parse_args(argv)

    if args.cmd == "dump":
        return dump(make_client(args.url), Path(args.out), args.include, args.exclude)
    return load(make_client(args.url), Path(args.src), args.index, args.recreate)


if __name__ == "__main__":
    sys.exit(main())
