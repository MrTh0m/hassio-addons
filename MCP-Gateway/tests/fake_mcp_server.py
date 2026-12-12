#!/usr/bin/env python3
"""Tiny stdio MCP server for the tests: three tools, prints a log line on stderr.

Without option it is a server of the handshake era that knows nothing of the
2026-07-28 revision. With --modern it behaves like the MCP SDKs that speak
both eras: the first request fixes the era of the connection, and a request
of the other era is refused afterwards.
"""

import json
import sys

TOOLS = [
    {"name": "echo", "description": "Echo a message", "inputSchema": {"type": "object"}},
    {"name": "list_items", "description": "List items", "inputSchema": {"type": "object"}},
    {"name": "delete_item", "description": "Delete an item", "inputSchema": {"type": "object"}},
]

print("fake server starting", file=sys.stderr, flush=True)
if len(sys.argv) > 1 and sys.argv[1] == "--crash":
    print("missing FAKE_TOKEN", file=sys.stderr, flush=True)
    sys.exit(3)

MODERN = "--modern" in sys.argv
KEY = "io.modelcontextprotocol/protocolVersion"
era = None
seen = []


def reply(ident, result=None, error=None):
    payload = {"jsonrpc": "2.0", "id": ident}
    if error:
        payload["error"] = error
    else:
        payload["result"] = result
    print(json.dumps(payload), flush=True)


for line in sys.stdin:
    message = json.loads(line)
    method, ident = message.get("method"), message.get("id")
    params = message.get("params") or {}
    if ident is None:
        continue
    if method == "debug/seen":
        reply(ident, {"seen": seen})
        continue
    seen.append({"method": method, "params": params})
    if MODERN:
        enveloped = KEY in (params.get("_meta") or {})
        if era is None:
            era = "modern" if enveloped and method != "initialize" else "legacy"
        if era == "legacy" and enveloped and method != "initialize":
            reply(ident, error={"code": -32600, "message": "this connection serves the handshake protocol era"})
            continue
        if era == "modern":
            if method == "initialize" or not enveloped:
                reply(ident, error={"code": -32602, "message": "2026-07-28 connection: envelope required"})
                continue
            if method == "server/discover":
                reply(ident, {"resultType": "complete", "cacheScope": "private", "capabilities": {"tools": {}},
                              "supportedVersions": ["2026-07-28"], "ttlMs": 0,
                              "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "fake-modern", "version": "2"}}})
                continue
            if method == "tools/list":
                reply(ident, {"resultType": "complete", "tools": TOOLS})
                continue
    if method == "initialize":
        # A notification before the answer, as real servers sometimes do.
        print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message", "params": {}}), flush=True)
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "fake", "version": "1"}}
    elif method == "tools/list":
        if (message.get("params") or {}).get("cursor") == "page2":
            result = {"tools": TOOLS[2:]}
        else:
            result = {"tools": TOOLS[:2], "nextCursor": "page2"}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "unknown"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}), flush=True)
