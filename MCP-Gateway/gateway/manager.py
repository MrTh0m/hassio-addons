#!/usr/bin/env python3
"""MCP Gateway add-on process: web page (Ingress), JSON API and agentgateway.

* serves the management page on the Ingress port;
* reads and writes the servers file (mcp_servers.json stays the source of truth);
* builds the agentgateway configuration and runs agentgateway as a child
  process, restarting it when changes are applied or when it crashes.

Standard library only.
"""

from __future__ import annotations

import collections
import contextlib
import fcntl
import hashlib
import secrets
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse


import bundles as bundles_mod
import clients as clients_mod
import generate_config as gc
import ha_entities
import mcp_probe
import tool_access
from process_env import child_env
from stdio_hub import StdioHub

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("MCPGW_DATA_DIR", "/data"))
CONFIG_DIR = Path(os.environ.get("MCPGW_CONFIG_DIR", "/config"))
AGW_BIN = os.environ.get("MCPGW_AGENTGATEWAY_BIN", "agentgateway")
UI_PORT = int(os.environ.get("MCPGW_UI_PORT", "8099"))
# Ingress traffic always comes from the Supervisor proxy. Everything else is
# refused, so the page is only reachable through Home Assistant's login.
# Not 127.0.0.1: local MCP servers run in this container, and a server (or a
# fetch tool led by a prompt) must not reach the page, its keys and secrets.
INGRESS_PEERS = {"172.30.32.2"}
UI_ALLOW_ALL = os.environ.get("MCPGW_UI_ALLOW_ALL") == "1"
VERSION = os.environ.get("MCPGW_VERSION", "dev")
MAX_BODY = 1024 * 1024
RESTART_BACKOFF = [2, 5, 10, 30, 60]
NAME_RE = gc.SERVER_NAME_RE


def log(message: str) -> None:
    print(f"[MCP Gateway] {message}", flush=True)


def load_options() -> dict[str, Any]:
    path = DATA_DIR / "options.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log("options.json is not valid JSON, using defaults")
    return {}


# --------------------------------------------------------------------------- servers file


class ServersFile:
    def __init__(self, options: dict[str, Any]):
        self.lock = threading.RLock()
        self.name = gc.servers_file_name(options)
        self.path = gc.ensure_files(CONFIG_DIR, self.name)
        self._lowercase_names()

    def _lowercase_names(self) -> None:
        """Rename servers saved with capitals by older versions ("DSM" -> "dsm").

        agentgateway refuses them and would not start at all.
        """
        try:
            servers = gc.load_servers(self.path)
        except gc.ConfigError:
            return
        renamed = {}
        for name in servers:
            lower = name.lower()
            if lower != name and lower not in servers and lower not in renamed.values():
                renamed[name] = lower
        if renamed:
            self.save({renamed.get(k, k): v for k, v in servers.items()})
            for old, new in renamed.items():
                log(f"server '{old}' renamed to '{new}' (names must be lowercase)")

    def raw(self) -> str:
        return self.path.read_text(encoding="utf-8")

    def digest(self) -> str:
        return hashlib.sha256(self.raw().encode("utf-8")).hexdigest()

    def load(self) -> dict[str, Any]:
        with self.lock:
            return gc.load_servers(self.path)

    def _write(self, text: str) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def save(self, servers: dict[str, Any]) -> None:
        with self.lock:
            self._write(json.dumps({"mcpServers": servers}, indent=2, ensure_ascii=False) + "\n")

    def save_raw(self, text: str) -> None:
        with self.lock:
            try:
                document = json.loads(text)
            except json.JSONDecodeError as err:
                raise gc.ConfigError(f"invalid JSON: {err}") from err
            servers = document.get("mcpServers") if isinstance(document, dict) else None
            if not isinstance(servers, dict):
                raise gc.ConfigError('the file must contain an object named "mcpServers"')
            for name, spec in servers.items():
                gc.validate_entry(name, spec)
            self._write(text if text.endswith("\n") else text + "\n")

    def upsert(self, name: str, entry: dict[str, Any], old_name: str | None) -> None:
        gc.validate_entry(name, entry)
        with self.lock:
            servers = self.load()
            if old_name and old_name != name and old_name in servers:
                if name in servers:
                    raise gc.ConfigError(f"a server named '{name}' already exists")
                # Keep the position of the renamed entry.
                servers = {(name if k == old_name else k): (entry if k == old_name else v) for k, v in servers.items()}
            elif old_name is None and name in servers:
                raise gc.ConfigError(f"a server named '{name}' already exists")
            else:
                servers[name] = entry
            self.save(servers)

    def delete(self, name: str) -> None:
        with self.lock:
            servers = self.load()
            if name not in servers:
                raise KeyError(name)
            del servers[name]
            self.save(servers)


# --------------------------------------------------------------------------- agentgateway


class Placeholder:
    """Answers on the MCP port while agentgateway is not running.

    Without it the port is simply closed, which looks like a network problem
    from the client side. Every request gets a 503 with a JSON-RPC error that
    says what to do.
    """

    def __init__(self, port: int):
        self.port = port
        self.server: ThreadingHTTPServer | None = None
        self.message = ""

    def start(self, message: str) -> None:
        self.message = message
        if self.server:
            return
        placeholder = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                if 0 < length <= MAX_BODY:
                    self.rfile.read(length)
                body = json.dumps({
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32000, "message": f"MCP Gateway is not serving: {placeholder.message}"},
                }).encode()
                self.send_response(HTTPStatus.SERVICE_UNAVAILABLE)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Retry-After", "30")
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_DELETE = do_PUT = do_OPTIONS = _answer

        try:
            self.server = ThreadingHTTPServer(("0.0.0.0", self.port), Handler)
        except OSError as err:
            log(f"cannot open the MCP port {self.port} for the status answer: {err}")
            return
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        server, self.server = self.server, None
        if server:
            server.shutdown()
            server.server_close()


class Gateway:
    """Runs agentgateway as a child process."""

    def __init__(self, servers_file: ServersFile):
        self.servers_file = servers_file
        self.lock = threading.RLock()
        self.process: subprocess.Popen | None = None
        self.logs: collections.deque = collections.deque(maxlen=400)
        self.state = "stopped"  # running | stopped | idle | error
        self.message = ""
        self.started_at: float | None = None
        self.applied_digest: str | None = None
        self.clients = clients_mod.ClientStore(DATA_DIR, CONFIG_DIR, self._log_manager)
        self.activity = clients_mod.Activity(DATA_DIR / "activity.jsonl")
        self.bundles = bundles_mod.Store(DATA_DIR, log=self._log_manager)
        self.api_keys: list[dict[str, Any]] = []
        self.applied_clients: str | None = None
        # Key of the page itself (tool counts), never shown nor saved: its
        # requests do not count as client activity.
        self.page_key = secrets.token_urlsafe(32)
        self.auth_disabled = False
        self.crashes = 0
        self.stopping = False
        self.live_cache: tuple[float, dict[str, Any]] | None = None
        self.placeholder = Placeholder(int(os.environ.get("MCPGW_GATEWAY_PORT", gc.GATEWAY_PORT)))
        # Local servers run once and are shared, see stdio_hub.py.
        self.hub = StdioHub(self._log, cwd=str(DATA_DIR))
        # Upstreams agentgateway skips (fail_open) are only visible in its log.
        self.upstream = ha_entities.UpstreamErrors()

    def _log(self, line: str) -> None:
        self.logs.append(f"{time.strftime('%H:%M:%S')} {line}")
        print(line, flush=True)

    def _log_manager(self, message: str) -> None:
        self._log(f"[MCP Gateway] {message}")

    def clients_digest(self) -> str:
        try:
            effective = self.clients.effective(load_options())
        except clients_mod.ClientError:
            return ""
        return hashlib.sha256(json.dumps(effective, sort_keys=True).encode()).hexdigest()

    def _build(self, options: dict[str, Any]) -> bool:
        """Write the agentgateway configuration. False when nothing can run."""
        servers = self.servers_file.load()
        self.applied_digest = self.servers_file.digest()
        self.auth_disabled = options.get("allow_unauthenticated") is True
        try:
            self.api_keys = self.clients.effective(options)
        except clients_mod.ClientError as err:
            raise gc.ConfigError(str(err)) from err
        self.applied_clients = self.clients_digest()
        if self.api_keys:
            self.api_keys.append({"name": clients_mod.PAGE_CLIENT, "key": self.page_key, "profile": clients_mod.FULL})
        if self.auth_disabled:
            self._log("[MCP Gateway] WARNING: authentication is disabled, anyone who reaches the port can use every tool")
        for name, spec in servers.items():
            gc.validate_entry(name, spec)
        local_urls = self.hub.sync(servers)
        enabled = [n for n, s in servers.items() if not (isinstance(s, dict) and s.get("disabled") is True)]
        if not enabled:
            self.state, self.message = "idle", "no enabled server"
            self._log("[MCP Gateway] no enabled MCP server: add one from the web page")
            return False
        config = gc.build_config(options, servers, self.api_keys, local_urls)
        # Give local servers a moment, so the first requests find them ready.
        self.hub.wait_ready(20)
        output = DATA_DIR / "agentgateway.yaml"
        output.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        os.chmod(output, 0o600)
        self._log(f"[MCP Gateway] {len(enabled)} MCP server(s): {', '.join(enabled)}")
        return True

    def start(self) -> None:
        with self.lock:
            self.stopping = False
            options = load_options()
            try:
                if not self._build(options):
                    self.placeholder.start("no MCP server is enabled, add one from the add-on page in Home Assistant")
                    return
            except gc.ConfigError as err:
                self.state, self.message = "error", str(err)
                self._log(f"[MCP Gateway] configuration error: {err}")
                self.placeholder.start(f"configuration error: {err}")
                return
            # agentgateway needs the port.
            self.placeholder.stop()
            try:
                self.process = subprocess.Popen(
                    [AGW_BIN, "-f", str(DATA_DIR / "agentgateway.yaml")],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    cwd=str(DATA_DIR),
                    # Its isolated local servers inherit this environment.
                    env=child_env(),
                )
            except OSError as err:
                self.state, self.message = "error", f"cannot start agentgateway: {err}"
                self._log(f"[MCP Gateway] {self.message}")
                self.placeholder.start(self.message)
                return
            self.state, self.message, self.started_at = "running", "", time.time()
            self.live_cache = None
            threading.Thread(target=self._watch, args=(self.process,), daemon=True).start()

    def _watch(self, process: subprocess.Popen) -> None:
        for line in process.stdout:
            self.upstream.feed(line)
            self.activity.feed(line)
            self._log(line.rstrip())
        code = process.wait()
        with self.lock:
            if process is not self.process or self.stopping:
                return
            self.crashes += 1
            delay = RESTART_BACKOFF[min(self.crashes - 1, len(RESTART_BACKOFF) - 1)]
            self.state, self.message = "error", f"agentgateway exited with code {code}, restarting in {delay}s"
            self._log(f"[MCP Gateway] {self.message}")
            self.placeholder.start("the gateway is restarting after an error, retry in a few seconds")
        time.sleep(delay)
        with self.lock:
            if process is self.process and not self.stopping:
                self.start()

    def stop(self) -> None:
        with self.lock:
            self.stopping = True
            process, self.process = self.process, None
            self.state, self.started_at = "stopped", None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()

    def restart(self) -> None:
        with self.lock:
            self.stop()
            self.crashes = 0
            self.start()

    def dirty(self) -> bool:
        try:
            return (self.servers_file.digest() != self.applied_digest
                    or self.clients_digest() != self.applied_clients)
        except OSError:
            return True

    def live(self) -> dict[str, Any]:
        """Tools currently exposed by the running gateway, grouped by server.

        Asked twice, as each protocol era would: `servers` is what a
        2026-07-28 client such as claude.ai gets, `legacyServers` what a
        client of the initialize handshake gets. A server missing from one of
        them is reported in `mismatch`.
        """
        with self.lock:
            if self.state != "running":
                return {"ok": False, "servers": {}, "legacyServers": {}, "mismatch": []}
            if self.live_cache and time.time() - self.live_cache[0] < 15:
                return self.live_cache[1]
            authenticated = bool(self.api_keys)
        spec = {"url": f"http://127.0.0.1:{gc.GATEWAY_PORT}/mcp"}
        if authenticated:
            spec["headers"] = {"Authorization": f"Bearer {self.page_key}"}
        readonly_spec = dict(spec, url=f"http://127.0.0.1:{gc.GATEWAY_PORT}{gc.READONLY_PATH}")

        def grouped(tools):
            counts: dict[str, int] = {}
            for tool in tools:
                prefix = tool["name"].split("_", 1)[0] if "_" in tool["name"] else ""
                counts[prefix] = counts.get(prefix, 0) + 1
            return counts

        modern = mcp_probe.list_tools_modern(spec, timeout=60)
        legacy = mcp_probe.probe(spec, timeout=60)
        servers, legacy_servers = grouped(modern["tools"]), grouped(legacy.get("tools", []))
        readonly = mcp_probe.list_tools_modern(readonly_spec, timeout=60)
        mismatch = []
        if modern["ok"] and legacy["ok"]:
            mismatch = sorted(n for n in set(servers) | set(legacy_servers)
                              if bool(servers.get(n)) != bool(legacy_servers.get(n)))
        live = {
            "ok": modern["ok"] and legacy["ok"],
            "error": modern.get("error") or legacy.get("error"),
            "total": len(modern["tools"]),
            "servers": servers,
            "legacyTotal": len(legacy.get("tools", [])),
            "legacyServers": legacy_servers,
            "mismatch": mismatch,
            "readonlyOk": readonly["ok"],
            "readonlyTotal": len(readonly["tools"]),
            "readonlyServers": grouped(readonly["tools"]),
        }
        with self.lock:
            # A gateway that just started may still be spawning its servers.
            if live["ok"] or (self.started_at and time.time() - self.started_at > 30):
                self.live_cache = (time.time(), live)
        return live


# --------------------------------------------------------------------------- HTTP API


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


FREEBOX_SERVER = "freebox_mcp.py"
FREEBOX_TOKEN_FILE = "/data/freebox_token.json"


class FreeboxTokens:
    """The token file of a Freebox server (one entry per box), read for the
    pairing state and emptied to pair again. Same file format and lock as
    the Freebox server, which may write it at the same time."""

    def __init__(self, path: str) -> None:
        self.path = path

    @contextlib.contextmanager
    def locked(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path + ".lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def read(self) -> dict[str, Any]:
        try:
            data = json.loads(Path(self.path).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def clear(self) -> None:
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("{}")
        os.replace(tmp, self.path)


def freebox_store(spec: Any):
    """Token file of a Freebox server entry, or None for other servers."""
    if not isinstance(spec, dict) or not any(str(a).endswith(FREEBOX_SERVER) for a in spec.get("args") or []):
        return None
    path = str((spec.get("env") or {}).get("FREEBOX_TOKEN_FILE") or FREEBOX_TOKEN_FILE)
    if path == FREEBOX_TOKEN_FILE:  # follow the data folder of the add-on (tests, Docker)
        path = str(DATA_DIR / "freebox_token.json")
    return FreeboxTokens(path)


def pairing_state(servers: dict[str, Any]) -> dict[str, Any]:
    """Pairing of each Freebox server, from its token file (never the token)."""
    out = {}
    for name, spec in servers.items():
        store = freebox_store(spec)
        if store is None:
            continue
        entries = [e for e in store.read().values() if isinstance(e, dict)]
        entry = max(entries, key=lambda e: e.get("requested") or 0) if entries else {}
        out[name] = {k: entry.get(k) for k in ("status", "model", "requested", "granted") if entry.get(k)}
        out[name].setdefault("status", "none")
    return out


def classify_probe(result: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """Add to each probed tool its kind (read/write) and where it comes from.

    The kinds already saved for the server count as manual choices when the
    server does not declare them, so a correction made on the page stays.
    """
    saved = entry.get("tools") if isinstance(entry.get("tools"), dict) else {}
    tools = result.get("tools") or []
    access = {t["name"]: t for t in tool_access.classify_all(tools)}
    for tool in tools:
        item = access.get(tool.get("name"), {})
        kind, source = item.get("kind"), item.get("source")
        choice = saved.get(tool.get("name"))
        if source != "declared" and choice in (tool_access.READ, tool_access.WRITE) and choice != kind:
            kind, source = choice, "manual"
        tool["access"] = {"kind": kind, "source": source}
    return result


def make_handler(servers_file: ServersFile, gateway: Gateway):
    index_path = APP_DIR / "web" / "index.html"

    def state() -> dict[str, Any]:
        options = load_options()
        try:
            servers, file_error = servers_file.load(), None
        except gc.ConfigError as err:
            servers, file_error = {}, str(err)
        try:
            clients, clients_error = gateway.clients.effective(options), None
        except clients_mod.ClientError as err:
            clients, clients_error = [], str(err)
        return {
            "version": VERSION,
            "gateway": {
                "state": gateway.state,
                "message": gateway.message,
                "startedAt": gateway.started_at,
                "dirty": gateway.dirty(),
            },
            "servers": servers,
            "local": gateway.hub.status(),
            "upstream": gateway.upstream.snapshot(),
            "fileError": file_error,
            "serversFile": servers_file.name,
            "auth": {"disabled": options.get("allow_unauthenticated") is True, "error": clients_error},
            "clients": [{k: c.get(k) for k in ("name", "key", "profile", "servers", "source", "created")} for c in clients],
            "activity": gateway.activity.snapshot(),
            "declaredTools": {n: bundles_mod.declared_tools(e) for n, e in servers.items() if bundles_mod.declared_tools(e)},
            "paths": {"full": "/mcp", "readonly": gc.READONLY_PATH, "sse": "/sse"},
            "pairing": pairing_state(servers),
            "options": {
                "prefixMode": options.get("prefix_mode", "always"),
                "failureMode": options.get("failure_mode", "fail_open"),
            },
            "port": gc.GATEWAY_PORT,
        }

    class Handler(BaseHTTPRequestHandler):
        server_version = "MCPGateway"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet access log
            pass

        def _allowed(self) -> bool:
            return UI_ALLOW_ALL or self.client_address[0] in INGRESS_PEERS

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: Any) -> None:
            self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _body(self) -> Any:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request too large")
            raw = self.rfile.read(length) if length else b""
            if not raw:
                return {}
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as err:
                raise ApiError(HTTPStatus.BAD_REQUEST, f"invalid JSON body: {err}") from err

        def _route(self, method: str) -> None:
            if not self._allowed():
                self._send(HTTPStatus.FORBIDDEN, b"Open this page from the Home Assistant sidebar.", "text/plain")
                return
            path = urlparse(self.path).path
            # Ingress may keep a trailing prefix: only the last segments matter.
            match = re.search(r"/api/(.*)$", path)
            try:
                if not match:
                    if method != "GET":
                        raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                    self._send(HTTPStatus.OK, index_path.read_bytes(), "text/html; charset=utf-8")
                    return
                self._api(method, match.group(1).strip("/"))
            except ApiError as err:
                self._json(err.status, {"error": str(err)})
            except gc.ConfigError as err:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(err)})
            except Exception as err:  # keep the page usable, report the bug
                log(f"internal error on {method} {path}: {err!r}")
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"internal error: {err}"})

        def _api(self, method: str, route: str) -> None:
            parts = [unquote(p) for p in route.split("/")] if route else []
            if method == "GET" and parts == ["state"]:
                return self._json(HTTPStatus.OK, state())
            if method == "GET" and parts == ["live"]:
                return self._json(HTTPStatus.OK, gateway.live())
            if method == "GET" and parts == ["activity"]:
                query = parse_qs(urlparse(self.path).query)
                first = lambda key: (query.get(key) or [""])[0]  # noqa: E731
                try:
                    limit = max(1, min(int(first("limit") or 200), 2000))
                except ValueError:
                    limit = 200
                return self._json(HTTPStatus.OK, {"events": gateway.activity.recent(
                    first("client"), first("status"), limit, first("path"))})
            if method == "GET" and parts == ["logs"]:
                return self._json(HTTPStatus.OK, {"lines": list(gateway.logs)})
            if method == "GET" and parts == ["raw"]:
                return self._json(HTTPStatus.OK, {"text": servers_file.raw()})
            if method == "PUT" and parts == ["raw"]:
                servers_file.save_raw(str(self._body().get("text", "")))
                return self._json(HTTPStatus.OK, state())
            if method == "POST" and parts == ["probe"]:
                body = self._body()
                entry = body.get("entry")
                if not isinstance(entry, dict):
                    raise ApiError(HTTPStatus.BAD_REQUEST, "missing entry")
                name = str(body.get("name") or "probe")
                gc.build_target(name if NAME_RE.match(name) else "probe", entry)
                result = mcp_probe.probe(entry, timeout=180, cwd=str(DATA_DIR))
                return self._json(HTTPStatus.OK, classify_probe(result, entry))
            if method == "POST" and parts == ["apply"]:
                gateway.restart()
                return self._json(HTTPStatus.OK, state())
            if parts[:1] == ["clients"]:
                return self._clients(method, parts[1:])
            if parts[:1] == ["bundles"]:
                return self._bundles(method, parts[1:])
            if method == "GET" and len(parts) == 3 and parts[0] == "servers" and parts[2] == "settings":
                entry = servers_file.load().get(unquote(parts[1]))
                if not isinstance(entry, dict):
                    return self._json(HTTPStatus.NOT_FOUND, {"error": "unknown server"})
                try:
                    template = gateway.bundles.settings_template(entry)
                except bundles_mod.BundleError as err:
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": str(err)})
                return self._json(HTTPStatus.OK, {"template": template})
            if method == "POST" and len(parts) == 3 and parts[0] == "servers" and parts[2] == "update":
                current = servers_file.load().get(parts[1])
                if not isinstance(current, dict) or not current.get("bundle"):
                    raise ApiError(HTTPStatus.NOT_FOUND, "not a server installed from a bundle")
                try:
                    entry = gateway.bundles.updated_entry(current)
                except bundles_mod.BundleError as err:
                    raise ApiError(HTTPStatus.BAD_REQUEST, str(err)) from err
                servers_file.upsert(parts[1], entry, parts[1])
                gateway.bundles.cleanup(servers_file.load())
                return self._json(HTTPStatus.OK, state())
            if method == "POST" and len(parts) == 3 and parts[0] == "servers" and parts[2] == "pair":
                store = freebox_store(servers_file.load().get(parts[1]))
                if store is None:
                    raise ApiError(HTTPStatus.NOT_FOUND, "not a Freebox server")
                # Forget the saved tokens: the running server asks the Freebox
                # for a new authorization within a few seconds.
                with store.locked():
                    store.clear()
                gateway._log(f"[{parts[1]}] pairing reset from the web page: a new authorization will be requested")
                return self._json(HTTPStatus.OK, state())
            if len(parts) == 2 and parts[0] == "servers":
                name = parts[1]
                if method == "PUT":
                    body = self._body()
                    entry = body.get("entry")
                    if not isinstance(entry, dict):
                        raise ApiError(HTTPStatus.BAD_REQUEST, "missing entry")
                    old_name = body.get("oldName")
                    old_name = old_name if isinstance(old_name, str) else None
                    servers_file.upsert(name, entry, old_name)
                    if old_name and old_name != name:
                        gateway.clients.rename_server(old_name, name)
                    return self._json(HTTPStatus.OK, state())
                if method == "DELETE":
                    try:
                        servers_file.delete(name)
                    except KeyError as err:
                        raise ApiError(HTTPStatus.NOT_FOUND, f"unknown server '{name}'") from err
                    gateway.clients.forget_server(name)
                    gateway.bundles.cleanup(servers_file.load())
                    return self._json(HTTPStatus.OK, state())
            raise ApiError(HTTPStatus.NOT_FOUND, "unknown API route")

        def _bundles(self, method: str, parts: list[str]) -> None:
            store = gateway.bundles
            try:
                if method == "GET" and not parts:
                    refresh = "refresh=1" in (urlparse(self.path).query or "")
                    return self._json(HTTPStatus.OK, store.catalog(refresh=refresh))
                if method == "POST" and parts == ["registry", "lookup"]:
                    names = self._body().get("names")
                    return self._json(HTTPStatus.OK, {"items": store.lookup_registry(names if isinstance(names, list) else [])})
                if method == "GET" and parts == ["registry"]:
                    query = parse_qs(urlparse(self.path).query or "").get("q", [""])[0]
                    return self._json(HTTPStatus.OK, {"registry": bundles_mod.REGISTRY,
                                                      "items": store.search_registry(query)})
                if parts == ["repositories"] and method in ("POST", "DELETE"):
                    body = self._body()
                    url = str(body.get("url") or "")
                    if method == "DELETE":
                        store.remove_repository(url)
                    else:
                        declaration = body.get("declaration")
                        if declaration is None:
                            needed = store.probe(url)
                            if needed:
                                return self._json(HTTPStatus.OK, needed)
                        store.add_repository(url, declaration)
                    return self._json(HTTPStatus.OK, store.catalog(refresh=True))
                if method == "POST" and parts == ["install"]:
                    body = self._body()
                    template = store.install(str(body.get("repo") or ""), str(body.get("name") or ""))
                    return self._json(HTTPStatus.OK, {"template": template})
            except bundles_mod.BundleError as err:
                raise ApiError(HTTPStatus.BAD_REQUEST, str(err)) from err
            raise ApiError(HTTPStatus.NOT_FOUND, "unknown API route")

        def _clients(self, method: str, parts: list[str]) -> None:
            store = gateway.clients
            try:
                if method == "POST" and not parts:
                    body = self._body()
                    store.add(str(body.get("name") or ""), str(body.get("profile") or clients_mod.FULL),
                              body.get("servers"))
                elif method == "PUT" and len(parts) == 1:
                    body = self._body()
                    profile = body.get("profile")
                    store.set_access(parts[0], str(profile) if profile is not None else None, body.get("servers"))
                elif method == "POST" and len(parts) == 2 and parts[1] == "regenerate":
                    store.regenerate(parts[0])
                elif method == "DELETE" and len(parts) == 1:
                    store.delete(parts[0])
                else:
                    raise ApiError(HTTPStatus.NOT_FOUND, "unknown API route")
            except clients_mod.ClientError as err:
                raise ApiError(HTTPStatus.BAD_REQUEST, str(err)) from err
            return self._json(HTTPStatus.OK, state())

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_PUT(self):
            self._route("PUT")

        def do_DELETE(self):
            self._route("DELETE")

    return Handler


def migrate_templates(servers_file: ServersFile, store: bundles_mod.Store) -> None:
    """Move the servers made from the built-in templates of older versions to
    the catalog entries that replace them, and give the renamed ones their
    current name. Tried at every start until done."""
    try:
        servers = servers_file.load()
        moved = store.migrate(servers)
        servers = {**servers, **moved}
        moved.update(store.relink(servers))
        moved.update(store.rename({**servers, **moved}))
    except (gc.ConfigError, bundles_mod.BundleError, OSError) as err:
        log(f"servers of older templates not moved yet: {err}")
        return
    for name, entry in moved.items():
        try:
            servers_file.upsert(name, entry, name)
        except gc.ConfigError as err:
            log(f"[{name}] not moved: {err}")
    left = [n for n, s in servers_file.load().items()
            if isinstance(s, dict) and s.get("template") in ("omada", "freebox")]
    if left:
        log(f"WARNING: {', '.join(left)} still use a built-in server removed from the add-on; "
            "they will be moved to their bundle at the next start once the bundle repository is reachable, "
            "or add them again from the catalog")


def main() -> int:
    options = load_options()
    try:
        servers_file = ServersFile(options)
    except gc.ConfigError as err:
        log(f"configuration error: {err}")
        return 2
    gateway = Gateway(servers_file)
    migrate_templates(servers_file, gateway.bundles)
    try:  # unpacked bundles left behind (an install that was not saved)
        gateway.bundles.cleanup(servers_file.load())
    except gc.ConfigError:
        pass
    gateway.start()

    def collect() -> dict[str, Any]:
        try:
            servers = servers_file.load()
        except gc.ConfigError:
            servers = {}
        return {
            "version": VERSION,
            "gateway": {"state": gateway.state, "message": gateway.message, "startedAt": gateway.started_at},
            "servers": servers,
            "local": gateway.hub.status(),
            "live": gateway.live(),
            "upstream": gateway.upstream.snapshot(),
        }

    publisher = ha_entities.Publisher(collect, log, ha_entities.make_sink(options, log, VERSION))
    publisher.start()

    server = ThreadingHTTPServer(("0.0.0.0", UI_PORT), make_handler(servers_file, gateway))
    server.daemon_threads = True
    stop = threading.Event()

    def shutdown(*_):
        if not stop.is_set():
            stop.set()
            threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    log(f"web page ready on the Ingress port {UI_PORT}")
    server.serve_forever()
    publisher.stop()
    gateway.stop()
    gateway.placeholder.stop()
    gateway.hub.stop()
    log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
