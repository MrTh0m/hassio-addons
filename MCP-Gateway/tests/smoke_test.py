#!/usr/bin/env python3
"""End-to-end check of a running MCP Gateway container.

Expects the servers of tests/smoke_servers.json: two copies of
@modelcontextprotocol/server-everything, "full" without filter and "filtered"
limited to its "echo" tool.

Usage: smoke_test.py <base_url> <api_key> [timeout_seconds]
"""

import json
import sys
import time
import urllib.error
import urllib.request

BASE, KEY = sys.argv[1].rstrip("/"), sys.argv[2]
TIMEOUT = int(sys.argv[3]) if len(sys.argv) > 3 else 240
ENDPOINT = BASE + "/mcp"
PROTOCOL = "2025-06-18"


def post(payload, key=KEY, session=None):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL,
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if session:
        headers["Mcp-Session-Id"] = session
    request = urllib.request.Request(ENDPOINT, json.dumps(payload).encode(), headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            body = response.read().decode()
            return response.status, response.headers.get("Mcp-Session-Id"), parse(body)
    except urllib.error.HTTPError as err:
        return err.code, None, err.read().decode()


def parse(body):
    """Return the JSON-RPC message from a JSON or SSE response body."""
    body = body.strip()
    if not body:
        return None
    if body.startswith("{"):
        return json.loads(body)
    for line in body.splitlines():
        if line.startswith("data:") and line[5:].strip().startswith("{"):
            message = json.loads(line[5:])
            if "id" in message:
                return message
    raise AssertionError(f"unexpected response body: {body[:300]}")


def check(condition, message):
    if not condition:
        print(f"FAIL: {message}")
        sys.exit(1)
    print(f"ok: {message}")


def initialize():
    return post(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "smoke-test", "version": "1"},
            },
        }
    )


def main():
    deadline = time.time() + TIMEOUT
    while True:
        try:
            status, session, result = initialize()
            if status == 200 and isinstance(result, dict) and "result" in result:
                break
            last = f"HTTP {status}: {str(result)[:200]}"
        except (urllib.error.URLError, ConnectionError, OSError) as err:
            last = str(err)
        if time.time() > deadline:
            check(False, f"gateway ready within {TIMEOUT}s ({last})")
        time.sleep(5)
    check(True, "initialize with the API key")

    status, _, _ = post({"jsonrpc": "2.0", "id": 9, "method": "tools/list"}, key=None)
    check(status == 401, f"request without key is refused (HTTP {status})")
    status, _, _ = post({"jsonrpc": "2.0", "id": 9, "method": "tools/list"}, key="wrong-key-0123456789")
    check(status == 401, f"request with a wrong key is refused (HTTP {status})")

    post({"jsonrpc": "2.0", "method": "notifications/initialized"}, session=session)

    _, _, listed = post({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, session=session)
    names = sorted(tool["name"] for tool in listed["result"]["tools"])
    print("tools:", ", ".join(names))
    full = [n for n in names if n.startswith("full_")]
    filtered = [n for n in names if n.startswith("filtered_")]
    check("full_echo" in names and len(full) > 1, "unfiltered server exposes all its tools")
    check(filtered == ["filtered_echo"], "allowedTools keeps only the listed tool")

    _, _, called = post(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "filtered_echo", "arguments": {"message": "hello"}}},
        session=session,
    )
    check("hello" in json.dumps(called.get("result", {})), "allowed tool can be called")

    hidden = next(n for n in full if n != "full_echo").replace("full_", "filtered_", 1)
    _, _, refused = post(
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": hidden, "arguments": {}}},
        session=session,
    )
    is_error = "error" in refused or refused.get("result", {}).get("isError") is True
    check(is_error, f"hidden tool {hidden} is refused")

    _, _, prompts = post({"jsonrpc": "2.0", "id": 5, "method": "prompts/list"}, session=session)
    check(len(prompts.get("result", {}).get("prompts", [])) > 0, "prompts stay available with tool filters")
    print("Smoke test passed")


if __name__ == "__main__":
    main()
