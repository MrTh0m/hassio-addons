"""Read or write: what each MCP tool does, for read-only exposure.

A tool is "read" or "write", and the source of that answer is:
  * "declared": the server says so with the MCP annotations readOnlyHint /
    destructiveHint (the most reliable),
  * "name": guessed from the verbs in the tool name (get_, list_, create_...):
    a single write verb anywhere in the name makes it a write, so
    "get_and_delete" or "list_then_reboot" are not taken for reads,
  * "manual": set by the user in the add-on page,
  * "unknown": none of the above. Unknown tools count as write: read-only
    exposure lets through only what is known to be a read.

The classification is saved in the servers file ("tools": {name: kind}) and
the gateway rules are built from it, so a tool that appears later is not in
it and stays blocked wherever only reads are allowed.
"""

from __future__ import annotations

import re
from typing import Any

READ, WRITE = "read", "write"

READ_VERBS = {
    "get", "list", "search", "find", "read", "fetch", "query", "show", "describe", "view", "count",
    "check", "status", "info", "inspect", "lookup", "browse", "history", "logs", "log", "ping", "probe", "summary", "overview", "health", "stats", "statistics", "diff",
    "explain", "preview", "validate", "resolve", "convert", "calculate", "compare", "detect",
    "discover", "echo", "current", "time", "whoami", "traces", "usage", "utilization",
    "posture", "smart", "tags", "metrics",
}
# A write verb followed by one of these words reads a state: update_status,
# backup_progress, sync_state...
STATE_WORDS = {"status", "progress", "state", "result", "results", "history"}
WRITE_VERBS = {
    "create", "add", "set", "update", "delete", "remove", "rm", "put", "post", "patch", "write",
    "edit", "move", "rename", "copy", "restart", "reboot", "start", "stop", "pause", "resume",
    "enable", "disable", "install", "uninstall", "upgrade", "download", "upload", "pull", "push",
    "send", "call", "run", "exec", "execute", "trigger", "toggle", "turn", "apply", "import",
    "manage", "kill", "prune", "clean", "build", "block", "unblock", "assign", "approve", "merge",
    "deploy", "reset", "sync", "save", "commit", "revert", "insert", "append", "replace", "modify",
    "change", "configure", "register", "unregister", "submit", "cancel", "close", "open", "lock",
    "unlock", "activate", "deactivate", "fire", "reload", "rotate", "grant", "revoke", "invite",
    "post", "reply", "comment", "archive", "restore", "backup", "format", "mount", "unmount",
}
TOKEN_RE = re.compile(r"[A-Za-z][a-z0-9]*|[0-9]+")


def tokens(name: str) -> list[str]:
    """Split snake_case, kebab-case, dotted and camelCase names into words."""
    out: list[str] = []
    for part in re.split(r"[_\-.\s/]+", name):
        out.extend(t.lower() for t in TOKEN_RE.findall(part))
    return out


def classify(tool: dict[str, Any]) -> tuple[str | None, str]:
    """(kind, source) for one tool as listed by tools/list."""
    annotations = tool.get("annotations") or {}
    if annotations.get("readOnlyHint") is True:
        return READ, "declared"
    if annotations.get("readOnlyHint") is False or annotations.get("destructiveHint") is True:
        return WRITE, "declared"
    words = tokens(str(tool.get("name") or ""))
    found_read = False
    for index, word in enumerate(words):
        if word in WRITE_VERBS:
            following = words[index + 1] if index + 1 < len(words) else ""
            if following not in STATE_WORDS:
                return WRITE, "name"
            found_read = True  # update_status, backup_progress: reads a state
        elif word in READ_VERBS:
            found_read = True
    return (READ, "name") if found_read else (None, "unknown")


def classify_all(tools: list[dict[str, Any]], manual: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Every tool with its kind and source, manual choices applied."""
    manual = manual or {}
    out = []
    for tool in tools:
        name = str(tool.get("name") or "")
        kind, source = classify(tool)
        if manual.get(name) in (READ, WRITE) and source != "declared":
            kind, source = manual[name], "manual"
        out.append({"name": name, "kind": kind or WRITE, "source": source})
    return out


def kinds_map(classified: list[dict[str, Any]]) -> dict[str, str]:
    """The {name: kind} map saved in the servers file."""
    return {t["name"]: t["kind"] for t in classified}


def read_tools(spec: dict[str, Any]) -> list[str]:
    """Names of the tools of a server entry known to be reads."""
    tools = spec.get("tools")
    if not isinstance(tools, dict):
        return []
    return sorted(name for name, kind in tools.items() if kind == READ)
