# MCP Gateway (Home Assistant add-on)

One authenticated MCP endpoint for Claude, ChatGPT or any MCP client, in front
of MCP servers run inside the add-on (stdio, via `npx`/`uvx`) or reached over
the network (Streamable HTTP or SSE). Built on
[agentgateway](https://agentgateway.dev).

- Web page in the sidebar, with a catalog of ready-made servers
- Same `mcpServers` format as Claude Desktop
- API key on every request, generated if you do not set one
- Tools of every server merged as `<server>_<tool>`, with allow/deny filters
- A server that is down does not take the others with it

Architectures: `amd64`, `aarch64`. See [DOCS.md](DOCS.md) for setup.
