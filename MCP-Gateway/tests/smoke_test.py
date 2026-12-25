#!/usr/bin/env python3
"""End-to-end check of a running MCP Gateway container.

Expects the servers of tests/smoke_servers.json: two copies of
@modelcontextprotocol/server-everything, "full" without filter and "filtered"
limited to its "echo" tool.

With a web page URL, it then drives the management API like the page does:
servers from the catalog (Time, Fetch, Memory) are tested with /api/probe,
saved, applied, and must show up in the gateway.

Usage: smoke_test.py <base_url> <api_key> [timeout_seconds] [ui_url]
"""

import json
import sys
import time
import urllib.error
import urllib.request

BASE, KEY = sys.argv[1].rstrip("/"), sys.argv[2]
TIMEOUT = int(sys.argv[3]) if len(sys.argv) > 3 else 240
UI = sys.argv[4].rstrip("/") if len(sys.argv) > 4 else None
ENDPOINT = BASE + "/mcp"
CATALOG_REPO = "https://github.com/nidobyte-fr/mcp-bundles"
# Servers of the default catalog (last part of their name), installed like
# the page does (other settings keep their defaults).
CATALOG_CHECKS = {
    "time": {"timezone": "Europe/Paris"},  # pypi package
    "fetch": {},                           # pypi package
    "memory": {},                          # npm package
    # Bundles: they list their tools without reaching a device.
    "omada": {"url": "https://127.0.0.1:9", "client_id": "smoke", "client_secret": "smoke"},
    "freebox": {"url": "http://127.0.0.1:9"},
}
PROTOCOL = "2025-06-18"


def post(payload, key=KEY, session=None, path="/mcp"):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL,
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if session:
        headers["Mcp-Session-Id"] = session
    request = urllib.request.Request(BASE + path, json.dumps(payload).encode(), headers, method="POST")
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


def initialize(key=KEY, path="/mcp"):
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
        },
        key=key,
        path=path,
    )


def session_tools(key=KEY, path="/mcp"):
    """Open a session and list the tools: (session, names), or (None, error)."""
    status, session, result = initialize(key, path)
    if status != 200 or not isinstance(result, dict) or "result" not in result:
        return None, f"HTTP {status}: {str(result)[:200]}"
    post({"jsonrpc": "2.0", "method": "notifications/initialized"}, key=key, session=session, path=path)
    _, _, listed = post({"jsonrpc": "2.0", "id": 6, "method": "tools/list"}, key=key, session=session, path=path)
    return session, sorted(t["name"] for t in listed.get("result", {}).get("tools", []))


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

    if UI:
        web_api_checks()
    print("Smoke test passed")


def ui_call(method, path, body=None, timeout=240):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"{UI}/api/{path}", data, {"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"{}")


def fill(value, values):
    if isinstance(value, str):
        for key, val in values.items():
            value = value.replace("{{" + key + "}}", val)
        return value
    if isinstance(value, list):
        return [fill(v, values) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, values) for k, v in value.items()}
    return value


def web_api_checks():
    status, state = ui_call("GET", "state")
    check(status == 200 and state["gateway"]["state"] == "running", "web API answers, gateway running")
    status, catalog = ui_call("GET", "bundles")
    names = {i["name"].rsplit("/", 1)[-1]: i["name"] for i in catalog.get("items", []) if i["repo"] == CATALOG_REPO}
    check(status == 200 and set(CATALOG_CHECKS) <= set(names), f"default catalog read ({len(names)} servers)")
    by_id = {}
    for template_id, given in CATALOG_CHECKS.items():
        status, body = ui_call("POST", "bundles/install", {"repo": CATALOG_REPO, "name": names[template_id]})
        check(status == 200, f"catalog '{template_id}' installed: {body.get('error', 'ok')}")
        template = by_id[template_id] = body["template"]
        values = {f["id"]: (str(f.get("default", "")).lower() if f["type"] == "bool" else str(f.get("default", "")))
                  for f in template["fields"]}
        values.update(given)
        entry = fill(template["entry"], values)
        _, probed = ui_call("POST", "probe", {"name": template_id, "entry": entry})
        detail = probed.get("error") or f"{len(probed['tools'])} tools in {probed['elapsed']}s"
        check(probed.get("ok") and probed["tools"], f"catalog '{template_id}' probe ({detail})")
        kinds = {t["name"]: (t.get("access") or {}).get("kind") for t in probed["tools"]}
        check(all(k in ("read", "write") for k in kinds.values()), f"catalog '{template_id}' tools classified: {kinds}")
        if template_id == "time":
            # Saved with its classification, like the page does after a test.
            entry["tools"] = kinds
        status, state = ui_call("PUT", f"servers/{template['defaultName']}", {"entry": entry, "oldName": None})
        check(status == 200, f"catalog '{template_id}' saved")

    check(state["gateway"]["dirty"], "pending changes are reported")
    status, state = ui_call("POST", "apply")
    check(status == 200 and state["gateway"]["state"] == "running", "apply restarts the gateway")

    deadline = time.time() + TIMEOUT
    while True:
        # The gateway is restarting: refused or reset connections are expected.
        try:
            status, session, result = initialize()
            if status == 200 and isinstance(result, dict) and "result" in result:
                post({"jsonrpc": "2.0", "method": "notifications/initialized"}, session=session)
                _, _, listed = post({"jsonrpc": "2.0", "id": 6, "method": "tools/list"}, session=session)
                names = {tool["name"].split("_", 1)[0] for tool in listed.get("result", {}).get("tools", [])}
                missing = {t["defaultName"] for t in (by_id[i] for i in CATALOG_CHECKS)} - names
                if not missing:
                    break
            else:
                missing = {"gateway"}
        except (urllib.error.URLError, ConnectionError, OSError):
            missing = {"gateway"}
        if time.time() > deadline:
            check(False, f"catalog servers exposed by the gateway (missing: {sorted(missing)})")
        time.sleep(5)
    check(True, "catalog servers exposed by the gateway after apply")

    # Local servers run once and are shared: a brand new session must not
    # wait for npx/uvx to start them again.
    durations = []
    for _ in range(3):
        started = time.time()
        status, session, _ = initialize()
        post({"jsonrpc": "2.0", "method": "notifications/initialized"}, session=session)
        post({"jsonrpc": "2.0", "id": 7, "method": "tools/list"}, session=session)
        durations.append(time.time() - started)
    check(max(durations) < 3, "new sessions are fast: " + ", ".join(f"{d:.2f}s" for d in durations))

    _, live = ui_call("GET", "live")
    check(live.get("ok") and live["servers"].get("time", 0) > 0, "live tool count per server")
    read_only_checks()


def read_only_checks():
    """Read-only endpoint and read-only client, after the catalog checks.

    Only "time" has a classification (all reads): every other server is
    unknown to read-only access, so hidden from it.
    """
    session, names = session_tools(path="/readonly/mcp")
    check(session and names and all(n.startswith("time_") for n in names),
          f"read-only endpoint exposes only classified reads: {names}")
    _, _, refused = post({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                          "params": {"name": "full_echo", "arguments": {"message": "x"}}},
                         session=session, path="/readonly/mcp")
    check("hello" not in json.dumps(refused) and ("error" in str(refused)),
          "a tool not known as a read is refused on the read-only endpoint")

    status, state = ui_call("POST", "clients", {"name": "reader", "profile": "readonly"})
    check(status == 200, "read-only client created")
    reader = next(c["key"] for c in state["clients"] if c["name"] == "reader")
    check(any(c["name"] == "option-1" for c in state["clients"]), "the key of the options is listed as a client")
    ui_call("POST", "apply")
    deadline = time.time() + TIMEOUT
    while True:
        try:
            session, names = session_tools(key=reader)
            if session and names:
                break
        except (urllib.error.URLError, ConnectionError, OSError):
            pass
        if time.time() > deadline:
            check(False, "read-only client connects")
        time.sleep(3)
    check(all(n.startswith("time_") for n in names), f"read-only client only gets reads on /mcp: {names}")
    _, _, refused = post({"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                          "params": {"name": "full_echo", "arguments": {"message": "hello"}}},
                         key=reader, session=session)
    check("hello" not in json.dumps(refused), "read-only client cannot call a write tool")
    _, state = ui_call("GET", "state")
    seen = state["activity"].get("reader", {})
    check(seen.get("toolCalls", 0) >= 1 and seen.get("denied", 0) >= 1, f"client activity is recorded: {seen}")


if __name__ == "__main__":
    main()
