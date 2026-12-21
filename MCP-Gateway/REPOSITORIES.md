# Publishing servers for MCP Gateway

MCP Gateway installs servers from GitHub repositories, from catalogs and
from the official MCP Registry. This page says how to publish a repository
the gateway can read, and how the gateway shows what it finds.

[nidobyte-fr/mcp-bundles](https://github.com/nidobyte-fr/mcp-bundles) is a
complete example: bundles, reference servers and connection helps, with a
build script that writes its catalog.

## What the gateway reads

| You publish | The user gives | The gateway reads |
|---|---|---|
| A catalog of several servers | `https://github.com/<owner>/<repo>` | `catalog.json` at the root of the default branch |
| A catalog hosted anywhere | its https URL, ending with `.json` | that file |
| A registry of your own | its https base URL | `<url>/v0.1/servers` (the MCP Registry API) |
| A single server | `https://github.com/<owner>/<repo>` | `server.json` at the root, or else the README |
| A server in the official MCP Registry | nothing | the catalog search finds it |

Only https addresses are accepted. Only the default repository of the add-on
is marked **verified**; any other source is **not verified**, and installing
a bundle or a package from it asks for a confirmation.

## Three kinds of entries

Each entry is a standard
[`server.json`](https://github.com/modelcontextprotocol/registry/blob/main/docs/reference/server-json/generic-server-json.md)
(schema `https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json`).
The gateway installs it from the first source it can run, in this order:

1. **Bundle**: a package with `"registryType": "mcpb"`, an https
   `identifier` (the `.mcpb` file, a GitHub release asset for instance) and
   its `fileSha256`. The gateway downloads the file, checks its SHA-256
   (a file that does not match is not installed), unpacks it and runs it.
2. **Package**: a `pypi` or `npm` package with an exact `version` and the
   `stdio` transport. The gateway runs it with `uvx <name>==<version>` or
   `npx -y <name>@<version>`. Its fingerprint is not checked: it is the code
   of its author, downloaded from PyPI or npm.
3. **Remote**: a `remotes` entry (`streamable-http`, or `sse`) with its URL
   and headers. Nothing runs in the gateway.

Packages from other registries (`oci`, `nuget`...) are not supported: an
entry with only those is shown as not installable.

## A catalog

`catalog.json` has the shape of the answer of the MCP Registry API
(`GET /v0.1/servers`):

```json
{
  "servers": [
    { "server": { "...": "a server.json" }, "_meta": { "your.namespace": { "...": "extras" } } }
  ],
  "metadata": { "count": 1 }
}
```

The extras of an entry go under one key of its `_meta`, any name that does
not start with `io.modelcontextprotocol.` (for example the reverse domain of
your repository). They are all optional.

| Key | Effect |
|---|---|
| `summary_fr` | French text of the card (the `description` of the server is the English one) |
| `description_en`, `description_fr` | Longer description in the install form |
| `defaultName` | Name proposed for the server in the gateway |
| `fields` | Labels, help and type of the inputs: `{"<variable>": {"label": {"en", "fr"}, "help": {"en", "fr"}, "type": "url"}}` (packages and remotes; a bundle takes them from its manifest) |
| `deniedTools` | Tool name patterns hidden when the server is added (`"*delete*"`) |
| `changelog` | Notes of each version, shown before an update: `[{"version", "date", "en": [...], "fr": [...]}]` |
| `changelogUrl` | Link to the release notes of the project, when there is no `changelog` |
| `formerNames` | Names the entry had before: servers installed under one of them still find their updates |
| `author` | `{"name", "url"}`: who wrote the code, when the addresses of the entry do not say it |
| `stage` | How far the server is tested: `experimental`, `beta` or `stable`; the catalog shows the first two on the card |

### How the gateway sorts the entries of a catalog

In the catalog, the entries of a repository are grouped by who wrote them,
found from `websiteUrl` (or `repository.url`, or `author`):

- **Code of this repository**: the address is in the repository itself.
  Use this for the bundles you build.
- **Third-party code listed by this repository**: a bundle or a package
  whose address points elsewhere. The card says whose code it runs. Set
  `websiteUrl` to the project of its author.
- **Connection helps**: a remote whose address points elsewhere. Nothing
  runs in the gateway; the entry says what to fill in to reach the server
  of its editor.

### Bundle

Build the `.mcpb` with the [MCPB tools](https://github.com/modelcontextprotocol/mcpb)
(manifest version 0.3), publish it as a release asset, and point the entry
to it:

```json
{
  "server": {
    "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
    "name": "io.github.you/weather",
    "title": "Weather",
    "description": "Forecasts of a weather station; changes optional",
    "version": "1.2.0",
    "websiteUrl": "https://github.com/you/your-catalog/tree/main/bundles/weather",
    "packages": [{
      "registryType": "mcpb",
      "identifier": "https://github.com/you/your-catalog/releases/download/weather-v1.2.0/weather-1.2.0.mcpb",
      "version": "1.2.0",
      "fileSha256": "<sha-256 of the file>",
      "transport": { "type": "stdio" }
    }]
  },
  "_meta": { "io.github.you.catalog": { "changelog": [{ "version": "1.2.0", "date": "2026-12-21", "en": ["..."], "fr": ["..."] }] } }
}
```

What the gateway needs in the manifest of the bundle:

- `server.type`: `python`, `node`, `uv` or `binary` (a Linux binary);
  `mcp_config` gives the command, with `${__dirname}` for the bundle folder
  and `${user_config.<id>}` for the settings. `platform_overrides.linux` is
  applied.
- `compatibility.platforms`, when set, must include `linux`;
  `compatibility.runtimes.python` must accept the Python of the add-on.
- `user_config` becomes the install form: a `boolean` is a switch, a
  `sensitive` setting a hidden field, a setting whose default is an http(s)
  address a URL field, any other one a text field (`title` is the label,
  `description` the help). French labels come from
  `mcpb-resources/fr-FR.json` (see `localization` in the MCPB format).
- `tools`: list every tool, writes included, even those your server only
  exposes when a setting allows it. The diagnostic of the gateway shows the
  declared tools a server does not expose.
- Annotate the tools themselves (`readOnlyHint`, `destructiveHint`): the
  gateway classes each tool as a read or a write from them, for its
  read-only access.

Publish a new version with a new file and a new SHA-256: never replace the
file of a published version.

### Third-party package

Pin the exact version, and give each setting as an input with its
variables:

```json
{
  "server": {
    "name": "io.github.you/nas-tools",
    "title": "NAS tools",
    "description": "Files and health of a NAS (by its author)",
    "version": "1.10.0",
    "websiteUrl": "https://github.com/author/nas-mcp",
    "packages": [{
      "registryType": "pypi",
      "identifier": "nas-mcp",
      "version": "1.10.0",
      "transport": { "type": "stdio" },
      "environmentVariables": [
        { "name": "NAS_URL", "value": "{url}", "isRequired": true,
          "variables": { "url": { "description": "NAS address.", "isRequired": true, "placeholder": "https://192.168.1.10:5001" } } },
        { "name": "NAS_PASSWORD", "value": "{password}", "isRequired": true, "isSecret": true,
          "variables": { "password": { "description": "Password.", "isRequired": true, "isSecret": true } } }
      ]
    }]
  },
  "_meta": { "io.github.you.catalog": { "changelogUrl": "https://github.com/author/nas-mcp/releases", "deniedTools": ["*delete*"] } }
}
```

Each `{variable}` becomes a field of the install form; a variable with
`"format": "boolean"` becomes a switch. `packageArguments` work the same way
(`positional` or `named`). Raising `version` in the catalog is what offers
the update to the users.

### Connection help

For a server the user runs himself (on a local network, behind his own
domain), make the whole URL a variable:

```json
{
  "server": {
    "name": "io.github.you/home-server",
    "title": "Home server",
    "description": "The MCP server of a home server, reached by its URL and a token",
    "version": "1.0.0",
    "websiteUrl": "https://example.org/docs/mcp",
    "remotes": [{
      "type": "streamable-http",
      "url": "{url}",
      "variables": { "url": { "description": "Address of the MCP endpoint.", "isRequired": true, "default": "http://192.168.1.20:8123/mcp" } },
      "headers": [{ "name": "Authorization", "value": "Bearer {token}", "isRequired": true, "isSecret": true,
                    "variables": { "token": { "description": "Access token.", "isRequired": true, "isSecret": true } } }]
    }]
  }
}
```

The official MCP Registry accepts only remote servers reachable from the
Internet, so a catalog is the place for such an entry.

## A single server

A GitHub repository with no `catalog.json` is read as the repository of one
server:

1. **`server.json` at the root**, the file you publish to the official MCP
   Registry. Its version can stay a template (`{{VERSION}}`, `${VERSION}`):
   the gateway then takes the version and the packages of the same `name`
   from the official MCP Registry, or else the version of the latest GitHub
   release (its tag, without a leading `v`).
2. **Otherwise, the README.** The gateway reads its fenced code blocks
   (no language, or `json`, `jsonc`, `json5`) holding an `mcpServers` object,
   and proposes each server it can run: a `uvx` or `npx` command (the
   package, its arguments and its `env`) or a `url`. The user confirms one;
   its package is then taken at its latest version on PyPI or npm, pinned
   at install, and the updates are offered as usual. Settings the README
   does not show are added by the user in the **Advanced** part of the
   server, and kept by the updates.

A `server.json` gives the users a real install form (labels, secrets,
defaults): prefer it to the README.

## The official MCP Registry

The catalog search (3 letters or more) also looks in the
[official MCP Registry](https://registry.modelcontextprotocol.io) and shows
the servers no repository of the list already offers (same `name`, or one
of its `formerNames`). Each card shows the namespace of its publisher,
which the registry checks; bundles and packages from there are marked
**not verified** and ask for a confirmation, since their code runs in the
gateway. Publish there with
[`mcp-publisher`](https://modelcontextprotocol.io/registry/quickstart); a
bundle needs its `fileSha256`, as in a catalog.

If you publish both a catalog and registry entries, give them the same
`name`: users who added your catalog see the entry once, from your catalog,
with its extras.
