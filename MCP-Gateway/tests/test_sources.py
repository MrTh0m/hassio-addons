"""Tests for the sources of gateway/bundles.py that are not catalogs: the
repository of a single server (server.json, a declaration from its README),
and the official MCP Registry. The network is a dict of URL -> answer."""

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
