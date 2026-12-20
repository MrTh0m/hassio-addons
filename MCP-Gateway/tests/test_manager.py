"""Tests for the manager (web API, servers file, agentgateway supervision) and the probe.

agentgateway itself is replaced by a small script; the end-to-end behaviour
with the real binary is covered by smoke_test.py in CI.
"""

import importlib
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "gateway"))

FAKE_SERVER = [sys.executable, str(HERE / "fake_mcp_server.py")]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def app(tmp_path, monkeypatch):
    data, conf = tmp_path / "data", tmp_path / "config"
    data.mkdir()
    conf.mkdir()
    fake_agw = tmp_path / "agentgateway"
    fake_agw.write_text("#!/bin/sh\necho fake agentgateway started with \"$@\"\nexec sleep 300\n")
    fake_agw.chmod(0o755)
    (data / "options.json").write_text(json.dumps({"api_keys": [], "servers_file": "mcp_servers.json"}))
    monkeypatch.setenv("MCPGW_DATA_DIR", str(data))
    monkeypatch.setenv("MCPGW_CONFIG_DIR", str(conf))
    monkeypatch.setenv("MCPGW_AGENTGATEWAY_BIN", str(fake_agw))
    mcp_port = free_port()
    monkeypatch.setenv("MCPGW_GATEWAY_PORT", str(mcp_port))
    # The tests call the page from 127.0.0.1, which the add-on refuses.
    monkeypatch.setenv("MCPGW_UI_ALLOW_ALL", "1")
    import manager
    importlib.reload(manager)

    servers_file = manager.ServersFile(manager.load_options())
    gateway = manager.Gateway(servers_file)
    gateway.start()
    server = ThreadingHTTPServer(("127.0.0.1", free_port()), manager.make_handler(servers_file, gateway))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/"

    def call(method, path, body=None):
        data_bytes = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data_bytes, {"Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                raw = res.read()
                return res.status, (json.loads(raw) if path.startswith("api/") else raw.decode())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read() or b"{}")

    call.gateway, call.data, call.conf, call.manager = gateway, data, conf, manager
    call.mcp_port = mcp_port
    call.base = base
    yield call
    server.shutdown()
    gateway.stop()
    gateway.placeholder.stop()
    gateway.hub.stop()


def test_capital_names_are_migrated(tmp_path, monkeypatch):
    data, conf = tmp_path / "data", tmp_path / "config"
    data.mkdir()
    conf.mkdir()
    (conf / "mcp_servers.json").write_text(json.dumps({"mcpServers": {
        "time": {"command": "a"}, "DSM": {"url": "http://h/mcp"}, "Ha": {"command": "b"}, "ha": {"command": "c"}}}))
    monkeypatch.setenv("MCPGW_DATA_DIR", str(data))
    monkeypatch.setenv("MCPGW_CONFIG_DIR", str(conf))
    import manager
    importlib.reload(manager)
    servers = manager.ServersFile({}).load()
    # Order kept; "Ha" stays as is because "ha" already exists (reported as an error later).
    assert list(servers) == ["time", "dsm", "Ha", "ha"]


def test_first_start_is_idle_with_empty_file(app):
    status, state = app("GET", "api/state")
    assert status == 200
    assert state["servers"] == {}
    assert state["gateway"]["state"] == "idle"
    assert json.loads((app.conf / "mcp_servers.json").read_text()) == {"mcpServers": {}}
    assert (app.conf / "mcp_servers.example.json").exists()


def mcp_port_answer(port):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", b"{}", {"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, res.read().decode()
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode()


def test_mcp_port_answers_while_idle(app):
    status, body = mcp_port_answer(app.mcp_port)
    assert status == 503
    assert "no MCP server is enabled" in json.loads(body)["error"]["message"]

    # Once agentgateway runs, the port is handed over to it (the fake one does
    # not listen, so the connection is refused).
    app("PUT", "api/servers/a", {"entry": {"command": "a"}, "oldName": None})
    app("POST", "api/apply")
    with pytest.raises(urllib.error.URLError):
        mcp_port_answer(app.mcp_port)

    # Back to idle: the status answer comes back.
    app("DELETE", "api/servers/a")
    app("POST", "api/apply")
    assert mcp_port_answer(app.mcp_port)[0] == 503


def test_index_page_is_served(app):
    status, html = app("GET", "")
    assert status == 200 and "<title>MCP Gateway</title>" in html


def test_add_apply_edit_rename_delete(app):
    entry = {"command": "uvx", "args": ["x"], "deniedTools": ["delete_*"]}
    status, state = app("PUT", "api/servers/nas", {"entry": entry, "oldName": None})
    assert status == 200 and state["servers"]["nas"] == entry
    assert state["gateway"]["dirty"] is True

    status, state = app("POST", "api/apply")
    assert state["gateway"]["state"] == "running" and state["gateway"]["dirty"] is False
    generated = json.loads((app.data / "agentgateway.yaml").read_text())
    target = generated["mcp"]["targets"][0]
    # Local servers go through their shared bridge, not one process per session.
    assert target["name"] == "nas" and target["mcp"]["host"].startswith("http://127.0.0.1:")
    assert "nas" in state["local"]
    assert state["auth"]["disabled"] is False
    assert [c["name"] for c in state["clients"]] == ["default"] and len(state["clients"][0]["key"]) >= 32

    # Duplicate name refused, rename keeps the position.
    app("PUT", "api/servers/ha", {"entry": {"url": "http://h/mcp"}, "oldName": None})
    status, err = app("PUT", "api/servers/nas", {"entry": {"url": "http://x/mcp"}, "oldName": None})
    assert status == 400 and "already exists" in err["error"]
    status, state = app("PUT", "api/servers/synology", {"entry": entry, "oldName": "nas"})
    assert list(state["servers"]) == ["synology", "ha"]

    status, state = app("DELETE", "api/servers/ha")
    assert list(state["servers"]) == ["synology"]
    assert app("DELETE", "api/servers/ha")[0] == 404


def test_invalid_entries_are_refused(app):
    status, err = app("PUT", "api/servers/bad_name", {"entry": {"command": "x"}, "oldName": None})
    assert status == 400 and "no '_'" in err["error"]
    status, err = app("PUT", "api/servers/a", {"entry": {"url": "ftp://h"}, "oldName": None})
    assert status == 400


def test_raw_edit_is_validated(app):
    status, err = app("PUT", "api/raw", {"text": "{not json"})
    assert status == 400 and "invalid JSON" in err["error"]
    status, err = app("PUT", "api/raw", {"text": json.dumps({"mcpServers": {"x_y": {"command": "a"}}})})
    assert status == 400
    text = json.dumps({"mcpServers": {"a": {"command": "a"}}}, indent=2)
    status, state = app("PUT", "api/raw", {"text": text})
    assert status == 200 and "a" in state["servers"]
    assert app("GET", "api/raw")[1]["text"].strip() == text


def test_broken_file_is_reported_not_fatal(app):
    (app.conf / "mcp_servers.json").write_text("{oops")
    status, state = app("GET", "api/state")
    assert status == 200 and "not valid JSON" in state["fileError"]


def test_regenerate_key(app):
    app("PUT", "api/servers/a", {"entry": {"command": "a"}, "oldName": None})
    _, state = app("POST", "api/apply")
    old = state["clients"][0]["key"]
    _, state = app("POST", "api/clients/default/regenerate")
    new = state["clients"][0]["key"]
    assert new != old and state["gateway"]["dirty"]
    assert (app.conf / "api_key.txt").read_text().strip() == new
    _, state = app("POST", "api/apply")
    generated = json.loads((app.data / "agentgateway.yaml").read_text())
    keys = generated["mcp"]["policies"]["apiKey"]["keys"]
    assert keys[0] == {"key": new, "metadata": {"client": "default", "profile": "full"}}
    # The page has its own key, not listed among the clients.
    assert [k["metadata"]["client"] for k in keys] == ["default", "_page"]
    assert all(c["name"] != "_page" for c in state["clients"])


def test_legacy_key_becomes_default_client(tmp_path, monkeypatch):
    data, conf = tmp_path / "data", tmp_path / "config"
    data.mkdir()
    conf.mkdir()
    (data / "api_key").write_text("legacy-key-0123456789abcdef\n")
    import clients
    store = clients.ClientStore(data, conf)
    assert store.managed()[0]["key"] == "legacy-key-0123456789abcdef"
    assert oct((data / "clients.json").stat().st_mode & 0o777) == "0o600"


def test_clients_api(app):
    app("PUT", "api/servers/a", {"entry": {"command": "a", "tools": {"get_x": "read", "set_x": "write"}},
                                 "oldName": None})
    status, state = app("POST", "api/clients", {"name": "Phone", "profile": "readonly"})
    assert status == 200
    phone = next(c for c in state["clients"] if c["name"] == "phone")
    assert phone["profile"] == "readonly" and len(phone["key"]) >= 32
    assert app("POST", "api/clients", {"name": "phone", "profile": "full"})[0] == 400
    assert app("POST", "api/clients", {"name": "bad name", "profile": "full"})[0] == 400
    assert app("POST", "api/clients", {"name": "x", "profile": "admin"})[0] == 400
    _, state = app("PUT", "api/clients/phone", {"profile": "full"})
    assert next(c for c in state["clients"] if c["name"] == "phone")["profile"] == "full"
    app("PUT", "api/clients/phone", {"profile": "readonly"})
    app("POST", "api/apply")
    generated = json.loads((app.data / "agentgateway.yaml").read_text())
    keys = generated["mcp"]["policies"]["apiKey"]["keys"]
    assert [k["metadata"] for k in keys] == [{"client": "default", "profile": "full"},
                                             {"client": "phone", "profile": "readonly"},
                                             {"client": "_page", "profile": "full"}]
    assert generated["frontendPolicies"]["accessLog"]["add"]["client"] == "apiKey.client"
    assert generated["mcp"]["endpoints"][0]["path"] == "/readonly/mcp"
    _, state = app("DELETE", "api/clients/phone")
    assert [c["name"] for c in state["clients"]] == ["default"]
    assert app("DELETE", "api/clients/default")[0] == 400  # the last one stays
    assert app("DELETE", "api/clients/nobody")[0] == 400


def test_activity_from_access_log(app):
    line = ('2026-12-12T11:19:05Z\tinfo\trequest gateway=default/default http.host=10.0.0.5:8780 http.path=/mcp http.status=200 '
            'protocol=mcp mcp.method.name=tools/call mcp.target=a gen_ai.tool.name=get_x duration=12ms '
            'client="phone" profile="readonly" ip="34.162.1.2" ua="Claude-User"')
    denied = line.replace("get_x", "set_x").replace("http.status=200", "http.status=400").replace(
        "duration", 'error="mcp: authorization denied for tool: a_set_x" reason=Authorization duration')
    listing = line.replace("tools/call", "tools/list")
    readonly = line.replace("http.path=/mcp", "http.path=/readonly/mcp").replace(
        'ua="Claude-User"', 'ua="Claude-User" host="mcp.example.org"')
    app.gateway.activity.feed(line)
    app.gateway.activity.feed(denied)
    app.gateway.activity.feed(listing)  # lists are not journaled
    app.gateway.activity.feed(line.replace('client="phone"', 'client="_page"'))
    _, state = app("GET", "api/state")
    phone = state["activity"]["phone"]
    assert phone["toolCalls"] == 2 and phone["denied"] == 1
    assert phone["lastTool"] == "a_set_x" and phone["lastDenied"] == "a_set_x"
    assert phone["lastIp"] == "34.162.1.2" and phone["lastUa"] == "Claude-User"
    assert "_page" not in state["activity"]
    _, journal = app("GET", "api/activity?client=phone")
    events = journal["events"]
    assert [e["status"] for e in events] == ["denied", "ok"]  # newest first
    assert events[1] == {"t": events[1]["t"], "client": "phone", "kind": "call", "method": "tools/call",
                         "tool": "a_get_x", "status": "ok", "ms": 12, "ip": "34.162.1.2", "ua": "Claude-User",
                         "path": "/mcp", "host": "10.0.0.5:8780"}
    _, only = app("GET", "api/activity?status=denied")
    assert [e["tool"] for e in only["events"]] == ["a_set_x"]
    _, none = app("GET", "api/activity?client=nobody")
    assert none["events"] == []
    app.gateway.activity.feed(readonly)
    _, ro = app("GET", "api/activity?path=/readonly/mcp")
    assert len(ro["events"]) == 1 and ro["events"][0]["host"] == "mcp.example.org"  # forwarded host wins
    _, state = app("GET", "api/state")
    assert state["activity"]["phone"]["lastPath"] == "/readonly/mcp"
    assert state["activity"]["phone"]["lastHost"] == "mcp.example.org"
    # The journal survives a restart, and its file is private.
    path = app.data / "activity.jsonl"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    import clients
    again = clients.Activity(path)
    assert [e["tool"] for e in again.recent()] == ["a_get_x", "a_set_x", "a_get_x"]
    assert again.snapshot()["phone"]["denied"] == 1


def test_activity_journal_is_bounded(tmp_path):
    import clients
    path = tmp_path / "activity.jsonl"
    activity = clients.Activity(path, keep=10)
    line = ('x\tinfo\trequest http.path=/mcp http.status=200 mcp.method.name=initialize duration=1ms '
            'client="c"')
    for _ in range(35):
        activity.feed(line)
    assert len(activity.recent(limit=100)) == 10
    assert len(path.read_text().splitlines()) <= 20
    assert len(clients.Activity(path, keep=10).recent()) == 10


def test_crashed_gateway_is_restarted(app, tmp_path):
    crash = tmp_path / "crash.sh"
    crash.write_text("#!/bin/sh\necho boom\nexit 7\n")
    crash.chmod(0o755)
    app.manager.AGW_BIN = str(crash)
    app.manager.RESTART_BACKOFF = [0.2]
    app("PUT", "api/servers/a", {"entry": {"command": "a"}, "oldName": None})
    app("POST", "api/apply")
    time.sleep(1.0)
    assert app.gateway.crashes >= 2
    assert any("code 7" in line for line in app.gateway.logs)


def test_probe_endpoint_stdio(app):
    entry = {"command": FAKE_SERVER[0], "args": FAKE_SERVER[1:]}
    status, result = app("POST", "api/probe", {"name": "fake", "entry": entry})
    assert status == 200 and result["ok"], result
    assert [t["name"] for t in result["tools"]] == ["echo", "list_items", "delete_item"]
    assert result["serverInfo"]["name"] == "fake"


# --------------------------------------------------------------------------- probe


def test_probe_stdio_failure_returns_stderr():
    import mcp_probe
    result = mcp_probe.probe({"command": FAKE_SERVER[0], "args": [*FAKE_SERVER[1:], "--crash"]}, timeout=10)
    assert not result["ok"]
    assert "exited" in result["error"]
    assert "missing FAKE_TOKEN" in "\n".join(result["stderr"])


def test_probe_missing_command():
    import mcp_probe
    result = mcp_probe.probe({"command": "definitely-not-a-command"}, timeout=5)
    assert not result["ok"] and "cannot start" in result["error"]


class FakeHttpMcp(BaseHTTPRequestHandler):
    """Streamable HTTP server answering in SSE, requiring a bearer token."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.headers.get("Authorization") != "Bearer secret":
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "id" not in message:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if message["method"] == "initialize":
            result = {"serverInfo": {"name": "http-fake"}, "capabilities": {}, "protocolVersion": "2025-06-18"}
        else:
            result = {"tools": [{"name": "a"}, {"name": "b", "description": "B"}]}
        body = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': result})}\n\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Mcp-Session-Id", "s1")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_DELETE(self):
        self.send_response(204)
        self.end_headers()


def test_probe_http_with_sse_answers():
    import mcp_probe
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeHttpMcp)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
    try:
        ok = mcp_probe.probe({"url": url, "headers": {"Authorization": "Bearer secret"}}, timeout=10)
        assert ok["ok"], ok
        assert [t["name"] for t in ok["tools"]] == ["a", "b"]
        refused = mcp_probe.probe({"url": url}, timeout=10)
        assert not refused["ok"] and "401" in refused["error"]
    finally:
        server.shutdown()
    unreachable = mcp_probe.probe({"url": f"http://127.0.0.1:{free_port()}/mcp"}, timeout=5)
    assert not unreachable["ok"] and "cannot reach" in unreachable["error"]


def test_freebox_pairing_state_and_reset(app):
    token_file = app.data / "freebox_token.json"
    entry = {"command": "python3", "args": ["/data/bundles/freebox/1.1.0/server/freebox_mcp.py"],
             "env": {"FREEBOX_URL": "http://127.0.0.1:9", "FREEBOX_TOKEN_FILE": str(token_file)}}
    app("PUT", "api/servers/freebox", {"entry": entry, "oldName": None})
    _, state = app("GET", "api/state")
    assert state["pairing"] == {"freebox": {"status": "none"}}
    token_file.write_text(json.dumps({"uid": {"app_token": "secret-token", "track_id": 3, "status": "granted",
                                              "requested": 10, "granted": 12, "model": "Freebox v9 (r1)"}}))
    _, state = app("GET", "api/state")
    assert state["pairing"]["freebox"] == {"status": "granted", "model": "Freebox v9 (r1)", "requested": 10, "granted": 12}
    assert "secret-token" not in json.dumps(state)
    _, state = app("POST", "api/servers/freebox/pair")
    assert state["pairing"]["freebox"]["status"] == "none"
    assert json.loads(token_file.read_text()) == {}
    app("PUT", "api/servers/other", {"entry": {"command": "x"}, "oldName": None})
    assert app("POST", "api/servers/other/pair")[0] == 404


def test_client_access_per_server(app):
    app("PUT", "api/servers/nas", {"entry": {"command": "a", "tools": {"get_x": "read"}}, "oldName": None})
    app("PUT", "api/servers/ha", {"entry": {"command": "b"}, "oldName": None})
    _, state = app("POST", "api/clients", {"name": "kid", "profile": "none", "servers": {"nas": "read"}})
    kid = next(c for c in state["clients"] if c["name"] == "kid")
    assert kid["profile"] == "none" and kid["servers"] == {"nas": "read"}
    # Entries equal to the default are not kept.
    _, state = app("PUT", "api/clients/kid", {"profile": "readonly", "servers": {"nas": "read", "ha": "none"}})
    kid = next(c for c in state["clients"] if c["name"] == "kid")
    assert kid["profile"] == "readonly" and kid["servers"] == {"ha": "none"}
    assert app("PUT", "api/clients/kid", {"servers": {"nas": "admin"}})[0] == 400
    assert app("PUT", "api/clients/kid", {"servers": ["nas"]})[0] == 400
    # Renaming a server keeps its access; deleting it forgets it.
    app("PUT", "api/servers/home", {"entry": {"command": "b"}, "oldName": "ha"})
    _, state = app("GET", "api/state")
    assert next(c for c in state["clients"] if c["name"] == "kid")["servers"] == {"home": "none"}
    _, state = app("DELETE", "api/servers/home")
    assert next(c for c in state["clients"] if c["name"] == "kid")["servers"] is None
    app("POST", "api/apply")
    generated = json.loads((app.data / "agentgateway.yaml").read_text())
    rules = generated["mcp"]["policies"]["mcpAuthorization"]["rules"]
    assert '"kid"' in rules[1] and "_page" in rules[1]


def test_bundles_api(app, monkeypatch):
    import test_bundles as tb
    import bundles

    monkeypatch.setattr(bundles, "ALLOWED_PREFIXES", ("https://", "http://127.0.0.1:"))
    repo = tb.Repo()
    try:
        repo.publish(tb.make_bundle("1.0.0"))
        status, catalog = app("GET", "api/bundles")
        assert status == 200 and catalog["repositories"][0]["url"] == bundles.DEFAULT_REPOS[0]
        status, catalog = app("POST", "api/bundles/repositories", {"url": repo.catalog})
        assert status == 200 and any(i["name"] == "io.github.t/demo" for i in catalog["items"])
        assert app("POST", "api/bundles/repositories", {"url": "ftp://x"})[0] == 400

        status, body = app("POST", "api/bundles/install", {"repo": repo.catalog, "name": "io.github.t/demo"})
        assert status == 200
        template = body["template"]
        entry = bundles.fill(template["entry"], {"token": "abc123", "url": "https://x.org", "flag": "false"})
        status, state = app("PUT", "api/servers/demo", {"entry": entry, "oldName": None})
        assert status == 200 and state["servers"]["demo"]["bundle"]["version"] == "1.0.0"

        assert app("POST", "api/servers/demo/update")[0] == 400  # up to date
        repo.publish(tb.make_bundle("1.1.0"), version="1.1.0")
        app("GET", "api/bundles?refresh=1")
        status, state = app("POST", "api/servers/demo/update")
        server = state["servers"]["demo"]
        assert status == 200 and server["bundle"]["version"] == "1.1.0" and server["env"]["DEMO_TOKEN"] == "abc123"

        bad = dict(entry, bundle={"repo": 1})
        assert app("PUT", "api/servers/demo2", {"entry": bad, "oldName": None})[0] == 400
        status, catalog = app("DELETE", "api/bundles/repositories", {"url": repo.catalog})
        assert all(i["repo"] != repo.catalog for i in catalog["items"])
    finally:
        repo.close()


def test_settings_of_catalog_servers(app, monkeypatch):
    import test_bundles as tb
    import bundles

    monkeypatch.setattr(bundles, "ALLOWED_PREFIXES", ("https://", "http://127.0.0.1:"))
    repo = tb.Repo()
    try:
        repo.publish(tb.make_bundle("1.0.0"))
        repo.add(tb.SYNO)
        app("POST", "api/bundles/repositories", {"url": repo.catalog})
        for name, values in (("io.github.t/demo", {"token": "abc", "url": "https://x", "flag": "true"}),
                             ("io.github.t/synology", {"url": "https://n", "password": "p", "verify_ssl": "false",
                                                       "api_token": "", "tz": "UTC"})):
            _, body = app("POST", "api/bundles/install", {"repo": repo.catalog, "name": name})
            entry = bundles.fill(body["template"]["entry"], values)
            app("PUT", "api/servers/" + body["template"]["defaultName"], {"entry": entry, "oldName": None})
        # A newer version in the catalog: the form is still the one of the version that runs.
        newer = json.loads(json.dumps(tb.SYNO))
        newer["version"] = newer["packages"][0]["version"] = "1.11.0"
        repo.add(newer)
        app("GET", "api/bundles?refresh=1")
        status, body = app("GET", "api/servers/synology/settings")
        assert status == 200 and body["template"]["entry"]["args"][0] == "mcp-server-synology==1.10.0"
        status, body = app("GET", "api/servers/demo/settings")
        assert status == 200 and {f["id"] for f in body["template"]["fields"]} == {"token", "url", "flag"}
        # The diagnostic knows the tools a bundle declares, offered or not.
        folder = Path(app("GET", "api/state")[1]["servers"]["demo"]["bundle"]["dir"])
        manifest = json.loads((folder / "manifest.json").read_text())
        manifest["tools"] = [{"name": "get_x", "description": "x"}, {"name": "set_x", "description": "x"}]
        (folder / "manifest.json").write_text(json.dumps(manifest))
        _, state = app("GET", "api/state")
        assert state["declaredTools"] == {"demo": ["get_x", "set_x"]}
        app("PUT", "api/servers/plain", {"entry": {"command": "x"}, "oldName": None})
        status, body = app("GET", "api/servers/plain/settings")
        assert status == 400 and "catalog" in body["error"]
        assert app("GET", "api/servers/nope/settings")[0] == 404
    finally:
        repo.close()


def test_probe_keeps_tool_annotations():
    import mcp_probe
    pages = {
        None: {"tools": [
            {"name": "summarize_events", "description": "Overview", "annotations": {"readOnlyHint": True}},
            {"name": "list_items", "description": "List"},
        ], "nextCursor": "p2"},
        "p2": {"tools": [{"name": "get_status", "annotations": {"readOnlyHint": False}}]},
    }
    tools = mcp_probe._list_tools(lambda method, params: pages[params.get("cursor")])
    assert tools[0]["annotations"] == {"readOnlyHint": True}
    assert "annotations" not in tools[1]
    assert tools[2]["annotations"] == {"readOnlyHint": False}


def test_declared_annotations_win_over_the_name():
    import manager
    result = {"tools": [
        {"name": "summarize_events", "annotations": {"readOnlyHint": True}},
        {"name": "autoblock_settings", "annotations": {"readOnlyHint": True}},
        {"name": "get_status", "annotations": {"readOnlyHint": False}},
    ]}
    entry = {"tools": {"summarize_events": "write", "autoblock_settings": "write"}}
    kinds = {t["name"]: t["access"] for t in manager.classify_probe(result, entry)["tools"]}
    assert kinds["summarize_events"] == {"kind": "read", "source": "declared"}
    assert kinds["autoblock_settings"] == {"kind": "read", "source": "declared"}
    assert kinds["get_status"] == {"kind": "write", "source": "declared"}


def test_page_refuses_local_processes(app, monkeypatch):
    """Local MCP servers run in the container: 127.0.0.1 must not reach the
    page, its API keys and the secrets of the servers."""
    monkeypatch.setattr(app.manager, "UI_ALLOW_ALL", False)
    for method, path in (("GET", "api/state"), ("GET", "api/raw"), ("POST", "api/clients")):
        req = urllib.request.Request(app.base + path, b"{}", {"Content-Type": "application/json"}, method=method)
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=10)
        assert err.value.code == 403
    assert app.manager.INGRESS_PEERS == {"172.30.32.2"}


def test_children_do_not_get_the_supervisor_token(monkeypatch):
    import process_env
    base = {"PATH": "/usr/bin", "HOME": "/data", "SUPERVISOR_TOKEN": "secret", "HASSIO_TOKEN": "secret",
            "MQTT_PASSWORD": "x"}
    env = process_env.child_env({"API_KEY": "own", "FLAG": True}, base=base)
    assert env == {"PATH": "/usr/bin", "HOME": "/data", "API_KEY": "own", "FLAG": "True"}
    # The entry of a server may still pass a variable of its own on purpose.
    assert process_env.child_env({"SUPERVISOR_TOKEN": "given"}, base=base)["SUPERVISOR_TOKEN"] == "given"
