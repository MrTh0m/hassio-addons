"""Tests for gateway/tool_access.py (read or write)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))

import tool_access as ta  # noqa: E402


@pytest.mark.parametrize("name,kind", [
    # Home Assistant (ha-mcp)
    ("ha_get_state", "read"), ("ha_config_get_automation", "read"), ("ha_search", "read"),
    ("ha_get_history", "read"), ("ha_manage_backup", "write"),
    ("ha_manage_updates", "write"), ("ha_get_camera_image", "read"),
    # Synology
    ("dsm_list_directory", "read"), ("dsm_create_file", "write"), ("dsm_ds_pause_tasks", "write"),
    ("synology_container_logs", "read"), ("synology_container_restart", "write"),
    ("synology_dsm_update_install", "write"), ("synology_health_summary", "read"),
    ("dsm_ds_list_downloaded_files", "read"), ("synology_container_image_pull", "write"),
    ("synology_update_status", "read"), ("backup_progress", "read"), ("synology_utilization", "read"),
    ("ha_manage_logs", "write"), ("synology_dsm_update_download", "write"),
    # Reference servers and camelCase
    ("convert_time", "read"), ("fetch", "read"), ("write_file", "write"), ("getUserProfile", "read"),
    ("deleteRepository", "write"), ("create-issue", "write"),
])
def test_names(name, kind):
    assert ta.classify({"name": name}) == (kind, "name")


@pytest.mark.parametrize("name", [
    "get_and_delete_item", "list_then_reboot", "search_replace", "validate_and_apply",
    "convert_and_upload", "check_apply", "export_and_wipe",
])
def test_a_write_verb_anywhere_makes_a_write(name):
    assert ta.classify_all([{"name": name}])[0]["kind"] == "write"


@pytest.mark.parametrize("name", ["eval_code", "evaluate_script", "ha_eval_template", "export_data"])
def test_ambiguous_verbs_are_not_reads(name):
    # eval runs code, export may write a file: only an annotation or a manual
    # choice makes them reads.
    assert ta.classify({"name": name})[0] != "read"


def test_unknown_names_count_as_write():
    assert ta.classify({"name": "ha_report_issue"}) == (None, "unknown")
    assert ta.classify_all([{"name": "frobnicate"}]) == [{"name": "frobnicate", "kind": "write", "source": "unknown"}]


def test_annotations_win_over_names():
    assert ta.classify({"name": "delete_x", "annotations": {"readOnlyHint": True}}) == ("read", "declared")
    assert ta.classify({"name": "get_x", "annotations": {"readOnlyHint": False}}) == ("write", "declared")
    assert ta.classify({"name": "get_x", "annotations": {"destructiveHint": True}}) == ("write", "declared")
    # An annotation block without the read-only hint says nothing.
    assert ta.classify({"name": "get_x", "annotations": {"title": "Get"}}) == ("read", "name")


def test_manual_choices_except_declared():
    tools = [{"name": "frob"}, {"name": "get_x", "annotations": {"readOnlyHint": True}}]
    out = ta.classify_all(tools, {"frob": "read", "get_x": "write"})
    assert out == [{"name": "frob", "kind": "read", "source": "manual"},
                   {"name": "get_x", "kind": "read", "source": "declared"}]
    assert ta.kinds_map(out) == {"frob": "read", "get_x": "read"}


def test_read_tools_of_an_entry():
    assert ta.read_tools({"tools": {"b": "read", "a": "read", "c": "write"}}) == ["a", "b"]
    assert ta.read_tools({}) == []
    assert ta.read_tools({"tools": ["a"]}) == []
