#!/usr/bin/env python3
"""Render the dnsmasq addn-hosts file for the karaoke blue/green switch.

One file, rewritten atomically by switch.sh; dnsmasq re-reads it on SIGHUP.
Stable per-colour names always resolve; active/standby follow the current colour.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile

IP = {"blue": "172.30.0.11", "green": "172.30.0.12"}
# stable per-colour aliases (always point at that colour)
_COLOUR_ALIASES = ["{c}", "os.{c}", "mq.{c}", "dash.{c}", "api.{c}"]
# role aliases (follow active/standby)
_ROLE_ALIASES = ["{r}", "os.{r}", "mq.{r}", "dash.{r}", "api.{r}"]
DOMAIN = "karaoke.internal"


def render_hosts(active: str) -> str:
    if active not in IP:
        raise ValueError(f"active must be one of {sorted(IP)}, got {active!r}")
    standby = "green" if active == "blue" else "blue"
    lines = []
    for colour in ("blue", "green"):
        names = " ".join(a.format(c=colour) + "." + DOMAIN for a in _COLOUR_ALIASES)
        lines.append(f"{IP[colour]} {names}")
    for role, colour in (("active", active), ("standby", standby)):
        names = " ".join(a.format(r=role) + "." + DOMAIN for a in _ROLE_ALIASES)
        lines.append(f"{IP[colour]} {names}")
    return "\n".join(lines) + "\n"


def write_atomic(path: str, content: str) -> None:
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".karaoke-hosts.")
    try:
        # dnsmasq drops privileges to the dnsmasq user; mkstemp defaults to 0600.
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, "w") as fh:
            fh.write(content)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("active", choices=sorted(IP))
    ap.add_argument("--out", help="write here atomically (default: stdout)")
    args = ap.parse_args(argv)
    content = render_hosts(args.active)
    if args.out:
        write_atomic(args.out, content)
    else:
        sys.stdout.write(content)
    return 0


if __name__ == "__main__":
    sys.exit(main())
