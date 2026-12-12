#!/usr/bin/env python3
"""Read-only MCP server (stdio) for Freebox servers running Freebox OS.

Uses the official Freebox OS API. The application is paired once: the server
asks for an authorization, which is accepted on the screen of the Freebox,
and keeps the application token in the add-on data. The Freebox password is
never used.

It only reads. Requests are GET, apart from the authorization and session
requests and the history (RRD) query, which the API defines as POST even
though it changes nothing. There is no tool that calls an arbitrary path.

Standard library only, like the rest of the add-on.

Environment:
  FREEBOX_URL          Address of the Freebox (default http://mafreebox.freebox.fr)
  FREEBOX_VERIFY_SSL   "true" to check the certificate with https
  FREEBOX_TOKEN_FILE   Where the application token is kept
                       (default /data/freebox_token.json)
  FREEBOX_DEVICE_NAME  Name shown on the Freebox for this application
  FREEBOX_TIMEOUT      HTTP timeout in seconds (default 20)
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

import mcp_stdio
from mcp_stdio import read_only, schema

SERVER_INFO = {"name": "freebox", "version": "1.0.0"}
APP_ID = "fr.mcpgateway.readonly"
APP_NAME = "MCP Gateway (lecture seule)"
APP_VERSION = "1.0.0"
# Session errors after which a new session is opened once.
SESSION_ERRORS = {"auth_required", "invalid_session", "invalid_token", "session_expired"}
POST_PATHS = {"/login/authorize/", "/login/session/", "/rrd/"}
RRD_DBS = ("net", "temp", "dsl", "switch")


class FreeboxError(mcp_stdio.ToolError):
    """An error to report to the assistant as a failed tool call."""


def log(message: str) -> None:
    mcp_stdio.log("freebox", message)


class TokenStore:
    """Application tokens kept on disk, per Freebox (uid), with a file lock.

    The add-on may run the server twice at the same time (the Test button and
    the gateway): the lock makes sure only one authorization is requested.
    """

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
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self, uid: str) -> dict[str, Any]:
        return dict(self.read().get(uid) or {})

    def put(self, uid: str, entry: dict[str, Any] | None) -> None:
        data = self.read()
        if entry is None:
            data.pop(uid, None)
        else:
            data[uid] = entry
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, self.path)


class FreeboxClient:
    def __init__(self, url: str, store: TokenStore, device_name: str = "MCP Gateway",
                 verify_ssl: bool = False, timeout: float = 20.0,
                 opener: Callable[..., Any] | None = None) -> None:
        if not re.match(r"^https?://", url):
            raise FreeboxError("FREEBOX_URL must start with http:// or https://")
        self.base = url.rstrip("/")
        self.store = store
        self.device_name = device_name
        self.timeout = timeout
        self.context = ssl.create_default_context()
        if not verify_ssl:
            self.context.check_hostname = False
            self.context.verify_mode = ssl.CERT_NONE
        self._open = opener or urllib.request.urlopen
        self._lock = threading.Lock()
        self._discovery: dict[str, Any] = {}
        self._session = ""
        self.permissions: dict[str, Any] = {}

    # -------------------------------------------------------------- transport

    def _http(self, method: str, url: str, body: Any = None, session: str = "") -> Any:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if session:
            headers["X-Fbx-App-Auth"] = session
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self._open(request, timeout=self.timeout, context=self.context) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            if not raw:
                raise FreeboxError(f"the Freebox answered HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise FreeboxError(f"cannot reach the Freebox at {self.base}: {reason}") from None
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            raise FreeboxError("the Freebox did not answer JSON") from None

    def discovery(self) -> dict[str, Any]:
        """GET /api_version: model, API version and unique id (no session)."""
        if not self._discovery:
            info = self._http("GET", self.base + "/api_version")
            if not info.get("uid") or not info.get("api_version"):
                raise FreeboxError(f"{self.base} does not look like a Freebox (no /api_version)")
            self._discovery = info
        return self._discovery

    def _api(self, path: str) -> str:
        info = self.discovery()
        major = str(info["api_version"]).lstrip("v").split(".")[0]
        base = "/" + str(info.get("api_base_url") or "/api/").strip("/") + "/"
        return f"{self.base}{base}v{major}{path}"

    def _raw(self, method: str, path: str, body: Any = None, session: str = "") -> Any:
        if method != "GET" and path not in POST_PATHS:
            raise FreeboxError(f"refused: {method} {path} (read-only server)")
        return self._http(method, self._api(path), body, session)

    # ----------------------------------------------------------------- pairing

    def _app(self) -> dict[str, str]:
        return {"app_id": APP_ID, "app_name": APP_NAME, "app_version": APP_VERSION,
                "device_name": self.device_name}

    def request_authorization(self) -> dict[str, Any]:
        """Ask the Freebox for an application token (to accept on its screen)."""
        answer = self._raw("POST", "/login/authorize/", self._app())
        if not answer.get("success"):
            raise FreeboxError(f"authorization request refused: {answer.get('msg') or answer.get('error_code')}")
        result = answer.get("result") or {}
        info = self.discovery()
        entry = {"app_token": result.get("app_token"), "track_id": result.get("track_id"),
                 "status": "pending", "requested": int(time.time()),
                 "model": info.get("box_model_name") or info.get("box_model")}
        self.store.put(info["uid"], entry)
        return entry

    def pairing_step(self) -> str:
        """One step of the pairing, for the watcher: ask when nothing is
        saved (first start, or "Pair again" on the page), follow a pending
        request, and return the status saved for this Freebox."""
        uid = self.discovery()["uid"]
        with self.store.locked():
            entry = self.store.get(uid)
            if not entry:
                entry = self.request_authorization()
            if entry.get("status") == "pending" and entry.get("track_id") is not None:
                answer = self._raw("GET", f"/login/authorize/{int(entry['track_id'])}")
                status = str((answer.get("result") or {}).get("status") or "unknown")
                if status != "pending":
                    entry["status"] = status
                    if status == "granted":
                        entry["granted"] = int(time.time())
                    self.store.put(uid, entry)
            return str(entry.get("status") or "unknown")

    def ensure_authorized(self, request: bool = True) -> dict[str, Any]:
        """Return the granted token entry, or raise a FreeboxError explaining what to do."""
        uid = self.discovery()["uid"]
        with self.store.locked():
            entry = self.store.get(uid)
            if entry.get("status") == "pending" and entry.get("track_id") is not None:
                answer = self._raw("GET", f"/login/authorize/{int(entry['track_id'])}")
                status = str((answer.get("result") or {}).get("status") or "unknown")
                if status != entry["status"]:
                    entry["status"] = status
                    if status == "granted":
                        entry["granted"] = int(time.time())
                    self.store.put(uid, entry)
            status = entry.get("status")
            if status == "granted" and entry.get("app_token"):
                return entry
            if status == "pending":
                raise FreeboxError(
                    f"waiting for the authorization of \"{APP_NAME}\": accept it on the screen of the "
                    "Freebox (Freebox Server), then ask again")
            if not request:
                raise FreeboxError("the application is not authorized on the Freebox yet")
            self.request_authorization()
        hint = {"denied": "it was refused on the Freebox", "timeout": "it was not accepted in time",
                "unknown": "the Freebox forgot it"}.get(str(status), "")
        raise FreeboxError(
            ("A new authorization was requested" + (f" ({hint})" if hint else "") + ": accept "
             f"\"{APP_NAME}\" on the screen of the Freebox (Freebox Server), then ask again"))

    def _open_session(self) -> str:
        entry = self.ensure_authorized()
        login = self._raw("GET", "/login/")
        challenge = str((login.get("result") or {}).get("challenge") or "")
        password = hmac.new(str(entry["app_token"]).encode(), challenge.encode(), hashlib.sha1).hexdigest()
        answer = self._raw("POST", "/login/session/", {"app_id": APP_ID, "password": password})
        if not answer.get("success"):
            code = answer.get("error_code")
            if code in ("invalid_token", "pending_token"):
                with self.store.locked():
                    self.store.put(self.discovery()["uid"], None)
                raise FreeboxError("the Freebox no longer knows this application (revoked?): ask again to pair it")
            raise FreeboxError(f"cannot open a session: {answer.get('msg') or code}")
        result = answer.get("result") or {}
        self._session = str(result.get("session_token") or "")
        self.permissions = result.get("permissions") or {}
        return self._session

    def call(self, method: str, path: str, body: Any = None) -> Any:
        """API call with a session, reopened once when it expired."""
        for attempt in range(2):
            with self._lock:
                session = self._session if self._session and attempt == 0 else self._open_session()
            answer = self._raw(method, path, body, session)
            if answer.get("success"):
                return answer.get("result")
            code = answer.get("error_code")
            if code in SESSION_ERRORS and attempt == 0:
                self._session = ""
                continue
            if code == "insufficient_rights":
                needed = answer.get("missing_right") or "?"
                raise FreeboxError(f"{path}: the application lacks the '{needed}' right "
                                   "(Freebox OS > Settings > Access management > Applications)")
            raise FreeboxError(f"{path}: {answer.get('msg') or code}")
        raise FreeboxError(f"{path}: session refused")

    def get(self, path: str) -> Any:
        return self.call("GET", path)


# ---------------------------------------------------------------------- tools

HOURS_ARG = {"type": "integer", "minimum": 1, "maximum": 720, "description": "How far back, default 24"}
TOOLS = read_only([
    {"name": "get_box_info", "title": "Freebox info",
     "description": "Model, firmware, uptime, temperatures, fans, disk, network mode (router or bridge) "
                    "and the rights granted to this application.",
     "inputSchema": schema()},
    {"name": "get_connection", "title": "Internet connection",
     "description": "Internet connection: state, media (fibre, xDSL, 4G backup), public IPv4/IPv6, "
                    "current and maximum rates, traffic counters, and fibre (SFP) or xDSL line details.",
     "inputSchema": schema()},
    {"name": "get_history", "title": "History",
     "description": "History recorded by the Freebox: 'net' (rates up/down), 'temp' (temperatures, fans), "
                    "'dsl' (xDSL line) or 'switch' (switch port rates).",
     "inputSchema": schema({"db": {"type": "string", "enum": list(RRD_DBS), "description": "Default net"},
                            "hours": HOURS_ARG,
                            "points": {"type": "integer", "minimum": 10, "maximum": 500,
                                       "description": "Maximum number of points returned, default 100"}})},
    {"name": "list_lan_hosts", "title": "Network devices",
     "description": "Devices seen on the Freebox network, with name, MAC, IP, vendor and last activity. "
                    "Empty when the Freebox is in bridge mode.",
     "inputSchema": schema({"active_only": {"type": "boolean", "description": "Only devices active now, default true"},
                            "search": {"type": "string", "description": "Filter on name, MAC, IP or vendor"}})},
    {"name": "get_wifi", "title": "Wi-Fi",
     "description": "Wi-Fi state, access points (band, channel, state) and networks (SSID, security). "
                    "Wi-Fi keys are never returned.",
     "inputSchema": schema()},
    {"name": "list_dhcp_leases", "title": "DHCP leases",
     "description": "DHCP configuration, dynamic and static leases of the Freebox (router mode).",
     "inputSchema": schema()},
    {"name": "list_port_forwards", "title": "Port forwarding",
     "description": "Port forwarding rules of the Freebox (router mode).",
     "inputSchema": schema()},
    {"name": "get_switch_status", "title": "Switch ports",
     "description": "Ethernet ports of the Freebox: link, speed, duplex and connected MAC addresses.",
     "inputSchema": schema()},
    {"name": "list_calls", "title": "Call log",
     "description": "Recent calls of the Freebox phone line. Needs the 'calls' right for the application.",
     "inputSchema": schema({"limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "Default 50"}})},
])


def _int(args: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(int(args.get(key) or default), high))
    except (TypeError, ValueError):
        raise FreeboxError(f"'{key}' must be a number") from None


def _thin(rows: list[Any], points: int) -> list[Any]:
    """Keep at most `points` rows, evenly spread, always with the last one."""
    if len(rows) <= points:
        return rows
    step = len(rows) / points
    picked = [rows[int(i * step)] for i in range(points - 1)]
    return picked + [rows[-1]]


def _host(host: dict[str, Any], interface: str) -> dict[str, Any]:
    l3 = host.get("l3connectivities") or []
    return {
        "name": host.get("primary_name"),
        "mac": (host.get("l2ident") or {}).get("id"),
        "ips": [c.get("addr") for c in l3 if c.get("active", True) and c.get("addr")],
        "vendor": host.get("vendor_name"),
        "type": host.get("host_type"),
        "active": host.get("active"),
        "reachable": host.get("reachable"),
        "lastActivity": host.get("last_activity"),
        "interface": interface,
    }


class Tools:
    def __init__(self, client: FreeboxClient) -> None:
        self.client = client

    def call(self, name: str, args: dict[str, Any]) -> Any:
        return getattr(self, "tool_" + name)(args)

    def _optional(self, path: str) -> Any:
        try:
            return self.client.get(path)
        except FreeboxError as exc:
            return {"error": str(exc)}

    def _mode(self) -> str:
        lan = self._optional("/lan/config/")
        return str(lan.get("type") or lan.get("mode") or "") if isinstance(lan, dict) else ""

    def tool_get_box_info(self, args: dict[str, Any]) -> Any:
        info = self.client.discovery()
        system = self.client.get("/system/")
        return {
            "model": info.get("box_model_name") or info.get("box_model") or info.get("device_name"),
            "apiVersion": info.get("api_version"),
            "system": system,
            "networkMode": self._mode(),
            "applicationRights": self.client.permissions,
            "note": ("This application can change settings: remove the 'settings' right in Freebox OS "
                     "(Settings > Access management > Applications) to keep it read-only on the Freebox side too.")
            if self.client.permissions.get("settings") else "",
        }

    def tool_get_connection(self, args: dict[str, Any]) -> Any:
        status = self.client.get("/connection/") or {}
        out: dict[str, Any] = {"status": status, "config": self._optional("/connection/config/")}
        media = str(status.get("media") or "").lower()
        if media == "ftth":
            out["ftth"] = self._optional("/connection/ftth/")
        elif media == "xdsl":
            out["xdsl"] = self._optional("/connection/xdsl/")
        return out

    def tool_get_history(self, args: dict[str, Any]) -> Any:
        db = args.get("db") or "net"
        if db not in RRD_DBS:
            raise FreeboxError(f"'db' must be one of {', '.join(RRD_DBS)}")
        end = int(time.time())
        start = end - _int(args, "hours", 24, 1, 720) * 3600
        result = self.client.call("POST", "/rrd/", {"db": db, "date_start": start, "date_end": end}) or {}
        rows = result.get("data") or []
        return {"db": db, "dateStart": result.get("date_start", start), "dateEnd": result.get("date_end", end),
                "pointsAvailable": len(rows), "data": _thin(rows, _int(args, "points", 100, 10, 500))}

    def tool_list_lan_hosts(self, args: dict[str, Any]) -> Any:
        active_only = args.get("active_only", True) is not False
        needle = str(args.get("search") or "").strip().lower()
        hosts = []
        for iface in self.client.get("/lan/browser/interfaces/") or []:
            name = str(iface.get("name") or "")
            if not name or not iface.get("host_count", 1):
                continue
            for host in self.client.get(f"/lan/browser/{urllib.parse.quote(name, safe='')}/") or []:
                row = _host(host, name)
                if active_only and not row["active"]:
                    continue
                if needle and needle not in json.dumps(row, ensure_ascii=False).lower():
                    continue
                hosts.append(row)
        out: dict[str, Any] = {"hosts": hosts, "count": len(hosts)}
        if self._mode() == "bridge":
            out["note"] = "The Freebox is in bridge mode: devices are seen by the router behind it."
        return out

    def tool_get_wifi(self, args: dict[str, Any]) -> Any:
        aps = self._optional("/wifi/ap/")
        out = {"config": self._optional("/wifi/config/"), "accessPoints": aps, "networks": self._optional("/wifi/bss/")}
        if isinstance(aps, list):
            out["stationsPerAccessPoint"] = {}
            for ap in aps:
                stations = self._optional(f"/wifi/ap/{int(ap.get('id', 0))}/stations/")
                out["stationsPerAccessPoint"][str(ap.get("name") or ap.get("id"))] = (
                    len(stations) if isinstance(stations, list) else stations)
        return out

    def tool_list_dhcp_leases(self, args: dict[str, Any]) -> Any:
        return {"networkMode": self._mode(), "config": self._optional("/dhcp/config/"),
                "dynamic": self._optional("/dhcp/dynamic_lease/"), "static": self._optional("/dhcp/static_lease/")}

    def tool_list_port_forwards(self, args: dict[str, Any]) -> Any:
        return {"networkMode": self._mode(), "rules": self.client.get("/fw/redir/") or []}

    def tool_get_switch_status(self, args: dict[str, Any]) -> Any:
        return self.client.get("/switch/status/") or []

    def tool_list_calls(self, args: dict[str, Any]) -> Any:
        calls = self.client.get("/call/log/") or []
        return calls[:_int(args, "limit", 50, 1, 500)]


INSTRUCTIONS = ("Read-only access to a Freebox (Freebox OS): box state, Internet connection, history, "
                "network devices, Wi-Fi, DHCP, port forwarding, switch ports and call log. The first "
                "call may ask the user to accept the application on the screen of the Freebox.")


def Server(tools: Tools) -> mcp_stdio.Server:  # noqa: N802
    return mcp_stdio.Server(TOOLS, tools.call, SERVER_INFO, INSTRUCTIONS, "freebox")


PAIRING_MESSAGES = {
    "pending": ('ACTION REQUIRED: on the screen of the Freebox Server, accept the application '
                f'"{APP_NAME}". The request expires after a few minutes.'),
    "granted": "paired with {model}: the application is authorized, the tools can read the Freebox",
    "denied": ('the authorization was refused on the Freebox. To ask again: "Pair again" on the server '
               "in the add-on page, or call a tool"),
    "timeout": ('the authorization was not accepted in time. To ask again: "Pair again" on the server '
                "in the add-on page, or call a tool"),
    "unknown": ('the Freebox no longer knows the request. To ask again: "Pair again" on the server '
                "in the add-on page, or call a tool"),
}


def start_pairing(client: FreeboxClient) -> str:
    """One pairing step, with its status logged; returns the status."""
    try:
        return client.pairing_step()
    except FreeboxError as exc:
        log(str(exc))
        return "unreachable"


def watch_pairing(client: FreeboxClient, interval: float = 5.0, stop: threading.Event | None = None) -> None:
    """Follow the pairing while the server runs and log each change, so the
    add-on page and its log always say what to do. When the page forgets
    the token ("Pair again"), a new authorization is requested here."""
    stop = stop or threading.Event()
    last = ""
    while not stop.is_set():
        status = start_pairing(client)
        if status != last and status != "unreachable":
            model = (client._discovery or {}).get("box_model_name") or "the Freebox"
            log(PAIRING_MESSAGES.get(status, f"pairing status: {status}").format(model=model))
        last = status
        stop.wait(interval)


def main() -> int:
    env = os.environ
    try:
        client = FreeboxClient(
            (env.get("FREEBOX_URL") or "http://mafreebox.freebox.fr").strip(),
            TokenStore((env.get("FREEBOX_TOKEN_FILE") or "/data/freebox_token.json").strip()),
            (env.get("FREEBOX_DEVICE_NAME") or "MCP Gateway").strip(),
            env.get("FREEBOX_VERIFY_SSL", "").strip().lower() == "true",
            float(env.get("FREEBOX_TIMEOUT") or 20),
        )
    except (FreeboxError, ValueError) as exc:
        log(str(exc))
        return 2
    threading.Thread(target=watch_pairing, args=(client,), daemon=True).start()
    Server(Tools(client)).serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
