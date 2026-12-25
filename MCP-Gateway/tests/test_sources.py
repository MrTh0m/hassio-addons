"""Tests for the sources of gateway/bundles.py that are not catalogs: the
repository of a single server (server.json, a declaration from its README),
the official MCP Registry, and the servers of entries that left their
repository (relink). The network is a dict of URL -> answer."""

import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bundles as bd  # noqa: E402

REPO = "https://github.com/someone/demo-mcp"
RAW = "https://raw.githubusercontent.com/someone/demo-mcp/HEAD/"
README = """# Demo
Install:
```json
{
  "mcpServers": {
    "demo": {
      "command": "uvx",
      "args": ["demo-mcp==0.1", "--verbose"],
      "env": {"DEMO_URL": "http://192.168.1.2", "DEMO_TOKEN": "your_token"}
    },
    "web": {"url": "https://demo.example.com/mcp"}
  }
}
```
"""


class Net:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        self.calls.append(url)
        for key, value in self.pages.items():
            if url == key or (key.endswith("*") and url.startswith(key[:-1])):
                data = value if isinstance(value, bytes) else json.dumps(value).encode() if not isinstance(value, str) else value.encode()
                return io.BytesIO(data)
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)


def store(tmp_path, pages):
    return bd.Store(tmp_path, opener=Net(pages))


def test_single_server_json_with_registry_version(tmp_path):
    template = {"name": "io.github.someone/demo-mcp", "version": "{{VERSION}}", "description": "Demo",
                "packages": [{"registryType": "pypi", "identifier": "demo-mcp", "version": "{{VERSION}}",
                              "transport": {"type": "stdio"}}]}
    published = dict(template, version="2.1.0", packages=[dict(template["packages"][0], version="2.1.0")])
    s = store(tmp_path, {RAW + "server.json": template,
                         bd.REGISTRY + "/v0.1/servers?search=*": {"servers": [{"server": published}]}})
    assert s.probe(REPO) is None
    s.add_repository(REPO)
    item = s.find(REPO, "io.github.someone/demo-mcp")
    assert item["version"] == "2.1.0" and item["kind"] == "pypi" and not item["trusted"]
    assert item["single"] == "server.json+registry"
    assert item["author"] == {"name": "someone", "url": REPO, "own": True}
    template = s.install(REPO, item["name"])
    assert template["entry"]["args"] == ["demo-mcp==2.1.0"]


def test_single_server_json_with_release_version(tmp_path):
    template = {"name": "io.github.someone/demo-mcp", "version": "${VERSION}",
                "packages": [{"registryType": "npm", "identifier": "demo-mcp", "version": "${VERSION}",
                              "transport": {"type": "stdio"}}]}
    s = store(tmp_path, {RAW + "server.json": template, bd.REGISTRY + "/v0.1/servers?search=*": {"servers": []},
                         "https://api.github.com/repos/someone/demo-mcp/releases/latest": {"tag_name": "v3.0.1"}})
    s.add_repository(REPO)
    item = s.catalog()["items"][0]
    assert item["version"] == "3.0.1" and item["source"]["version"] == "3.0.1"


def test_readme_declaration(tmp_path):
    s = store(tmp_path, {RAW + "README.md": README, "https://pypi.org/pypi/demo-mcp/json": {"info": {"version": "0.4.2"}}})
    needed = s.probe(REPO)
    assert needed["needsDeclaration"] and len(needed["proposals"]) == 2
    package = needed["proposals"][0]["packages"][0]
    assert package["identifier"] == "demo-mcp" and package["packageArguments"] == [{"type": "positional", "value": "--verbose"}]
    token = next(v for v in package["environmentVariables"] if v["name"] == "DEMO_TOKEN")
    assert token["isSecret"] and "default" not in token
    with pytest.raises(bd.BundleError):
        s.add_repository(REPO, {"packages": [{"registryType": "pypi", "identifier": "bad name; rm"}]})
    s.add_repository(REPO, needed["proposals"][0])
    assert s.probe(REPO) is None
    item = s.catalog()["items"][0]
    assert item["name"] == "io.github.someone/demo-mcp" and item["version"] == "0.4.2" and item["single"] == "readme"
    template = s.install(REPO, item["name"])
    assert template["entry"]["args"] == ["demo-mcp==0.4.2", "--verbose"]
    assert {f["id"] for f in template["fields"]} == {"demo_url", "demo_token"}
    s.remove_repository(REPO)
    assert REPO not in s._declarations()


def test_missing_single_repository(tmp_path):
    s = store(tmp_path, {})
    s._save_repositories([REPO])
    repo = s.catalog()["repositories"][0]
    assert not repo["ok"] and repo["missing"]


def test_registry_search_remotes_only(tmp_path):
    remote = {"name": "io.github.github/github-mcp-server", "version": "1.12.2", "title": "GitHub",
              "remotes": [{"type": "streamable-http", "url": "https://api.githubcopilot.com/mcp/",
                           "headers": [{"name": "Authorization", "isSecret": True}]}]}
    package = {"name": "io.github.x/pkg", "version": "1.0.0",
               "packages": [{"registryType": "pypi", "identifier": "pkg", "version": "1.0.0", "transport": {"type": "stdio"}}]}
    old = dict(remote, name="io.github.x/old")
    listed = dict(package, name="io.github.me/listed")
    s = store(tmp_path, {bd.REGISTRY + "/v0.1/servers?search=*": {"servers": [
        {"server": remote}, {"server": package}, {"server": listed},
        {"server": old, "_meta": {"io.modelcontextprotocol.registry/official": {"status": "deprecated"}}}]},
        "https://raw.githubusercontent.com/me/cat/HEAD/catalog.json": {"servers": [{"server": dict(listed, name="io.github.me/new"),
                                                                              "_meta": {"x": {"formerNames": ["io.github.me/listed"]}}}]}})
    s._save_repositories(["https://github.com/me/cat"])
    assert s.search_registry("gi") == []
    items = s.search_registry("github")
    assert [i["name"] for i in items] == ["io.github.github/github-mcp-server", "io.github.x/pkg"]
    assert items[1]["kind"] == "pypi" and not items[1]["trusted"]
    assert [i["name"] for i in s.lookup_registry(["io.github.x/pkg", "io.github.nobody/none"])] == ["io.github.x/pkg"]
    assert items[0]["author"]["name"] == "io.github.github" and items[0]["author"]["namespace"]
    template = s.install(bd.REGISTRY, "io.github.github/github-mcp-server")
    assert template["entry"]["url"] == "https://api.githubcopilot.com/mcp/"
    with pytest.raises(bd.BundleError):
        s.add_repository(bd.REGISTRY)


def test_relink_github_and_atom2ueki(tmp_path):
    remote = {"name": "io.github.github/github-mcp-server", "version": "1.12.2", "title": "GitHub",
              "remotes": [{"type": "streamable-http", "url": "https://api.githubcopilot.com/mcp/",
                           "headers": [{"name": "Authorization", "isSecret": True}]}]}
    raw = "https://raw.githubusercontent.com/atom2ueki/mcp-server-synology/HEAD/"
    s = store(tmp_path, {bd.REGISTRY + "/v0.1/servers?search=*": {"servers": [{"server": remote}]},
                         raw + "README.md": "# x", "https://pypi.org/pypi/mcp-server-synology/json": {"info": {"version": "1.11.0"}}})
    s._save_repositories(list(bd.DEFAULT_REPOS))
    servers = {
        "gh": {"url": "https://api.githubcopilot.com/mcp/", "type": "http", "headers": {"Authorization": "Bearer abc"},
               "readOnly": True, "bundle": {"repo": "https://github.com/MrTh0m/mcp-bundles", "name": "io.github.mrth0m/github",
                                            "kind": "remote", "version": "1.0.0", "config": {"token": "abc"}}},
        "dsm": {"command": "uvx", "args": ["mcp-server-synology==1.10.0"], "deniedTools": ["*delete*"],
                "env": {"SYNOLOGY_URL": "https://nas:5001", "SYNOLOGY_USERNAME": "mcp", "SYNOLOGY_PASSWORD": "pw",
                        "VERIFY_SSL": "true", "AUTO_LOGIN": "true", "MCP_AUDIT_LOG": "/data/a.jsonl"},
                "bundle": {"repo": bd.DEFAULT_REPOS[0], "name": "io.github.mrth0m/synology-atom2ueki", "kind": "pypi",
                           "version": "1.10.0", "config": {}}},
        "other": {"command": "x"},
    }
    moved = s.relink(servers)
    assert set(moved) == {"gh", "dsm"}
    gh = moved["gh"]
    assert gh["headers"] == {"Authorization": "Bearer abc"} and gh["readOnly"] is True
    assert gh["bundle"]["repo"] == bd.REGISTRY and gh["bundle"]["config"] == {"authorization": "Bearer abc"}
    dsm = moved["dsm"]
    assert dsm["args"] == ["mcp-server-synology==1.10.0"] and dsm["deniedTools"] == ["*delete*"]
    assert dsm["env"]["SYNOLOGY_PASSWORD"] == "pw" and dsm["env"]["VERIFY_SSL"] == "true"
    assert dsm["bundle"]["repo"] == "https://github.com/atom2ueki/mcp-server-synology"
    assert dsm["bundle"]["config"]["url"] == "https://nas:5001"
    assert "https://github.com/atom2ueki/mcp-server-synology" in s.repositories()
    # the update is offered as usual, with the settings kept
    entry = s.updated_entry(dsm)
    assert entry["args"] == ["mcp-server-synology==1.11.0"] and entry["env"]["SYNOLOGY_USERNAME"] == "mcp"
    assert s.relink(moved) == {}


def test_update_keeps_what_was_added_by_hand(tmp_path):
    s = store(tmp_path, {RAW + "README.md": README, "https://pypi.org/pypi/demo-mcp/json": {"info": {"version": "0.5.0"}}})
    proposal = s.probe(REPO)["proposals"][0]
    del proposal["packages"][0]["environmentVariables"]
    del proposal["packages"][0]["packageArguments"]
    s.add_repository(REPO, proposal)
    entry = {"command": "uvx", "args": ["demo-mcp==0.4.0", "--port", "9"], "env": {"DEMO_URL": "http://x"},
             "bundle": {"repo": REPO, "name": "io.github.someone/demo-mcp", "kind": "pypi", "version": "0.4.0", "config": {}}}
    new = s.updated_entry(entry)
    assert new["args"] == ["demo-mcp==0.5.0", "--port", "9"] and new["env"] == {"DEMO_URL": "http://x"}
    assert new["bundle"]["version"] == "0.5.0"


def test_relink_older_builtin_template(tmp_path):
    raw = "https://raw.githubusercontent.com/atom2ueki/mcp-server-synology/HEAD/"
    s = store(tmp_path, {raw + "README.md": "# x", "https://pypi.org/pypi/mcp-server-synology/json": {"info": {"version": "1.11.0"}}})
    old = {"template": "synology", "command": "uvx", "args": ["mcp-server-synology"],
           "env": {"SYNOLOGY_URL": "https://nas:5001", "SYNOLOGY_USERNAME": "u", "SYNOLOGY_PASSWORD": "p"}}
    moved = s.relink({"nas": old})["nas"]
    assert "template" not in moved and moved["bundle"]["repo"].endswith("atom2ueki/mcp-server-synology")
    assert moved["env"]["SYNOLOGY_PASSWORD"] == "p" and moved["bundle"]["config"]["username"] == "u"


def test_registry_bundle_checked_by_sha256(tmp_path):
    import hashlib
    from test_bundles import make_bundle
    data = make_bundle("1.0.0")
    url = "https://github.com/x/demo/releases/download/v1.0.0/demo-1.0.0.mcpb"
    server = {"name": "io.github.x/demo", "version": "1.0.0", "packages": [
        {"registryType": "mcpb", "identifier": url, "version": "1.0.0", "transport": {"type": "stdio"},
         "fileSha256": hashlib.sha256(data).hexdigest()}]}
    s = store(tmp_path, {bd.REGISTRY + "/v0.1/servers?search=*": {"servers": [{"server": server}]}, url: data})
    item = s.search_registry("demo")[0]
    assert item["kind"] == "mcpb" and item["author"]["name"] == "io.github.x"
    template = s.install(bd.REGISTRY, "io.github.x/demo")
    assert template["entry"]["bundle"]["repo"] == bd.REGISTRY and template["entry"]["bundle"]["kind"] == "mcpb"
    server["packages"][0]["fileSha256"] = "0" * 64
    s._registry.clear()
    with pytest.raises(bd.BundleError, match="SHA-256"):
        s.install(bd.REGISTRY, "io.github.x/demo")


def test_rename_former_names_and_address(tmp_path):
    old_repo, new_repo = next(iter(bd.REPO_ALIASES.items()))
    server = {"name": "io.github.nidobyte-fr/time", "version": "2.0.0", "packages": [
        {"registryType": "pypi", "identifier": "mcp-server-time", "version": "2.0.0", "transport": {"type": "stdio"}}]}
    pages = {"https://raw.githubusercontent.com/nidobyte-fr/mcp-bundles/HEAD/catalog.json": {"servers": [
        {"server": server, "_meta": {"x": {"formerNames": [bd.FORMER_NAMESPACE + "time"]}}}]}}
    s = store(tmp_path, pages)
    s._save_repositories([old_repo])
    entry = {"command": "uvx", "args": ["mcp-server-time==1.0.0"], "readOnly": True, "deniedTools": ["x"],
             "bundle": {"repo": old_repo, "name": bd.FORMER_NAMESPACE + "time", "kind": "pypi", "version": "1.0.0",
                        "config": {"timezone": "Europe/Paris"}}}
    servers = {"time": entry, "plain": {"command": "x"},
               "elsewhere": {"command": "y", "bundle": {"repo": REPO, "name": bd.FORMER_NAMESPACE + "time"}}}
    moved = s.rename(servers)
    assert set(moved) == {"time"}
    assert moved["time"] == {**entry, "bundle": {**entry["bundle"], "repo": new_repo, "name": "io.github.nidobyte-fr/time"}}
    assert json.loads(s.repos_file.read_text())["repositories"] == [new_repo]
    # Done once: the next start reads nothing.
    s.opener.calls.clear()
    assert s.rename({**servers, **moved}) == {} and s.opener.calls == []


def test_rename_waits_for_the_catalog(tmp_path):
    s = store(tmp_path, {})
    entry = {"command": "uvx", "bundle": {"repo": bd.DEFAULT_REPOS[0], "name": bd.FORMER_NAMESPACE + "time", "version": "1"}}
    assert s.rename({"time": entry}) == {}
    # Catalog not renamed yet: the name stays.
    s = store(tmp_path, {"https://raw.githubusercontent.com/nidobyte-fr/mcp-bundles/HEAD/catalog.json": {"servers": [
        {"server": {"name": bd.FORMER_NAMESPACE + "time", "version": "1"}}]}})
    assert s.rename({"time": entry}) == {}
