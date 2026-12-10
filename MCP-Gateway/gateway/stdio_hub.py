"""Long-lived local (stdio) MCP servers shared by every client.

agentgateway starts a new stdio process for each MCP session, and for every
single request of the stateless MCP revision used by claude.ai. A local server
started with npx/uvx takes seconds to boot on a Raspberry Pi, so each request
took seconds and clients gave up.

Here each local server runs once. A small Streamable HTTP endpoint on
127.0.0.1 forwards JSON-RPC requests to it, remapping request ids, so any
number of gateway sessions share the same ready process. agentgateway reaches
these endpoints as ordinary remote servers.

Limits of sharing one process: server-to-client requests (sampling,
elicitation, roots) are refused, and server notifications are dropped.
A server that needs them can opt out with "isolated": true.
"""

from __future__ import annotations

import collections
import json
import os
import queue
import subprocess
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

PROTOCOL = "2025-06-18"
INIT_TIMEOUT = 300  # first start may download the server
REQUEST_TIMEOUT = 300
BACKOFF = [2, 5, 10, 30, 60]
MAX_BODY = 4 * 1024 * 1024


class StdioBridge:
    """One local MCP server process and its local HTTP endpoint."""

    def __init__(self, name: str, spec: dict[str, Any], log: Callable[[str], None], cwd: str | None = None):
        self.name = name
        self.spec = spec
        self.log = log
        self.cwd = cwd
        self.lock = threading.RLock()
        self.process: subprocess.Popen | None = None
        self.pending: dict[int, queue.Queue] = {}
        self.counter = 0
        self.init_result: dict[str, Any] | None = None
        self.state = "starting"  # starting | ready | error | stopped
        self.error = ""
        self.stderr: collections.deque = collections.deque(maxlen=60)
        self.failures = 0
        self.stopped = False
        self.ready = threading.Event()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        threading.Thread(target=self._run, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    # ------------------------------------------------------------------ process

    def _run(self) -> None:
        """Start the process, restart it with a backoff while not stopped."""
        while not self.stopped:
            started = time.monotonic()
            self._start_once()
            process = self.process
            if process is not None:
                code = process.wait()
            else:
                code = None
            with self.lock:
                self.ready.clear()
                self.init_result = None
                for waiter in self.pending.values():
                    waiter.put(None)
                self.pending.clear()
                if self.stopped:
                    self.state = "stopped"
                    return
                if time.monotonic() - started > 120:
                    self.failures = 0
                self.failures += 1
                delay = BACKOFF[min(self.failures - 1, len(BACKOFF) - 1)]
                if code is not None and not self.error:
                    self.error = f"exited with code {code}"
                self.state = "error"
            self.log(f"[{self.name}] {self.error}, restarting in {delay}s")
            time.sleep(delay)

    def _start_once(self) -> None:
        env = dict(os.environ)
        env.update({k: str(v) for k, v in (self.spec.get("env") or {}).items()})
        with self.lock:
            self.state, self.error = "starting", ""
            try:
                self.process = subprocess.Popen(
                    [self.spec["command"], *(self.spec.get("args") or [])],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                    cwd=self.cwd,
                    text=True,
                    bufsize=1,
                )
            except OSError as err:
                self.process = None
                self.error = f"cannot start '{self.spec['command']}': {err.strerror or err}"
                return
        process = self.process
        threading.Thread(target=self._read_stdout, args=(process,), daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(process,), daemon=True).start()
        try:
            result = self._call(
                "initialize",
                {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "mcp-gateway", "version": "1"}},
                INIT_TIMEOUT,
            )
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except RuntimeError as err:
            self.error = f"initialize failed: {err}"
            self._kill(process)
            return
        with self.lock:
            self.init_result = result
            self.state = "ready"
        self.ready.set()
        info = result.get("serverInfo") or {}
        self.log(f"[{self.name}] ready ({info.get('name', '?')} {info.get('version', '')})".rstrip())

    def _read_stdout(self, process: subprocess.Popen) -> None:
        for line in process.stdout:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "method" in message and "id" in message:
                # Server-to-client request: nobody can answer it here.
                self._send({"jsonrpc": "2.0", "id": message["id"],
                            "error": {"code": -32601, "message": "not supported through MCP Gateway"}})
            elif "id" in message:
                with self.lock:
                    waiter = self.pending.pop(message["id"], None)
                if waiter:
                    waiter.put(message)
        # The process closed its output (exited): release every waiting request.
        with self.lock:
            for waiter in self.pending.values():
                waiter.put(None)
            self.pending.clear()

    def _read_stderr(self, process: subprocess.Popen) -> None:
        for line in process.stderr:
            line = line.rstrip()
            self.stderr.append(line)
            self.log(f"[{self.name}] {line}")

    def _send(self, payload: dict[str, Any]) -> None:
        process = self.process
        if process is None or process.poll() is not None:
            raise RuntimeError("the server is not running")
        try:
            with self.lock:
                process.stdin.write(json.dumps(payload) + "\n")
                process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as err:
            raise RuntimeError("the server closed its input") from err

    def _call(self, method: str, params: Any, timeout: float, original: dict | None = None) -> dict[str, Any]:
        """Send a request and return the raw response message (or the result for initialize)."""
        with self.lock:
            self.counter += 1
            ident = self.counter
            waiter: queue.Queue = queue.Queue()
            self.pending[ident] = waiter
        payload = dict(original) if original else {"jsonrpc": "2.0", "method": method}
        payload["id"] = ident
        if params is not None:
            payload["params"] = params
        try:
            self._send(payload)
            message = waiter.get(timeout=timeout)
        except queue.Empty as err:
            raise RuntimeError(f"no answer to {method} within {int(timeout)}s") from err
        finally:
            with self.lock:
                self.pending.pop(ident, None)
        if message is None:
            raise RuntimeError(f"the server stopped while answering {method}")
        if original is not None:
            return message
        if "error" in message:
            raise RuntimeError(message["error"].get("message", str(message["error"])))
        return message.get("result") or {}

    def _kill(self, process: subprocess.Popen) -> None:
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.terminate()
            process.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            process.kill()

    def stop(self) -> None:
        self.stopped = True
        process = self.process
        if process and process.poll() is None:
            self._kill(process)
        self.server.shutdown()
        self.server.server_close()

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "error": self.error, "stderr": list(self.stderr)[-15:]}

    # ------------------------------------------------------------------ HTTP

    def handle(self, message: Any) -> tuple[int, Any]:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return HTTPStatus.BAD_REQUEST, {"jsonrpc": "2.0", "id": None,
                                            "error": {"code": -32600, "message": "invalid request"}}
        method = message.get("method")
        if "id" not in message:
            # Notifications: the process was initialized once already.
            if method and method != "notifications/initialized":
                try:
                    self._send(message)
                except RuntimeError:
                    pass
            return HTTPStatus.ACCEPTED, None
        ident = message["id"]

        def error(code, text):
            return HTTPStatus.OK, {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": text}}

        # A server still starting (first download) gets a moment; a failed one
        # answers at once so the gateway can skip it.
        if not self.ready.wait(timeout=60 if self.state == "starting" else 0):
            return error(-32000, f"local server '{self.name}' is not ready: {self.error or self.state}")
        if method == "initialize":
            return HTTPStatus.OK, {"jsonrpc": "2.0", "id": ident, "result": self.init_result}
        if method == "ping":
            return HTTPStatus.OK, {"jsonrpc": "2.0", "id": ident, "result": {}}
        try:
            answer = self._call(method, message.get("params"), REQUEST_TIMEOUT, original=message)
        except RuntimeError as err:
            return error(-32000, str(err))
        answer["id"] = ident
        return HTTPStatus.OK, answer

    def _handler(self):
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _reply(self, status, payload=None):
                body = json.dumps(payload).encode() if payload is not None else b""
                self.send_response(status)
                if payload is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    return self._reply(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                try:
                    message = json.loads(self.rfile.read(length) or b"null")
                except (UnicodeDecodeError, json.JSONDecodeError):
                    return self._reply(HTTPStatus.BAD_REQUEST, {"jsonrpc": "2.0", "id": None,
                                                                "error": {"code": -32700, "message": "parse error"}})
                if isinstance(message, list):
                    answers = [a for a in (bridge.handle(m)[1] for m in message) if a is not None]
                    return self._reply(HTTPStatus.OK, answers) if answers else self._reply(HTTPStatus.ACCEPTED)
                status, payload = bridge.handle(message)
                self._reply(status, payload)

            def do_GET(self):
                # No server-initiated stream: notifications are not relayed.
                self._reply(HTTPStatus.METHOD_NOT_ALLOWED)

            def do_DELETE(self):
                self._reply(HTTPStatus.OK)

        return Handler


class StdioHub:
    """The set of shared local servers, kept in line with the servers file."""

    def __init__(self, log: Callable[[str], None], cwd: str | None = None):
        self.log = log
        self.cwd = cwd
        self.bridges: dict[str, StdioBridge] = {}
        self.lock = threading.Lock()

    @staticmethod
    def shared(spec: Any) -> bool:
        return isinstance(spec, dict) and "command" in spec and not spec.get("disabled") and not spec.get("isolated")

    @staticmethod
    def _key(spec: dict[str, Any]) -> str:
        """What requires a restart when it changes (tool filters do not)."""
        return json.dumps({k: spec.get(k) for k in ("command", "args", "env")}, sort_keys=True)

    def sync(self, servers: dict[str, Any]) -> dict[str, str]:
        """Start, keep or stop bridges; return {server name: local URL}."""
        wanted = {name: spec for name, spec in servers.items() if self.shared(spec)}
        with self.lock:
            for name in list(self.bridges):
                bridge = self.bridges[name]
                if name not in wanted or self._key(bridge.spec) != self._key(wanted[name]):
                    bridge.stop()
                    del self.bridges[name]
                    self.log(f"[{name}] local server stopped")
            for name, spec in wanted.items():
                if name not in self.bridges:
                    self.log(f"[{name}] starting local server: {spec['command']} {' '.join(spec.get('args') or [])}")
                    self.bridges[name] = StdioBridge(name, spec, self.log, self.cwd)
                else:
                    self.bridges[name].spec = spec
            return {name: bridge.url for name, bridge in self.bridges.items()}

    def wait_ready(self, timeout: float) -> None:
        """Wait until every bridge is ready or failed, at most timeout seconds."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if all(b.state in ("ready", "error") for b in list(self.bridges.values())):
                return
            time.sleep(0.1)

    def status(self) -> dict[str, Any]:
        return {name: bridge.status() for name, bridge in self.bridges.items()}

    def stop(self) -> None:
        with self.lock:
            for bridge in self.bridges.values():
                bridge.stop()
            self.bridges.clear()
