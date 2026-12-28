#!/usr/bin/env python3
"""Print ONE OpenSearch login password from OpenBao (kv-work/karaoke/opensearch) for a supervised ops step.

  OS_PASSWORD="$(scripts/os_login.py admin)" OS_USER=admin ...

Used by scripts/kind_bg/switch.sh for the one step that needs `admin` (repairing the Dashboards aliases on the new
cluster); admin is deliberately in no env file. Same trust as everything else the host AppRole can already read.
The password goes to stdout for command substitution only; nothing else is printed.
"""
import sys

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
from os_security_seed import PATH, USERS, call, login  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in USERS:
        print(f"usage: os_login.py {{{'|'.join(USERS)}}}", file=sys.stderr)
        return 2
    print(call("GET", PATH, login())["data"]["data"][sys.argv[1]])
    return 0


if __name__ == "__main__":
    sys.exit(main())
