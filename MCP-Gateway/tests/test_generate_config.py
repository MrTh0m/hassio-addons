"""Tests for gateway/generate_config.py.

Run from the add-on folder: python -m pytest tests
Set AGENTGATEWAY_SCHEMA to agentgateway's schema/config.json to also validate
the generated configuration against the upstream JSON schema.
"""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))

import generate_config as gc  # noqa: E402


def tool_rules(rules):
    """The rules on tools (the prompt and resource rules are tested apart)."""
    return [r for r in rules if not r.startswith("(has(mcp.prompt)")]

KEY = "k" * 32


def build(servers, **options):
    return gc.build_config(options, servers, [KEY])


def test_stdio_and_remote_targets():
    config = build(
        {
            "nas": {"command": "uvx", "args": ["mcp-server-synology"], "env": {"VERIFY": False}},
            "ha": {"url": "http://192.168.0.42:9583/mcp", "headers": {"Authorization": "Bearer x"}},
            "old": {"url": "https://example.com/sse", "type": "sse", "insecureTls": True},
        }
    )
    targets = config["mcp"]["targets"]
    assert targets[0] == {
        "name": "nas",
        "stdio": {"cmd": "uvx", "args": ["mcp-server-synology"], "env": {"VERIFY": "false"}},
    }
    assert targets[1]["mcp"] == {"host": "http://192.168.0.42:9583/mcp"}
    assert targets[1]["policies"]["requestHeaderModifier"]["set"] == {"Authorization": "Bearer x"}
    assert targets[2]["sse"] == {"host": "https://example.com/sse"}
    assert targets[2]["policies"]["backendTLS"] == {"insecure": True}


def test_api_key_is_strict():
    policies = build({"a": {"command": "x"}})["mcp"]["policies"]
    assert policies["apiKey"] == {"mode": "strict", "keys": [
        {"key": KEY, "metadata": {"client": "default", "profile": "full"}}]}
    assert tool_rules(policies["mcpAuthorization"]["rules"]) == [gc.BASE_RULE, 'mcp.tool.target == "a" && apiKey.client in ["default"]']


def test_no_api_key_when_unauthenticated():
    config = gc.build_config({}, {"a": {"command": "x"}}, [])
    assert "apiKey" not in config["mcp"]["policies"]


def test_disabled_servers_are_skipped():
    config = build({"a": {"command": "x"}, "b": {"command": "y", "disabled": True}})
    assert [t["name"] for t in config["mcp"]["targets"]] == ["a"]


def test_all_disabled_is_an_error():
    with pytest.raises(gc.ConfigError, match="no enabled"):
        build({"a": {"command": "x", "disabled": True}})


def test_tool_filters_generate_rules():
    config = build(
        {
            "nas": {"command": "x", "allowedTools": ["list_*", "get_info"], "deniedTools": ["list_secret"]},
            "ha": {"url": "http://h/mcp"},
        }
    )
    rules = tool_rules(config["mcp"]["policies"]["mcpAuthorization"]["rules"])
    assert rules[0] == gc.BASE_RULE
    assert rules[1] == (
        'mcp.tool.target == "nas" && mcp.tool.name.matches("^(list_.*|get_info)$")'
        ' && !mcp.tool.name.matches("^(list_secret)$") && apiKey.client in ["default"]'
    )
    # Servers without filters keep all their tools (for full clients).
    assert rules[2] == 'mcp.tool.target == "ha" && apiKey.client in ["default"]'


@pytest.mark.parametrize(
    "name,spec,message",
    [
        ("my_server", {"command": "x"}, "no '_'"),
        ("DSM", {"command": "x"}, "lowercase"),
        ("a", {}, "either 'command'"),
        ("a", {"command": "x", "url": "http://h"}, "either 'command'"),
        ("a", {"url": "ftp://h"}, "http:// or https://"),
        ("a", {"url": "http://h", "type": "websocket"}, "unknown type"),
        ("a", {"url": "http://h", "env": {"A": "1"}}, "only apply to local"),
        ("a", {"command": "x", "headers": {"A": "1"}}, "only applies to remote"),
        ("a", {"command": "x", "args": "--flag"}, "list of strings"),
        ("a", {"url": "http://h", "headers": {"Bad Header": "1"}}, "invalid header"),
        ("a", {"command": "x", "allowedTools": []}, "is empty"),
    ],
)
def test_invalid_servers(name, spec, message):
    with pytest.raises(gc.ConfigError, match=message):
        build({name: spec})


def test_options_mapping():
    config = build({"a": {"command": "x"}}, prefix_mode="conditional", failure_mode="fail_closed",
                   log_level="debug", sse_keep_alive_seconds=0)
    assert config["mcp"]["prefixMode"] == "conditional"
    assert config["mcp"]["failureMode"] == "failClosed"
    assert config["config"]["logging"]["level"] == "debug"
    assert "sseKeepAlive" not in config["mcp"]


def test_glob_escaping():
    assert gc.glob_to_regex(["a.b*", "c?"]) == r"^(a\.b.*|c.)$"


def test_main_creates_template_then_runs(tmp_path, monkeypatch, capsys):
    data, conf = tmp_path / "data", tmp_path / "config"
    data.mkdir()
    conf.mkdir()
    monkeypatch.setenv("MCPGW_DATA_DIR", str(data))
    monkeypatch.setenv("MCPGW_CONFIG_DIR", str(conf))
    (data / "options.json").write_text(json.dumps({"api_keys": [], "servers_file": "mcp_servers.json"}))

    # First start: empty servers file and example written, nothing to run.
    assert gc.main() == 2
    assert json.loads((conf / "mcp_servers.json").read_text()) == {"mcpServers": {}}
    example = json.loads((conf / "mcp_servers.example.json").read_text())
    assert all(s["disabled"] for s in example["mcpServers"].values())

    # Add one server: the key of the client "default" is generated once and kept.
    (conf / "mcp_servers.json").write_text(json.dumps({"mcpServers": {"everything": {"command": "npx"}}}))
    assert gc.main() == 0
    key = json.loads((data / "clients.json").read_text())["clients"][0]["key"]
    assert len(key) >= 32
    # The whole key never reaches the log.
    assert key not in capsys.readouterr().err
    assert (conf / "api_key.txt").read_text().strip() == key
    assert gc.main() == 0
    assert json.loads((data / "clients.json").read_text())["clients"][0]["key"] == key
    generated = json.loads((data / "agentgateway.yaml").read_text())
    assert generated["mcp"]["policies"]["apiKey"]["keys"] == [
        {"key": key, "metadata": {"client": "default", "profile": "full"}}]
    assert oct((data / "agentgateway.yaml").stat().st_mode & 0o777) == "0o600"


def test_short_configured_key_rejected(tmp_path):
    import clients

    with pytest.raises(clients.ClientError, match="16 characters"):
        clients.ClientStore(tmp_path, tmp_path).effective({"api_keys": ["short"]})


def test_servers_file_must_stay_in_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("MCPGW_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MCPGW_CONFIG_DIR", str(tmp_path))
    (tmp_path / "options.json").write_text(json.dumps({"servers_file": "../etc/passwd"}))
    assert gc.main() == 2


@pytest.mark.skipif(not os.environ.get("AGENTGATEWAY_SCHEMA"), reason="AGENTGATEWAY_SCHEMA not set")
def test_matches_agentgateway_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(Path(os.environ["AGENTGATEWAY_SCHEMA"]).read_text())
    config = build(
        {
            "nas": {"command": "uvx", "args": ["x"], "env": {"A": "1"}, "deniedTools": ["delete_*"]},
            "ha": {"url": "http://h:9583/mcp", "headers": {"Authorization": "Bearer x"}},
            "old": {"url": "https://h/sse", "type": "sse", "insecureTls": True},
        }
    )
    jsonschema.validate(config, schema)


def test_template_marker_is_accepted_and_not_passed_on():
    config = build({"nas": {"template": "synology", "command": "uvx", "args": ["mcp-server-synology"]}})
    assert "template" not in json.dumps(config)
    with pytest.raises(gc.ConfigError, match="template"):
        gc.validate_entry("nas", {"template": 3, "command": "uvx"})


READ_WRITE = {"get_x": "read", "list_y": "read", "set_x": "write"}


def test_read_only_rules():
    config = build({
        "nas": {"command": "x", "tools": READ_WRITE},
        "ha": {"command": "y", "readOnly": True, "tools": {"get_state": "read", "call_service": "write"}},
        "new": {"command": "z"},
        "blind": {"command": "w", "readOnly": True},
    })
    rules = tool_rules(config["mcp"]["policies"]["mcpAuthorization"]["rules"])
    assert rules == [
        gc.BASE_RULE,
        'mcp.tool.target == "nas" && apiKey.client in ["default"]',
        'mcp.tool.target == "ha" && (mcp.tool.name.matches("^(get_state)$") && apiKey.client in ["default"])',
        'mcp.tool.target == "new" && apiKey.client in ["default"]',
    ]  # "blind": read-only without known reads, nothing allowed
    endpoint = config["mcp"]["endpoints"][0]
    assert endpoint["path"] == "/readonly/mcp" and endpoint["targets"] == config["mcp"]["targets"]
    assert endpoint["policies"]["mcpAuthorization"]["rules"] == [{"require": (
        '!has(mcp.tool) || (mcp.tool.target == "nas" && mcp.tool.name.matches("^(get_x|list_y)$"))'
        ' || (mcp.tool.target == "ha" && mcp.tool.name.matches("^(get_state)$"))')}]


def test_access_per_client_and_server():
    clients = [
        {"name": "desk", "key": "a" * 20, "profile": "full", "servers": {"ha": "read"}},
        {"name": "phone", "key": "b" * 20, "profile": "readonly", "servers": {"nas": "none", "ha": "full"}},
        {"name": "kid", "key": "c" * 20, "profile": "none", "servers": {"ro": "read"}},
    ]
    all_rules = gc.build_config({}, {
        "nas": {"command": "x", "tools": READ_WRITE},
        "ha": {"command": "y", "tools": READ_WRITE},
        "ro": {"command": "z", "readOnly": True, "tools": READ_WRITE},
        "new": {"command": "w"},
    }, clients)["mcp"]["policies"]["mcpAuthorization"]["rules"]
    rules = tool_rules(all_rules)
    reads = 'mcp.tool.name.matches("^(get_x|list_y)$")'
    assert rules == [
        gc.BASE_RULE,
        'mcp.tool.target == "nas" && apiKey.client in ["desk"]',
        f'mcp.tool.target == "ha" && (({reads} && apiKey.client in ["desk"]) || apiKey.client in ["phone"])',
        f'mcp.tool.target == "ro" && ({reads} && apiKey.client in ["desk", "phone", "kid"])',
        'mcp.tool.target == "new" && apiKey.client in ["desk"]',  # no known read: readers get nothing
    ]
    # Prompts and resources are reads: every client with read or full access.
    content = [r for r in all_rules if r.startswith("(has(mcp.prompt)")]
    assert content == [
        f'{gc.content_rule("nas")} && apiKey.client in ["desk"]',
        f'{gc.content_rule("ha")} && apiKey.client in ["desk", "phone"]',
        f'{gc.content_rule("ro")} && apiKey.client in ["desk", "phone", "kid"]',
        f'{gc.content_rule("new")} && apiKey.client in ["desk", "phone"]',
    ]


def test_read_only_without_authentication():
    config = gc.build_config({}, {"nas": {"command": "x", "tools": READ_WRITE},
                                  "ha": {"command": "y", "readOnly": True, "tools": READ_WRITE}}, [])
    rules = tool_rules(config["mcp"]["policies"]["mcpAuthorization"]["rules"])
    assert rules[1] == 'mcp.tool.target == "nas"'
    assert rules[2] == 'mcp.tool.target == "ha" && mcp.tool.name.matches("^(get_x|list_y)$")'
    assert "frontendPolicies" not in config


def test_tool_names_are_escaped():
    config = build({"a": {"command": "x", "tools": {"get.x+y": "read"}}})
    require = config["mcp"]["endpoints"][0]["policies"]["mcpAuthorization"]["rules"][0]["require"]
    assert r'^(get\\.x\\+y)$' in require


@pytest.mark.parametrize("spec,message", [
    ({"command": "x", "readOnly": "yes"}, "readOnly"),
    ({"command": "x", "tools": {"a": "admin"}}, "tools"),
    ({"command": "x", "tools": ["a"]}, "tools"),
])
def test_invalid_access_fields(spec, message):
    with pytest.raises(gc.ConfigError, match=message):
        gc.validate_entry("a", spec)


def test_prompts_and_resources_follow_the_access_of_the_client():
    """A client without access to a server must not list or read its prompts
    and resources (checked against agentgateway: they are refused)."""
    clients = [{"name": "full", "key": "a" * 20, "profile": "full"},
               {"name": "limited", "key": "b" * 20, "profile": "none", "servers": {"b": "full"}}]
    rules = gc.build_config({}, {"a": {"command": "x"}, "b": {"command": "y"}}, clients)[
        "mcp"]["policies"]["mcpAuthorization"]["rules"]
    assert rules[0] == "!has(mcp.tool) && !has(mcp.prompt) && !has(mcp.resource)"
    assert ('(has(mcp.prompt) && mcp.prompt.target == "a" || has(mcp.resource) && mcp.resource.target == "a")'
            ' && apiKey.client in ["full"]') in rules
    assert ('(has(mcp.prompt) && mcp.prompt.target == "b" || has(mcp.resource) && mcp.resource.target == "b")'
            ' && apiKey.client in ["full", "limited"]') in rules
    # No client with access: no rule at all.
    nobody = [{"name": "limited", "key": "b" * 20, "profile": "none"}]
    rules = gc.build_config({}, {"a": {"command": "x"}}, nobody)["mcp"]["policies"]["mcpAuthorization"]["rules"]
    assert not [r for r in rules if r.startswith("(has(mcp.prompt)")]
