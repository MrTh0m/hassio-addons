# MCP Gateway (Home Assistant add-on)

One authenticated MCP endpoint for Claude, ChatGPT or any MCP client, in front
of MCP servers run inside the add-on (stdio, via `npx`/`uvx`) or reached over
the network (Streamable HTTP or SSE). Built on
[agentgateway](https://agentgateway.dev).

- Web page in the sidebar, with a catalog of MCP servers from repositories in the MCP Registry
  format (bundles `.mcpb`, pypi and npm packages, remote servers), from the repository of a single
  server, or from the official MCP Registry, installed in one click and kept up to date
- Same `mcpServers` format as Claude Desktop
- One API key per client, Full or Read-only, with its last activity
- Tools classified as read or write; read-only servers, and a `/readonly/mcp`
  endpoint that only exposes reads
- Tools of every server merged as `<server>_<tool>`, with allow/deny filters
- A server that is down does not take the others with it

Architectures: `amd64`, `aarch64`. See [DOCS.md](DOCS.md) for setup, and [REPOSITORIES.md](REPOSITORIES.md) to publish servers for it.
