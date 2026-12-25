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
  * https://github.com/<owner>/<repo>  its catalog.json on the default branch,
                                       or, without one, the single server of
                                       the repository (see below);
  * a URL ending with .json            that file;
  * anything else                      an MCP registry: <url>/v0.1/servers.

The repository of a single server, with no catalog.json, is read from:
  1. its server.json at the root; a version left as a template
     ({{VERSION}}, ${VERSION}) is taken from the official MCP Registry by
     the server name, or else from the latest GitHub release;
  2. or else a declaration the user confirmed on the page, proposed from the
     configuration blocks of its README (uvx or npx command, or a URL); the
     version of its package is the latest one on PyPI or npm.

The official MCP Registry is not listed as a repository: the catalog
searches it (search_registry) for the servers no repository of the list
offers, and installs and updates them by name (lookup_registry).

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
REGISTRY = "https://registry.modelcontextprotocol.io"
PYPI_URL = "https://pypi.org/pypi/{}/json"
NPM_URL = "https://registry.npmjs.org/{}/latest"
GITHUB_API = "https://api.github.com/repos/{}/{}/releases/latest"
GITHUB_RAW = "https://raw.githubusercontent.com/{}/{}/HEAD/{}"
PLACEHOLDER_RE = re.compile(r"\$\{[A-Za-z_]+\}|\{\{[A-Za-z_]+\}\}")
PACKAGE_RE = re.compile(r"^(@[a-z0-9][\w.-]*/)?[A-Za-z0-9][\w.-]*$")
REGISTRY_TTL = 300
# Former addresses of repositories that moved: a list of repositories, an
# installed server or a request that still names one is read as the new one.
REPO_ALIASES = {"https://github.com/MrTh0m/mcp-bundles": "https://github.com/nidobyte-fr/mcp-bundles"}


# Namespace the entries of the default repository had before; the servers
# installed under it take the current name at start (Store.rename).
FORMER_NAMESPACE = "io.github.mrth0m/"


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
        self.declared_file = data_dir / "declared_servers.json"
        self._registry: dict[str, tuple[float, list[dict[str, Any]]]] = {}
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

    def add_repository(self, url: str, declaration: dict[str, Any] | None = None) -> None:
        """Add a repository; `declaration` is the server the user confirmed
        for the repository of a single server with no server.json."""
        url = canonical_repo(url)
        if not url.startswith(ALLOWED_PREFIXES):
            raise BundleError("a repository address starts with https://")
        if url.rstrip("/").lower() == REGISTRY:
            raise BundleError("the official MCP Registry is not added as a repository: "
                              "type the name of a server in the search field of the catalog")
        repos = self.repositories()
        if url in repos:
            raise BundleError("this repository is already in the list")
        if declaration is not None:
            if not GITHUB_RE.match(url):
                raise BundleError("a server is declared for a GitHub repository only")
            self._save_declaration(url, clean_declaration(declaration, url))
        self._save_repositories(repos + [url])

    def remove_repository(self, url: str) -> None:
        url = canonical_repo(url)
        repos = self.repositories()
        if url not in repos:
            raise BundleError("unknown repository")
        self._save_repositories([r for r in repos if r != url])
        if url in self._declarations():
            self._save_declaration(url, None)

    def _declarations(self) -> dict[str, Any]:
        try:
            data = json.loads(self.declared_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_declaration(self, repo: str, server: dict[str, Any] | None) -> None:
        data = self._declarations()
        if server is None:
            data.pop(repo, None)
        else:
            data[repo] = server
        self.declared_file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        self._cache_at = None

    def probe(self, url: str) -> dict[str, Any] | None:
        """What adding a repository needs: None when the gateway can read it
        (catalog.json, server.json or a declaration), otherwise the servers
        proposed from its README, for the user to confirm."""
        url = canonical_repo(url)
        match = GITHUB_RE.match(url)
        if not match:
            return None
        owner, name = match.group(1), match.group(2)
        for file in ("catalog.json", "server.json"):
            try:
                fetch(GITHUB_RAW.format(owner, name, file), MAX_CATALOG, self.opener)
                return None
            except BundleError as err:
                if err.status not in MISSING_STATUSES:
                    raise
        if url in self._declarations():
            return None
        readme = self._readme(owner, name)
        return {"needsDeclaration": True, "repo": url, "proposals": proposals_from_readme(readme, url)}

    def _readme(self, owner: str, name: str) -> str:
        for file in ("README.md", "readme.md", "README.MD", "README"):
            try:
                return fetch(GITHUB_RAW.format(owner, name, file), MAX_CATALOG, self.opener).decode("utf-8", "replace")
            except BundleError as err:
                if err.status not in MISSING_STATUSES:
                    raise
        raise BundleError(f"https://github.com/{owner}/{name} not found, or without catalog.json, "
                          "server.json or README", status=404)

    # ---------------------------------------------------------------- catalog

    def _read_catalog(self, repo: str) -> list[dict[str, Any]]:
        try:
            data = json.loads(fetch(catalog_url(repo), MAX_CATALOG, self.opener))
        except BundleError as err:
            if err.status in MISSING_STATUSES and GITHUB_RE.match(repo):
                return self._read_single(repo)
            raise
        entries = data.get("servers") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise BundleError("no server list in this catalog")
        return self._items(entries, repo)

    def _read_single(self, repo: str) -> list[dict[str, Any]]:
        """The one server of a repository with no catalog.json."""
        owner, name = GITHUB_RE.match(repo).group(1), GITHUB_RE.match(repo).group(2)
        declared = self._declarations().get(repo)
        if isinstance(declared, dict):
            server, origin = json.loads(json.dumps(declared)), "readme"
        else:
            try:
                server = json.loads(fetch(GITHUB_RAW.format(owner, name, "server.json"), MAX_CATALOG, self.opener))
                origin = "server.json"
            except BundleError as err:
                if err.status not in MISSING_STATUSES:
                    raise
                self._readme(owner, name)  # 404 when the repository itself is gone
                raise BundleError("no catalog.json and no server.json: remove the repository and add it "
                                  "again to declare its server from its README") from None
        if not isinstance(server, dict) or not server.get("name"):
            raise BundleError("the server.json of this repository has no name")
        server, origin = self._resolve(server, owner, name, origin)
        server.setdefault("websiteUrl", repo)
        server["repository"] = {"url": repo, "source": "github"}
        meta = server.pop("_meta", None)
        items = self._items([{"server": server, "_meta": meta or {}}], repo)
        for item in items:
            item["single"] = origin
        return items

    def _resolve(self, server: dict[str, Any], owner: str, name: str, origin: str) -> tuple[dict[str, Any], str]:
        """A server.json with real versions: a templated version from the
        official MCP Registry or the latest release; the package of a
        declaration at its latest version on PyPI or npm."""
        text = json.dumps(server)
        if origin == "readme":
            for package in server.get("packages") or []:
                package["version"] = self.latest_package(package["registryType"], package["identifier"])
            versions = [p["version"] for p in server.get("packages") or []]
            server["version"] = versions[0] if versions else self._latest_release(owner, name) or "0"
            return server, origin
        if not PLACEHOLDER_RE.search(text) and server.get("version"):
            return server, origin
        published = self.registry_server(str(server["name"]))
        if published:
            for key in ("version", "packages", "remotes"):
                if key in published:
                    server[key] = published[key]
                else:
                    server.pop(key, None)
            return server, origin + "+registry"
        tag = self._latest_release(owner, name)
        if not tag:
            raise BundleError("the version of its server.json is a template, and neither the official MCP "
                              "Registry nor a GitHub release gives it")
        server = json.loads(PLACEHOLDER_RE.sub(tag, text))
        return server, origin + "+release"

    def _latest_release(self, owner: str, name: str) -> str:
        try:
            data = json.loads(fetch(GITHUB_API.format(owner, name), MAX_CATALOG, self.opener))
        except (BundleError, ValueError):
            return ""
        tag = str(data.get("tag_name") or "") if isinstance(data, dict) else ""
        return re.sub(r"^[^0-9]*", "", tag)

    def latest_package(self, kind: str, identifier: str) -> str:
        if not PACKAGE_RE.match(identifier):
            raise BundleError(f"invalid package name: {identifier}")
        url = (PYPI_URL if kind == "pypi" else NPM_URL).format(urllib.parse.quote(identifier, safe="@"))
        data = json.loads(fetch(url, MAX_CATALOG, self.opener))
        version = (data.get("info") or {}).get("version") if kind == "pypi" else data.get("version")
        if not version:
            raise BundleError(f"no version of {identifier} on {'PyPI' if kind == 'pypi' else 'npm'}")
        return str(version)

    # --------------------------------------------------------------- registry

    def _registry_query(self, query: str) -> list[dict[str, Any]]:
        """Latest versions of the servers of the official MCP Registry that
        match `query`, active ones only."""
        now = time.monotonic()
        cached = self._registry.get(query)
        if cached and now - cached[0] < REGISTRY_TTL:
            return cached[1]
        url = f"{REGISTRY}/v0.1/servers?search={urllib.parse.quote(query)}&version=latest&limit=100"
        data = json.loads(fetch(url, MAX_CATALOG, self.opener))
        servers = []
        for entry in data.get("servers") or [] if isinstance(data, dict) else []:
            server = entry.get("server") if isinstance(entry, dict) else None
            if not isinstance(server, dict) or not server.get("name"):
                continue
            official = ((entry.get("_meta") or {}).get("io.modelcontextprotocol.registry/official") or {})
            if official.get("status", "active") != "active":
                continue
            servers.append(server)
        self._registry[query] = (now, servers)
        if len(self._registry) > 200:
            self._registry.pop(next(iter(self._registry)))
        return servers

    def registry_server(self, name: str) -> dict[str, Any] | None:
        """The latest version of a server of the official MCP Registry, by name."""
        try:
            return next((s for s in self._registry_query(name) if s["name"] == name), None)
        except (BundleError, ValueError):
            return None

    def listed_names(self) -> set[str]:
        """Names (and former names) of the servers the repositories of the
        list already offer: the registry results leave them out."""
        names: set[str] = set()
        for item in self.catalog().get("items", []):
            names.add(item["name"])
            names.update(former_names(item))
        return names

    def search_registry(self, query: str) -> list[dict[str, Any]]:
        """Servers of the official MCP Registry the gateway can install:
        bundles (with their SHA-256), pypi and npm packages, and remotes.
        Those a repository of the list already offers are left out, so the
        catalog shows each server once, from the repository that lists it."""
        query = " ".join(str(query or "").split())[:80]
        if len(query) < 3:
            return []
        listed = self.listed_names()
        servers = [s for s in self._registry_query(query) if s["name"] not in listed]
        return [i for i in self._items([{"server": s} for s in servers], REGISTRY) if i["installable"]][:30]

    def lookup_registry(self, names: list[str]) -> list[dict[str, Any]]:
        """Latest versions in the official MCP Registry of installed servers
        that come from it, for their updates; unknown names are left out."""
        found = []
        for name in list(dict.fromkeys(str(n) for n in names if isinstance(n, str)))[:50]:
            server = self.registry_server(name)
            if server:
                found.extend(i for i in self._items([{"server": server}], REGISTRY) if i["installable"])
        return found

    def _items(self, entries: list[Any], repo: str) -> list[dict[str, Any]]:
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
            if repo == REGISTRY:
                item["author"] = {"name": server["name"].split("/", 1)[0], "own": False, "namespace": True,
                                  "url": server.get("websiteUrl") or (server.get("repository") or {}).get("url") or ""}
            items.append(item)
        return items

    def catalog(self, refresh: bool = False) -> dict[str, Any]:
        with self.lock:
            if refresh or self._cache_at is None or time.monotonic() - self._cache_at > CATALOG_TTL:
                if refresh:
                    self._registry.clear()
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
                self._cache = {"repositories": repos, "items": items, "aliases": dict(REPO_ALIASES),
                               "registry": REGISTRY}
                self._cache_at = time.monotonic()
            return self._cache

    def find(self, repo: str, name: str) -> dict[str, Any]:
        repo = canonical_repo(repo)
        if repo == REGISTRY:
            server = self.registry_server(name)
            items = self._items([{"server": server}], REGISTRY) if server else []
            if not items or not items[0]["installable"]:
                raise BundleError(f"{name} is not in the official MCP Registry, or has nothing the gateway can run")
            return items[0]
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
        return {**keep_manual(new, entry, template), **keep}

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

    def relink(self, servers: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Servers installed from a catalog entry that left its repository
        (MOVED), linked to the source that replaces it: name -> new entry.
        The repository of the new source is added (with its declaration),
        the version a package runs is kept (its update is offered as usual),
        and the settings are read back from the entry. Entries whose new
        source cannot be read now are left as they are."""
        moved = {}
        for name, entry in servers.items():
            if not isinstance(entry, dict):
                continue
            bundle = entry.get("bundle")
            if isinstance(bundle, dict):
                target = MOVED.get((canonical_repo(str(bundle.get("repo") or "")), str(bundle.get("name") or "")))
            elif isinstance(entry.get("template"), str):  # a built-in template of an older add-on
                target, bundle = MOVED_TEMPLATES.get(entry["template"]), {"repo": "template " + entry["template"]}
            else:
                target = None
            if target is None:
                continue
            new_repo, new_name, declaration = target
            try:
                if declaration is not None and new_repo not in self._declarations():
                    self._save_declaration(new_repo, clean_declaration(declaration, new_repo))
                if new_repo != REGISTRY and new_repo not in self.repositories():
                    self._save_repositories(self.repositories() + [new_repo])
                item = dict(self.find(new_repo, new_name))
            except (BundleError, ValueError) as err:
                self.log(f"[{name}] its catalog entry moved to {new_repo}, not linked yet: {err}")
                continue
            if item["kind"] in ("pypi", "npm") and bundle.get("version"):
                source = json.loads(json.dumps(item["source"]))
                source["version"] = str(bundle["version"])
                item.update(source=source, version=str(bundle["version"]))
            template = registry_template(item, self.data_dir)
            new = fill(template["entry"], read_values(template, entry))
            keep = {k: v for k, v in entry.items() if k not in ENTRY_KEYS + ("template",)}
            moved[name] = {**new, **keep}
            self.log(f"[{name}] its catalog entry left {bundle.get('repo')}: now follows {item['title']} "
                     f"of {new_repo}")
        return moved

    def rename(self, servers: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Servers that still name the former address of a repository, or the
        former name of a catalog entry, given the current ones: name -> new
        entry. Only these two references change: the version, the settings
        and the choices made on the page stay, nothing is downloaded. An
        entry whose catalog cannot be read now keeps its name until the next
        start."""
        saved = None
        if self.repos_file.exists():
            try:
                saved = json.loads(self.repos_file.read_text(encoding="utf-8")).get("repositories")
            except (OSError, ValueError, AttributeError):
                saved = None
        if isinstance(saved, list) and saved != self.repositories():
            self._save_repositories(self.repositories())
        moved = {}
        for name, entry in servers.items():
            bundle = entry.get("bundle") if isinstance(entry, dict) else None
            if not isinstance(bundle, dict) or not bundle.get("repo") or not bundle.get("name"):
                continue
            repo, current = canonical_repo(bundle["repo"]), str(bundle["name"])
            if repo in DEFAULT_REPOS and current.startswith(FORMER_NAMESPACE):
                try:
                    current = self.find(repo, current)["name"]
                except BundleError as err:
                    self.log(f"[{name}] its catalog name is not updated yet: {err}")
            if (repo, current) != (bundle["repo"], bundle["name"]):
                moved[name] = {**entry, "bundle": {**bundle, "repo": repo, "name": current}}
                self.log(f"[{name}] now follows {current} of {repo}")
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


# ------------------------------------------------------ declared servers

def clean_declaration(server: Any, repo: str) -> dict[str, Any]:
    """The declared server of a repository, kept to what the gateway runs:
    pypi or npm packages (no version: the latest one is read each time) and
    https remotes, with their inputs."""
    if not isinstance(server, dict):
        raise BundleError("invalid declaration")
    match = GITHUB_RE.match(repo)
    owner, name = (match.group(1), match.group(2)) if match else ("", "")
    out: dict[str, Any] = {
        "name": f"io.github.{owner.lower()}/{name}" if match else str(server.get("name") or ""),
        "title": str(server.get("title") or name)[:100],
        "description": str(server.get("description") or "")[:300],
        "websiteUrl": repo,
    }
    packages = []
    for package in server.get("packages") or []:
        if not isinstance(package, dict) or package.get("registryType") not in ("pypi", "npm"):
            continue
        identifier = str(package.get("identifier") or "")
        if not PACKAGE_RE.match(identifier):
            raise BundleError(f"invalid package name: {identifier}")
        clean = {"registryType": package["registryType"], "identifier": identifier, "transport": {"type": "stdio"}}
        for key in ("packageArguments", "environmentVariables"):
            values = [v for v in package.get(key) or [] if isinstance(v, dict)]
            if values:
                clean[key] = json.loads(json.dumps(values))
        packages.append(clean)
    remotes = []
    for remote in server.get("remotes") or []:
        if isinstance(remote, dict) and remote.get("type") in ("streamable-http", "sse") \
                and str(remote.get("url") or "").startswith(("https://", "http://", "{")):
            remotes.append(json.loads(json.dumps(remote)))
    if not packages and not remotes:
        raise BundleError("the declaration has no package (PyPI or npm) and no remote server")
    if packages:
        out["packages"] = packages
    if remotes:
        out["remotes"] = remotes
    meta = server.get("_meta")
    if isinstance(meta, dict):
        out["_meta"] = json.loads(json.dumps(meta))
    return out


SECRET_NAME_RE = re.compile(r"(pass|secret|token|key|auth)", re.I)
FENCE_RE = re.compile(r"^\s*(```+|~~~+)\s*([\w+-]*)")


def code_blocks(text: str) -> list[str]:
    """The fenced code blocks of a Markdown text that may hold JSON."""
    blocks, fence, lang, lines = [], "", "", []
    for line in (text or "").splitlines():
        match = FENCE_RE.match(line)
        if not fence:
            if match:
                fence, lang, lines = match.group(1), match.group(2).lower(), []
        elif match and match.group(1).startswith(fence) and not match.group(2):
            if lang in ("", "json", "jsonc", "json5"):
                blocks.append("\n".join(lines))
            fence = ""
        else:
            lines.append(line)
    return blocks


def proposals_from_readme(text: str, repo: str) -> list[dict[str, Any]]:
    """Servers a README shows in its configuration blocks (mcpServers):
    a uvx or npx command (its package, arguments and environment variables)
    or a URL. Each one is a declaration the user confirms or not."""
    match = GITHUB_RE.match(repo)
    title = match.group(2) if match else repo
    proposals, seen = [], set()
    for block in code_blocks(text):
        cleaned = re.sub(r"^\s*//.*$", "", block, flags=re.M)
        try:
            doc = json.loads(cleaned)
        except ValueError:
            continue
        servers = doc.get("mcpServers") or doc.get("servers") if isinstance(doc, dict) else None
        if not isinstance(servers, dict):
            continue
        for key, spec in servers.items():
            if not isinstance(spec, dict):
                continue
            server = _declare(spec, title)
            if server is None:
                continue
            marker = json.dumps([server.get("packages"), server.get("remotes")], sort_keys=True)
            if marker in seen:
                continue
            seen.add(marker)
            server["title"] = title
            server["_key"] = str(key)
            proposals.append(server)
    return proposals[:10]


def _declare(spec: dict[str, Any], title: str) -> dict[str, Any] | None:
    url = spec.get("url") or spec.get("serverUrl")
    if isinstance(url, str) and url.startswith(("https://", "http://")):
        kind = "sse" if spec.get("type") == "sse" or url.rstrip("/").endswith("/sse") else "streamable-http"
        remote: dict[str, Any] = {"type": kind, "url": url}
        headers = spec.get("headers")
        if isinstance(headers, dict) and headers:
            remote["headers"] = [{"name": str(n), "description": str(n), "isRequired": True,
                                  "isSecret": bool(SECRET_NAME_RE.search(str(n)))} for n in headers]
        return {"remotes": [remote]}
    command = str(spec.get("command") or "")
    args = [str(a) for a in spec.get("args") or [] if isinstance(a, (str, int, float))]
    if command not in ("uvx", "npx"):
        return None
    identifier = ""
    rest = list(args)
    while rest and rest[0].startswith("-"):
        flag = rest.pop(0)
        if flag in ("--from",) and rest:
            identifier = rest.pop(0)
            if rest:
                rest.pop(0)  # the command of the package
            break
    if not identifier:
        if not rest:
            return None
        identifier = rest.pop(0)
    if command == "uvx":
        identifier = re.split(r"[=<>!~\[@]", identifier, maxsplit=1)[0]
    else:
        identifier = identifier[:1] + identifier[1:].split("@", 1)[0]
    if not PACKAGE_RE.match(identifier):
        return None
    package: dict[str, Any] = {"registryType": "pypi" if command == "uvx" else "npm",
                               "identifier": identifier, "transport": {"type": "stdio"}}
    if rest:
        package["packageArguments"] = [{"type": "positional", "value": a} for a in rest]
    env = spec.get("env")
    if isinstance(env, dict) and env:
        variables = []
        for var, value in env.items():
            secret = bool(SECRET_NAME_RE.search(str(var)))
            item: dict[str, Any] = {"name": str(var), "description": str(var), "isRequired": secret}
            if secret:
                item["isSecret"] = True
            elif isinstance(value, (str, int, float, bool)) and str(value):
                item["default"] = str(value).lower() if isinstance(value, bool) else str(value)
            variables.append(item)
        package["environmentVariables"] = variables
    return {"packages": [package]}


# Catalog entries that left their repository: (repository, name) ->
# (new repository, new name, declaration of the new repository or None).
# The servers installed from them follow the new source (Store.relink).
_BUNDLES = "https://github.com/nidobyte-fr/mcp-bundles"
_ATOM2UEKI = "https://github.com/atom2ueki/mcp-server-synology"


def _env(name: str, var: str, en: str, **spec: Any) -> dict[str, Any]:
    return {"name": name, "value": "{" + var + "}", "description": en,
            "variables": {var: {"description": en, **spec}}}


MOVED: dict[tuple[str, str], tuple[str, str, dict[str, Any] | None]] = {
    (_BUNDLES, "io.github.mrth0m/github"): (REGISTRY, "io.github.github/github-mcp-server", None),
    (_BUNDLES, "io.github.mrth0m/synology-atom2ueki"): (_ATOM2UEKI, "io.github.atom2ueki/mcp-server-synology", {
        "title": "Synology NAS (atom2ueki)",
        "description": "Synology DSM 7: files, Download Station, health, Container Manager",
        "packages": [{"registryType": "pypi", "identifier": "mcp-server-synology", "environmentVariables": [
            _env("SYNOLOGY_URL", "url", "DSM address", isRequired=True, placeholder="https://192.168.1.10:5001"),
            _env("SYNOLOGY_USERNAME", "username", "DSM user", isRequired=True),
            _env("SYNOLOGY_PASSWORD", "password", "Password", isRequired=True, isSecret=True),
            _env("VERIFY_SSL", "verify_ssl", "Check the NAS certificate", format="boolean", default="false"),
            {"name": "AUTO_LOGIN", "value": "true", "description": "Log in at start"},
            _env("MCP_AUDIT_LOG", "audit_log", "Audit log file of the changes",
                 default="/data/synology-audit.jsonl"),
        ]}],
        "_meta": {"io.github.nidobyte-fr.mcp-gateway": {"fields": {
            "url": {"label": {"en": "DSM address", "fr": "Adresse de DSM"}, "type": "url"},
            "username": {"label": {"en": "DSM user", "fr": "Utilisateur DSM"}},
            "password": {"label": {"en": "Password", "fr": "Mot de passe"}},
            "verify_ssl": {"label": {"en": "Check the NAS certificate", "fr": "Vérifier le certificat du NAS"}},
            "audit_log": {"label": {"en": "Audit log file", "fr": "Fichier du journal d'audit"}},
        }}},
    }),
}


# Built-in templates of older add-on versions whose catalog entry left too.
MOVED_TEMPLATES = {"github": MOVED[(_BUNDLES, "io.github.mrth0m/github")],
                   "synology": MOVED[(_BUNDLES, "io.github.mrth0m/synology-atom2ueki")]}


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


def keep_manual(new: dict[str, Any], old: dict[str, Any], template: dict[str, Any]) -> dict[str, Any]:
    """An updated entry with what was added by hand to the old one kept: the
    variables and headers its template does not set, and, for a package with
    no settings (declared from a README), its arguments with only the package
    version changed."""
    out = dict(new)
    for section in ("env", "headers"):
        extra = {k: v for k, v in (old.get(section) or {}).items() if k not in (new.get(section) or {})}
        if extra:
            out[section] = {**extra, **(new.get(section) or {})}
    old_args, new_args = list(old.get("args") or []), list(new.get("args") or [])
    if not template.get("fields") and old_args and new_args and old.get("command") == new.get("command"):
        base = re.split(r"==|@(?=[^@]*$)", new_args[0])[0] if new_args[0] else ""
        if base and re.split(r"==|@(?=[^@]*$)", old_args[0])[0] == base:
            out["args"] = [new_args[0], *old_args[1:]]
    return out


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
