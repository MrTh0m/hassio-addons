"""Environment of the processes the add-on starts (MCP servers, agentgateway).

The add-on process holds secrets of its own, above all SUPERVISOR_TOKEN, which
opens the Home Assistant API. An MCP server is third-party code (an npm or
PyPI package, a bundle): it gets only what it needs to run, plus the
variables set in its own entry, never the whole environment of the add-on.

Standard library only.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

# Variables a server may need to run: paths, locale, time zone, caches of
# uv and npm, certificates and proxies.
PASSED = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "TZ",
    "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_MESSAGES",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    "UV_CACHE_DIR", "UV_TOOL_DIR", "UV_PYTHON_INSTALL_DIR",
    "npm_config_cache", "npm_config_update_notifier",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
}


def child_env(extra: Mapping[str, Any] | None = None, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment of a child process: the passed variables of the add-on,
    then the variables of its entry (which may set any name, a token of its
    own included)."""
    source = os.environ if base is None else base
    env = {k: v for k, v in source.items() if k in PASSED}
    env.update({str(k): str(v) for k, v in (extra or {}).items()})
    return env
