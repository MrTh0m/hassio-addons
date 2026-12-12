"""MCP Bundles (.mcpb) from bundle repositories.

A bundle repository publishes a catalog in the shape of the MCP Registry API
(GET /v0.1/servers): a list of standard server.json entries. Entries with an
"mcpb" package point to a .mcpb file (a zip with the server and its
manifest.json, see https://github.com/modelcontextprotocol/mcpb) and carry
its SHA-256.

A repository is given by URL:
  * https://github.com/<owner>/<repo>  its catalog.json on the default branch;
  * a URL ending with .json            that file;
  * anything else                      an MCP registry: <url>/v0.1/servers.

Installing a bundle downloads it, checks its SHA-256, unpacks it under
/data/bundles/<name>/<version> and turns its manifest into a template of the
page: the form comes from "user_config", the server entry from
"server.mcp_config". The entry keeps a "bundle" key (repository, name,
version, SHA-256 and the settings given), which updates use.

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
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

DEFAULT_REPOS = ["https://github.com/MrTh0m/mcp-bundles"]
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
    """A request the bundle store refuses, with a message for the page."""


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

    # ----------------------------------------------------------- repositories

    def repositories(self) -> list[str]:
        try:
            repos = json.loads(self.repos_file.read_text(encoding="utf-8")).get("repositories")
            return [r for r in repos if isinstance(r, str)]
        except (OSError, ValueError, AttributeError):
            return list(DEFAULT_REPOS)

    def _save_repositories(self, repos: list[str]) -> None:
        self.repos_file.write_text(json.dumps({"repositories": repos}, indent=2) + "\n", encoding="utf-8")
        self._cache_at: float | None = None

    def add_repository(self, url: str) -> None:
        url = str(url or "").strip().rstrip("/")
        if not url.startswith(ALLOWED_PREFIXES):
            raise BundleError("a repository address starts with https://")
        repos = self.repositories()
        if url in repos:
            raise BundleError("this repository is already in the list")
        self._save_repositories(repos + [url])

    def remove_repository(self, url: str) -> None:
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
            meta = next((v for v in ((entry.get("_meta") or {}) if isinstance(entry, dict) else {}).values()
                         if isinstance(v, dict)), {})
            packages = server.get("packages") or []
            mcpb = next((p for p in packages if isinstance(p, dict) and p.get("registryType") == "mcpb"), None)
            item = {
                "repo": repo,
                "trusted": repo in DEFAULT_REPOS,
                "name": server["name"],
                "title": server.get("title") or server["name"].rsplit("/", 1)[-1],
                "description": server.get("description") or "",
                "descriptionFr": meta.get("summary_fr") or "",
                "version": str(server.get("version") or ""),
                "website": server.get("websiteUrl") or (server.get("repository") or {}).get("url") or "",
                "installable": bool(mcpb and mcpb.get("fileSha256") and str(mcpb.get("identifier", "")).startswith(ALLOWED_PREFIXES)),
            }
            if not item["installable"]:
                kinds = sorted({str(p.get("registryType")) for p in packages if isinstance(p, dict)} | (
                    {"remote"} if server.get("remotes") else set()))
                item["notInstallable"] = ", ".join(kinds) or "no package"
            else:
                item["package"] = {"url": mcpb["identifier"], "sha256": str(mcpb["fileSha256"]).lower()}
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
                    except (BundleError, ValueError) as err:
                        repos.append({"url": repo, "ok": False, "error": str(err), "trusted": repo in DEFAULT_REPOS})
                self._cache = {"repositories": repos, "items": items}
                self._cache_at = time.monotonic()
            return self._cache

    def find(self, repo: str, name: str) -> dict[str, Any]:
        for item in self.catalog().get("items", []):
            if item["repo"] == repo and item["name"] == name:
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
        """Download, check and unpack a bundle; return its page template."""
        item = self.find(repo, name)
        if not item["installable"]:
            raise BundleError(f"{item['title']} has no .mcpb package ({item.get('notInstallable')})")
        data = fetch(item["package"]["url"], MAX_BUNDLE, self.opener)
        sha256 = hashlib.sha256(data).hexdigest()
        if sha256 != item["package"]["sha256"]:
            raise BundleError(f"the file of {item['title']} does not match the SHA-256 of the catalog: not installed")
        target = self.root / slug(name) / item["version"]
        self._unpack(data, target)
        try:
            template = make_template(target, self.data_dir, item, sha256)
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
        keep = {k: v for k, v in entry.items() if k not in ("command", "args", "env", "url", "headers", "bundle")}
        return {**new, **keep}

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
        "version": str(manifest.get("version") or item["version"]), "sha256": sha256, "dir": str(folder),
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
        "bundle": {"version": entry["bundle"]["version"], "trusted": item["trusted"], "repo": item["repo"],
                   "tools": len(manifest.get("tools") or [])},
    }
