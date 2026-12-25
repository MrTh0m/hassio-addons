"""State of the gateway published as Home Assistant entities.

Two destinations (`entities_mode`):

* MQTT with Home Assistant discovery: a device with entities that have unique
  ids, availability through the last will. Works with any broker, so also for
  a standalone installation outside Home Assistant (Docker...);
* Home Assistant's REST API through the Supervisor: nothing to set up inside
  Home Assistant, but entities without unique id (no device, no renaming,
  back within a minute after a Home Assistant restart).

`auto` takes MQTT when a broker is set or provided by the Supervisor
(Mosquitto add-on), the REST API otherwise. Standard library only.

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


# --------------------------------------------------------------------------- destinations


class RestSink:
    """Home Assistant REST API (inside Home Assistant, through the Supervisor).

    Entities without unique id: no device, no renaming, gone after a Home
    Assistant restart until the next publication.
    """

    name = "rest"

    def __init__(self, token: str, api_url: str = API_URL):
        self.token = token
        self.api_url = api_url.rstrip("/")
        self.published: set[str] = set()

    def describe(self) -> str:
        return "Home Assistant REST API"

    def _request(self, method: str, entity_id: str, payload: Any = None) -> None:
        body = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            f"{self.api_url}/states/{entity_id}", body,
            {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}, method=method,
        )
        urllib.request.urlopen(req, timeout=10).close()

    def publish(self, states: dict[str, dict[str, Any]]) -> None:
        try:
            for entity_id, payload in states.items():
                self._request("POST", entity_id, payload)
            for entity_id in self.published - set(states):
                try:
                    self._request("DELETE", entity_id)
                except urllib.error.HTTPError:
                    pass
        except (urllib.error.URLError, OSError) as err:
            raise ConnectionError(str(getattr(err, "reason", err))) from err
        self.published = set(states)

    def close(self) -> None:
        pass


# Attributes of build_states() that are entity settings, not attributes.
SETTINGS = {"friendly_name": "name", "icon": "icon", "device_class": "device_class",
            "unit_of_measurement": "unit_of_measurement", "state_class": "state_class"}


class MqttSink:
    """MQTT with Home Assistant discovery: one device, entities with unique
    ids, availability through the broker's last will. Works with any broker,
    inside or outside Home Assistant."""

    name = "mqtt"

    def __init__(self, client, discovery_prefix: str = "homeassistant", topic_prefix: str = PREFIX,
                 version: str | None = None):
        self.client = client
        self.discovery_prefix = discovery_prefix.strip("/") or "homeassistant"
        self.node = slug(topic_prefix) or PREFIX
        self.base = self.node
        self.version = version
        self.announced: dict[str, str] = {}  # config topic -> payload sent

    def describe(self) -> str:
        return f"MQTT {self.client.host}:{self.client.port}"

    @property
    def availability(self) -> str:
        return f"{self.base}/availability"

    def _key(self, entity_id: str) -> tuple[str, str]:
        component, object_id = entity_id.split(".", 1)
        key = object_id[len(PREFIX) + 1:] if object_id.startswith(PREFIX + "_") else object_id
        return component, key

    def _config(self, entity_id: str, attributes: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        component, key = self._key(entity_id)
        state_topic = f"{self.base}/{key}/state"
        config: dict[str, Any] = {
            "unique_id": f"{self.node}_{key}",
            "default_entity_id": f"{component}.{self.node}_{key}",
            "state_topic": state_topic,
            "json_attributes_topic": f"{self.base}/{key}/attributes",
            "availability_topic": self.availability,
            "device": {
                "identifiers": [self.node],
                "name": "MCP Gateway" if self.node == PREFIX else f"MCP Gateway {self.node}",
                "manufacturer": "Nidobyte",
                "model": "MCP Gateway",
                "sw_version": self.version,
            },
        }
        for attribute, setting in SETTINGS.items():
            if attributes.get(attribute) is not None:
                config[setting] = attributes[attribute]
        if component == "binary_sensor":
            config.update(payload_on="on", payload_off="off")
        else:
            # "unknown" becomes Home Assistant's unknown state, also for
            # numeric sensors.
            config["value_template"] = "{{ none if value == 'unknown' else value }}"
        topic = f"{self.discovery_prefix}/{component}/{self.node}/{key}/config"
        return topic, config

    def _connect(self) -> None:
        self.client.connect(will_topic=self.availability, will_payload="offline", will_retain=True)
        self.announced.clear()

    def publish(self, states: dict[str, dict[str, Any]]) -> None:
        from mqtt_client import MqttError

        try:
            if not self.client.connected:
                self._connect()
            wanted: dict[str, str] = {}
            for entity_id, payload in states.items():
                attributes = payload.get("attributes") or {}
                topic, config = self._config(entity_id, attributes)
                text = json.dumps(config, sort_keys=True)
                wanted[topic] = text
                if self.announced.get(topic) != text:
                    self.client.publish(topic, text, retain=True)
                _, key = self._key(entity_id)
                extra = {k: v for k, v in attributes.items() if k not in SETTINGS}
                self.client.publish(f"{self.base}/{key}/state", str(payload["state"]), retain=True)
                self.client.publish(f"{self.base}/{key}/attributes", json.dumps(extra), retain=True)
            # Servers removed from the file: an empty config removes the entity.
            for topic in set(self.announced) - set(wanted):
                self.client.publish(topic, "", retain=True)
            self.client.publish(self.availability, "online", retain=True)
            self.announced = wanted
        except MqttError as err:
            self.client.close()
            raise ConnectionError(str(err)) from err

    def keepalive(self) -> None:
        from mqtt_client import MqttError

        if self.client.connected:
            try:
                self.client.ping()
            except MqttError:
                self.client.close()

    def close(self) -> None:
        if self.client.connected:
            try:
                self.client.publish(self.availability, "offline", retain=True)
            except Exception:
                pass
            self.client.close(graceful=True)


# --------------------------------------------------------------------------- configuration


def _setting(options: dict[str, Any], key: str, default: Any = None) -> Any:
    """An add-on option, else the MCPGW_<KEY> environment variable (for a
    standalone installation, in Docker for instance), else the default."""
    value = options.get(key)
    if value in (None, ""):
        value = os.environ.get("MCPGW_" + key.upper())
    return default if value in (None, "") else value


def _flag(value: Any) -> bool:
    return value is True or str(value).lower() in ("1", "true", "yes", "on")


def supervisor_mqtt(token: str, log: Callable[[str], None]) -> dict[str, Any] | None:
    """Broker the Supervisor provides (Mosquitto add-on), with its credentials."""
    url = os.environ.get("MCPGW_SUPERVISOR_URL", "http://supervisor").rstrip("/") + "/services/mqtt"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8") or "{}").get("data") or {}
    except urllib.error.HTTPError:
        return None  # no MQTT service
    except (urllib.error.URLError, OSError, ValueError) as err:
        log(f"cannot ask the Supervisor for the MQTT broker: {err}")
        return None
    return data if data.get("host") else None


def make_sink(options: dict[str, Any], log: Callable[[str], None], version: str | None = None,
              token: str | None = None):
    """The destination chosen by `entities_mode`: auto, mqtt, rest or off.

    auto: MQTT when a broker is configured or provided by the Supervisor,
    else the REST API inside Home Assistant, else nothing.
    """
    from mqtt_client import MqttClient

    token = token if token is not None else os.environ.get("SUPERVISOR_TOKEN", "")
    mode = str(_setting(options, "entities_mode", "auto")).lower()
    if mode == "off":
        return None
    if mode not in ("auto", "mqtt", "rest"):
        log(f"entities_mode '{mode}' is invalid, entities are not published")
        return None

    if mode in ("auto", "mqtt"):
        broker = None
        host = _setting(options, "mqtt_host")
        if host:
            broker = {
                "host": host,
                "port": int(_setting(options, "mqtt_port", 1883)),
                "username": _setting(options, "mqtt_username"),
                "password": _setting(options, "mqtt_password"),
                "ssl": _flag(_setting(options, "mqtt_tls", False)),
            }
        elif token:
            broker = supervisor_mqtt(token, log)
        if broker:
            client = MqttClient(
                broker["host"], int(broker.get("port") or 1883), broker.get("username"), broker.get("password"),
                client_id=f"mcp-gateway-{slug(str(_setting(options, 'mqtt_topic_prefix', PREFIX)))}",
                tls=_flag(broker.get("ssl")), tls_insecure=_flag(_setting(options, "mqtt_tls_insecure", False)),
            )
            return MqttSink(client, str(_setting(options, "mqtt_discovery_prefix", "homeassistant")),
                            str(_setting(options, "mqtt_topic_prefix", PREFIX)), version)
        if mode == "mqtt":
            log("entities_mode is mqtt but no broker is set (mqtt_host) "
                "nor provided by the Supervisor: entities are not published")
            return None
    if token:
        return RestSink(token, os.environ.get("MCPGW_HA_API_URL", API_URL))
    if mode == "rest":
        log("entities_mode is rest but there is no Supervisor token "
            "(only inside Home Assistant): entities are not published")
    return None


# --------------------------------------------------------------------------- publication


class Publisher:
    """Pushes build_states() to a destination every INTERVAL seconds."""

    def __init__(self, collect: Callable[[], dict[str, Any]], log: Callable[[str], None], sink,
                 interval: float = INTERVAL):
        self.collect = collect
        self.log = log
        self.sink = sink
        self.interval = interval
        self.stopped = threading.Event()
        self.failing = False

    @property
    def enabled(self) -> bool:
        return self.sink is not None

    def start(self) -> None:
        if not self.enabled:
            self.log("entities are not published")
            return
        self.log(f"entities published through {self.sink.describe()}")
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self) -> None:
        self.stopped.set()
        if self.sink is not None:
            self.sink.close()

    def _loop(self) -> None:
        # Let agentgateway and the local servers start first.
        if self.stopped.wait(20):
            return
        while not self.stopped.is_set():
            self.publish_once()
            # MQTT: keep the connection alive between publications, so the
            # last will only fires when the add-on is really gone.
            deadline = time.monotonic() + self.interval
            while not self.stopped.is_set() and time.monotonic() < deadline:
                if self.stopped.wait(min(30, max(0.0, deadline - time.monotonic()))):
                    return
                if hasattr(self.sink, "keepalive") and time.monotonic() < deadline:
                    self.sink.keepalive()

    def publish_once(self) -> bool:
        try:
            states = build_states(self.collect())
        except Exception as err:  # never take the add-on down for its entities
            self.log(f"cannot build the entities: {err!r}")
            return False
        try:
            self.sink.publish(states)
        except ConnectionError as err:
            if not self.failing:
                self.log(f"cannot publish the entities ({self.sink.describe()}): {err}")
            self.failing = True
            return False
        if self.failing:
            self.log("entities published again")
        self.failing = False
        return True
