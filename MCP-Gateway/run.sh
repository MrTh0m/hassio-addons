#!/bin/sh
set -e

# Caches for uvx/npx live in /data so local MCP servers are not downloaded
# again at every start (and survive add-on updates).
export HOME=/data
export XDG_CACHE_HOME=/data/cache
export UV_CACHE_DIR=/data/cache/uv
export UV_TOOL_DIR=/data/cache/uv-tools
export npm_config_cache=/data/cache/npm
export npm_config_update_notifier=false
mkdir -p /data/cache /config

cd /data

# The manager serves the web page (Ingress), owns mcp_servers.json and runs
# agentgateway as a child process.
echo "[MCP Gateway] Endpoint: http://<home-assistant-ip>:<port>/mcp (Streamable HTTP), /sse (SSE)"
exec python3 /opt/mcp-gateway/manager.py
