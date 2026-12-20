#!/usr/bin/env python3
"""Build the agentgateway configuration from the add-on options.

Inputs:
  * /data/options.json          add-on options written by the Supervisor
  * /config/<servers_file>      MCP servers, in the usual {"mcpServers": {...}} format
Outputs:
  * /data/agentgateway.yaml     agentgateway configuration (JSON is valid YAML)
  * /data/clients.json          clients and their API keys (see clients.py)

Standard library only, so the image needs no extra Python package.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import clients as clients_mod
import tool_access

GATEWAY_PORT = 8780
# Second MCP endpoint, limited to the tools known to be reads. agentgateway
# refuses /mcp/readonly, a path that overlaps /mcp.
READONLY_PATH = "/readonly/mcp"
LOG_PREFIX = "[MCP Gateway]"

# agentgateway prefixes each tool as "<server>_<tool>" and splits on the first
# underscore to route a call back, so a server name must not contain "_". It
# also requires a Gateway API SectionName: lowercase only, or it refuses to
# start at all.
SERVER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
REMOTE_TYPES = {
    "http": "mcp",
    "streamable-http": "mcp",
    "streamablehttp": "mcp",
    "streamable_http": "mcp",
    "sse": "sse",
}
PREFIX_MODES = {"always": "always", "conditional": "conditional"}
FAILURE_MODES = {"fail_open": "failOpen", "fail_closed": "failClosed"}
LOG_LEVELS = {"trace", "debug", "info", "warn", "error"}

SERVERS_TEMPLATE = {
    "mcpServers": {
        "everything": {
            "disabled": True,
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-everything"],
        },
        "remote-example": {
            "disabled": True,
            "url": "http://192.168.1.10:8765/mcp",
            "headers": {"Authorization": "Bearer change-me"},
            "deniedTools": ["delete_*"],
        },
    }
}


class ConfigError(Exception):
    """Invalid user configuration, reported without a traceback."""


def log(message: str) -> None:
    print(f"{LOG_PREFIX} {message}", file=sys.stderr, flush=True)


def glob_to_regex(patterns: list[str]) -> str:
    """Turn tool name globs (*, ?) into one anchored RE2 alternation."""
    parts = []
    for pattern in patterns:
        out = []
        for char in pattern:
            if char == "*":
                out.append(".*")
            elif char == "?":
                out.append(".")
            else:
                out.append(re.escape(char))
        parts.append("".join(out))
    return "^(" + "|".join(parts) + ")$"


def cel_string(value: str) -> str:
    """Quote a value as a CEL string literal (JSON escaping is valid CEL)."""
    return json.dumps(value)


def _str_list(server: str, field: str, value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"server '{server}': '{field}' must be a list of strings")
    return value


def _str_map(server: str, field: str, value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"server '{server}': '{field}' must be an object")
    out = {}
    for key, val in value.items():
        if not isinstance(val, (str, int, float, bool)):
            raise ConfigError(f"server '{server}': '{field}.{key}' must be a string")
        out[str(key)] = str(val).lower() if isinstance(val, bool) else str(val)
    return out


def build_target(name: str, spec: Any) -> dict[str, Any]:
    if not SERVER_NAME_RE.match(name):
        raise ConfigError(
            f"server name '{name}' is invalid: use lowercase letters, digits and '-' only "
            "(no '_', it separates the server name from the tool name)"
        )
    if not isinstance(spec, dict):
        raise ConfigError(f"server '{name}': definition must be an object")
    if "template" in spec and not (isinstance(spec["template"], str) and spec["template"]):
        raise ConfigError(f"server '{name}': 'template' must be the id of a catalog template")
    bundle = spec.get("bundle")
    if bundle is not None and not (
        isinstance(bundle, dict) and all(isinstance(bundle.get(k), str) and bundle.get(k) for k in ("repo", "name", "version"))
    ):
        raise ConfigError(f"server '{name}': 'bundle' must name the repository, name and version of the bundle")
    if "readOnly" in spec and not isinstance(spec["readOnly"], bool):
        raise ConfigError(f"server '{name}': 'readOnly' must be true or false")
    tools = spec.get("tools")
    if tools is not None and not (
        isinstance(tools, dict) and all(v in (tool_access.READ, tool_access.WRITE) for v in tools.values())
    ):
        raise ConfigError(f"server '{name}': 'tools' must map tool names to \"read\" or \"write\"")

    has_command = "command" in spec
    has_url = "url" in spec
    if has_command == has_url:
        raise ConfigError(f"server '{name}': set either 'command' (local) or 'url' (remote)")

    if has_command:
        command = spec["command"]
        if not isinstance(command, str) or not command.strip():
            raise ConfigError(f"server '{name}': 'command' must be a non-empty string")
        for field in ("headers", "insecureTls"):
            if field in spec:
                raise ConfigError(f"server '{name}': '{field}' only applies to remote servers")
        if "isolated" in spec and not isinstance(spec["isolated"], bool):
            raise ConfigError(f"server '{name}': 'isolated' must be true or false")
        stdio: dict[str, Any] = {"cmd": command}
        args = _str_list(name, "args", spec.get("args"))
        env = _str_map(name, "env", spec.get("env"))
        if args:
            stdio["args"] = args
        if env:
            stdio["env"] = env
        return {"name": name, "stdio": stdio}

    url = spec["url"]
    if not isinstance(url, str) or not re.match(r"^https?://", url):
        raise ConfigError(f"server '{name}': 'url' must start with http:// or https://")
    kind = REMOTE_TYPES.get(str(spec.get("type", "http")).lower())
    if kind is None:
        raise ConfigError(
            f"server '{name}': unknown type '{spec.get('type')}' (use 'http' or 'sse')"
        )
    if "env" in spec or "args" in spec:
        raise ConfigError(f"server '{name}': 'args' and 'env' only apply to local servers")

    target: dict[str, Any] = {"name": name, kind: {"host": url}}
    policies: dict[str, Any] = {}
    headers = _str_map(name, "headers", spec.get("headers"))
    for header in headers:
        if not HEADER_NAME_RE.match(header):
            raise ConfigError(f"server '{name}': invalid header name '{header}'")
    if headers:
        policies["requestHeaderModifier"] = {"set": headers}
    if spec.get("insecureTls") is True:
        policies["backendTLS"] = {"insecure": True}
    if policies:
        target["policies"] = policies
    return target


def filter_rule(name: str, spec: dict[str, Any]) -> str:
    """CEL condition: a tool of this server that its filters let through."""
    allowed = _str_list(name, "allowedTools", spec.get("allowedTools"))
    denied = _str_list(name, "deniedTools", spec.get("deniedTools"))
    if "allowedTools" in spec and not allowed:
        raise ConfigError(f"server '{name}': 'allowedTools' is empty, remove it or list tools")
    rule = f"mcp.tool.target == {cel_string(name)}"
    if allowed:
        rule += f" && mcp.tool.name.matches({cel_string(glob_to_regex(allowed))})"
    if denied:
        rule += f" && !mcp.tool.name.matches({cel_string(glob_to_regex(denied))})"
    return rule


def read_rule(spec: dict[str, Any]) -> str | None:
    """CEL condition: a tool known to be a read, or None when there is none."""
    names = tool_access.read_tools(spec)
    if not names:
        return None
    exact = "^(" + "|".join(re.escape(n) for n in names) + ")$"
    return f"mcp.tool.name.matches({cel_string(exact)})"


def cel_list(values: list[str]) -> str:
    return "[" + ", ".join(cel_string(v) for v in values) + "]"


def build_rule(name: str, spec: dict[str, Any], clients: list[dict[str, Any]] | None = None) -> str | None:
    """CEL rule allowing this server's tools on the main endpoint, or None
    when nothing can be allowed.

    clients: the clients and their access (see clients.py); None when
    authentication is disabled, every request then counts as full access.
    The rule names the clients: readers get the known reads, writers every
    tool. A read-only server has no writers.
    """
    rule = filter_rule(name, spec)
    reads = read_rule(spec)
    read_only = spec.get("readOnly") is True
    if clients is None:
        if read_only:
            return f"{rule} && {reads}" if reads else None
        return rule
    readers = [c["name"] for c in clients if clients_mod.access_of(c, name) in ("read", "full")]
    writers = [] if read_only else [c["name"] for c in clients if clients_mod.access_of(c, name) == "full"]
    parts = []
    if writers:
        parts.append(f"apiKey.client in {cel_list(writers)}")
    readers_only = [r for r in readers if r not in writers]
    if reads and readers_only:
        parts.insert(0, f"({reads} && apiKey.client in {cel_list(readers_only)})")
    if not parts:
        return None
    return f"{rule} && ({' || '.join(parts)})" if len(parts) > 1 else f"{rule} && {parts[0]}"


# Requests that are neither a tool, a prompt nor a resource (initialize,
# lists, notifications): allowed for every client, the lists are filtered by
# the rules of each server.
BASE_RULE = "!has(mcp.tool) && !has(mcp.prompt) && !has(mcp.resource)"


def content_rule(name: str, clients: list[dict[str, Any]] | None = None) -> str | None:
    """CEL rule allowing the prompts and resources of this server to the
    clients with read or full access to it (all requests when authentication
    is disabled), or None when no client has access. They are reads: the
    read-only endpoint lets them through too."""
    target = cel_string(name)
    rule = f"(has(mcp.prompt) && mcp.prompt.target == {target} || has(mcp.resource) && mcp.resource.target == {target})"
    if clients is None:
        return rule
    readers = [c["name"] for c in clients if clients_mod.access_of(c, name) in ("read", "full")]
    return f"{rule} && apiKey.client in {cel_list(readers)}" if readers else None


def readonly_rule(servers: dict[str, Any]) -> str:
    """CEL requirement of the read-only endpoint: no tool, or a known read."""
    parts = []
    for name, spec in servers.items():
        reads = read_rule(spec)
        if reads:
            parts.append(f"({filter_rule(name, spec)} && {reads})")
    return " || ".join(["!has(mcp.tool)", *parts])


def validate_entry(name: str, spec: Any) -> None:
    """Raise ConfigError when a single mcp_servers.json entry is invalid."""
    build_target(name, spec)
    filter_rule(name, spec)


def servers_file_name(options: dict[str, Any]) -> str:
    name = options.get("servers_file") or "mcp_servers.json"
    if "/" in name or name.startswith("."):
        raise ConfigError("servers_file must be a plain file name inside the add-on config folder")
    return name


def ensure_files(config_dir: Path, servers_name: str) -> Path:
    """Write the example file, and an empty servers file on first start."""
    example = config_dir / "mcp_servers.example.json"
    example.write_text(json.dumps(SERVERS_TEMPLATE, indent=2) + "\n", encoding="utf-8")
    servers_path = config_dir / servers_name
    if not servers_path.exists():
        servers_path.write_text(json.dumps({"mcpServers": {}}, indent=2) + "\n", encoding="utf-8")
        log(f"created an empty {servers_name}: add servers from the web page or in that file")
    return servers_path


def load_servers(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        raise ConfigError(f"{path} is not valid JSON: {err}") from err
    if not isinstance(document, dict):
        raise ConfigError(f"{path} must contain a JSON object")
    servers = document.get("mcpServers", document.get("servers"))
    if not isinstance(servers, dict):
        raise ConfigError(f'{path} must contain an object named "mcpServers"')
    return servers


def _clients(api_keys: list[Any]) -> list[dict[str, Any]]:
    """Accept clients ({"name", "key", "profile"}) or plain keys (full)."""
    out = []
    for index, item in enumerate(api_keys, 1):
        if isinstance(item, str):
            item = {"name": "default" if index == 1 else f"key-{index}", "key": item, "profile": "full"}
        profile = item.get("profile") if item.get("profile") in clients_mod.PROFILES else "full"
        client = {"name": str(item["name"]), "key": str(item["key"]), "profile": profile}
        if isinstance(item.get("servers"), dict):
            client["servers"] = dict(item["servers"])
        out.append(client)
    return out


def build_config(
    options: dict[str, Any],
    servers: dict[str, Any],
    api_keys: list[Any],
    local_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    """api_keys: clients ({"name", "key", "profile"}) or plain keys; empty
    when authentication is disabled.
    local_urls: local servers already running behind a shared bridge
    (stdio_hub), reached over HTTP instead of being started per session."""
    clients = _clients(api_keys)
    targets = []
    rules = []
    enabled: dict[str, Any] = {}
    for name, spec in servers.items():
        if isinstance(spec, dict) and spec.get("disabled") is True:
            continue
        target = build_target(name, spec)
        if local_urls and name in local_urls:
            target = {"name": name, "mcp": {"host": local_urls[name]}}
        targets.append(target)
        enabled[name] = spec
        for rule in (build_rule(name, spec, clients or None), content_rule(name, clients or None)):
            if rule:
                rules.append(rule)
    if not targets:
        raise ConfigError("no enabled MCP server, add at least one in the servers file")

    level = str(options.get("log_level", "info")).lower()
    if level not in LOG_LEVELS:
        raise ConfigError(f"log_level '{level}' is invalid")

    policies: dict[str, Any] = {
        # Browser based MCP clients (MCP Inspector) need CORS. Requests still
        # need the API key, so allowing any origin exposes nothing more.
        "cors": {
            "allowOrigins": ["*"],
            "allowHeaders": ["*"],
            "exposeHeaders": ["Mcp-Session-Id"],
        },
    }
    if clients:
        # "optional" is agentgateway's default and lets anonymous requests
        # through: strict is mandatory here. The metadata names the client in
        # the rules (apiKey.profile) and in the access log (apiKey.client).
        policies["apiKey"] = {"mode": "strict", "keys": [
            {"key": c["key"], "metadata": {"client": c["name"], "profile": c["profile"]}} for c in clients]}
    # Everything not matched is denied: tools, prompts and resources of a
    # server only reach the clients with access to it.
    policies["mcpAuthorization"] = {"rules": [BASE_RULE, *rules]}

    mcp: dict[str, Any] = {
        "targets": targets,
        "prefixMode": PREFIX_MODES.get(options.get("prefix_mode", "always"), "always"),
        "failureMode": FAILURE_MODES.get(options.get("failure_mode", "fail_open"), "failOpen"),
        "policies": policies,
    }
    keep_alive = options.get("sse_keep_alive_seconds", 30)
    if isinstance(keep_alive, int) and keep_alive > 0:
        mcp["sseKeepAlive"] = f"{keep_alive}s"
    # Same servers, only their reads. The rules of an endpoint add up with
    # the top-level ones, so a read-only client stays read-only here too.
    mcp["endpoints"] = [{
        "path": READONLY_PATH,
        "targets": targets,
        "policies": {"mcpAuthorization": {"rules": [{"require": readonly_rule(enabled)}]}},
    }]

    config: dict[str, Any] = {
        "config": {
            "logging": {"level": level},
            # Admin UI and stats stay inside the container.
            "adminAddr": "127.0.0.1:15000",
            "statsAddr": "127.0.0.1:15020",
            "readinessAddr": "127.0.0.1:15021",
        },
        "gateways": {"default": {"port": GATEWAY_PORT}},
        "mcp": mcp,
    }
    if clients:
        # Who made each request, for the activity journal of the page: the
        # client of the key, its real IP (first X-Forwarded-For hop behind a
        # reverse proxy), its application (User-Agent) and the host it called
        # (X-Forwarded-Host, else the Host header logged as http.host).
        config["frontendPolicies"] = {"accessLog": {"add": {
            "client": "apiKey.client",
            "profile": "apiKey.profile",
            "ip": '"x-forwarded-for" in request.headers ? request.headers["x-forwarded-for"].split(",")[0].trim()'
                  " : source.address",
            "ua": '"user-agent" in request.headers ? request.headers["user-agent"] : ""',
            # The address the client called, as the reverse proxy saw it.
            "host": '"x-forwarded-host" in request.headers ? request.headers["x-forwarded-host"].split(",")[0].trim() : ""',
        }}}
    return config


def main() -> int:
    data_dir = Path(os.environ.get("MCPGW_DATA_DIR", "/data"))
    config_dir = Path(os.environ.get("MCPGW_CONFIG_DIR", "/config"))
    output = Path(os.environ.get("MCPGW_OUTPUT", data_dir / "agentgateway.yaml"))
    try:
        options_file = data_dir / "options.json"
        options = json.loads(options_file.read_text(encoding="utf-8")) if options_file.exists() else {}

        servers_name = servers_file_name(options)
        servers_path = ensure_files(config_dir, servers_name)
        servers = load_servers(servers_path)
        import clients as clients_mod

        try:
            api_keys = clients_mod.ClientStore(data_dir, config_dir, log).effective(options)
        except clients_mod.ClientError as err:
            raise ConfigError(str(err)) from err
        if not api_keys:
            log("WARNING: authentication is disabled, anyone who reaches the port can use every tool")
        config = build_config(options, servers, api_keys)
    except ConfigError as err:
        log(f"configuration error: {err}")
        return 2

    output.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    os.chmod(output, 0o600)
    names = ", ".join(t["name"] for t in config["mcp"]["targets"])
    log(f"{len(config['mcp']['targets'])} MCP server(s): {names}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
