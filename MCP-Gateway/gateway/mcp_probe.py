"""Minimal MCP client used to test a server and list its tools.

Supports the three transports of the gateway: stdio, Streamable HTTP and the
legacy SSE transport. Standard library only.
"""

from __future__ import annotations

import collections
import json
import os
import queue
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

PROTOCOL = "2025-06-18"
MODERN_PROTOCOL = "2026-07-28"
CLIENT_INFO = {"name": "mcp-gateway-probe", "version": "1"}
MAX_PAGES = 20


class ProbeError(Exception):
    pass


def _initialize_params() -> dict[str, Any]:
    return {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": CLIENT_INFO}


def _result(message: dict[str, Any], method: str) -> dict[str, Any]:
    if "error" in message:
        error = message["error"]
        raise ProbeError(f"{method}: {error.get('message', error)}")
    return message.get("result") or {}


def _list_tools(request) -> list[dict[str, Any]]:
    """Name, description and MCP annotations of every tool, all pages read.

    The annotations (readOnlyHint, destructiveHint) are kept: they are the
    most reliable way to tell a read tool from a write tool.
    """
    tools, cursor = [], None
    for _ in range(MAX_PAGES):
        params = {"cursor": cursor} if cursor else {}
        result = request("tools/list", params)
        for tool in result.get("tools", []):
            item = {"name": tool.get("name", ""), "description": (tool.get("description") or "").strip()}
            if isinstance(tool.get("annotations"), dict):
                item["annotations"] = tool["annotations"]
            tools.append(item)
        cursor = result.get("nextCursor")
        if not cursor:
            break
    return tools


# --------------------------------------------------------------------------- stdio


def _probe_stdio(spec: dict[str, Any], timeout: float, cwd: str | None) -> dict[str, Any]:
    env = dict(os.environ)
    env.update({k: str(v) for k, v in (spec.get("env") or {}).items()})
    try:
        process = subprocess.Popen(
            [spec["command"], *(spec.get("args") or [])],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=cwd,
            text=True,
            bufsize=1,
        )
    except OSError as err:
        raise ProbeError(f"cannot start '{spec['command']}': {err.strerror or err}") from err

    messages: queue.Queue = queue.Queue()
    stderr_tail: collections.deque = collections.deque(maxlen=40)

    def read_stdout():
        for line in process.stdout:
            line = line.strip()
            if line.startswith("{"):
                try:
                    messages.put(json.loads(line))
                except json.JSONDecodeError:
                    pass
        messages.put(None)

    def read_stderr():
        for line in process.stderr:
            stderr_tail.append(line.rstrip())

    threading.Thread(target=read_stdout, daemon=True).start()
    threading.Thread(target=read_stderr, daemon=True).start()
    deadline = time.monotonic() + timeout
    counter = [0]

    def send(payload):
        try:
            process.stdin.write(json.dumps(payload) + "\n")
            process.stdin.flush()
        except (BrokenPipeError, OSError) as err:
            raise ProbeError("the server closed its input") from err

    def request(method, params):
        counter[0] += 1
        ident = counter[0]
        send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProbeError(f"no answer to {method} within {int(timeout)}s")
            try:
                message = messages.get(timeout=remaining)
            except queue.Empty:
                continue
            if message is None:
                raise ProbeError(f"the server exited (code {process.poll()}) before answering {method}")
            if message.get("id") == ident and "method" not in message:
                return _result(message, method)

    try:
        init = request("initialize", _initialize_params())
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = _list_tools(request)
        return {"serverInfo": init.get("serverInfo", {}), "tools": tools, "stderr": list(stderr_tail)}
    except ProbeError as err:
        time.sleep(0.2)
        err.stderr = list(stderr_tail)  # type: ignore[attr-defined]
        raise
    finally:
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()


# --------------------------------------------------------------------------- HTTP


def _ssl_context(spec: dict[str, Any]):
    if spec.get("insecureTls") is True:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    return None


def _sse_events(lines):
    """Yield (event, data) pairs from an iterable of text lines."""
    event, data = "message", []
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = "message", []
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        yield event, "\n".join(data)


def _probe_http(spec: dict[str, Any], timeout: float) -> dict[str, Any]:
    url = spec["url"]
    context = _ssl_context(spec)
    headers = {str(k): str(v) for k, v in (spec.get("headers") or {}).items()}
    session: dict[str, str] = {}
    counter = [0]

    def post(payload, expect_reply=True):
        request_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL,
            **headers,
        }
        if "id" in session:
            request_headers["Mcp-Session-Id"] = session["id"]
        req = urllib.request.Request(url, json.dumps(payload).encode(), request_headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
                if response.headers.get("Mcp-Session-Id"):
                    session["id"] = response.headers["Mcp-Session-Id"]
                if not expect_reply:
                    return None
                content_type = response.headers.get("Content-Type", "")
                if "text/event-stream" in content_type:
                    lines = (line.decode("utf-8", "replace") for line in response)
                    for _, data in _sse_events(lines):
                        try:
                            message = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if message.get("id") == payload.get("id") and "method" not in message:
                            return message
                    raise ProbeError("the stream ended without an answer")
                return json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8", "replace")[:300]
            hint = " (check the URL)" if err.code in (404, 405) else ""
            if err.code in (401, 403):
                hint = " (authentication refused, check the headers)"
            raise ProbeError(f"HTTP {err.code}{hint}: {body}") from err
        except urllib.error.URLError as err:
            raise ProbeError(f"cannot reach {url}: {err.reason}") from err
        except (TimeoutError, OSError) as err:
            raise ProbeError(f"cannot reach {url}: {err}") from err

    def request(method, params):
        counter[0] += 1
        return _result(post({"jsonrpc": "2.0", "id": counter[0], "method": method, "params": params}), method)

    init = request("initialize", _initialize_params())
    post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_reply=False)
    tools = _list_tools(request)
    if "id" in session:
        try:
            req = urllib.request.Request(url, headers={**headers, "Mcp-Session-Id": session["id"]}, method="DELETE")
            urllib.request.urlopen(req, timeout=5, context=context).close()
        except (urllib.error.URLError, OSError):
            pass
    return {"serverInfo": init.get("serverInfo", {}), "tools": tools, "stderr": []}


def list_tools_modern(spec: dict[str, Any], timeout: float = 60) -> dict[str, Any]:
    """List the tools of a Streamable HTTP endpoint with stateless 2026-07-28
    requests, the way claude.ai does: no initialize, no session, the protocol
    envelope in each request. Shows what such a client really gets, which can
    differ from what the handshake era gets."""
    url = spec["url"]
    context = _ssl_context(spec)
    headers = {str(k): str(v) for k, v in (spec.get("headers") or {}).items()}
    meta = {
        "io.modelcontextprotocol/protocolVersion": MODERN_PROTOCOL,
        "io.modelcontextprotocol/clientInfo": CLIENT_INFO,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    counter = [0]

    def request(method, params):
        counter[0] += 1
        payload = {"jsonrpc": "2.0", "id": counter[0], "method": method, "params": {**params, "_meta": meta}}
        request_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MODERN_PROTOCOL,
            "Mcp-Method": method,
            **headers,
        }
        req = urllib.request.Request(url, json.dumps(payload).encode(), request_headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
                if "text/event-stream" in response.headers.get("Content-Type", ""):
                    lines = (line.decode("utf-8", "replace") for line in response)
                    for _, data in _sse_events(lines):
                        try:
                            message = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if message.get("id") == payload["id"] and "method" not in message:
                            return _result(message, method)
                    raise ProbeError("the stream ended without an answer")
                return _result(json.loads(response.read().decode("utf-8") or "{}"), method)
        except urllib.error.HTTPError as err:
            raise ProbeError(f"HTTP {err.code}: {err.read().decode('utf-8', 'replace')[:300]}") from err
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise ProbeError(f"cannot reach {url}: {getattr(err, 'reason', err)}") from err

    started = time.monotonic()
    try:
        result = {"ok": True, "error": None, "tools": _list_tools(request)}
    except ProbeError as err:
        result = {"ok": False, "error": str(err), "tools": []}
    result["elapsed"] = round(time.monotonic() - started, 1)
    return result


# --------------------------------------------------------------------------- SSE (legacy)


def _probe_sse(spec: dict[str, Any], timeout: float) -> dict[str, Any]:
    url = spec["url"]
    context = _ssl_context(spec)
    headers = {str(k): str(v) for k, v in (spec.get("headers") or {}).items()}
    req = urllib.request.Request(url, headers={"Accept": "text/event-stream", **headers})
    try:
        stream = urllib.request.urlopen(req, timeout=timeout, context=context)
    except urllib.error.HTTPError as err:
        raise ProbeError(f"HTTP {err.code} on the SSE stream") from err
    except (urllib.error.URLError, OSError) as err:
        raise ProbeError(f"cannot reach {url}: {getattr(err, 'reason', err)}") from err

    events: queue.Queue = queue.Queue()

    def read():
        try:
            lines = (line.decode("utf-8", "replace") for line in stream)
            for event in _sse_events(lines):
                events.put(event)
        except (OSError, ValueError):
            pass
        events.put(None)

    threading.Thread(target=read, daemon=True).start()
    deadline = time.monotonic() + timeout

    def next_event():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProbeError(f"no answer within {int(timeout)}s")
        try:
            event = events.get(timeout=remaining)
        except queue.Empty as err:
            raise ProbeError(f"no answer within {int(timeout)}s") from err
        if event is None:
            raise ProbeError("the SSE stream was closed")
        return event

    try:
        while True:
            name, data = next_event()
            if name == "endpoint":
                endpoint = urllib.parse.urljoin(url, data.strip())
                break
        counter = [0]

        def send(payload):
            post_req = urllib.request.Request(
                endpoint, json.dumps(payload).encode(), {"Content-Type": "application/json", **headers}, method="POST"
            )
            try:
                urllib.request.urlopen(post_req, timeout=timeout, context=context).close()
            except urllib.error.HTTPError as err:
                raise ProbeError(f"HTTP {err.code} when sending a message") from err

        def request(method, params):
            counter[0] += 1
            ident = counter[0]
            send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
            while True:
                _, data = next_event()
                try:
                    message = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if message.get("id") == ident and "method" not in message:
                    return _result(message, method)

        init = request("initialize", _initialize_params())
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = _list_tools(request)
        return {"serverInfo": init.get("serverInfo", {}), "tools": tools, "stderr": []}
    finally:
        stream.close()


# --------------------------------------------------------------------------- entry point


def probe(spec: dict[str, Any], timeout: float = 180, cwd: str | None = None) -> dict[str, Any]:
    """Connect to a server described like an mcp_servers.json entry."""
    started = time.monotonic()
    try:
        if "command" in spec:
            result = _probe_stdio(spec, timeout, cwd)
        elif str(spec.get("type", "http")).lower() == "sse":
            result = _probe_sse(spec, timeout)
        else:
            result = _probe_http(spec, timeout)
        result.update(ok=True, error=None)
    except ProbeError as err:
        result = {"ok": False, "error": str(err), "tools": [], "stderr": getattr(err, "stderr", [])}
    except (KeyError, TypeError, ValueError) as err:
        result = {"ok": False, "error": f"invalid definition: {err}", "tools": [], "stderr": []}
    result["elapsed"] = round(time.monotonic() - started, 1)
    return result
