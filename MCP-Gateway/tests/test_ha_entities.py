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
        sink = ha_entities.RestSink("tok", ha.url)
        pub = ha_entities.Publisher(lambda: data["info"], logs.append, sink)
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
        pub = ha_entities.Publisher(info, logs.append, ha_entities.RestSink("tok", ha.url))
        assert not pub.publish_once()
        assert not pub.publish_once()
        assert sum("cannot publish" in line for line in logs) == 1  # logged once, not every minute
        ha.fail = False
        assert pub.publish_once()
        assert any("published again" in line for line in logs)
    finally:
        ha.close()


def test_no_destination_no_thread():
    logs = []
    pub = ha_entities.Publisher(info, logs.append, None)
    pub.start()
    assert not pub.enabled and "not published" in logs[0]


# --------------------------------------------------------------------------- MQTT


import socket  # noqa: E402
import struct  # noqa: E402

import mqtt_client  # noqa: E402


class FakeBroker:
    """Accepts MQTT 3.1.1 connections and records CONNECT and PUBLISH packets."""

    def __init__(self, refuse=0):
        self.refuse = refuse
        self.connects = []
        self.messages = []  # (topic, payload, retain)
        self.retained = {}
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.clients = []
        self.acceptor = threading.Thread(target=self._accept, daemon=True)
        self.acceptor.start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.clients.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    @staticmethod
    def _read(conn, n):
        data = b""
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                raise EOFError
            data += chunk
        return data

    def _serve(self, conn):
        try:
            while True:
                header = self._read(conn, 1)[0]
                length, mult = 0, 1
                while True:
                    byte = self._read(conn, 1)[0]
                    length += (byte & 0x7F) * mult
                    mult *= 128
                    if not byte & 0x80:
                        break
                body = self._read(conn, length)
                kind = header >> 4
                if kind == 1:
                    self.connects.append(self._parse_connect(body))
                    conn.sendall(bytes([0x20, 2, 0, self.refuse]))
                elif kind == 3:
                    size = struct.unpack("!H", body[:2])[0]
                    topic, payload = body[2:2 + size].decode(), body[2 + size:].decode()
                    self.messages.append((topic, payload, bool(header & 1)))
                    if header & 1:
                        self.retained[topic] = payload
                elif kind == 12:
                    conn.sendall(b"\xd0\x00")
                elif kind == 14:
                    return
        except (EOFError, OSError):
            return

    @staticmethod
    def _parse_connect(body):
        pos = 2 + 4 + 1
        flags = body[pos]
        pos += 3

        def take():
            nonlocal pos
            size = struct.unpack("!H", body[pos:pos + 2])[0]
            value = body[pos + 2:pos + 2 + size].decode()
            pos += 2 + size
            return value

        out = {"client_id": take(), "flags": flags}
        if flags & 0x04:
            out["will_topic"], out["will_payload"] = take(), take()
        if flags & 0x80:
            out["username"] = take()
        if flags & 0x40:
            out["password"] = take()
        return out

    def settle(self, count=None, timeout=5):
        """QoS 0 publications are asynchronous: wait until no new message arrives."""
        deadline = time.time() + timeout
        last = -1
        while time.time() < deadline:
            now = len(self.messages)
            if now == last and (count is None or now >= count):
                return
            last = now
            time.sleep(0.1)

    def drop_clients(self):
        for conn in self.clients:
            try:
                conn.shutdown(socket.SHUT_RDWR)
                conn.close()
            except OSError:
                pass
        self.clients.clear()

    def close(self):
        # Wake the accept() thread before closing: a thread still blocked on
        # a closed descriptor would accept on whatever socket reuses its
        # number next (a later test's HTTP server).
        self.drop_clients()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.acceptor.join(timeout=2)
        self.sock.close()


def test_mqtt_discovery_device_and_states():
    broker = FakeBroker()
    data = {"info": info()}
    try:
        client = mqtt_client.MqttClient("127.0.0.1", broker.port, "gw", "pw", client_id="test")
        sink = ha_entities.MqttSink(client, version="0.3.1")
        pub = ha_entities.Publisher(lambda: data["info"], [].append, sink)
        assert pub.publish_once()
        broker.settle()
        connect = broker.connects[0]
        assert connect["username"] == "gw" and connect["password"] == "pw"
        assert connect["will_topic"] == "mcp_gateway/availability" and connect["will_payload"] == "offline"

        config = json.loads(broker.retained["homeassistant/sensor/mcp_gateway/server_dsm/config"])
        assert config["unique_id"] == "mcp_gateway_server_dsm"
        assert config["default_entity_id"] == "sensor.mcp_gateway_server_dsm"
        assert config["name"] == "MCP Gateway serveur dsm"
        assert config["device"]["identifiers"] == ["mcp_gateway"] and config["device"]["sw_version"] == "0.3.1"
        assert config["availability_topic"] == "mcp_gateway/availability"
        assert broker.retained["mcp_gateway/server_dsm/state"] == "ok"
        attributes = json.loads(broker.retained["mcp_gateway/server_dsm/attributes"])
        assert attributes["tools"] == 109 and "friendly_name" not in attributes

        problem = json.loads(broker.retained["homeassistant/binary_sensor/mcp_gateway/problem/config"])
        assert problem["device_class"] == "problem" and problem["payload_on"] == "on"
        tools = json.loads(broker.retained["homeassistant/sensor/mcp_gateway/tools/config"])
        assert tools["state_class"] == "measurement" and "none if value" in tools["value_template"]
        assert broker.retained["mcp_gateway/availability"] == "online"

        # Second round: configs are not sent again, states are.
        count = len(broker.messages)
        assert pub.publish_once()
        broker.settle()
        new = [m[0] for m in broker.messages[count:]]
        assert not any(t.endswith("/config") for t in new) and "mcp_gateway/tools/state" in new

        # A removed server: empty retained config, Home Assistant deletes the entity.
        data["info"] = info(servers={k: v for k, v in SERVERS.items() if k != "time"})
        assert pub.publish_once()
        broker.settle()
        assert broker.retained["homeassistant/sensor/mcp_gateway/server_time/config"] == ""

        # Graceful stop: offline, then DISCONNECT (no will needed).
        pub.stop()
        broker.settle()
        assert broker.retained["mcp_gateway/availability"] == "offline"
    finally:
        broker.close()


def test_mqtt_reconnects_and_announces_again():
    broker = FakeBroker()
    logs = []
    try:
        client = mqtt_client.MqttClient("127.0.0.1", broker.port, client_id="test")
        pub = ha_entities.Publisher(info, logs.append, ha_entities.MqttSink(client))
        assert pub.publish_once()
        broker.drop_clients()
        time.sleep(0.2)
        pub.sink.keepalive()  # notices the dead connection
        assert not client.connected
        broker.messages.clear()
        assert pub.publish_once()
        broker.settle()
        assert len(broker.connects) == 2
        assert any(t.endswith("/config") for t, _, _ in broker.messages)  # configs sent again
    finally:
        broker.close()


def test_mqtt_refused_and_unreachable():
    broker = FakeBroker(refuse=5)
    logs = []
    try:
        client = mqtt_client.MqttClient("127.0.0.1", broker.port, "gw", "bad", client_id="test")
        pub = ha_entities.Publisher(info, logs.append, ha_entities.MqttSink(client))
        assert not pub.publish_once()
        assert "not authorized" in logs[0]
    finally:
        broker.close()
    client = mqtt_client.MqttClient("127.0.0.1", 1, client_id="test", timeout=2)
    logs = []
    assert not ha_entities.Publisher(info, logs.append, ha_entities.MqttSink(client)).publish_once()
    assert "cannot reach" in logs[0]


def test_topic_prefix_for_a_second_gateway():
    sink = ha_entities.MqttSink(mqtt_client.MqttClient("h"), "ha", "garage_gw")
    topic, config = sink._config("sensor.mcp_gateway_status", {"friendly_name": "x"})
    assert topic == "ha/sensor/garage_gw/status/config"
    assert config["unique_id"] == "garage_gw_status" and config["state_topic"] == "garage_gw/status/state"
    assert config["device"]["name"] == "MCP Gateway garage_gw"


# --------------------------------------------------------------------------- choice of destination


def test_make_sink(monkeypatch):
    for key in list(__import__("os").environ):
        if key.startswith("MCPGW_"):
            monkeypatch.delenv(key)
    logs = []
    make = ha_entities.make_sink
    assert make({"entities_mode": "off"}, logs.append, token="t") is None
    # Broker in the options wins, in auto mode too.
    sink = make({"mqtt_host": "b", "mqtt_port": 8883, "mqtt_tls": True}, logs.append, token="t")
    assert sink.name == "mqtt" and sink.client.port == 8883 and sink.client.tls
    # Standalone: environment variables, no Supervisor.
    monkeypatch.setenv("MCPGW_MQTT_HOST", "envbroker")
    monkeypatch.setenv("MCPGW_MQTT_USERNAME", "u")
    sink = make({}, logs.append, token="")
    assert sink.name == "mqtt" and sink.client.host == "envbroker" and sink.client.username == "u"
    monkeypatch.delenv("MCPGW_MQTT_HOST")
    # Inside Home Assistant without broker: Supervisor MQTT service, else REST.
    monkeypatch.setattr(ha_entities, "supervisor_mqtt",
                        lambda token, log: {"host": "core-mosquitto", "port": 1883, "username": "addons",
                                            "password": "p", "ssl": False})
    sink = make({}, logs.append, token="t")
    assert sink.name == "mqtt" and sink.client.host == "core-mosquitto"
    assert make({"entities_mode": "rest"}, logs.append, token="t").name == "rest"
    monkeypatch.setattr(ha_entities, "supervisor_mqtt", lambda token, log: None)
    assert make({}, logs.append, token="t").name == "rest"
    assert make({"entities_mode": "mqtt"}, logs.append, token="t") is None
    assert make({}, logs.append, token="") is None
    assert make({"entities_mode": "rest"}, logs.append, token="") is None
