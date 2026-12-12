"""The Remote Script's get_capabilities command and the command lists it reports.

get_capabilities is how the MCP server learns which of its tools a copy of the
script installed in Live supports, so the lists it reports must name exactly
the commands _process_command handles. These tests read the dispatch code to
check that, which makes adding a command without listing it fail here.
"""
import hashlib
import os
import sys
import types
from unittest.mock import MagicMock

import pytest


class _StubControlSurface:
    def __init__(self, c_instance):
        pass

    def log_message(self, msg):
        pass


_cs_module = types.ModuleType("_Framework.ControlSurface")
_cs_module.ControlSurface = _StubControlSurface
sys.modules.setdefault("_Framework", types.ModuleType("_Framework"))
sys.modules.setdefault("_Framework.ControlSurface", _cs_module)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import AbletonMCP_Remote_Script as rs  # noqa: E402
from AbletonMCP_Remote_Script import AbletonMCP  # noqa: E402
from MCP_Server import install_remote_script  # noqa: E402


def _make_script():
    script = AbletonMCP.__new__(AbletonMCP)
    script._song = MagicMock()
    script.log_message = MagicMock()
    script.schedule_message = MagicMock(side_effect=lambda _delay, fn: fn())
    return script


def _dispatched_commands():
    with open(rs.__file__, encoding="utf-8") as f:
        return install_remote_script.handled_commands(f.read())


def test_command_lists_name_exactly_the_dispatched_commands():
    listed = set(rs.READ_COMMANDS) | set(rs.MAIN_THREAD_COMMANDS)
    dispatched = _dispatched_commands()
    assert listed == dispatched, (
        "Add new Remote Script commands to READ_COMMANDS or MAIN_THREAD_COMMANDS so "
        "get_capabilities reports them. Dispatched but not listed: {0}. Listed but not "
        "dispatched: {1}".format(sorted(dispatched - listed), sorted(listed - dispatched)))


def test_read_and_main_thread_lists_do_not_overlap_or_repeat():
    assert not set(rs.READ_COMMANDS) & set(rs.MAIN_THREAD_COMMANDS)
    assert len(set(rs.READ_COMMANDS)) == len(rs.READ_COMMANDS)


def test_get_capabilities_reports_commands_path_and_hash():
    script = _make_script()
    response = script._process_command({"type": "get_capabilities", "params": {}})
    assert response["status"] == "success"
    result = response["result"]
    assert result["commands"] == sorted(set(rs.READ_COMMANDS) | set(rs.MAIN_THREAD_COMMANDS))
    assert "get_capabilities" in result["commands"]
    assert result["script_path"] == os.path.abspath(rs.__file__)
    with open(rs.__file__, "rb") as f:
        assert result["script_sha256"] == hashlib.sha256(f.read()).hexdigest()


def test_get_capabilities_points_at_the_source_when_loaded_from_bytecode(monkeypatch, tmp_path):
    source = tmp_path / "__init__.py"
    source.write_bytes(b"x = 1\n")
    monkeypatch.setattr(rs, "__file__", str(tmp_path / "__init__.pyc"))
    result = _make_script()._get_capabilities()
    assert result["script_path"] == str(source)
    assert result["script_sha256"] == hashlib.sha256(b"x = 1\n").hexdigest()


def test_get_capabilities_without_a_readable_source(monkeypatch, tmp_path):
    monkeypatch.setattr(rs, "__file__", str(tmp_path / "missing.py"))
    result = _make_script()._get_capabilities()
    assert result["script_path"] == str(tmp_path / "missing.py")
    assert result["script_sha256"] is None
    assert result["commands"]


@pytest.mark.parametrize("command", ["select_track", "get_clip_warp_markers"])
def test_issue_62_commands_are_reported(command):
    assert command in _make_script()._get_capabilities()["commands"]
