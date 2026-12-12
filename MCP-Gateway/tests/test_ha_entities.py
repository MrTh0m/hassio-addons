"""Tests for the Home Assistant entities (gateway/ha_entities.py)."""

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "gateway"))

import ha_entities  # noqa: E402

# Lines as agentgateway 1.8.1 writes them (shortened).
SKIP_LINE = ('2026-12-12T08:24:03.001630Z\twarn\tmcp::mergestream\tupstream JSON-RPC error, skipping '
             '(failure_mode=FailOpen): JsonRpcError { error: ErrorData { code: ErrorCode(-32600), message: '
             '"this connection serves the handshake protocol era; requests carrying the 2026-07-28 envelope '
             'are not accepted on it", data: None } }\tconnection.id=24')
LISTEN_LINE = ('2026-12-12T08:13:32.442707Z\twarn\tmcp::subscriptions\tupstream failed during listen setup, '
               'skipping\tconnection.id=22 request.id=22 target=dsm error=Upstream(Error(JsonRpcError { '
               'error: ErrorData { code: ErrorCode(-32600), message: "boom", data: None } }))')
EXPECTED_LISTEN = LISTEN_LINE.replace("boom", "subscriptions/listen is not supported by shared local servers")
INFO_LINE = '2026-12-12T08:12:00Z\tinfo\trequest gateway=default/default mcp.method.name=tools/list'


def test_upstream_errors_from_log_lines():
    errors = ha_entities.UpstreamErrors()
    for line in (SKIP_LINE, LISTEN_LINE, INFO_LINE, EXPECTED_LISTEN):
        errors.feed(line)
    snap = errors.snapshot()
    assert snap["count"] == 2
    assert snap["by_target"] == {"dsm": 1}
    assert snap["last"]["target"] == "dsm" and snap["last"]["message"] == "boom"


SERVERS = {
    "ha1": {"url": "http://192.168.0.41:9584/x/readonly"},
    "dsm": {"command": "uvx", "args": ["mcp-server-synology"]},
    "time": {"command": "uvx", "args": ["mcp-server-time"]},
    "old": {"url": "http://h/mcp", "disabled": True},
}


def info(**over):
    base = {
        "version": "0.3.0",
        "gateway": {"state": "running", "message": "", "startedAt": 1797000000},
        "servers": SERVERS,
        "local": {
            "dsm": {"state": "ready", "protocol": "2026-07-28", "serverInfo": {"name": "synology"}},
            "time": {"state": "ready", "protocol": "2026-07-28"},
        },
        "live": {"ok": True, "total": 152, "servers": {"ha1": 40, "dsm": 109, "time": 3},
                 "legacyTotal": 152, "legacyServers": {"ha1": 40, "dsm": 109, "time": 3}, "mismatch": []},
        "upstream": {"count": 0, "last": None, "by_target": {}},
    }
    base.update(over)
    return base


def test_healthy_gateway():
    states = ha_entities.build_states(info())
    assert states["sensor.mcp_gateway_status"]["state"] == "running"
    assert states["binary_sensor.mcp_gateway_problem"]["state"] == "off"
    assert states["sensor.mcp_gateway_tools"]["state"] == 152
    assert states["sensor.mcp_gateway_server_dsm"]["state"] == "ok"
    assert states["sensor.mcp_gateway_server_dsm"]["attributes"]["protocol"] == "2026-07-28"
    assert states["sensor.mcp_gateway_server_ha1"]["attributes"]["type"] == "remote"
    assert states["sensor.mcp_gateway_server_old"]["state"] == "disabled"
    assert states["sensor.mcp_gateway_status"]["attributes"]["servers_enabled"] == 3


def test_the_december_bug_is_a_problem():
    """dsm and time listed for handshake clients only: what claude.ai saw before 0.3.0."""
    live = {"ok": True, "total": 40, "servers": {"ha1": 40}, "legacyTotal": 152,
            "legacyServers": {"ha1": 40, "dsm": 109, "time": 3}, "mismatch": ["dsm", "time"]}
    upstream = {"count": 12, "last": {"at": time.time(), "target": None, "message": "handshake protocol era"},
                "by_target": {}}
    states = ha_entities.build_states(info(live=live, upstream=upstream))
    problem = states["binary_sensor.mcp_gateway_problem"]
    assert problem["state"] == "on"
    assert any(p.startswith("dsm:") for p in problem["attributes"]["problems"])
    assert any("upstream skipped" in p for p in problem["attributes"]["problems"])
    dsm = states["sensor.mcp_gateway_server_dsm"]
    assert dsm["state"] == "partial" and dsm["attributes"]["tools_handshake_clients"] == 109
    assert states["sensor.mcp_gateway_upstream_errors"]["state"] == 12


def test_old_upstream_errors_are_not_a_problem_any_more():
    upstream = {"count": 3, "last": {"at": time.time() - 3600, "target": "dsm", "message": "x"},
                "by_target": {"dsm": 3}}
    states = ha_entities.build_states(info(upstream=upstream))
    assert states["binary_sensor.mcp_gateway_problem"]["state"] == "off"
    assert states["sensor.mcp_gateway_server_dsm"]["attributes"]["upstream_errors"] == 3


def test_local_server_error_and_stopped_gateway():
    local = {"dsm": {"state": "error", "error": "initialize failed: no credentials"}, "time": {"state": "starting"}}
    states = ha_entities.build_states(info(local=local))
    assert states["sensor.mcp_gateway_server_dsm"]["state"] == "error"
    assert states["sensor.mcp_gateway_server_time"]["state"] == "starting"
    assert "dsm: initialize failed: no credentials" in states["binary_sensor.mcp_gateway_problem"]["attributes"]["problems"]

    states = ha_entities.build_states(info(gateway={"state": "error", "message": "agentgateway exited"},
                                           live={"ok": False, "servers": {}}))
    assert states["binary_sensor.mcp_gateway_problem"]["state"] == "on"
    assert states["sensor.mcp_gateway_tools"]["state"] == "unknown"
    assert states["sensor.mcp_gateway_server_ha1"]["state"] == "unknown"


class FakeHA:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                fake.calls.append((self.command, self.path, self.headers.get("Authorization"), body))
                self.send_response(500 if fake.fail else 200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_POST = do_DELETE = _answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/api"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def test_publisher_posts_and_removes_entities():
    ha = FakeHA()
    data = {"info": info()}
    logs = []
    try:
        pub = ha_entities.Publisher(lambda: data["info"], logs.append, token="tok", api_url=ha.url)
        assert pub.publish_once()
        posted = {path: body for method, path, auth, body in ha.calls if method == "POST"}
        assert "/api/states/sensor.mcp_gateway_server_time" in posted
        assert all(auth == "Bearer tok" for _, _, auth, _ in ha.calls)
        assert posted["/api/states/binary_sensor.mcp_gateway_problem"]["state"] == "off"

        # A server removed from the file: its entity is removed from Home Assistant.
        ha.calls.clear()
        data["info"] = info(servers={k: v for k, v in SERVERS.items() if k != "time"})
        assert pub.publish_once()
        assert ("DELETE", "/api/states/sensor.mcp_gateway_server_time") in [(m, p) for m, p, _, _ in ha.calls]
    finally:
        ha.close()


def test_publisher_survives_home_assistant_errors():
    ha = FakeHA(fail=True)
    logs = []
    try:
        pub = ha_entities.Publisher(info, logs.append, token="tok", api_url=ha.url)
        assert not pub.publish_once()
        assert not pub.publish_once()
        assert sum("cannot update" in line for line in logs) == 1  # logged once, not every minute
        ha.fail = False
        assert pub.publish_once()
        assert any("updated again" in line for line in logs)
    finally:
        ha.close()


def test_no_token_no_thread():
    logs = []
    pub = ha_entities.Publisher(info, logs.append, token="")
    pub.start()
    assert not pub.enabled and "not published" in logs[0]
