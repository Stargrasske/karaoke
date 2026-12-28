#!/usr/bin/env python3
"""Ask the karaoke MCP one small question and print a compact answer.

Streamable HTTP needs an initialize round trip first; the returned
Mcp-Session-Id is then used for tools/call. Exit non-zero on any failure so
scripts/kind_bg/rollback_test.sh can treat this as a real gate.
"""
from __future__ import annotations

import json
import sys
import urllib.request

URL = "http://127.0.0.1:8888/mcp"
HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}


def post(body: dict, session: str | None = None) -> tuple[bytes, dict]:
    headers = dict(HEADERS)
    if session:
        headers["Mcp-Session-Id"] = session
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read(), dict(resp.headers)


def payload(raw: bytes) -> dict:
    text = raw.decode(errors="replace")
    # FastMCP replies as SSE: "event: message\r\ndata: {...}\r\n".
    for line in text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    return json.loads(text)


def main() -> int:
    raw, headers = post({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "karaoke-switch-test", "version": "1.0"}},
    })
    init = payload(raw)
    if "error" in init:
        print("MCP initialize failed:", init["error"], file=sys.stderr)
        return 1
    session = next((v for k, v in headers.items() if k.lower() == "mcp-session-id"), None)
    if not session:
        print("MCP initialize gave no session id", file=sys.stderr)
        return 1
    raw, _ = post({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "get_dj_stats", "arguments": {}},
    }, session)
    result = payload(raw)
    if "error" in result:
        print("MCP tools/call failed:", result["error"], file=sys.stderr)
        return 1
    text = result["result"]["content"][0]["text"]
    stats = json.loads(text)
    print("MCP question: 'what does the DJ know about the library?'")
    print(f"MCP answer: {stats.get('distinct_tracks')} tracks, "
          f"{stats.get('distinct_artists')} artists, {stats.get('total_events')} events")
    return 0


if __name__ == "__main__":
    sys.exit(main())
