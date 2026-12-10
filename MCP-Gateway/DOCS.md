# MCP Gateway

MCP Gateway gives your AI assistant (Claude, ChatGPT, Cursor, or any MCP
client) **one MCP endpoint** in front of several MCP servers:

- **local servers**, started inside the add-on from a command (`npx`, `uvx`,
  ...), the way Claude Desktop runs them;
- **remote servers** reached over your network in Streamable HTTP or SSE
  (another add-on, a NAS, a container, a second Home Assistant...).

The client sees a single server whose tools are named `<server>_<tool>`. The
gateway checks an API key on every request, so the servers behind it never
have to be exposed themselves.

It is built on [agentgateway](https://agentgateway.dev), an open source MCP
proxy from the Linux Foundation.

```
MCP client ── HTTPS + API key ──► reverse proxy ──► MCP Gateway :8780/mcp
                                                     ├─ local server (stdio)
                                                     ├─ http://192.168.1.10:8765/mcp
                                                     └─ http://another-addon:9583/mcp
```

## Quick start

1. Install and start the add-on once. It stops right away and creates
   `mcp_servers.json` (with disabled examples) in its config folder:
   `/addon_configs/<repository>_mcp_gateway/`. Open it with the File editor or
   Studio Code Server add-on, or over Samba (`addon_configs` share).
2. Describe your servers in that file (see below), then start the add-on again.
3. Read the API key: it is printed in the log on first start and saved in
   `api_key.txt` in the same folder. You can also set your own keys in the
   add-on options.
4. Point your MCP client at `http://<home-assistant>:8780/mcp` with the header
   `Authorization: Bearer <key>`.

## Servers file

The format is the `mcpServers` object used by Claude Desktop and most MCP
server READMEs, so you can usually paste their examples as they are.

```json
{
  "mcpServers": {
    "synology": {
      "command": "uvx",
      "args": ["mcp-server-synology"],
      "env": {
        "SYNOLOGY_URL": "https://192.168.1.10:5001",
        "SYNOLOGY_USERNAME": "mcp",
        "SYNOLOGY_PASSWORD": "secret"
      },
      "deniedTools": ["*delete*", "synology_container_*"]
    },
    "home": {
      "url": "http://192.168.1.20:9583/private_abc123",
      "type": "http"
    },
    "notes": {
      "url": "https://notes.example.com/mcp",
      "headers": { "Authorization": "Bearer another-token" },
      "allowedTools": ["search_*", "read_note"]
    }
  }
}
```

| Field | Applies to | Meaning |
|---|---|---|
| `command`, `args`, `env` | local | Program started by the gateway, talking MCP over stdio. |
| `url` | remote | Server address, starting with `http://` or `https://`. |
| `type` | remote | `http` (Streamable HTTP, default) or `sse`. |
| `headers` | remote | Headers sent to that server, for example its own token. |
| `insecureTls` | remote | `true` accepts a self-signed certificate. |
| `allowedTools` | both | Only these tools are exposed. `*` and `?` wildcards. |
| `deniedTools` | both | These tools are hidden and refused. Applied after `allowedTools`. |
| `disabled` | both | `true` keeps the entry without starting it. |

Notes:

- **Server names** use letters, digits and `-` only. `_` is reserved: it joins
  the server name and the tool name.
- **Tool filters** use the tool names of the server itself, without prefix.
  Hidden tools are also refused if a client calls them anyway. Use them: a
  client works better with a few dozen tools than with a few hundred.
- **Local servers**: `npx` (Node.js 24), `uvx` (Python) and `git` are available
  in the add-on. Packages are cached in `/data`, so only the first start
  downloads them. The add-on cannot run servers that need Docker.
- The file is read at startup: **restart the add-on** after a change.

## Options

| Option | Default | Description |
|---|---|---|
| `servers_file` | `mcp_servers.json` | Servers file name in the add-on config folder. |
| `api_keys` | empty | Accepted keys (16 characters minimum). Empty: generated key, see `api_key.txt`. |
| `allow_unauthenticated` | `false` | Disables authentication. Only on a trusted network, or behind a proxy that authenticates. |
| `prefix_mode` | `always` | `conditional` prefixes a tool only when two servers share its name. |
| `failure_mode` | `fail_open` | `fail_open`: a server that is down is skipped. `fail_closed`: every request fails. |
| `sse_keep_alive_seconds` | `30` | Keep-alive on long streams, so a reverse proxy keeps them open. `0` disables. |
| `log_level` | `info` | `trace`, `debug`, `info`, `warn` or `error`. |

To replace the generated key, delete `api_key.txt` **and** set new keys in
`api_keys`, or remove the add-on data by reinstalling it.

## Using it from Claude (claude.ai, desktop and mobile apps)

Claude connects to custom connectors from Anthropic's cloud, so the gateway
must be reachable from the Internet over HTTPS.

1. Publish port 8780 through your reverse proxy (NGINX Proxy Manager,
   Cloudflare Tunnel, Traefik...) under a name such as
   `https://mcp.example.com`. See the NGINX example below.
2. In Claude: **Settings > Connectors > Add custom connector**, URL
   `https://mcp.example.com/mcp`.
3. In **Request headers**, add `Authorization` with the value `Bearer <key>`.

Other clients:

- **Claude Code**: `claude mcp add --transport http gateway https://mcp.example.com/mcp --header "Authorization: Bearer <key>"`
- **Clients without header support**: they can still use the gateway through
  [mcp-remote](https://www.npmjs.com/package/mcp-remote):
  `npx mcp-remote https://mcp.example.com/mcp --header "Authorization:Bearer <key>"`

### NGINX example

Streams must not be buffered and must be allowed to stay open:

```nginx
server {
    listen 443 ssl;
    server_name mcp.example.com;
    # ssl_certificate ...;

    location / {
        proxy_pass http://192.168.1.20:8780;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 1h;
        proxy_send_timeout 1h;
    }
}
```

## Security

- Every request must carry a valid API key, unless you enable
  `allow_unauthenticated`. The key opens **every tool of every server**:
  keep it secret, give the servers behind it the least rights they need (a
  read-only account, for example) and hide destructive tools with
  `deniedTools`.
- Always publish the gateway over HTTPS: the key travels in a header.
- The gateway has no access to the Home Assistant or Supervisor APIs. The
  servers you run inside it only get the variables you give them in `env`.
- `mcp_servers.json` usually holds passwords: it is stored in the add-on
  config folder, which is included in Home Assistant backups.

## Troubleshooting

- **The add-on stops at startup**: the log starts with `configuration error`
  and says what to fix in the servers file or the options.
- **A server is missing from the tool list**: with `fail_open`, a server that
  fails to start or to answer is skipped. Its error is in the log. Set
  `log_level` to `debug` for details.
- **A local server is slow on first start**: `npx`/`uvx` are downloading it.
  Later starts use the cache.
- **The client gets 401**: the `Authorization` header is missing, or it does
  not start with `Bearer ` followed by one of the keys.
