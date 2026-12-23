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

1. Install and start the add-on, then open **MCP Gateway** in the sidebar
   (or the **Open web UI** button of the add-on).
2. Click **Add a server** and pick one in the catalog (Omada, Freebox,
   Synology, Home Assistant...), fill in its few fields, enter one
   by hand (**Manual**), or paste a configuration copied from a README.
3. Click **Test** to check that the server starts and to see its tools, untick
   the ones you do not want, then **Save** and **Apply**.
4. Copy the endpoint and the `Authorization` header shown in the
   **Connection** card into your MCP client.

## The web page

The page has six tabs: **Servers**, **Clients**, **Activity**,
**Diagnostic**, **Connection** and **Log**. They sit at the bottom of the screen on a phone,
at the top on a tablet or a narrow window, and on the left on a wide screen.
A badge shows the servers with unclassified tools and the calls refused over
24 hours. **Compact view** folds the servers list to one line per server (tap
a server to unfold it); the page remembers the tab and the view.
The servers list can be sorted by configuration order, name, status (issues
first), number of tools or origin; the arrow reverses the order. The page
remembers it, and the configuration file keeps its own order.

Everything is managed from the page in the sidebar. It is served through
Home Assistant (Ingress): only users logged in to Home Assistant can open it,
and it is not published on any port.

- **Status**: running, idle (no enabled server) or error, with the reason.
  Each server shows how many tools the running gateway exposes for it.
- **Connection**: endpoint URL, API key (show, copy, create a new one) and the
  exact header to send.
- **Servers**: enable or disable with the switch, edit, delete. A label
  shows where each server comes from: the catalog entry it was installed
  from, with its version (for example "Home Assistant (ha-mcp) 1.0.0"), or
  "Custom" for a server added by hand or pasted. Changes are
  saved at once but only become active when you click **Apply**, which
  restarts the gateway in a few seconds. A banner reminds you of pending
  changes.
- **Add a server**:
  - **Catalog**: ready-made servers. You only fill in addresses and
    credentials; safe tool filters are set where it matters (for Synology,
    deletions and admin changes are hidden).
  - **Manual**: a form for a local command or a network URL.
  - **Paste JSON**: a `{"mcpServers": {...}}` block as found in most READMEs.
- **Edit a server**, in two tabs:
  - **Server**: name, origin and the connection. A server from the catalog
    shows the form of its settings, the same as at install (for Omada and
    Freebox, **Allow changes** is a box of this form); the command,
    arguments, variables, URL and headers it builds are in **Advanced
    connection**, folded, and rewritten when a setting changes. A server
    added by hand shows them directly. Secrets are masked.
  - **Tools**: the **Read-only** box, the tool filters and the list of tools
    with their kind (read or write), with a field to filter it. **Test**
    connects to the server exactly as the gateway will and lists its tools
    with their description: untick the ones to hide. Its result shows above
    both tabs.

  **Allow changes** (Server tab, for Omada and Freebox) and **Read-only**
  (Tools tab) are two different switches. The first is a setting of the
  server itself: off, the server has no write tool at all and refuses every
  change, whatever the gateway does. The second is a gateway setting, for any
  server: the server keeps its write tools and the gateway hides them from
  every client, which is the only way to keep a server that has no such
  setting on the safe side. When **Allow changes** is off, the Tools tab says
  that **Read-only** changes nothing for that server.
- **Log**: the last lines of the gateway log.
- **Edit the file directly**: the raw `mcp_servers.json`, checked before it is
  saved.

### Catalog and repositories

**Add a server** has four tabs:

- **Catalog**: the servers of the repositories, one section per repository
  that folds (the page remembers the folded ones). The search field looks in
  the title, description, author and kind of the servers, and the buttons
  next to it keep one kind only: bundles, packages or remote servers. The
  servers already installed have a colored card with their names in the
  gateway; two lists filter on them and sort the cards. Each
  card says what it is, where it runs (**Runs in the gateway** or **Reached
  over the network**) and who wrote it: the repository itself, a third party
  (**Third party**), or, for a connection help, the service it connects to
  (**Service**). Hovering a card explains its kind:
  - **Bundle**: an `.mcpb` file (the
    [MCP Bundle format](https://github.com/modelcontextprotocol/mcpb), a zip
    with the server and its `manifest.json`). The add-on downloads it,
    checks its SHA-256 against the catalog (a file that does not match is
    not installed) and unpacks it in the add-on data. Python (`python3`),
    Node.js (`node`), `uv` and Linux binaries are supported; a bundle made
    only for Windows or macOS, or that needs a newer Python, is refused with
    the reason.
  - **Package**: a pypi or npm package, run with `uvx` or `npx` at the
    version given by the catalog. It is the code of its author, downloaded
    from PyPI or npm; the add-on does not check its fingerprint.
  - **Remote**: a server reached over the network, by URL (Streamable HTTP
    or SSE) with its headers. Nothing runs in the gateway.

  With 3 letters or more in the search field, the catalog also searches the
  [official MCP Registry](https://registry.modelcontextprotocol.io) and
  shows the servers no repository of your list already offers (same name).
  Each one shows the namespace of its publisher, which the registry checks
  (a GitHub account or a domain); the registry does not check the server
  itself. Remote servers run on the side of their editor; bundles and
  packages from the registry run their code in the gateway, are marked
  **not verified** and ask for a confirmation. Their updates are offered as
  for the other servers.
- **Repositories**: add or remove repositories. A repository publishes a
  catalog in the format of the [MCP Registry](https://github.com/modelcontextprotocol/registry)
  (standard `server.json` entries). Accepted addresses: a GitHub repository
  (its `catalog.json` on the default branch), the address of a catalog
  ending with `.json`, or the address of an MCP registry (its `/v0.1/servers`
  list). Only https.

  The GitHub repository of a single server, with no `catalog.json`, works
  too. The add-on reads its `server.json` at the root; when its version is
  a template (`{{VERSION}}`), the version comes from the official MCP
  Registry, by the name of the server, or else from the latest GitHub
  release. With no `server.json`, the add-on shows the configurations of its
  README (a `uvx` or `npx` command, or a URL) and you declare the one to
  use; its package is then taken at its latest version on PyPI or npm, and
  the settings the README does not give are added in the **Advanced** part
  of the server. Removing the repository removes the declaration.

  The repository of the add-on,
  [nidobyte-fr/mcp-bundles](https://github.com/nidobyte-fr/mcp-bundles), is there by
  default and marked **verified**; a server from any other repository is
  marked **not verified** and asks for a confirmation.
  To publish a repository of your own (bundles, third-party packages,
  connection helps, or a single server), see
  [REPOSITORIES.md](https://github.com/nidobyte-fr/hassio-addons/blob/main/MCP-Gateway/REPOSITORIES.md).
- **Manual**: a command or a URL entered by hand.
- **Paste JSON**: a configuration copied from a README (`mcpServers`).

**Updates**: when a repository publishes a newer version of an installed
server, its row shows it with an **Update** button (in the compact view, a
badge to click). **Updates**, above the list, looks for new versions now. The
**Update** button opens what changed
between the installed version and the new one, from the change notes of the
catalog (for a package, a link to the release notes of its project), before
anything is installed. The update keeps the settings, the read-only switch,
the tool classification and the client access. The install form of a
catalog entry shows the notes of its latest version. The unpacked files of a bundle version no server uses any more are
deleted.

A catalog entry can be renamed: it lists its old names (`formerNames` in its
`_meta`), so the servers installed under an old name still see their
updates, and take the new name with the next one.

When the source of an installed server goes away, its row says so and the
server keeps running with its installed version: **source not found** (the
repository no longer exists, HTTP 404 or 410), **source unreachable** (the
repository does not answer for now), **no longer in its catalog** (the
repository no longer lists it) or **repository removed** (taken out of the
list). The missing repository is also marked in the catalog and in the list
of repositories, and written once in the log.

Servers added from the built-in templates of versions before 0.11.0 are
moved to the matching catalog entry at start, with their settings; a server
the add-on cannot move (repository unreachable) is tried again at the next
start.

Servers installed from a catalog entry that left its repository follow the
source that replaces it, at start, with their settings and the version they
run: the GitHub entry of the default repository now comes from the official
MCP Registry, and the Synology NAS entry (atom2ueki) from its own repository,
added to the list with its declaration.

| In the default repository | Kind | Notes |
|---|---|---|
| TP-Link Omada | bundle | Omada SDN controller through its Open API, read only unless changes are allowed. See below. |
| Freebox | bundle | Freebox OS (Ultra, Pop, Delta, Revolution, mini 4K), read only unless writes are allowed. See below. |
| Synology | bundle | Security of a DSM 7 NAS: connection and file logs, auto block list. |
| Home Assistant (built-in MCP server) | connection help | Needs the Model Context Protocol integration and a long-lived token. |
| Home Assistant (ha-mcp) | connection help | The URL with its secret path given by ha-mcp. |
| Fetch, Time | package (pypi) | Web pages as Markdown; current time and time zones. |
| Filesystem | package (npm) | One folder: `/share` (read-write) or `/media` (read-only) are mapped. |
| Memory | package (npm) | Knowledge graph stored in the add-on data. |
| Everything (test) | package (npm) | Sample tools, to check a client. |

### TP-Link Omada

A server for Omada SDN controllers, published as a bundle in the
repository of the add-on; it only needs Python, already in the image. It uses the
official Open API, so it works with hardware controllers (OC200, OC300...),
the Software Controller and Omada Cloud-Based Controller, provided the Open
API is available in your controller version.

On the controller:

1. Go to **Settings > Platform Integration > Open API** and click **Add New
   App**.
2. Choose the **Client** mode and give the application a role limited to the
   sites you want to expose: **Viewer** to only read, **Administrator** (or a
   role with the matching rights) if you allow changes.
3. Note the **Client ID**, the **Client Secret** and the **Interface Access
   Address** shown on that page.

In the add-on, pick **TP-Link Omada** in the catalog and fill in these values.
The Omada ID is read from the controller when left empty. The default site is
only needed when the controller manages several sites; otherwise the assistant
can always name the site in its requests.

Reads: `get_controller_info`, `list_sites`, `get_site_overview`,
`list_devices`, `get_device`, `list_clients`, `get_client`, `get_wan_status`,
`list_wifi_networks`, `list_events`, `list_alerts`, `list_port_profiles`.

Changes, only when **Allow changes** is ticked (off by default):
`block_client`, `unblock_client`, `reconnect_client`, `rename_client`,
`set_client_rate_limit`, `reboot_device`, `locate_device`,
`upgrade_device_firmware`, `set_site_leds`, `set_ssid_enabled`,
`set_switch_port` (on/off, PoE, name, profile), `power_cycle_poe`,
`scan_rogue_aps`. They are declared as writes, so the read-only switch, the
read-only endpoint and Read-only clients never see them. Every tool calls
fixed Open API paths: there is no tool that calls an arbitrary endpoint.

Security:

- Without **Allow changes**, the server sends nothing but `GET` requests,
  apart from the token request: every other method is refused before it
  leaves the add-on. The role of the application is a second barrier on the
  controller side.
- With it, changes apply at once to the live network (blocking a client,
  rebooting a switch, cutting PoE). Give the access to the clients that need
  it only, per server, in **Clients**.
- Wi-Fi passwords, RADIUS secrets and any other field that looks like a key or
  a password are replaced with `<hidden>` before answers leave the add-on.
- Most controllers use a self-signed certificate: leave **Check the controller
  certificate** unticked in that case, and tick it if yours has a valid one.

### Freebox

A server for Freebox servers running Freebox OS, published as a bundle in
the repository of the add-on. It
uses the official Freebox OS API and never the Freebox password: the
application is paired once on the box itself. It reads by default; writes
are an option.

1. Pick **Freebox** in the catalog. Keep the default address
   `http://mafreebox.freebox.fr` on a Free line (it usually also answers when
   the Freebox is in bridge mode), or give the remote access address
   (`https://xxxxxxxx.fbxos.fr:port`). Tick **Allow writes** only if you want
   the write tools.
2. **Save** and **Apply**. The server asks the Freebox for an authorization
   at once: accept **MCP Gateway** (named **MCP Gateway (lecture seule)**
   without writes) on the screen of the Freebox Server within a few minutes.
   The server row on the page shows where the pairing stands (waiting for
   your approval, paired with the model of the box, refused, expired) and
   updates by itself; the log says the same. **Pair again** sends a new
   request, for example after a refusal, an expired request or a revoked
   application.
3. In Freebox OS, **Settings > Access management > Applications**, give the
   application only the rights it needs. Reading the settings is always
   allowed. Writes need **Settings** (Wi-Fi, guest access, port forwarding,
   DHCP, reboot), **Parental control** and **Calls** (call log, also needed to
   read it). `get_box_info` lists the rights the application has.

The application token is kept in the add-on data (`/data/freebox_token.json`,
readable by the add-on only). Revoking the application in Freebox OS is
enough to cut the access; the server then forgets the token.

Read tools: `get_box_info`, `get_connection`, `get_history` (rates,
temperatures, xDSL line or switch ports over the last hours),
`list_lan_hosts`, `get_wifi`, `list_guest_wifi_access`, `list_dhcp_leases`,
`list_port_forwards`, `list_parental_filters`, `get_switch_status`,
`list_calls`.

Write tools, with **Allow writes**: `set_wifi_enabled`,
`set_wifi_network_enabled`, `create_guest_wifi_access` (returns the code to
give to a visitor; Internet only by default), `delete_guest_wifi_access`,
`add_port_forward`, `set_port_forward_enabled`, `delete_port_forward`,
`add_dhcp_static_lease`, `delete_dhcp_static_lease`, `block_devices`,
`set_parental_filter_mode`, `delete_parental_filter`, `mark_calls_read`,
`delete_call`, `reboot_freebox` (asks for `confirm=true`). They are declared
as writes, so read-only access (server, endpoint or client) never sees them.

In bridge mode the Freebox does not route: devices, DHCP and port forwarding
are then on the router behind it.

The API does not give the system log of the Freebox. The history, the line
statistics and the call log are what it offers.

Security: the client sends `GET` requests, the pairing, the session opening
and the history query (`POST /rrd/`, a read the API defines as POST). With
writes allowed, it also sends the changes of the write tools, and only
those: each method and path is checked against a fixed list before leaving
the add-on. Wi-Fi keys and any field that looks like a key or a password are
replaced with `<hidden>`, except the guest code that
`create_guest_wifi_access` creates for you.

## Servers file

The page reads and writes `mcp_servers.json` in the add-on config folder
(`/addon_configs/<repository>_mcp_gateway/`, reachable with Studio Code
Server, File editor or the Samba `addon_configs` share). You can also edit it
by hand: the page reloads it every time, then use **Apply**.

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
| `isolated` | local | `true` starts one process per client session instead of one shared process. See below. |

Notes:

- **Server names** use lowercase letters, digits and `-` only. `_` is reserved: it joins
  the server name and the tool name.
- **Tool filters** use the tool names of the server itself, without prefix.
  Hidden tools are also refused if a client calls them anyway. Use them: a
  client works better with a few dozen tools than with a few hundred.
- **Local servers run once and are shared.** Each one is started when the
  gateway starts (or when you apply a change to its command, arguments or
  environment) and kept running; every client and every request uses that
  process, so answers are immediate. The catch: requests the server would send
  back to the client (sampling, elicitation, roots) are refused, and its
  notifications are not relayed. For a server that needs them, set
  `"isolated": true` (or tick the box in the editor): it then gets one process
  per client session, started on demand, which is much slower.
- **Local servers**: `npx` (Node.js 24), `uvx` (Python) and `git` are available
  in the add-on. Packages are cached in `/data`, so only the first start
  downloads them. The add-on cannot run servers that need Docker.
- After editing the file by hand, click **Apply** on the page (or restart the
  add-on).

## Options

| Option | Default | Description |
|---|---|---|
| `servers_file` | `mcp_servers.json` | Servers file name in the add-on config folder. |
| `api_keys` | empty | Extra accepted keys (16 characters minimum), as full clients named `option-1`, `option-2`... Clients are normally managed on the web page. |
| `allow_unauthenticated` | `false` | Disables authentication. Only on a trusted network, or behind a proxy that authenticates. |
| `prefix_mode` | `always` | `conditional` prefixes a tool only when two servers share its name. |
| `failure_mode` | `fail_open` | `fail_open`: a server that is down is skipped. `fail_closed`: every request fails. |
| `sse_keep_alive_seconds` | `30` | Keep-alive on long streams, so a reverse proxy keeps them open. `0` disables. |
| `log_level` | `info` | `trace`, `debug`, `info`, `warn` or `error`. |
| `entities_mode` | `auto` | Where the gateway state is published as Home Assistant entities: `auto`, `mqtt`, `rest` or `off`. See below. |
| `mqtt_host`, `mqtt_port`, `mqtt_username`, `mqtt_password`, `mqtt_tls` | empty | MQTT broker. Empty host: the Mosquitto add-on, when installed. |
| `mqtt_discovery_prefix` | `homeassistant` | Home Assistant MQTT discovery prefix. |
| `mqtt_topic_prefix` | `mcp_gateway` | Topics prefix, also the device and entities id: change it to run several gateways. |

Clients and their keys are managed in the **Clients** card of the web page
(see [Clients and read-only access](#clients-and-read-only-access)). Keys set
in `api_keys` are managed in the add-on options only.

## Clients and read-only access

### Read or write

Each tool is classified as a **read** or a **write**:

- as the server declares it (MCP annotations `readOnlyHint`,
  `destructiveHint`): the Omada and Freebox bundles declare all
  their tools, many others do not;
- otherwise from the verbs in its name (`get_`, `list_`, `search_` are reads;
  `create_`, `set_`, `delete_`, `restart_` are writes). One write verb
  anywhere in the name makes a write (`get_and_delete` is a write), and
  `eval` or `export` are not taken for reads;
- a tool with no recognisable verb is **unknown** and counts as a write.

The classification is done when you **Test** a server and saved with it when
you **Save** (key `tools` of the server in `mcp_servers.json`). The editor
shows each tool with its kind and where it comes from; a kind that was only
guessed can be changed with a click. A banner lists the servers not
classified yet, with a **Classify now** button. A tool that appears later
is not in the saved classification: it counts as a write until you test and
save the server again.

### Where a write can be stopped

For a write tool to be used, every layer must let it through; the most
restrictive wins:

| Layer | Set in | When it blocks |
|---|---|---|
| The device or service | its own rights (e.g. the role of the Omada Open API application, the rights of the Freebox application) | the tool exists but the call fails |
| The server | its settings (**Allow changes** of Omada and Freebox) | the tool does not exist |
| The gateway, per server | **Read-only** box and tool filters (**Tools** tab) | the tool is hidden from everyone |
| The gateway, per client | the access of the client to the server | the tool is hidden from this client |
| The gateway, per address | `/readonly/mcp` | the tool is hidden on this address |

The three gateway levels in detail:

1. **Server**: the **Read-only** box of a server only exposes its reads, to
   every client and on every endpoint (key `readOnly`).
2. **Endpoint**: `/mcp` exposes everything the clients may use;
   `/readonly/mcp` only exposes reads, whatever the key. Give this address to
   a client you want to keep on the safe side.
3. **Client**: each client has its own key, and its own access to each
   server: **None** (the server is hidden), **Read** or **Full**. The
   **Access** button of a client sets it server by server; the default access
   applies to the servers not set and to the servers added later. A default
   of **None** gives a client only the servers you pick.

The gateway enforces it: the tools a client may not use are missing from its
tool list, and a direct call to one of them is refused.

### Diagnostic

The **Diagnostic** tab answers "why can't this client use this tool?". Pick
a client and the address it uses (`/mcp` or `/readonly/mcp`): each server
lists its tools, read or write, visible or blocked, with the layer that
blocks it and a link to where it is changed:

- hidden by the tool filters of the server, or the server is read-only:
  **Tools** tab of the server;
- the client has no access, or read access, to the server: **Access** of
  the client;
- the read-only address: give the client the full address;
- tools a bundle declares but its server does not offer with its current
  settings (for example the changes of Omada or Freebox while **Allow
  changes** is off): **Server** tab of the server.

A field filters the tools by name or description. It is opened from the
**Diagnostic** button of a client, or from **Why?** on
a refused call in **Activity**. It works from the saved classification of
the tools: a server never tested shows no tools. A visible tool can still
fail on the device or service itself, when the account the server uses
lacks the rights.

### Clients

The **Clients** card lists one key per client, to send as the header
`Authorization: Bearer <key>`. Create one per application (claude.ai, Claude
Code, a script...), so each can be revoked or given a new key alone. Each
client shows when it was last seen, its tool calls and refused calls over 24
hours, its last IP address, its application and its last tool.

### Activity

The **Activity** card answers "who called what": every tool call and every
connection, newest first, with the client, the tool, the result (OK,
refused, error), the duration, the IP address and the application of the
caller, and the address it called: host and path, for example
`mcp.example.com/readonly/mcp`, marked when it is the read-only address.
Filter it by client, by address (full or read-only), or show only the
refused calls or the errors. Each client shows the last address it used. The **Activity** button
of a client opens it filtered on that client.

- The IP address is the first `X-Forwarded-For` hop when a reverse proxy
  sets it (NGINX does with the example below), otherwise the address of the
  connection.
- The host is the `X-Forwarded-Host` header when a reverse proxy sets it,
  otherwise the `Host` header.
- The application is read from the `User-Agent` header (claude.ai, Claude
  Code, mcp-remote, Python...); hover a line to see the full header.
- The journal keeps the last 2,000 events in `/data/activity.jsonl`
  (readable by the add-on only), so it survives restarts. Tool lists and
  notifications are not journaled.

The key generated by earlier versions became the client **default**, with the
Full profile: existing connections keep working. `api_key.txt` still holds
the key of **default**. Changes of clients, like changes of servers, take
effect when you **Apply** them.

## Home Assistant entities

The add-on publishes its state every minute as Home Assistant entities:

| Entity | State |
|---|---|
| `sensor.mcp_gateway_status` | `running`, `idle`, `error` or `stopped`, with the version and start time. |
| `binary_sensor.mcp_gateway_problem` | `on` when something needs attention. The `problems` attribute says what. |
| `sensor.mcp_gateway_tools` | Tools a client of the MCP 2026-07-28 revision (claude.ai) gets, per server in the attributes. |
| `sensor.mcp_gateway_upstream_errors` | Upstream errors agentgateway skipped (`fail_open`) since the add-on started, with the last one. |
| `sensor.mcp_gateway_server_<name>` | One per server: `ok`, `starting`, `error`, `partial`, `no_tools`, `unknown` or `disabled`. |

The tools are listed twice every minute, once with each protocol era: the
stateless 2026-07-28 requests of claude.ai, and the `initialize` handshake of
older clients. A server listed for one era only is `partial` and raises the
problem sensor: it works for some clients and silently not for others.

### Where they are published (`entities_mode`)

- **`mqtt`**: MQTT discovery. The entities belong to an "MCP Gateway" device,
  have unique ids (rename them, put them in an area) and become unavailable
  when the gateway stops or crashes (last will on
  `mcp_gateway/availability`). Works with any broker, so also outside Home
  Assistant. Needs the MQTT integration in Home Assistant.
- **`rest`**: Home Assistant REST API, only inside Home Assistant, nothing to
  set up. The entities have no unique id: no device, no renaming, and after a
  Home Assistant restart they come back within a minute.
- **`auto`** (default): MQTT when `mqtt_host` is set or the Mosquitto add-on
  is installed (its credentials are provided by the Supervisor), REST
  otherwise.
- **`off`**: nothing is published.

### Standalone (Docker...)

Outside Home Assistant, the entities options can also be given as
environment variables `MCPGW_<OPTION>` in capitals, for instance:

```
MCPGW_ENTITIES_MODE=mqtt
MCPGW_MQTT_HOST=192.168.1.10
MCPGW_MQTT_PORT=1883
MCPGW_MQTT_USERNAME=mcp
MCPGW_MQTT_PASSWORD=...
MCPGW_MQTT_TLS=false
```

An automation can watch `binary_sensor.mcp_gateway_problem` to notify you.

## Using it from Claude (claude.ai, desktop and mobile apps)

Claude connects to custom connectors from Anthropic's cloud, so the gateway
must be reachable from the Internet over HTTPS.

1. Publish port 8780 through your reverse proxy (NGINX Proxy Manager,
   Cloudflare Tunnel, Traefik...) under a name such as
   `https://mcp.example.com`. See the NGINX example below.
2. In Claude: **Settings > Connectors > Add custom connector**, URL
   `https://mcp.example.com/mcp`.
3. In **Request headers**, add `Authorization` with the value `Bearer <key>`,
   using the key of a client created for claude.ai. Use
   `https://mcp.example.com/readonly/mcp` as URL, or a Read-only client, to
   let Claude only read.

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
  `allow_unauthenticated`. A Full key opens every tool the servers expose:
  give each client its own key, use the Read-only profile or the
  `/readonly/mcp` endpoint wherever writes are not needed, and give the
  servers behind the gateway the least rights they need.
- Always publish the gateway over HTTPS: the key travels in a header.
- The add-on may use the Home Assistant API, only to publish its own
  entities (`entities_mode`). The servers you run inside it never get that
  access: they only get the variables you give them in `env`, plus the
  path, locale, cache and proxy variables they need to start.
- The access of a client to a server covers its tools, prompts and
  resources: "none" hides all three; prompts and resources count as reads.
- The web page only answers the Home Assistant Ingress proxy. The servers
  running inside the add-on cannot reach it, nor the local endpoints of the
  other servers.
- The servers inside the add-on still share its container: a server you do
  not trust belongs in a container of its own, added as a remote server.
- `mcp_servers.json` usually holds passwords: it is stored in the add-on
  config folder, which is included in Home Assistant backups.
- Bundles and packages run their own code inside the add-on, with the
  variables of their form. Install them from repositories you trust; the
  SHA-256 check of a bundle only proves the file is the one the repository
  published.

## Troubleshooting

- **Status "Error"**: the reason is shown on the page and in the log
  (`configuration error ...`). Fix the server concerned, then **Apply**.
- **Use Test first**: it starts the server alone and shows its own error
  output, which is the quickest way to find a wrong password or URL.
- **A server is missing from the tool list**: with `fail_open`, a server that
  fails to start or to answer is skipped. Its error is in the log. Set
  `log_level` to `debug` for details.
- **A server works on the page but not in claude.ai**: claude.ai uses the
  MCP 2026-07-28 revision, the page and older clients the `initialize`
  handshake. The page shows such a server in red ("not for claude.ai") and
  `binary_sensor.mcp_gateway_problem` turns on.
- **A local server is slow on first start**: `npx`/`uvx` are downloading it.
  Later starts use the cache.
- **The client gets 503**: the gateway is not serving yet. The message says
  why, usually that no server is enabled: add one on the page and **Apply**.
- **The client gets 401**: the `Authorization` header is missing, or it does
  not start with `Bearer ` followed by one of the keys.
