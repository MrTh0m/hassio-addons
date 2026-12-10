# Changelog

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
