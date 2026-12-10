#!/usr/bin/env python3
"""Tiny stdio MCP server for the tests: three tools, prints a log line on stderr."""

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

for line in sys.stdin:
    message = json.loads(line)
    method, ident = message.get("method"), message.get("id")
    if ident is None:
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
