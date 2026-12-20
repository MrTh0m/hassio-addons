"""Tests for the shared local server bridges (gateway/stdio_hub.py)."""

import json
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "gateway"))

import stdio_hub  # noqa: E402

FAKE = {"command": sys.executable, "args": [str(HERE / "fake_mcp_server.py")]}
LOGS = []


def post(url, payload):
    req = urllib.request.Request(url, json.dumps(payload).encode(), {"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as res:
        body = res.read()
        return res.status, (json.loads(body) if body else None)


@pytest.fixture
def hub():
    LOGS.clear()
    h = stdio_hub.StdioHub(LOGS.append)
    yield h
    h.stop()


def test_bridge_shares_one_ready_process(hub):
    urls = hub.sync({"fake": FAKE})
    hub.wait_ready(10)
    assert hub.status()["fake"]["state"] == "ready"
    pid = hub.bridges["fake"].process.pid
    url = urls["fake"]

    # initialize is answered from the cached handshake, whatever the client id.
    status, init = post(url, {"jsonrpc": "2.0", "id": "abc", "method": "initialize", "params": {}})
    assert status == 200 and init["id"] == "abc" and init["result"]["serverInfo"]["name"] == "fake"
    assert post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"})[0] == 202

    # Requests from several "sessions" at once, same client ids: answers are
    # routed back by the bridge's own ids.
    results = {}

    def ask(i):
        results[i] = post(url, {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})[1]

    threads = [threading.Thread(target=ask, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for answer in results.values():
        assert answer["id"] == 1
        assert [t["name"] for t in answer["result"]["tools"]] == ["echo", "list_items"]
        assert answer["result"]["nextCursor"] == "page2"

    # Errors from the server are passed through with the client id.
    _, err = post(url, {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "x"}})
    assert err["id"] == 7 and err["error"]["code"] == -32601

    assert hub.bridges["fake"].process.pid == pid
    assert any("[fake] ready" in line for line in LOGS)


def test_sync_keeps_unchanged_and_restarts_changed(hub):
    hub.sync({"fake": FAKE})
    hub.wait_ready(10)
    bridge = hub.bridges["fake"]
    # A tool filter change does not restart the process.
    hub.sync({"fake": {**FAKE, "deniedTools": ["echo"]}})
    assert hub.bridges["fake"] is bridge
    # An env change does.
    hub.sync({"fake": {**FAKE, "env": {"A": "1"}}})
    assert hub.bridges["fake"] is not bridge
    # Disabled, isolated or remote servers get no bridge.
    hub.sync({"fake": {**FAKE, "disabled": True}, "iso": {**FAKE, "isolated": True}, "r": {"url": "http://h"}})
    assert hub.bridges == {}


def test_crashing_server_reports_error_and_retries(hub, monkeypatch):
    monkeypatch.setattr(stdio_hub, "BACKOFF", [0.2])
    urls = hub.sync({"bad": {"command": sys.executable, "args": [str(HERE / "fake_mcp_server.py"), "--crash"]}})
    deadline = time.time() + 10
    while hub.status()["bad"]["state"] != "error" and time.time() < deadline:
        time.sleep(0.05)
    status = hub.status()["bad"]
    assert status["state"] == "error" and "initialize failed" in status["error"]
    assert "missing FAKE_TOKEN" in "\n".join(status["stderr"])
    _, answer = post(urls["bad"], {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert answer["id"] == 3 and "not ready" in answer["error"]["message"]
    time.sleep(0.8)
    assert sum("restarting" in line for line in LOGS) >= 2


def test_missing_command(hub):
    hub.sync({"nope": {"command": "definitely-not-a-command"}})
    hub.wait_ready(5)
    assert "cannot start" in hub.status()["nope"]["error"]


def test_restarted_after_exit(hub, monkeypatch):
    monkeypatch.setattr(stdio_hub, "BACKOFF", [0.1])
    urls = hub.sync({"fake": FAKE})
    hub.wait_ready(10)
    hub.bridges["fake"].process.kill()
    deadline = time.time() + 10
    while time.time() < deadline:
        time.sleep(0.2)
        if hub.status()["fake"]["state"] == "ready" and hub.bridges["fake"].process.poll() is None:
            break
    _, answer = post(urls["fake"], {"jsonrpc": "2.0", "id": 5, "method": "tools/list"})
    assert answer["id"] == 5 and "result" in answer


# --------------------------------------------------------------------------- protocol eras

ENV = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "claude", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
MODERN_FAKE = {"command": sys.executable, "args": [str(HERE / "fake_mcp_server.py"), "--modern"]}


def seen(bridge):
    """Requests the fake server received, read straight from the process."""
    return bridge._call("debug/seen", None, 5)["seen"]


def test_legacy_server_serves_2026_clients(hub):
    """A handshake-only server behind the hub answers 2026-07-28 requests."""
    url = hub.sync({"fake": FAKE})["fake"]
    hub.wait_ready(10)
    bridge = hub.bridges["fake"]
    assert bridge.era == "legacy" and hub.status()["fake"]["protocol"] == "2025-06-18"
    # The probe did not leave the server in a bad state: it was started again.
    assert any("using the initialize handshake" in line for line in LOGS)

    _, discover = post(url, {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {"_meta": ENV}})
    result = discover["result"]
    assert result["resultType"] == "complete" and result["supportedVersions"] == ["2026-07-28"]
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "fake"

    _, tools = post(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list",
                          "params": {"_meta": {**ENV, "progressToken": 9}}})
    assert tools["id"] == 2 and tools["result"]["resultType"] == "complete"
    assert [t["name"] for t in tools["result"]["tools"]] == ["echo", "list_items"]
    # The envelope was removed, the other _meta keys kept.
    last = seen(bridge)[-1]
    assert last["method"] == "tools/list" and last["params"]["_meta"] == {"progressToken": 9}

    _, listen = post(url, {"jsonrpc": "2.0", "id": 3, "method": "subscriptions/listen", "params": {"_meta": ENV}})
    assert listen["error"]["code"] == -32601

    # Handshake clients are unchanged: no resultType added for them.
    _, old = post(url, {"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}})
    assert "resultType" not in old["result"]


def test_modern_server_serves_both_eras(hub):
    """A server that speaks 2026-07-28 runs in that era and still serves handshake clients."""
    url = hub.sync({"m": MODERN_FAKE})["m"]
    hub.wait_ready(10)
    bridge = hub.bridges["m"]
    assert bridge.era == "modern"
    status = hub.status()["m"]
    assert status["protocol"] == "2026-07-28" and status["serverInfo"]["name"] == "fake-modern"

    # 2026-07-28 requests pass through unchanged.
    _, tools = post(url, {"jsonrpc": "2.0", "id": "a", "method": "tools/list", "params": {"_meta": ENV}})
    assert tools["id"] == "a" and len(tools["result"]["tools"]) == 3
    assert seen(bridge)[-1]["params"]["_meta"]["io.modelcontextprotocol/clientInfo"]["name"] == "claude"

    # A handshake client: initialize is answered by the hub, its requests get an envelope.
    _, init = post(url, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                         "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {}}})
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["serverInfo"]["name"] == "fake-modern"
    _, tools = post(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": {"progressToken": 1}}})
    assert len(tools["result"]["tools"]) == 3
    meta = seen(bridge)[-1]["params"]["_meta"]
    assert meta["io.modelcontextprotocol/protocolVersion"] == "2026-07-28" and meta["progressToken"] == 1

    # An unknown handshake version gets the newest one the hub knows.
    _, init = post(url, {"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})
    assert init["result"]["protocolVersion"] == "2025-11-25"


def test_restart_keeps_the_era(hub, monkeypatch):
    monkeypatch.setattr(stdio_hub, "BACKOFF", [0.1])
    hub.sync({"fake": FAKE})
    hub.wait_ready(10)
    LOGS.clear()
    hub.bridges["fake"].process.kill()
    deadline = time.time() + 10
    while time.time() < deadline and not any("ready" in line for line in LOGS):
        time.sleep(0.1)
    assert hub.bridges["fake"].era == "legacy"
    # Known era: no second probe after a restart.
    assert not any("using the initialize handshake" in line for line in LOGS)


def test_bridge_answers_only_on_its_secret_path(hub):
    """Any process of the container reaches 127.0.0.1: without the path that
    only agentgateway knows, a bridge answers nothing."""
    url = hub.sync({"fake": FAKE})["fake"]
    hub.wait_ready(10)
    bridge = hub.bridges["fake"]
    assert url.endswith(f"/{bridge.token}/mcp") and len(bridge.token) >= 24
    guessed = f"http://127.0.0.1:{bridge.port}/mcp"
    with pytest.raises(urllib.error.HTTPError) as err:
        post(guessed, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert err.value.code == 404
    assert post(url, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})[0] == 200
