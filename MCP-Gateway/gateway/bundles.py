"""Catalogs of MCP servers from repositories: bundles, packages, remotes.

A repository publishes a catalog in the shape of the MCP Registry API
(GET /v0.1/servers): a list of standard server.json entries. Each entry is
installed from the first source the gateway can run:
  * an "mcpb" package: a .mcpb file (a zip with the server and its
    manifest.json, see https://github.com/modelcontextprotocol/mcpb) with its
    SHA-256, downloaded, checked and unpacked;
  * a "pypi" or "npm" package: run with uvx or npx, pinned to its version;
  * a remote (streamable-http or sse): its URL and headers.

A repository is given by URL:
  * https://github.com/<owner>/<repo>  its catalog.json on the default branch;
  * a URL ending with .json            that file;
  * anything else                      an MCP registry: <url>/v0.1/servers.

Installing a bundle downloads it, checks its SHA-256, unpacks it under
/data/bundles/<name>/<version> and turns its manifest into a template of the
page: the form comes from "user_config", the server entry from
"server.mcp_config". Packages and remotes become a template from their
standard inputs (environment variables, arguments, headers, URL variables).
The entry keeps a "bundle" key (repository, name, kind, version and the
settings given), which updates use.

Optional extras of a repository go in the "_meta" of a catalog entry:
summary_fr, description_fr, defaultName, deniedTools, replaces (ids of
templates of older add-on versions it replaces), formerNames (names the
entry had before: servers installed under one of them are still found and
updated, and take the new name with the update) and fields
({id: {label: {en, fr}, help: {en, fr}, type}}).

A repository that answers 404 or 410 is reported as missing: the servers
installed from it keep running, and the page says that they no longer get
updates.

Standard library only.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

DEFAULT_REPOS = ["https://github.com/nidobyte-fr/mcp-bundles"]
# Former addresses of repositories that moved: a list of repositories, an
# installed server or a request that still names one is read as the new one.
REPO_ALIASES = {"https://github.com/MrTh0m/mcp-bundles": "https://github.com/nidobyte-fr/mcp-bundles"}


def canonical_repo(url: str) -> str:
    url = str(url or "").strip().rstrip("/")
    for old, new in REPO_ALIASES.items():
        if url.lower() == old.lower():
            return new
    return url
CATALOG_TTL = 600
MAX_CATALOG = 5 * 1024 * 1024
MAX_BUNDLE = 100 * 1024 * 1024
MAX_UNPACKED = 300 * 1024 * 1024
MAX_FILES = 5000
TIMEOUT = 30
NAME_RE = re.compile(r"[^a-z0-9-]+")
VAR_RE = re.compile(r"\$\{([^}]+)\}")
GITHUB_RE = re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")


class BundleError(Exception):
    """A request the bundle store refuses, with a message for the page.
    `status` is the HTTP status of a failed download, when there is one."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


# A repository whose catalog answers one of these no longer exists.
MISSING_STATUSES = (404, 410)


def former_names(item: dict[str, Any]) -> list[str]:
    names = (item.get("meta") or {}).get("formerNames")
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def owner_of(url: str) -> str:
    """Who publishes an address: the GitHub owner, or the host name."""
    match = re.match(r"^https?://github\.com/([\w.-]+)", str(url or ""), re.I)
    if match:
        return match.group(1)
    host = urllib.parse.urlparse(str(url or "")).hostname or ""
    return host[4:] if host.startswith("www.") else host


def author_of(server: dict[str, Any], meta: dict[str, Any], repo: str) -> dict[str, Any]:
    """Author of a catalog entry, for the page: "own" when the code comes from
    the repository of the catalog itself, otherwise the project it points to
    (an "author" in its _meta, or its website)."""
    declared = meta.get("author")
    if isinstance(declared, dict) and declared.get("name"):
        return {"name": str(declared["name"]), "url": str(declared.get("url") or ""),
                "own": bool(declared.get("own"))}
    website = str(server.get("websiteUrl") or "")
    source = str((server.get("repository") or {}).get("url") or "")
    homes = tuple(u.rstrip("/").lower() + "/" for u in [repo, *(old for old, new in REPO_ALIASES.items() if new == repo)])
    for url in (website, source):
        if url and not (url.rstrip("/").lower() + "/").startswith(homes):
            return {"name": owner_of(url), "url": url, "own": False}
    return {"name": owner_of(repo), "url": repo, "own": True}


def slug(name: str) -> str:
    """Folder name of a bundle: the last part of its registry name."""
    return NAME_RE.sub("-", name.rsplit("/", 1)[-1].lower()).strip("-") or "bundle"


def version_key(version: str) -> tuple:
    """Sort key of a semantic version: a pre-release comes before its release."""
    main, _, pre = str(version or "0").split("+", 1)[0].partition("-")
    numbers = tuple(int(p) if p.isdigit() else 0 for p in main.split("."))
    numbers += (0,) * (3 - len(numbers))
    extra = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split(".")) if pre else ()
    return numbers, 0 if pre else 1, extra


def catalog_url(repo: str) -> str:
    match = GITHUB_RE.match(repo)
    if match:
        return f"https://raw.githubusercontent.com/{match.group(1)}/{match.group(2)}/HEAD/catalog.json"
    if urllib.parse.urlparse(repo).path.endswith(".json"):
        return repo
    return repo.rstrip("/") + "/v0.1/servers?version=latest&limit=100"


# Tests serve catalogs from a local http server; never set outside tests.
ALLOWED_PREFIXES = ("https://",)


def fetch(url: str, limit: int, opener=urllib.request.urlopen) -> bytes:
    if not url.startswith(ALLOWED_PREFIXES):
        raise BundleError(f"only https addresses are accepted: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "mcp-gateway", "Accept": "*/*"})
    try:
        with opener(request, timeout=TIMEOUT) as response:
            data = response.read(limit + 1)
    except urllib.error.HTTPError as err:
        raise BundleError(f"cannot download {url}: HTTP {err.code} {err.reason}", status=err.code) from None
    except OSError as err:
        raise BundleError(f"cannot download {url}: {getattr(err, 'reason', err)}") from None
    if len(data) > limit:
        raise BundleError(f"{url} is too large")
    return data


class Store:
    def __init__(self, data_dir: Path, opener=urllib.request.urlopen, log=lambda message: None) -> None:
        self.data_dir = data_dir
        self.root = data_dir / "bundles"
        self.repos_file = data_dir / "bundle_repositories.json"
        self.opener = opener
        self.log = log
        self.lock = threading.Lock()
        self._cache: dict[str, Any] = {}
        self._cache_at: float | None = None
        self._missing: set[str] = set()  # repositories last seen missing, logged once

    # ----------------------------------------------------------- repositories

    def repositories(self) -> list[str]:
        try:
            repos = json.loads(self.repos_file.read_text(encoding="utf-8")).get("repositories")
            return list(dict.fromkeys(canonical_repo(r) for r in repos if isinstance(r, str)))
        except (OSError, ValueError, AttributeError):
            return list(DEFAULT_REPOS)

    def _save_repositories(self, repos: list[str]) -> None:
        self.repos_file.write_text(json.dumps({"repositories": repos}, indent=2) + "\n", encoding="utf-8")
        self._cache_at: float | None = None

    def add_repository(self, url: str) -> None:
        url = canonical_repo(url)
        if not url.startswith(ALLOWED_PREFIXES):
            raise BundleError("a repository address starts with https://")
        repos = self.repositories()
        if url in repos:
            raise BundleError("this repository is already in the list")
        self._save_repositories(repos + [url])

    def remove_repository(self, url: str) -> None:
        url = canonical_repo(url)
        repos = self.repositories()
        if url not in repos:
            raise BundleError("unknown repository")
        self._save_repositories([r for r in repos if r != url])

    # ---------------------------------------------------------------- catalog

    def _read_catalog(self, repo: str) -> list[dict[str, Any]]:
        data = json.loads(fetch(catalog_url(repo), MAX_CATALOG, self.opener))
        entries = data.get("servers") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise BundleError("no server list in this catalog")
        items = []
        for entry in entries:
            server = entry.get("server") if isinstance(entry, dict) and "server" in entry else entry
            if not isinstance(server, dict) or not server.get("name"):
                continue
            metas = (entry.get("_meta") or {}) if isinstance(entry, dict) else {}
            meta = next((v for k, v in metas.items() if isinstance(v, dict) and not k.startswith("io.modelcontextprotocol.")), {})
            source = pick_source(server)
            item = {
                "repo": repo,
                "trusted": repo in DEFAULT_REPOS,
                "name": server["name"],
                "title": server.get("title") or server["name"].rsplit("/", 1)[-1],
                "description": server.get("description") or "",
                "descriptionFr": meta.get("summary_fr") or "",
                "version": str(server.get("version") or ""),
                "website": server.get("websiteUrl") or (server.get("repository") or {}).get("url") or "",
                "author": author_of(server, meta, repo),
                "installable": source is not None,
                "kind": source[0] if source else "",
                "meta": meta,
            }
            if source is None:
                packages = [p for p in server.get("packages") or [] if isinstance(p, dict)]
                kinds = sorted({str(p.get("registryType")) for p in packages} | (
                    {"remote"} if server.get("remotes") else set()))
                item["notInstallable"] = ", ".join(kinds) or "no package"
            elif source[0] == "mcpb":
                item["package"] = {"url": source[1]["identifier"], "sha256": str(source[1]["fileSha256"]).lower()}
            else:
                item["source"] = source[1]
            items.append(item)
        return items

    def catalog(self, refresh: bool = False) -> dict[str, Any]:
        with self.lock:
            if refresh or self._cache_at is None or time.monotonic() - self._cache_at > CATALOG_TTL:
                repos, items = [], []
                for repo in self.repositories():
                    try:
                        found = self._read_catalog(repo)
                        repos.append({"url": repo, "ok": True, "count": len(found), "trusted": repo in DEFAULT_REPOS})
                        items.extend(found)
                        self._missing.discard(repo)
                    except (BundleError, ValueError) as err:
                        missing = getattr(err, "status", None) in MISSING_STATUSES
                        repos.append({"url": repo, "ok": False, "missing": missing, "error": str(err),
                                      "trusted": repo in DEFAULT_REPOS})
                        if missing and repo not in self._missing:
                            self.log(f"bundle repository {repo} not found: the servers installed from it "
                                     "keep running but no longer get updates")
                        (self._missing.add if missing else self._missing.discard)(repo)
                self._cache = {"repositories": repos, "items": items, "aliases": dict(REPO_ALIASES)}
                self._cache_at = time.monotonic()
            return self._cache

    def find(self, repo: str, name: str) -> dict[str, Any]:
        repo = canonical_repo(repo)
        catalog = self.catalog()
        state = next((r for r in catalog.get("repositories", []) if r["url"] == repo), None)
        if state is None:
            raise BundleError(f"{repo} is no longer in the list of repositories")
        if not state["ok"]:
            raise BundleError(f"the repository {repo} is not found: no update is possible" if state.get("missing")
                              else f"the repository {repo} cannot be read now: {state['error']}")
        items = [i for i in catalog.get("items", []) if i["repo"] == repo]
        for item in items:
            if item["name"] == name:
                return item
        for item in items:  # renamed: the name it had before
            if name in former_names(item):
                return item
        raise BundleError(f"{name} is not in the catalog of {repo}")

    # ---------------------------------------------------------------- install

    def _unpack(self, data: bytes, target: Path) -> None:
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            raise BundleError("the bundle is not a zip file") from None
        members = archive.infolist()
        if len(members) > MAX_FILES or sum(m.file_size for m in members) > MAX_UNPACKED:
            raise BundleError("the bundle is too large once unpacked")
        tmp = target.with_name(target.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        root = tmp.resolve()
        for member in members:
            name = member.filename
            path = (tmp / name).resolve()
            mode = member.external_attr >> 16
            if name.startswith(("/", "\\")) or ".." in Path(name).parts or not str(path).startswith(str(root)):
                shutil.rmtree(tmp, ignore_errors=True)
                raise BundleError(f"unsafe path in the bundle: {name}")
            if stat.S_ISLNK(mode):
                shutil.rmtree(tmp, ignore_errors=True)
                raise BundleError(f"links are not accepted in a bundle: {name}")
            if member.is_dir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as src, open(path, "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.chmod(path, 0o755 if mode & 0o111 else 0o644)
        shutil.rmtree(target, ignore_errors=True)
        os.replace(tmp, target)

    def install(self, repo: str, name: str) -> dict[str, Any]:
        """Return the page template of a catalog entry; a bundle is first
        downloaded, checked and unpacked."""
        item = self.find(repo, name)
        if not item["installable"]:
            raise BundleError(f"{item['title']} has nothing the gateway can run ({item.get('notInstallable')})")
        if item["kind"] != "mcpb":
            return registry_template(item, self.data_dir)
        data = fetch(item["package"]["url"], MAX_BUNDLE, self.opener)
        sha256 = hashlib.sha256(data).hexdigest()
        if sha256 != item["package"]["sha256"]:
            raise BundleError(f"the file of {item['title']} does not match the SHA-256 of the catalog: not installed")
        target = self.root / slug(item["name"]) / item["version"]
        self._unpack(data, target)
        try:
            template = make_template(target, self.data_dir, item, sha256)
            _apply_meta(template, item)
        except BundleError:
            shutil.rmtree(target, ignore_errors=True)
            raise
        self.log(f"bundle {item['title']} {item['version']} installed from {repo} (SHA-256 checked)")
        return template

    def updated_entry(self, entry: dict[str, Any]) -> dict[str, Any]:
        """The entry of a server moved to the latest version of its bundle,
        with its settings and everything set on the page kept."""
        bundle = entry.get("bundle") or {}
        item = self.find(bundle.get("repo", ""), bundle.get("name", ""))
        if version_key(item["version"]) <= version_key(bundle.get("version", "")):
            raise BundleError(f"{item['title']} is already up to date")
        template = self.install(bundle["repo"], bundle["name"])
        config = dict(bundle.get("config") or {})
        values = {f["id"]: config.get(f["id"], str(f.get("default", "")).lower() if f["type"] == "bool"
                                      else f.get("default", "")) for f in template["fields"]}
        new = fill(template["entry"], values)
        keep = {k: v for k, v in entry.items() if k not in ENTRY_KEYS}
        return {**new, **keep}

    def settings_template(self, entry: dict[str, Any]) -> dict[str, Any]:
        """The template (fields and entry) of the version a server runs, to
        change its settings with the form it was installed with."""
        bundle = entry.get("bundle") if isinstance(entry, dict) else None
        if not isinstance(bundle, dict) or not bundle.get("repo") or not bundle.get("name"):
            raise BundleError("this server does not come from a catalog")
        kind = bundle.get("kind") or "mcpb"
        base = {"repo": canonical_repo(bundle["repo"]), "name": bundle["name"], "title": bundle.get("title") or bundle["name"],
                "version": bundle.get("version", ""), "description": "",
                "trusted": canonical_repo(bundle["repo"]) in DEFAULT_REPOS}
        if kind == "mcpb":
            folder = Path(str(bundle.get("dir") or ""))
            if not folder.is_dir() or self.root not in folder.parents:
                raise BundleError("the files of this bundle are missing: update or install it again")
            return make_template(folder, self.data_dir, base, str(bundle.get("sha256") or ""))
        item = dict(self.find(bundle["repo"], bundle["name"]))
        source = json.loads(json.dumps(item.get("source") or {}))
        if kind in ("pypi", "npm"):
            source["version"] = base["version"]  # the version it runs, not the latest
        item.update(version=base["version"], source=source)
        return registry_template(item, self.data_dir)

    def migrate(self, servers: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Entries made from the templates of older add-on versions, moved to
        the catalog entry that replaces their template: name -> new entry.
        The settings are read back from the old entry; the choices made on
        the page are kept. Entries that cannot be moved are left as they are."""
        moved = {}
        pending = {n: s for n, s in servers.items()
                   if isinstance(s, dict) and isinstance(s.get("template"), str) and not s.get("bundle")}
        if not pending:
            return moved
        items = self.catalog().get("items", [])
        for name, old in pending.items():
            item = next((i for i in items if old["template"] in ((i.get("meta") or {}).get("replaces") or [])
                         and i["installable"]), None)
            if item is None:
                continue
            try:
                template = self.install(item["repo"], item["name"])
            except BundleError as err:
                self.log(f"[{name}] cannot move to {item['title']} from {item['repo']}: {err}")
                continue
            values = read_values(template, old)
            new = fill(template["entry"], values)
            keep = {k: v for k, v in old.items() if k not in ENTRY_KEYS + ("template",)}
            moved[name] = {**new, **keep}
            self.log(f"[{name}] moved from the built-in template '{old['template']}' to "
                     f"{item['title']} {item['version']} of {item['repo']}")
        return moved

    def cleanup(self, servers: dict[str, Any], grace: float = 3600) -> None:
        """Delete the unpacked bundles no server uses any more. A bundle
        unpacked less than `grace` seconds ago is kept: its server may still
        be in the add form."""
        used = {str((s.get("bundle") or {}).get("dir")) for s in servers.values() if isinstance(s, dict)}
        if not self.root.exists():
            return
        for folder in self.root.glob("*/*"):
            if folder.is_dir() and str(folder) not in used and not folder.name.endswith(".tmp") \
                    and time.time() - folder.stat().st_mtime >= grace:
                shutil.rmtree(folder, ignore_errors=True)
                self.log(f"bundle folder {folder.relative_to(self.root)} removed (no server uses it)")
        for parent in self.root.glob("*"):
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()


# ------------------------------------------------------------------ templates

# Keys of an entry that come from its catalog entry; the others are choices
# made on the page (read-only, tools, denied tools...) and are kept.
ENTRY_KEYS = ("command", "args", "env", "url", "type", "headers", "bundle")
BRACES_RE = re.compile(r"\{([A-Za-z_][\w.-]*)\}")


def declared_tools(entry: Any) -> list[str]:
    """Tool names a bundle declares in its manifest (all its tools, writes
    included, whatever its settings), or [] for other servers."""
    bundle = entry.get("bundle") if isinstance(entry, dict) else None
    if not isinstance(bundle, dict) or (bundle.get("kind") or "mcpb") != "mcpb" or not bundle.get("dir"):
        return []
    try:
        manifest = json.loads((Path(str(bundle["dir"])) / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(t["name"]) for t in manifest.get("tools") or [] if isinstance(t, dict) and t.get("name")]


def pick_source(server: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The source of a server.json the gateway runs: (kind, package/remote)."""
    packages = [p for p in server.get("packages") or [] if isinstance(p, dict)]
    for package in packages:
        if package.get("registryType") == "mcpb" and package.get("fileSha256") \
                and str(package.get("identifier", "")).startswith(ALLOWED_PREFIXES):
            return "mcpb", package
    for registry in ("pypi", "npm"):
        for package in packages:
            transport = (package.get("transport") or {}).get("type", "stdio")
            if package.get("registryType") == registry and package.get("identifier") and package.get("version") \
                    and transport == "stdio":
                return registry, package
    for remote in server.get("remotes") or []:
        if isinstance(remote, dict) and remote.get("type") in ("streamable-http", "sse") and remote.get("url"):
            return "remote", remote
    return None


def _input_field(fid: str, spec: dict[str, Any], meta: dict[str, Any], label: str = "") -> dict[str, Any]:
    """A field of the page from a standard input of server.json."""
    extra = (meta.get("fields") or {}).get(fid) or {}
    default = spec.get("default")
    if extra.get("type"):
        ftype = extra["type"]
    elif spec.get("format") == "boolean":
        ftype = "bool"
    elif spec.get("isSecret"):
        ftype = "password"
    elif str(default or spec.get("placeholder") or "").startswith(("http://", "https://")):
        ftype = "url"
    else:
        ftype = "text"
    description = str(spec.get("description") or "")
    field: dict[str, Any] = {"id": fid, "type": ftype, "required": bool(spec.get("isRequired"))}
    if extra.get("label"):
        field["label"] = extra["label"]
        help_text = extra.get("help")
    else:
        text = description or label or fid
        field["label"] = {"en": text, "fr": text}
        help_text = extra.get("help")
    if help_text:
        field["help"] = help_text
    if default is not None:
        field["default"] = str(default).lower() == "true" if ftype == "bool" else str(default)
    if spec.get("placeholder"):
        field["placeholder"] = str(spec["placeholder"])
    if spec.get("choices"):
        field["choices"] = [str(c) for c in spec["choices"]]
    return field


def registry_template(item: dict[str, Any], home: Path) -> dict[str, Any]:
    """A template of the page from a pypi/npm package or a remote."""
    kind, source = item["kind"], item["source"]
    meta = item.get("meta") or {}
    fields: dict[str, dict[str, Any]] = {}

    def value_of(spec: dict[str, Any], fid: str, label: str = "") -> str:
        """The text of an input: its fixed value with {variables} as fields,
        or a field of its own."""
        if "value" in spec:
            variables = spec.get("variables") or {}

            def one(match: re.Match) -> str:
                var = match.group(1)
                if var in variables:
                    fields.setdefault(var, _input_field(var, variables[var], meta, var))
                    return "{{" + var + "}}"
                return match.group(0)
            return BRACES_RE.sub(one, str(spec["value"]).replace("${HOME}", str(home)))
        fields.setdefault(fid, _input_field(fid, spec, meta, label))
        return "{{" + fid + "}}"

    entry: dict[str, Any] = {}
    if kind in ("pypi", "npm"):
        args = []
        for arg in source.get("packageArguments") or []:
            if not isinstance(arg, dict):
                continue
            if arg.get("type") == "named":
                fid = re.sub(r"\W+", "_", str(arg.get("name", "")).lstrip("-")).lower() or "arg"
                args += [str(arg["name"]), value_of(arg, fid, str(arg["name"]))]
            else:
                fid = str(arg.get("valueHint") or "arg")
                args.append(value_of(arg, fid, fid))
        identifier, version = str(source["identifier"]), str(source["version"])
        if kind == "pypi":
            entry["command"], entry["args"] = "uvx", [f"{identifier}=={version}", *args]
        else:
            entry["command"], entry["args"] = "npx", ["-y", f"{identifier}@{version}", *args]
        env = {}
        for var in source.get("environmentVariables") or []:
            if isinstance(var, dict) and var.get("name"):
                env[str(var["name"])] = value_of(var, str(var["name"]).lower())
        if env:
            entry["env"] = env
    else:
        variables = source.get("variables") or {}
        url = str(source["url"])
        for var in BRACES_RE.findall(url):
            if var in variables:
                fields.setdefault(var, _input_field(var, variables[var], meta, var))
        entry["url"] = BRACES_RE.sub(lambda m: "{{" + m.group(1) + "}}" if m.group(1) in variables else m.group(0), url)
        entry["type"] = "http" if source["type"] == "streamable-http" else "sse"
        headers = {}
        for header in source.get("headers") or []:
            if isinstance(header, dict) and header.get("name"):
                fid = re.sub(r"\W+", "_", str(header["name"])).lower()
                headers[str(header["name"])] = value_of(header, fid, str(header["name"]))
        if headers:
            entry["headers"] = headers
    field_list = list(fields.values())
    entry["bundle"] = {
        "repo": item["repo"], "name": item["name"], "title": item["title"], "kind": kind,
        "version": item["version"], "config": {f["id"]: "{{" + f["id"] + "}}" for f in field_list},
    }
    template = {
        "id": "bundle:" + item["name"],
        "name": item["title"],
        "description": {"en": item["description"], "fr": item.get("descriptionFr") or item["description"]},
        "homepage": item.get("website") or item["repo"],
        "defaultName": slug(item["name"]),
        "fields": field_list,
        "entry": entry,
        "bundle": {"version": item["version"], "trusted": item["trusted"], "repo": item["repo"], "kind": kind},
    }
    _apply_meta(template, item)
    return template


def _apply_meta(template: dict[str, Any], item: dict[str, Any]) -> None:
    """The extras of a catalog entry: longer descriptions, name, denied tools."""
    meta = item.get("meta") or {}
    if meta.get("description_fr"):
        template["description"]["fr"] = meta["description_fr"]
    if meta.get("description_en"):
        template["description"]["en"] = meta["description_en"]
    if meta.get("defaultName"):
        template["defaultName"] = slug(str(meta["defaultName"]))
    denied = meta.get("deniedTools")
    if isinstance(denied, list) and all(isinstance(d, str) for d in denied):
        template["entry"]["deniedTools"] = list(denied)


def read_values(template: dict[str, Any], old: dict[str, Any]) -> dict[str, str]:
    """Read the settings of a template back from an existing entry: each
    templated text of the template is matched with the same place in the old
    entry (env and headers by name, URL, arguments by position)."""
    values: dict[str, str] = {}
    pattern = re.compile(r"\{\{(\w+)\}\}")

    def match(tpl: Any, real: Any) -> None:
        if not isinstance(tpl, str) or not isinstance(real, str) or "{{" not in tpl:
            return
        parts, names = [], []
        last = 0
        for m in pattern.finditer(tpl):
            parts.append(re.escape(tpl[last:m.start()]))
            parts.append("(.*)")
            names.append(m.group(1))
            last = m.end()
        parts.append(re.escape(tpl[last:]))
        found = re.fullmatch("".join(parts), real, re.S)
        if found:
            for key, val in zip(names, found.groups()):
                values.setdefault(key, val)

    entry = template["entry"]
    for section in ("env", "headers"):
        for key, tpl in (entry.get(section) or {}).items():
            match(tpl, (old.get(section) or {}).get(key))
    match(entry.get("url"), old.get("url"))
    new_args, old_args = entry.get("args") or [], old.get("args") or []
    if len(new_args) == len(old_args):
        for tpl, real in zip(new_args, old_args):
            match(tpl, real)
    for field in template["fields"]:
        if field["id"] not in values:
            default = field.get("default", "")
            values[field["id"]] = str(default).lower() if field["type"] == "bool" else str(default)
    return values


def fill(value: Any, values: dict[str, str]) -> Any:
    if isinstance(value, str):
        return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values.get(m.group(1), "")), value)
    if isinstance(value, list):
        return [fill(v, values) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, values) for k, v in value.items()}
    return value


def _locale(folder: Path, manifest: dict[str, Any], locale: str) -> dict[str, Any]:
    resources = str((manifest.get("localization") or {}).get("resources") or "mcpb-resources/${locale}.json")
    path = (folder / resources.replace("${locale}", locale)).resolve()
    if not str(path).startswith(str(folder.resolve())):
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _field(key: str, spec: dict[str, Any], fr: dict[str, Any]) -> dict[str, Any]:
    kind = spec.get("type")
    default = spec.get("default")
    if kind == "boolean":
        ftype = "bool"
    elif spec.get("sensitive"):
        ftype = "password"
    elif isinstance(default, str) and default.startswith(("http://", "https://")):
        ftype = "url"
    else:
        ftype = "text"
    field = {"id": key, "type": ftype, "required": bool(spec.get("required")),
             "label": {"en": spec.get("title") or key, "fr": fr.get("title") or spec.get("title") or key}}
    if spec.get("description"):
        field["help"] = {"en": spec["description"], "fr": fr.get("description") or spec["description"]}
    if default is not None:
        field["default"] = bool(default) if ftype == "bool" else str(default)
    return field


def make_template(folder: Path, home: Path, item: dict[str, Any], sha256: str) -> dict[str, Any]:
    """Turn an unpacked bundle into a template of the page (fields + entry)."""
    try:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BundleError("the bundle has no readable manifest.json") from None
    server = manifest.get("server") or {}
    platforms = (manifest.get("compatibility") or {}).get("platforms")
    if platforms and "linux" not in platforms:
        raise BundleError(f"{item['title']} does not run on Linux ({', '.join(platforms)})")
    kind = server.get("type")
    config = dict(server.get("mcp_config") or {})
    config.update((config.pop("platform_overrides", None) or {}).get("linux") or {})
    entry_point = str(server.get("entry_point") or "")
    if kind == "uv":
        command = "uv"
        args = ["run", "--quiet", "--project", "${__dirname}", "python", "${__dirname}/" + entry_point]
    elif kind in ("python", "node", "binary"):
        command = str(config.get("command") or {"python": "python3", "node": "node"}.get(kind, entry_point))
        args = [str(a) for a in config.get("args") or []]
        if kind == "python" and command in ("python", "python3"):
            command = "python3"
        if kind == "binary" and not command.startswith(("/", "${")):
            command = "${__dirname}/" + command
    else:
        raise BundleError(f"unsupported bundle type: {kind!r}")
    env = {str(k): str(v) for k, v in (config.get("env") or {}).items()}

    user_config = manifest.get("user_config") or {}

    def resolve(text: str) -> str:
        def one(match: re.Match) -> str:
            key = match.group(1)
            if key == "__dirname":
                return str(folder)
            if key in ("HOME", "DESKTOP", "DOCUMENTS", "DOWNLOADS"):
                return str(home)
            if key in ("/", "pathSeparator"):
                return os.sep
            if key.startswith("user_config."):
                name = key.split(".", 1)[1]
                if name in user_config:
                    return "{{" + name + "}}"
            return match.group(0)
        return VAR_RE.sub(one, text)

    if kind == "binary":
        binary = Path(resolve(command))
        if binary.exists():
            binary.chmod(binary.stat().st_mode | 0o111)
    if kind == "python":
        need = str(((manifest.get("compatibility") or {}).get("runtimes") or {}).get("python") or "")
        match = re.match(r">=\s*(\d+)\.(\d+)", need)
        if match and sys.version_info[:2] < (int(match.group(1)), int(match.group(2))):
            raise BundleError(f"{item['title']} needs Python {need}, the add-on has {sys.version.split()[0]}")

    fr = _locale(folder, manifest, "fr-FR")
    fr_fields = fr.get("user_config") or {}
    fields = [_field(k, v, fr_fields.get(k) or {}) for k, v in user_config.items() if isinstance(v, dict)]
    entry: dict[str, Any] = {"command": resolve(command), "args": [resolve(a) for a in args]}
    if env:
        entry["env"] = {k: resolve(v) for k, v in env.items()}
    entry["bundle"] = {
        "repo": item["repo"], "name": item["name"], "title": manifest.get("display_name") or item["title"],
        "version": str(manifest.get("version") or item["version"]), "sha256": sha256, "dir": str(folder), "kind": "mcpb",
        "config": {f["id"]: "{{" + f["id"] + "}}" for f in fields},
    }
    description = {"en": manifest.get("description") or item["description"],
                    "fr": fr.get("description") or manifest.get("description") or item["description"]}
    return {
        "id": "bundle:" + item["name"],
        "name": manifest.get("display_name") or item["title"],
        "description": description,
        "homepage": manifest.get("homepage") or item.get("website") or item["repo"],
        "defaultName": slug(manifest.get("name") or item["name"]),
        "fields": fields,
        "entry": entry,
        "bundle": {"version": entry["bundle"]["version"], "trusted": item["trusted"], "repo": item["repo"], "kind": "mcpb",
                   "tools": len(manifest.get("tools") or [])},
    }
