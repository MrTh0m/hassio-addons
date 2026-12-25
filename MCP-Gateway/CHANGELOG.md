# Changelog

## 0.16.6

- The former address of the default repository and the former names of its
  entries are no longer known: 0.16.5 gives the installed servers the current
  ones. Coming from an older version, install 0.16.5 and start it once first.
- The move of the GitHub and Synology NAS (atom2ueki) entries to their new
  source, done at start since they left the default repository, is removed too.

## 0.16.5

- Servers installed under the former name of a catalog entry, or from the
  former address of the default repository, take the current ones at start.
  Their version, settings and tool choices do not change. When the catalog
  cannot be read, it is tried again at the next start.
- The gateway device in Home Assistant shows Nidobyte as its manufacturer.

## 0.16.4

- The servers list can be sorted: configuration order, name, status (issues
  first), number of tools or origin, in either direction. The page remembers
  the order; the configuration file is not changed.
- **Updates** button above the servers list: reads the repositories and the
  servers again, without waiting for the cache, and says how many updates are
  available. The compact view shows the available updates too.
- In the catalog, the installed servers stand out: colored card and the names
  they have in the gateway. A filter keeps the installed or the not installed
  ones, the cards can be sorted, and each repository shows how many of its
  servers are installed.

## 0.16.3

- The catalog shows how far a server is tested, from `"stage"` in the
  `_meta` of its entry: **Experimental** or **Beta** on its card (nothing
  for `stable`). REPOSITORIES.md documents the key.

## 0.16.2

- The search in the official MCP Registry shows bundles and pypi or npm
  packages too, not only remote servers, except the servers a repository of
  the list already offers (same name, or one of its former names). Bundles
  and packages from the registry are marked not verified and ask for a
  confirmation; a bundle is still checked against its SHA-256.
- The servers installed from the registry get their updates, and say when
  the registry no longer lists them.
- REPOSITORIES.md: how to publish a repository the gateway reads (catalog,
  bundles, third-party packages, connection helps, single server, official
  MCP Registry).

## 0.16.1

- In the catalog, a repository that lists more than one family of servers
  shows them apart: its own code, the third-party code it lists, and the
  connection helps (nothing runs in the gateway). A third-party card says
  whose code it runs ("Code: <author>"), and the "verified" mark of the
  repository explains that it covers the code of the repository only.

## 0.16.0

Catalog easier to read, and third-party servers taken from their source.

- Search field over the title, description, author and kind of the
  entries, and a kind filter: all, bundles, packages, remote.
- Each repository is a group that folds; the page remembers the folded
  ones. A search opens the groups that match and hides the others.
- Each entry says where it runs (in the gateway, or reached over the
  network) and who wrote it: the repository itself, a third party, or the
  service a connection help points to. Hovering an entry explains its kind:
  a bundle is checked against its SHA-256, a package is code of its author
  downloaded from PyPI or npm.
- The search also looks in the official MCP Registry for public remote
  servers published by their editors, with the namespace of the publisher.
  They install, and their settings change, like the other entries.
- The GitHub repository of a single server, with no `catalog.json`, can be
  added: from its `server.json` (a templated version is taken from the
  official MCP Registry, or from the latest release), or else from a
  configuration of its README that you confirm. Its package is taken at its
  latest version and its updates are offered as usual.
- An update keeps the variables and headers added by hand, and, for a server
  declared from a README, its arguments.
- Servers installed from the GitHub and Synology NAS (atom2ueki) entries,
  which leave the default repository, follow their new source at start
  (the official MCP Registry, and the repository of atom2ueki), with their
  settings and the version they run.

## 0.15.1

The add-on repository moved to the GitHub organization nidobyte-fr.

- Image: `ghcr.io/nidobyte-fr/mcp-gateway`.
- The default bundle repository is `https://github.com/nidobyte-fr/mcp-bundles`.
  Its former address (`https://github.com/MrTh0m/mcp-bundles`) is read as the
  new one: in the saved list of repositories, for the servers installed from
  it (updates, settings, "verified") and when it is added again.

## 0.15.0

Renamed catalog entries and missing repositories.

- A catalog entry can list its old names (`formerNames` in its `_meta`): a
  server installed under an old name still finds its entry, shows its
  updates and takes the new name with the next update. This lets a
  repository rename its servers, for instance to publish them in the
  official MCP Registry under a namespace of its own.
- A repository that answers 404 or 410 is reported as not found, in the
  catalog and in the list of repositories, and written once in the log.
- The row of an installed server says when its source goes away: source not
  found, source unreachable, no longer in its catalog, or repository
  removed. The server keeps running with its installed version; an update
  asked anyway explains why it cannot be done.

## 0.14.2

Security hardening.

- The web page no longer answers requests from inside the container: a
  local server, or a fetch tool led by a prompt, could read the API keys and
  the secrets of the servers, or add a client. Only the Ingress proxy of
  Home Assistant reaches it.
- Local servers (and agentgateway) no longer inherit the environment of the
  add-on, which held the token of the Home Assistant API: they get their own
  variables, plus path, locale, cache, certificate and proxy variables.
- The local endpoint of each shared server answers on a random path that
  only agentgateway knows, so another process of the container cannot call
  its tools around the access rules.
- Prompts and resources follow the access of each client: a client without
  access to a server could still list and read its resources and get its
  prompts (only its tools were refused). They are reads, so a client with
  read or full access to the server gets them, on both endpoints.
- Read or write from the tool name: one write verb anywhere in the name now
  makes a write (`get_and_delete_item`, `list_then_reboot` were reads), and
  `eval`, `evaluate` and `export` no longer count as read verbs. Tools
  already classified keep their saved kind until the server is tested again.

## 0.14.1

- Tools keep the read or write kind their server declares (MCP annotations
  `readOnlyHint` and `destructiveHint`): reading the tools of a server no
  longer dropped them, so a read tool with an unusual name is no longer
  taken for a write tool and hidden in read-only mode.

## 0.14.0

- **Update** opens what changed between the installed version and the new
  one (change notes of the catalog, newest first), or a link to the release
  notes of the project for a package, before installing it.
- The install form of a catalog entry shows the notes of its latest version.

## 0.13.1

- Editor of a server: real tabs; the result of **Test** shows above both
  tabs, with a link to the tools and their count on the Tools tab.
- **Read-only** explains how it differs from **Allow changes** of a bundle,
  and says when it changes nothing for the server.
- A field filters the tools in the editor and in **Diagnostic**.

## 0.13.0

- **Diagnostic** tab: for a client and an address, each server lists its
  tools, visible or blocked, with the layer that blocks them (tool filters,
  read-only server, access of the client, read-only address, settings of the
  bundle) and a link to change it. Opened from a client, or from **Why?** on
  a refused call in **Activity**.

## 0.12.0

- **Edit a server** has two tabs: **Server** (connection and settings) and
  **Tools** (read-only, filters, classification).
- A server from the catalog is edited with the form of its settings, as at
  install: Omada and Freebox **Allow changes** is a box, not a variable to
  type. The command, variables, URL and headers built from it are in
  **Advanced connection**.
- **Activity** shows the address each call used (host and path, with the
  read-only address marked) and filters by address; each client shows the
  last address it used.
- Documentation: the layers that can stop a write tool, from the device to
  the address; Omada bundle 3.0.0 with optional changes.

## 0.11.0

- **One catalog, from the repositories**: besides bundles, a repository can
  list pypi and npm packages (run with uvx or npx at the version of the
  catalog) and remote servers (URL and headers), described by standard
  server.json entries. Each card says Bundle, Package or Remote; the catalog
  is shown one section per repository.
- The servers of the former "Other servers" list (Synology, Home Assistant,
  ha-mcp, GitHub, Fetch, Time, Filesystem, Memory, Everything) now come from
  the default repository, with updates like the bundles.
- Servers added from the built-in templates of older versions are moved to
  the matching catalog entry at start, with their settings, access and tool
  classification.
- The built-in Omada and Freebox servers are removed from the add-on: they
  are the bundles of the default repository.
- **Manual** stays in the **Add a server** dialog: its tabs remain visible
  above the form.

## 0.10.0

- **MCP bundles (`.mcpb`)**: the catalog lists the servers of bundle
  repositories. One click downloads the bundle, checks its SHA-256 against
  the catalog, unpacks it and opens the form made from its settings.
- **Repositories** tab in **Add a server**: add or remove repositories (a
  GitHub repository, a catalog URL or an MCP registry). The repository of the
  add-on, MrTh0m/mcp-bundles, is there by default and verified; bundles from
  other repositories are marked not verified and ask for a confirmation.
- **Updates**: the server row shows a newer version of its bundle with an
  **Update** button, which keeps the settings, access and tool
  classification.
- TP-Link Omada and Freebox now come from the bundle repository. Their
  built-in templates leave the catalog; servers already added with them keep
  working unchanged.

## 0.9.0

- **Access per client and per server**: each client gets None, Read or Full
  on each server, with a default access for the other servers and the ones
  added later (Full, Read or None). The **Access** button of a client opens
  the list of servers; its row shows the access to each one. Renaming a
  server keeps the access, deleting it forgets it. Existing clients keep
  their access: Full stays Full everywhere, Read-only stays Read everywhere.
  Enforced by agentgateway, per client name.
- **Freebox writes**, off by default (**Allow writes** in the catalog): Wi-Fi
  and Wi-Fi networks on or off, guest Wi-Fi access codes, port forwarding,
  DHCP reservations, parental control (block devices, change or delete a
  rule), call log (mark as read, delete), reboot. Each write may only send
  its own method and path. New read tools: guest access codes and parental
  control rules.
- The Freebox application is named "MCP Gateway" when writes are allowed.

## 0.8.1

- Freebox: the pairing is visible on the page. The server row says what to
  do (accept the application on the screen of the Freebox) and then shows
  the paired model, or a refused or expired request with a **Pair again**
  button. The page follows a pending request every few seconds.
- Freebox: the server follows the pending request by itself and logs each
  step in plain words ("ACTION REQUIRED...", "paired with..."), instead of
  waiting for the next tool call.
- Built-in servers no longer repeat their name in the log lines.

## 0.8.0

- The page is organised in tabs: Servers, Clients, Activity, Connection and
  Log. At the bottom on a phone, at the top on a tablet, on the left on a
  wide screen. Badges show the servers to classify and the refused calls.
- **Compact view** of the servers: one line per server, tap to unfold. On a
  phone it is the default; the choice and the open tab are remembered.
- The open tab refreshes its data (activity, log) every 20 seconds.

## 0.7.0

- **Activity**: a new card shows who called what, newest first: client,
  tool, result (OK, refused, error), duration, IP address and application of
  the caller, read-only endpoint. Filter by client or by result; an
  **Activity** button on each client opens it filtered. The journal keeps the
  last 2,000 events and survives restarts.
- Clients show their last IP address and application, and their calls and
  refusals over 24 hours.
- The gateway log now names, for each request, the client, its real IP
  (`X-Forwarded-For` behind a reverse proxy) and its `User-Agent`.
- Page usable on a phone: buttons go under the server and client rows,
  labels no longer wrap word by word, editor full width, checkbox labels
  aligned.

## 0.6.0

- **Read or write**: each tool is classified from the MCP annotations of its
  server, or from the verb of its name; unknown tools count as writes. The
  classification is saved with the server when you test and save it, shown
  in the editor (a guessed kind can be changed with a click) and counted in
  the servers list. A **Classify now** button handles the servers added
  before.
- **Read-only server**: a new box exposes only the reads of a server.
- **Read-only endpoint**: `/readonly/mcp` exposes only reads, whatever the
  key; `/mcp` is unchanged.
- **Clients**: one API key per client, with a name and a profile (Full or
  Read-only), created, given a new key or deleted on the page. Each client
  shows its last activity, tool calls and refused calls, and the gateway log
  names the client of each request. The existing key becomes the client
  "default" (Full): nothing to change on the clients already connected.
- The rules are enforced by agentgateway: a tool a client may not use is
  missing from its list and refused when called directly.

## 0.5.0

- New catalog server **Freebox**, built into the add-on: read-only access to
  a Freebox OS box (connection, box state with temperatures and fans,
  history, network devices, Wi-Fi, DHCP, port forwarding, switch ports, call
  log). Paired once on the screen of the Freebox, without its password; the
  token stays in the add-on data. Only read requests are sent.
- The built-in servers (Omada, Freebox) share one small MCP module.

## 0.4.1

- The servers list shows where each server comes from: the catalog template
  it was added from, or "Custom". Servers added from the catalog now keep the
  template id in `mcp_servers.json` (`"template"` key, ignored by the
  gateway). For servers added before, the template is recognised from the
  command or the URL.

## 0.4.0

- New catalog server **TP-Link Omada**, built into the add-on: read-only
  access to an Omada SDN controller through the official Open API (sites,
  devices, clients, WAN status, Wi-Fi networks, events, alerts). No download,
  standard library only. No tool changes the network, and Wi-Fi passwords and
  other secrets are hidden from the answers. See the documentation for the
  Open API application to create on the controller.

## 0.3.1

- Home Assistant entities through MQTT discovery: an "MCP Gateway" device,
  entities with unique ids (renamable, assignable to an area), unavailable
  when the gateway stops or crashes (last will). Works with any broker, so
  also for a standalone installation outside Home Assistant.
- The option `ha_entities` of 0.3.0 becomes `entities_mode`: `auto`
  (default: MQTT when a broker is set or the Mosquitto add-on is installed,
  REST API otherwise), `mqtt`, `rest` or `off`. New options `mqtt_host`,
  `mqtt_port`, `mqtt_username`, `mqtt_password`, `mqtt_tls`,
  `mqtt_discovery_prefix` and `mqtt_topic_prefix`.
- The entities options can also be set with `MCPGW_<OPTION>` environment
  variables, for a standalone installation (Docker).
- MQTT client written with the standard library: no new dependency.

## 0.3.0

- Fix: local servers (npx, uvx...) were invisible to claude.ai. Since 0.2.2
  they are shared, and the bridge opened them with the `initialize` handshake,
  then passed on the stateless MCP 2026-07-28 requests of claude.ai unchanged.
  Servers built on recent MCP SDKs (Synology, Time...) refuse to mix the two
  eras, and agentgateway skipped them without a word (`fail_open`): only
  remote servers reached claude.ai, while the page showed every tool.
  The bridge now speaks the 2026-07-28 revision to the servers that support
  it, the handshake to the others, and translates both ways, so every client
  sees every server.
- Shared local servers refuse `subscriptions/listen` (their notifications are
  not relayed) instead of keeping the request open.
- The page lists the tools as claude.ai gets them, and shows in red a server
  only older clients can see.
- New option `ha_entities` (on by default): the gateway state as Home
  Assistant entities, with a problem sensor that says what is wrong, the tools
  exposed, upstream errors skipped by agentgateway and one sensor per server.
  See the documentation.

## 0.2.4

- Uses the `app_config` folder mapping instead of the legacy `addon_config`,
  which the Supervisor now reports as deprecated. Same folder, nothing to do.

## 0.2.3

- Server names must be lowercase: agentgateway refuses capitals and did not
  start at all, taking every server down. The page now lowercases names as you
  type, the validation refuses capitals, and names saved with capitals by
  earlier versions are renamed automatically at startup ("DSM" becomes "dsm").

## 0.2.2

- Local servers (npx, uvx...) now run once and are shared by every client,
  instead of being started again for each session, or each request with
  clients using the stateless MCP revision such as claude.ai. On a Raspberry
  Pi each request took several seconds and claude.ai reported "the server is
  not responding". Requests now answer at once.
- Applying changes no longer restarts local servers whose command, arguments
  and environment did not change.
- The page shows when a local server is starting or has failed, with its error
  output. A failed server is restarted automatically.
- New per server option `isolated`: one process per client session, as
  before, for servers that need sampling or elicitation.
- ha-mcp template: direct URL of the integration (port 9584), `/readonly`
  hint, default name `maison` (ha-mcp tools already start with `ha_`).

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
