# Changelog

## 0.2.1

- The MCP port answers even when no server is enabled or the configuration is
  wrong: HTTP 503 with a message saying what to do, instead of a closed port
  that looks like a network problem.
- The generated API key is no longer written in full in the log, only its last
  4 characters. The whole key stays on the add-on page and in `api_key.txt`.

## 0.2.0

- Management page in the Home Assistant sidebar (Ingress), in English and
  French, light and dark: status, connection details, servers list.
- Add servers from a catalog (Synology NAS, Home Assistant built-in MCP
  server, ha-mcp, Fetch, Time, Filesystem, Memory, GitHub, Everything), from
  a form, or by pasting a `mcpServers` JSON block.
- Test a server before saving it, list its tools and tick the ones to expose.
- Apply changes with one click (restarts the gateway), generate a new API key,
  view the log, edit the raw file with validation.
- Tools exposed per server shown from the running gateway.
- The add-on no longer stops when no server is configured: it waits for one.
- agentgateway is restarted automatically if it exits unexpectedly.
- `/share` (read-write) and `/media` (read-only) mapped for local servers.

## 0.1.0

- First version, based on agentgateway v1.8.1.
- Local (stdio) and remote (Streamable HTTP, SSE) MCP servers, described in a
  `mcp_servers.json` file using the Claude Desktop format.
- API key authentication (`Authorization: Bearer`), with a generated key when
  none is set.
- Per server tool filters (`allowedTools`, `deniedTools`), headers for remote
  servers, self-signed certificate support.
- `npx` (Node.js 24), `uvx` and `git` available for local servers, with a
  persistent cache.
