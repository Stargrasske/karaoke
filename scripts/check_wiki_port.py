#!/usr/bin/env python3
"""scripts/check_wiki_port.py - CI check that docs/ still ports cleanly into the Quartz wiki.

The published karaoke wiki is built from docs/ by scripts/build_docs.py (the MkDocs replacement). This check runs that
port into a throw-away directory and verifies the result:

* every Markdown page under docs/ (except mkdocs-only ``stylesheets/``) exists in the ported content;
* no mkdocstrings ``::: module`` directive, ``!!!``/``???`` admonition or ``--8<--`` snippet is left unconverted
  (fenced code blocks are ignored);
* ``api.md`` was expanded from directives into real documentation;
* ``tools-karaoke.md`` (the sub-package page) exists.

It does not run Quartz itself: the Quartz site is a separate repository (see ``make wiki``).

Usage:  python scripts/check_wiki_port.py          # exit 1 on any problem
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCS = REPO_ROOT / "docs"
UNCONVERTED = (
    (re.compile(r"^\s*:::\s+\S"), "unexpanded mkdocstrings directive"),
    (re.compile(r"^\s*(?:!!!|\?\?\?\+?)\s+\w"), "unconverted admonition"),
    (re.compile(r"--8<--"), "unresolved snippet include"),
)


def source_pages(docs: Path) -> set[str]:
    return {
        p.relative_to(docs).as_posix()
        for p in docs.rglob("*.md")
        if p.relative_to(docs).parts[0] != "stylesheets"
    }


def leftovers(text: str) -> list[tuple[int, str]]:
    """Lines outside fenced code blocks that still hold MkDocs-only syntax."""
    found, fence = [], None
    for n, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^\s*(`{3,}|~{3,})", line)
        if m:
            marker = m.group(1)[0]
            fence = None if fence == marker else (fence or marker)
            continue
        if fence:
            continue
        for rx, what in UNCONVERTED:
            if rx.search(line):
                found.append((n, what))
    return found


def problems_for(docs: Path, content: Path) -> list[str]:
    problems: list[str] = []
    ported = {p.relative_to(content).as_posix() for p in content.rglob("*.md")}
    for rel in sorted(source_pages(docs) - ported):
        problems.append(f"{rel}: in docs/ but missing from the ported wiki content")
    for rel in sorted(ported):
        for n, what in leftovers((content / rel).read_text(encoding="utf-8", errors="ignore")):
            problems.append(f"{rel}:{n}: {what}")
    api_src, api_out = docs / "api.md", content / "api.md"
    if api_src.exists() and api_out.exists() and len(api_out.read_text(encoding="utf-8")) <= len(api_src.read_text(encoding="utf-8")):
        problems.append("api.md: not expanded (no documentation was generated from the module directives)")
    if (REPO_ROOT / "src" / "karaoke" / "docs" / "index.md").exists() and "tools-karaoke.md" not in ported:
        problems.append("tools-karaoke.md: sub-package page was not ported")
    return problems


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        site = Path(tmp) / "wiki-web"
        (site / "content").mkdir(parents=True)
        env = {**os.environ, "WIKI_WEB": str(site)}
        run = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "build_docs.py")], env=env, capture_output=True, text=True)
        print(run.stdout.strip())
        if run.returncode != 0:
            print(run.stderr.strip(), file=sys.stderr)
            print("Wiki port FAILED: scripts/build_docs.py exited with", run.returncode)
            return 1
        problems = problems_for(DOCS, site / "content")
    if problems:
        print(f"Wiki port check: {len(problems)} problem(s)")
        for p in problems:
            print("  -", p)
        return 1
    print("Wiki port check: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
