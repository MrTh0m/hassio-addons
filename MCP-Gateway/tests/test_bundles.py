"""Tests for gateway/bundles.py: catalogs, install, update, cleanup.

A local HTTP server plays the bundle repository: it serves a catalog in the
MCP Registry shape and .mcpb files built on the fly.
"""

import hashlib
import io
import json
import stat
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))

import bundles as bd  # noqa: E402

SERVER_CODE = '''
import json, os, sys
for line in sys.stdin:
    m = json.loads(line)
    if m.get("id") is None:
        continue
    if m["method"] == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
             "serverInfo": {"name": "demo", "version": os.environ.get("DEMO_VERSION", "?")}}
    else:
        r = {"tools": [{"name": "get_" + os.environ["DEMO_TOKEN"][:3], "inputSchema": {"type": "object"}}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


def make_bundle(version="1.0.0", extra=None, manifest_patch=None):
    manifest = {
        "manifest_version": "0.3", "name": "demo", "display_name": "Demo", "version": version,
        "description": "A demo server", "author": {"name": "t"},
        "server": {"type": "python", "entry_point": "server/demo.py", "mcp_config": {
            "command": "python", "args": ["${__dirname}/server/demo.py"],
            "env": {"DEMO_TOKEN": "${user_config.token}", "DEMO_VERSION": version, "DEMO_HOME": "${HOME}/demo",
                    "DEMO_FLAG": "${user_config.flag}"}}},
        "user_config": {
            "token": {"type": "string", "title": "Token", "description": "API token", "required": True, "sensitive": True},
            "url": {"type": "string", "title": "Address", "description": "Where", "default": "https://example.org"},
            "flag": {"type": "boolean", "title": "Flag", "description": "A flag", "default": False}},
        "compatibility": {"platforms": ["linux", "darwin"], "runtimes": {"python": ">=3.8"}},
    }
    manifest.update(manifest_patch or {})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest))
        z.writestr("server/demo.py", SERVER_CODE)
        z.writestr("mcpb-resources/fr-FR.json", json.dumps({
            "description": "Un serveur de démo", "user_config": {"token": {"title": "Jeton"}}}))
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


class Repo:
    def __init__(self):
        self.files = {}
        self.entries = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.catalog = self.base + "/catalog.json"

    def add(self, server, meta=None):
        """A catalog entry that is not a bundle (package or remote)."""
        self.entries = [e for e in self.entries if e["server"]["name"] != server["name"]]
        self.entries.append({"server": server, "_meta": {"io.github.t": meta or {}}})

    def publish(self, data, version="1.0.0", name="io.github.t/demo", sha=None, packages=None, meta=None):
        path = f"/releases/demo-mcp-{version}.mcpb"
        self.files[path] = data
        package = {"registryType": "mcpb", "identifier": self.base + path,
                   "fileSha256": sha or hashlib.sha256(data).hexdigest(), "transport": {"type": "stdio"}}
        self.entries = [e for e in self.entries if e["server"]["name"] != name]
        self.entries.append({"server": {"name": name, "title": "Demo", "description": "A demo", "version": version,
                                        "packages": packages if packages is not None else [package]},
                             "_meta": {"io.github.t": {"summary_fr": "Une démo", **(meta or {})}}})

    def close(self):
        self.httpd.shutdown()

    def _handler(self):
        repo = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/catalog.json":
                    body = json.dumps({"servers": repo.entries}).encode()
                elif self.path in repo.files:
                    body = repo.files[self.path]
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setattr(bd, "ALLOWED_PREFIXES", ("https://", "http://127.0.0.1:"))
    r = Repo()
    yield r
    r.close()


@pytest.fixture
def store(tmp_path, repo):
    s = bd.Store(tmp_path)
    s._save_repositories([repo.catalog])
    return s


def test_catalog_urls():
    assert bd.catalog_url("https://github.com/nidobyte-fr/mcp-bundles") == \
        "https://raw.githubusercontent.com/nidobyte-fr/mcp-bundles/HEAD/catalog.json"
    assert bd.catalog_url("https://github.com/a/b.git/") == "https://raw.githubusercontent.com/a/b/HEAD/catalog.json"
    assert bd.catalog_url("https://example.org/x/catalog.json") == "https://example.org/x/catalog.json"
    assert bd.catalog_url("https://registry.example.org") == \
        "https://registry.example.org/v0.1/servers?version=latest&limit=100"


def test_default_and_managed_repositories(tmp_path):
    s = bd.Store(tmp_path)
    assert s.repositories() == bd.DEFAULT_REPOS
    s.add_repository("https://github.com/someone/bundles/")
    assert s.repositories() == bd.DEFAULT_REPOS + ["https://github.com/someone/bundles"]
    with pytest.raises(bd.BundleError, match="already"):
        s.add_repository("https://github.com/someone/bundles")
    with pytest.raises(bd.BundleError, match="https"):
        s.add_repository("http://example.org")
    s.remove_repository(bd.DEFAULT_REPOS[0])
    assert s.repositories() == ["https://github.com/someone/bundles"]


def test_catalog_lists_installable_and_others(store, repo):
    repo.publish(make_bundle())
    repo.publish(b"", name="io.github.t/npm-only", packages=[{"registryType": "npm", "identifier": "x"}])
    catalog = store.catalog(refresh=True)
    assert catalog["repositories"][0]["ok"] and catalog["repositories"][0]["count"] == 2
    demo, npm = catalog["items"]
    assert demo["installable"] and demo["descriptionFr"] == "Une démo" and not demo["trusted"]
    assert not npm["installable"] and npm["notInstallable"] == "npm"


def test_broken_repository_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "ALLOWED_PREFIXES", ("https://", "http://127.0.0.1:"))
    s = bd.Store(tmp_path)
    s._save_repositories(["http://127.0.0.1:9/catalog.json"])
    catalog = s.catalog(refresh=True)
    assert catalog["items"] == [] and not catalog["repositories"][0]["ok"]


def test_install_makes_a_template_and_the_server_runs(store, repo, tmp_path):
    repo.publish(make_bundle())
    template = store.install(repo.catalog, "io.github.t/demo")
    folder = tmp_path / "bundles" / "demo" / "1.0.0"
    assert (folder / "server" / "demo.py").exists()
    fields = {f["id"]: f for f in template["fields"]}
    assert fields["token"]["type"] == "password" and fields["token"]["required"]
    assert fields["token"]["label"] == {"en": "Token", "fr": "Jeton"}
    assert fields["url"]["type"] == "url" and fields["url"]["default"] == "https://example.org"
    assert fields["flag"]["type"] == "bool" and fields["flag"]["default"] is False
    entry = template["entry"]
    assert entry["command"] == "python3" and entry["args"] == [f"{folder}/server/demo.py"]
    assert entry["env"]["DEMO_TOKEN"] == "{{token}}" and entry["env"]["DEMO_HOME"] == f"{tmp_path}/demo"
    assert entry["bundle"]["version"] == "1.0.0" and entry["bundle"]["dir"] == str(folder)
    assert template["description"]["fr"] == "Un serveur de démo"
    # Filled like the page does, the entry starts a working server.
    filled = bd.fill(entry, {"token": "abc123", "url": "https://example.org", "flag": "false"})
    proc = subprocess.run([sys.executable, *filled["args"]], env=filled["env"], capture_output=True, text=True,
                          input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n', timeout=20)
    assert json.loads(proc.stdout)["result"]["tools"][0]["name"] == "get_abc"


def test_wrong_checksum_is_refused(store, repo, tmp_path):
    repo.publish(make_bundle(), sha="0" * 64)
    with pytest.raises(bd.BundleError, match="SHA-256"):
        store.install(repo.catalog, "io.github.t/demo")
    assert not (tmp_path / "bundles" / "demo" / "1.0.0").exists()


@pytest.mark.parametrize("name", ["../evil.py", "/etc/evil", "server/../../evil.py"])
def test_unsafe_paths_are_refused(store, repo, tmp_path, name):
    repo.publish(make_bundle(extra={name: "x"}))
    with pytest.raises(bd.BundleError, match="unsafe"):
        store.install(repo.catalog, "io.github.t/demo")
    assert not (tmp_path / "evil.py").exists() and not (tmp_path / "bundles" / "demo" / "1.0.0").exists()


def test_links_are_refused(store, repo):
    buf = io.BytesIO(make_bundle())
    with zipfile.ZipFile(buf, "a") as z:
        info = zipfile.ZipInfo("server/link")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(info, "/etc/passwd")
    repo.publish(buf.getvalue())
    with pytest.raises(bd.BundleError, match="links"):
        store.install(repo.catalog, "io.github.t/demo")


def test_platform_and_runtime_checks(store, repo):
    repo.publish(make_bundle(manifest_patch={"compatibility": {"platforms": ["win32"]}}))
    with pytest.raises(bd.BundleError, match="Linux"):
        store.install(repo.catalog, "io.github.t/demo")
    repo.publish(make_bundle(manifest_patch={"compatibility": {"runtimes": {"python": ">=9.0"}}}))
    store.catalog(refresh=True)
    with pytest.raises(bd.BundleError, match="Python"):
        store.install(repo.catalog, "io.github.t/demo")
    repo.publish(make_bundle(manifest_patch={"server": {"type": "java"}}))
    store.catalog(refresh=True)
    with pytest.raises(bd.BundleError, match="unsupported"):
        store.install(repo.catalog, "io.github.t/demo")


def test_update_keeps_settings_and_page_choices(store, repo, tmp_path):
    repo.publish(make_bundle("1.0.0"))
    template = store.install(repo.catalog, "io.github.t/demo")
    entry = bd.fill(template["entry"], {"token": "secret", "url": "https://x.org", "flag": "true"})
    entry.update({"readOnly": True, "tools": {"get_sec": "read"}, "deniedTools": ["x"]})
    with pytest.raises(bd.BundleError, match="up to date"):
        store.updated_entry(entry)
    repo.publish(make_bundle("1.2.0"), version="1.2.0")
    store.catalog(refresh=True)
    new = store.updated_entry(entry)
    assert new["bundle"]["version"] == "1.2.0" and new["env"]["DEMO_VERSION"] == "1.2.0"
    assert new["env"]["DEMO_TOKEN"] == "secret" and new["env"]["DEMO_FLAG"] == "true"
    assert new["readOnly"] is True and new["tools"] == {"get_sec": "read"} and new["deniedTools"] == ["x"]
    assert "1.2.0" in new["args"][0]
    # The old version is removed once no server uses it.
    store.cleanup({"demo": new})
    assert (tmp_path / "bundles" / "demo" / "1.0.0").exists()  # just unpacked: kept for a while
    store.cleanup({"demo": new}, grace=0)
    assert not (tmp_path / "bundles" / "demo" / "1.0.0").exists()
    assert (tmp_path / "bundles" / "demo" / "1.2.0").exists()
    store.cleanup({}, grace=0)
    assert not (tmp_path / "bundles").exists() or not any((tmp_path / "bundles").iterdir())


def test_versions_compare():
    assert bd.version_key("1.10.0") > bd.version_key("1.9.3")
    assert bd.version_key("2.0.0") > bd.version_key("2.0.0-beta")
    assert bd.version_key("2.0.0-beta.2") > bd.version_key("2.0.0-beta.1")
    assert bd.version_key("1.0") == bd.version_key("1.0.0")


def test_http_is_refused():
    with pytest.raises(bd.BundleError, match="https"):
        bd.fetch("http://127.0.0.1:9/catalog.json", 10)


SYNO = {
    "name": "io.github.t/synology", "title": "Synology", "description": "NAS", "version": "1.10.0",
    "packages": [{
        "registryType": "pypi", "identifier": "mcp-server-synology", "version": "1.10.0", "transport": {"type": "stdio"},
        "environmentVariables": [
            {"name": "SYNOLOGY_URL", "value": "{url}", "variables": {"url": {"description": "DSM", "isRequired": True}}},
            {"name": "SYNOLOGY_PASSWORD", "value": "{password}",
             "variables": {"password": {"description": "Password", "isRequired": True, "isSecret": True}}},
            {"name": "VERIFY_SSL", "value": "{verify_ssl}", "variables": {"verify_ssl": {"format": "boolean", "default": "false"}}},
            {"name": "AUTO_LOGIN", "value": "true"},
            {"name": "API_TOKEN", "description": "A token", "isSecret": True},
        ],
        "packageArguments": [{"type": "named", "name": "--zone", "value": "{tz}", "variables": {"tz": {"default": "Europe/Paris"}}}],
    }],
}
FILES = {
    "name": "io.github.t/files", "title": "Files", "description": "Files", "version": "2.4.3",
    "packages": [{"registryType": "npm", "identifier": "@mcp/server-files", "version": "2.4.3", "transport": {"type": "stdio"},
                  "packageArguments": [{"type": "positional", "valueHint": "path", "default": "/share", "isRequired": True}]}],
}
REMOTE = {
    "name": "io.github.t/ha", "title": "HA", "description": "Home Assistant", "version": "1.0.0",
    "remotes": [{"type": "streamable-http", "url": "{url}",
                 "variables": {"url": {"default": "http://homeassistant:8123/api/mcp"}},
                 "headers": [{"name": "Authorization", "value": "Bearer {token}",
                              "variables": {"token": {"isRequired": True, "isSecret": True}}}]}],
}
DOCKER = {"name": "io.github.t/docker", "title": "D", "description": "D", "version": "1",
          "packages": [{"registryType": "oci", "identifier": "x/y", "version": "1", "transport": {"type": "stdio"}}]}


def test_packages_and_remotes_become_templates(store, repo):
    gc = pytest.importorskip("generate_config")
    meta = {"replaces": ["synology"], "deniedTools": ["*delete*"], "defaultName": "nas", "description_fr": "Un NAS",
            "fields": {"url": {"label": {"en": "DSM address", "fr": "Adresse de DSM"}, "type": "url"}}}
    repo.add(SYNO, meta)
    repo.add(FILES)
    repo.add(REMOTE)
    repo.add(DOCKER)
    items = {i["name"]: i for i in store.catalog(refresh=True)["items"]}
    assert [items[n]["kind"] for n in ("io.github.t/synology", "io.github.t/files", "io.github.t/ha")] == ["pypi", "npm", "remote"]
    assert not items["io.github.t/docker"]["installable"] and items["io.github.t/docker"]["notInstallable"] == "oci"

    syno = store.install(repo.catalog, "io.github.t/synology")
    fields = {f["id"]: f for f in syno["fields"]}
    assert set(fields) == {"url", "password", "verify_ssl", "api_token", "tz"}
    assert fields["url"]["label"]["fr"] == "Adresse de DSM" and fields["url"]["type"] == "url"
    assert fields["password"]["type"] == "password" and fields["api_token"]["type"] == "password"
    assert fields["verify_ssl"]["type"] == "bool" and fields["verify_ssl"]["default"] is False
    entry = syno["entry"]
    assert entry["command"] == "uvx" and entry["args"] == ["mcp-server-synology==1.10.0", "--zone", "{{tz}}"]
    assert entry["env"]["AUTO_LOGIN"] == "true" and entry["env"]["SYNOLOGY_URL"] == "{{url}}"
    assert entry["deniedTools"] == ["*delete*"] and syno["defaultName"] == "nas" and syno["description"]["fr"] == "Un NAS"
    assert entry["bundle"]["kind"] == "pypi"
    gc.validate_entry("nas", bd.fill(entry, {"url": "https://n:5001", "password": "p", "verify_ssl": "false",
                                             "api_token": "t", "tz": "UTC"}))

    files = store.install(repo.catalog, "io.github.t/files")
    assert files["entry"]["args"] == ["-y", "@mcp/server-files@2.4.3", "{{path}}"]
    assert files["fields"][0]["default"] == "/share"

    ha = store.install(repo.catalog, "io.github.t/ha")
    assert ha["entry"]["url"] == "{{url}}" and ha["entry"]["type"] == "http"
    assert ha["entry"]["headers"] == {"Authorization": "Bearer {{token}}"}
    filled = bd.fill(ha["entry"], {"url": "http://homeassistant:8123/api/mcp", "token": "abc"})
    gc.validate_entry("ha", filled)


def test_older_template_entries_are_moved(store, repo, tmp_path):
    repo.add(SYNO, {"replaces": ["synology"], "deniedTools": ["*delete*"]})
    repo.publish(make_bundle(), meta={"replaces": ["demo-old"]})
    old_syno = {"template": "synology", "command": "uvx", "args": ["mcp-server-synology", "--zone", "UTC"],
                "env": {"SYNOLOGY_URL": "https://nas:5001", "SYNOLOGY_PASSWORD": "secret", "VERIFY_SSL": "true",
                        "AUTO_LOGIN": "true"},
                "readOnly": True, "tools": {"list_files": "read"}, "deniedTools": ["*prune*"]}
    old_demo = {"template": "demo-old", "command": "python3", "args": ["/opt/old/demo.py"],
                "env": {"DEMO_TOKEN": "tok", "DEMO_FLAG": "true"}}
    other = {"template": "unknown", "command": "x"}
    moved = store.migrate({"nas": old_syno, "demo": old_demo, "other": other, "plain": {"command": "y"}})
    assert set(moved) == {"nas", "demo"}
    nas = moved["nas"]
    assert "template" not in nas and nas["bundle"]["name"] == "io.github.t/synology"
    assert nas["args"] == ["mcp-server-synology==1.10.0", "--zone", "UTC"]
    assert nas["env"]["SYNOLOGY_PASSWORD"] == "secret" and nas["env"]["VERIFY_SSL"] == "true"
    assert nas["env"]["API_TOKEN"] == ""  # not in the old entry: its default
    assert nas["readOnly"] is True and nas["tools"] == {"list_files": "read"} and nas["deniedTools"] == ["*prune*"]
    assert nas["bundle"]["config"]["password"] == "secret"
    demo = moved["demo"]
    assert demo["env"]["DEMO_TOKEN"] == "tok" and demo["env"]["DEMO_FLAG"] == "true"
    assert demo["args"][0].endswith("/bundles/demo/1.0.0/server/demo.py")


def test_package_update_moves_the_version(store, repo):
    repo.add(SYNO)
    template = store.install(repo.catalog, "io.github.t/synology")
    entry = bd.fill(template["entry"], {"url": "https://n", "password": "p", "verify_ssl": "true", "api_token": "", "tz": "UTC"})
    entry["readOnly"] = True
    newer = json.loads(json.dumps(SYNO))
    newer["version"] = newer["packages"][0]["version"] = "1.11.0"
    repo.add(newer)
    store.catalog(refresh=True)
    updated = store.updated_entry(entry)
    assert updated["args"][0] == "mcp-server-synology==1.11.0" and updated["env"]["SYNOLOGY_PASSWORD"] == "p"
    assert updated["readOnly"] is True and updated["bundle"]["version"] == "1.11.0"


def test_renamed_entry_keeps_its_servers(store, repo, tmp_path):
    repo.publish(make_bundle("1.0.0"), name="io.github.t/demo")
    template = store.install(repo.catalog, "io.github.t/demo")
    entry = bd.fill(template["entry"], {"token": "secret", "url": "https://x.org", "flag": "false"})
    entry["readOnly"] = True
    # The entry is renamed in the catalog, with its old name in formerNames.
    repo.entries = []
    repo.publish(make_bundle("1.1.0"), version="1.1.0", name="fr.example/demo",
                 meta={"formerNames": ["io.github.t/demo"]})
    store.catalog(refresh=True)
    assert store.find(repo.catalog, "io.github.t/demo")["name"] == "fr.example/demo"
    new = store.updated_entry(entry)
    assert new["bundle"]["name"] == "fr.example/demo" and new["bundle"]["version"] == "1.1.0"
    assert new["env"]["DEMO_TOKEN"] == "secret" and new["readOnly"] is True
    assert (tmp_path / "bundles" / "demo" / "1.1.0").exists()
    # The current name wins over a former name of another entry.
    repo.publish(make_bundle("2.0.0"), version="2.0.0", name="io.github.t/demo")
    store.catalog(refresh=True)
    assert store.find(repo.catalog, "io.github.t/demo")["version"] == "2.0.0"


def test_missing_repository_is_reported_once(store, repo):
    logs = []
    store.log = logs.append
    repo.publish(make_bundle())
    template = store.install(repo.catalog, "io.github.t/demo")
    entry = bd.fill(template["entry"], {"token": "secret", "url": "https://x.org", "flag": "false"})
    gone = repo.base + "/gone.json"
    store._save_repositories([gone])
    state = store.catalog(refresh=True)["repositories"][0]
    assert not state["ok"] and state["missing"] and "404" in state["error"]
    store.catalog(refresh=True)
    assert sum("not found" in line for line in logs) == 1
    entry["bundle"]["repo"] = gone
    with pytest.raises(bd.BundleError, match="not found"):
        store.updated_entry(entry)
    # A repository that cannot be reached (no answer) is not missing.
    store._save_repositories(["http://127.0.0.1:9/catalog.json"])
    state = store.catalog(refresh=True)["repositories"][0]
    assert not state["ok"] and not state["missing"]


def test_moved_repository_is_read_at_its_new_address(tmp_path, monkeypatch):
    old, new = "https://github.com/Old/bundles", "https://github.com/new-org/bundles"
    monkeypatch.setattr(bd, "REPO_ALIASES", {old: new})
    monkeypatch.setattr(bd, "DEFAULT_REPOS", [new])
    s = bd.Store(tmp_path)
    s._save_repositories([old + "/", "https://example.org/x.json", new])
    assert s.repositories() == [new, "https://example.org/x.json"]
    with pytest.raises(bd.BundleError, match="already"):
        s.add_repository("https://github.com/old/bundles")
    s.remove_repository(old)
    assert s.repositories() == ["https://example.org/x.json"]
    assert bd.canonical_repo("https://github.com/OLD/bundles/") == new


def test_author_of_own_and_third_party():
    from gateway import bundles as b
    repo = "https://github.com/nidobyte-fr/mcp-bundles"
    own = b.author_of({"websiteUrl": "https://github.com/nidobyte-fr/mcp-bundles/tree/main/bundles/omada",
                       "repository": {"url": repo}}, {}, repo)
    assert own["own"] and own["name"] == "nidobyte-fr"
    third = b.author_of({"websiteUrl": "https://github.com/atom2ueki/mcp-server-synology",
                         "repository": {"url": repo}}, {}, repo)
    assert not third["own"] and third["name"] == "atom2ueki"
    site = b.author_of({"websiteUrl": "https://www.home-assistant.io/integrations/mcp_server/"}, {}, repo)
    assert site["name"] == "home-assistant.io" and not site["own"]
    declared = b.author_of({}, {"author": {"name": "Someone", "url": "https://x.example"}}, repo)
    assert declared == {"name": "Someone", "url": "https://x.example", "own": False}
