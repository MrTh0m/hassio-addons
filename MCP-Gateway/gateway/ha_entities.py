"""State of the add-on published as Home Assistant entities.

Uses Home Assistant's REST API through the Supervisor (`homeassistant_api` in
config.yaml), so it needs neither an MQTT broker nor an integration. Entities
created this way have no unique id: they cannot be renamed from the UI and
disappear when Home Assistant restarts, until the next publication (every
minute). Standard library only.

Entities (all ids start with `mcp_gateway_`):

* sensor.mcp_gateway_status: running, idle, error or stopped;
* binary_sensor.mcp_gateway_problem: on when a server is failing, missing for
  one protocol era, or when agentgateway skipped an upstream recently; the
  reasons are in the `problems` attribute;
* sensor.mcp_gateway_tools: tools a 2026-07-28 client (claude.ai) gets;
* sensor.mcp_gateway_upstream_errors: upstream errors agentgateway skipped
  since the add-on started;
* sensor.mcp_gateway_server_<name>: one per server, ok, starting, error,
  no_tools or disabled.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

API_URL = os.environ.get("MCPGW_HA_API_URL", "http://supervisor/core/api")
INTERVAL = 60
RECENT = 15 * 60  # upstream errors younger than this make a problem
PREFIX = "mcp_gateway"

UPSTREAM_RE = re.compile(r"\bupstream\b.*\b(skipping|failed)\b", re.IGNORECASE)
TARGET_RE = re.compile(r"\btarget=([A-Za-z0-9_-]+)")
MESSAGE_RE = re.compile(r'message: "([^"]+)"')
# Expected refusals, not problems: shared local servers do not relay
# notifications, so they refuse subscriptions/listen by design.
IGNORED = ("is not supported by shared local servers",)


class UpstreamErrors:
    """Upstream errors seen in agentgateway's log."""

    def __init__(self):
        self.lock = threading.Lock()
        self.count = 0
        self.last: dict[str, Any] | None = None
        self.by_target: dict[str, int] = {}

    def feed(self, line: str) -> None:
        lowered = line.lower()
        if not UPSTREAM_RE.search(line) or ("warn" not in lowered and "error" not in lowered):
            return
        if any(text in line for text in IGNORED):
            return
        target = TARGET_RE.search(line)
        message = MESSAGE_RE.search(line)
        with self.lock:
            self.count += 1
            name = target.group(1) if target else None
            if name:
                self.by_target[name] = self.by_target.get(name, 0) + 1
            self.last = {
                "at": time.time(),
                "target": name,
                "message": (message.group(1) if message else line.strip())[:300],
            }

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {"count": self.count, "last": dict(self.last) if self.last else None,
                    "by_target": dict(self.by_target)}


def iso(timestamp: float | None) -> str | None:
    if not timestamp:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(timestamp))


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", name.lower())


def build_states(info: dict[str, Any], now: float | None = None) -> dict[str, dict[str, Any]]:
    """{entity_id: {"state": ..., "attributes": {...}}} from the add-on state.

    info keys: version, gateway (state, message, startedAt), servers (the
    servers file), local (hub status), live (Gateway.live()), upstream
    (UpstreamErrors.snapshot()).
    """
    now = now or time.time()
    gateway = info.get("gateway") or {}
    servers = info.get("servers") or {}
    local = info.get("local") or {}
    live = info.get("live") or {}
    upstream = info.get("upstream") or {"count": 0, "last": None, "by_target": {}}
    running = gateway.get("state") == "running"
    live_ok = running and live.get("ok")
    modern = live.get("servers") or {}
    legacy = live.get("legacyServers") or {}
    mismatch = set(live.get("mismatch") or [])
    problems: list[str] = []
    states: dict[str, dict[str, Any]] = {}

    if gateway.get("state") == "error":
        problems.append(f"gateway: {gateway.get('message') or 'error'}")
    if running and live and not live.get("ok") and live.get("error"):
        problems.append(f"gateway not answering MCP requests: {live['error']}")

    for name, spec in servers.items():
        spec = spec if isinstance(spec, dict) else {}
        kind = "local" if "command" in spec else "remote"
        attributes: dict[str, Any] = {
            "friendly_name": f"MCP Gateway serveur {name}",
            "icon": "mdi:server-network",
            "type": kind,
            "tools": modern.get(name, 0),
            "tools_handshake_clients": legacy.get(name, 0),
        }
        if spec.get("disabled") is True:
            state = "disabled"
        else:
            bridge = local.get(name)
            if bridge:
                attributes["protocol"] = bridge.get("protocol")
                attributes["server_info"] = bridge.get("serverInfo")
            if bridge and bridge.get("state") in ("starting", "error"):
                state = bridge["state"]
                if bridge.get("error"):
                    attributes["error"] = bridge["error"]
            elif not live_ok:
                state = "unknown"
            elif name in mismatch:
                state = "partial"
                attributes["error"] = ("tools visible to handshake clients only"
                                       if legacy.get(name) else "tools visible to 2026-07-28 clients only")
            elif modern.get(name, 0) == 0:
                state = "no_tools"
            else:
                state = "ok"
            if state in ("error", "partial", "no_tools"):
                problems.append(f"{name}: {attributes.get('error') or state.replace('_', ' ')}")
            errors = upstream["by_target"].get(name)
            if errors:
                attributes["upstream_errors"] = errors
        states[f"sensor.{PREFIX}_server_{slug(name)}"] = {"state": state, "attributes": attributes}

    last = upstream.get("last")
    if last and now - last["at"] < RECENT:
        who = f"{last['target']}: " if last.get("target") else ""
        problems.append(f"upstream skipped ({who}{last['message']})")

    states[f"sensor.{PREFIX}_status"] = {
        "state": gateway.get("state") or "unknown",
        "attributes": {
            "friendly_name": "MCP Gateway état",
            "icon": "mdi:hub-outline",
            "version": info.get("version"),
            "message": gateway.get("message") or None,
            "started_at": iso(gateway.get("startedAt")),
            "servers": len(servers),
            "servers_enabled": sum(1 for s in servers.values() if not (isinstance(s, dict) and s.get("disabled") is True)),
        },
    }
    states[f"binary_sensor.{PREFIX}_problem"] = {
        "state": "on" if problems else "off",
        "attributes": {
            "friendly_name": "MCP Gateway problème",
            "device_class": "problem",
            "problems": problems,
        },
    }
    states[f"sensor.{PREFIX}_tools"] = {
        "state": live.get("total", 0) if live_ok else "unknown",
        "attributes": {
            "friendly_name": "MCP Gateway outils exposés",
            "icon": "mdi:tools",
            "unit_of_measurement": "outils",
            "state_class": "measurement",
            "per_server": modern,
            "handshake_clients_total": live.get("legacyTotal"),
            "handshake_clients_per_server": legacy,
        },
    }
    states[f"sensor.{PREFIX}_upstream_errors"] = {
        "state": upstream["count"],
        "attributes": {
            "friendly_name": "MCP Gateway erreurs upstream",
            "icon": "mdi:alert-circle-outline",
            "state_class": "total_increasing",
            "last_error": last["message"] if last else None,
            "last_target": last.get("target") if last else None,
            "last_at": iso(last["at"]) if last else None,
            "per_server": upstream["by_target"],
        },
    }
    return states


class Publisher:
    """Pushes build_states() to Home Assistant every INTERVAL seconds."""

    def __init__(self, collect: Callable[[], dict[str, Any]], log: Callable[[str], None],
                 token: str | None = None, api_url: str = API_URL, interval: float = INTERVAL):
        self.collect = collect
        self.log = log
        self.token = token if token is not None else os.environ.get("SUPERVISOR_TOKEN", "")
        self.api_url = api_url.rstrip("/")
        self.interval = interval
        self.published: set[str] = set()
        self.stopped = threading.Event()
        self.failing = False

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def start(self) -> None:
        if not self.enabled:
            self.log("[MCP Gateway] no Supervisor token: Home Assistant entities are not published")
            return
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self) -> None:
        self.stopped.set()

    def _loop(self) -> None:
        # Let agentgateway and the local servers start first.
        if self.stopped.wait(20):
            return
        while not self.stopped.is_set():
            self.publish_once()
            self.stopped.wait(self.interval)

    def _request(self, method: str, entity_id: str, payload: Any = None) -> None:
        body = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            f"{self.api_url}/states/{entity_id}", body,
            {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}, method=method,
        )
        urllib.request.urlopen(req, timeout=10).close()

    def publish_once(self) -> bool:
        try:
            states = build_states(self.collect())
        except Exception as err:  # never take the add-on down for its entities
            self.log(f"[MCP Gateway] cannot build the Home Assistant entities: {err!r}")
            return False
        try:
            for entity_id, payload in states.items():
                self._request("POST", entity_id, payload)
            for entity_id in self.published - set(states):
                try:
                    self._request("DELETE", entity_id)
                except urllib.error.HTTPError:
                    pass
        except (urllib.error.URLError, OSError) as err:
            if not self.failing:
                self.log(f"[MCP Gateway] cannot update the Home Assistant entities: {getattr(err, 'reason', err)}")
            self.failing = True
            return False
        if self.failing:
            self.log("[MCP Gateway] Home Assistant entities updated again")
        self.failing = False
        self.published = set(states)
        return True
