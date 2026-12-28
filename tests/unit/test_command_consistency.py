"""The MCP server and the Remote Script must agree on which commands write.

The Remote Script runs MAIN_THREAD_COMMANDS on Live's main thread; the MCP
server gives MODIFYING_COMMANDS the longer write timeout. Nothing else ties the
two lists together, so these tests compare them, and check them against the
commands the MCP tools actually send over the wire. In that protocol, read
commands are named ``get_*`` and everything else changes Live's state.
"""

import inspect
import os
import sys
import tempfile
import types
from unittest.mock import MagicMock, patch

import pytest

_mock_fastmcp = MagicMock()
_mock_fastmcp.FastMCP.return_value.tool.return_value = lambda fn: fn
sys.modules['mcp'] = MagicMock()
sys.modules['mcp.server'] = MagicMock()
sys.modules['mcp.server.fastmcp'] = _mock_fastmcp


class _StubControlSurface:
    def __init__(self, c_instance=None):
        pass

    def log_message(self, msg):
        pass


_cs_module = types.ModuleType("_Framework.ControlSurface")
_cs_module.ControlSurface = _StubControlSurface
sys.modules.setdefault("_Framework", types.ModuleType("_Framework"))
sys.modules.setdefault("_Framework.ControlSurface", _cs_module)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from AbletonMCP_Remote_Script import MAIN_THREAD_COMMANDS  # noqa: E402
from MCP_Server import (  # noqa: E402
    connection,
    live_export,
    plugin_discovery,
    remote_script_compat,
    tools,
)

_PLACEHOLDERS = {int: 1, float: 1.0, str: "x", bool: True}

# Arguments that get a tool past its input checks to the command it exists for.
_TOOL_ARGS = {
    "create_take_lane_audio_clip": {"start_marker": 4.0, "end_marker": 8.0},
    "set_take_lane_clip_bounds": {"start_marker": 1.0},
    "delete_arrangement_clip": {"clip_index": 1},
    "copy_arrangement_clip_region": {"clip_index": 1},
    "move_arrangement_clip": {"clip_index": 1},
    "set_arrangement_clip_property": {"muted": True},
    "get_arrangement_clip_notes": {"clip_index": 1},
    "remove_arrangement_clip_notes": {"clip_index": 1},
    "set_arrangement_clip_bounds": {"clip_index": 1},
    "set_arrangement_clip_end": {"clip_index": 1},
    "split_arrangement_clip": {"clip_index": 1},
    "delete_track": {"track_index": 1},
    "set_track_mute": {"track_index": 1},
    "set_track_solo": {"track_index": 1},
    "set_track_arm": {"track_index": 1},
    "set_track_input": {"track_index": 1},
    "set_track_monitoring": {"track_index": 1, "state": "in"},
    "get_track_routing_options": {"track_index": 1},
    "set_tracks_state": {"changes": [{"track_index": 1, "mute": True}]},
    "comp_take_lane_region": {"end_time": 2.0},
    # Values at beats: Remote Script reads only (the UI is used only for breakpoints).
    "get_track_automation": {"track": 1, "parameter": "volume", "beats": [1.0]},
    # The recorded reply has no arrangement clips, which stops the export
    # after it has read the Arrangement and before any UI scripting.
    "export_audio": {"output_path": os.path.join(tempfile.gettempdir(), "mcp-consistency.wav"),
                     "overwrite": True},
    "export_video": {"output_path": os.path.join(tempfile.gettempdir(), "mcp-consistency.wav"),
                     "overwrite": True},
}

# Tools that drive Live's UI and send no Remote Script command. They are
# never run here: they would reach for osascript, so they have their own tests.
_UI_ONLY_TOOLS = {"get_ui_state", "clear_selection", "save_set", "save_set_as",
                  "insert_time", "delete_time", "cut_time", "paste_time", "duplicate_time",
                  "set_track_automation", "get_track_delay", "set_track_delay",
                  "delete_take_lane_clip", "delete_take_lane", "freeze_tracks", "unfreeze_tracks"}

# Read commands whose names do not start with "get_".
_NON_GET_READS = {"list_tracks"}


def _is_read(command):
    return command.startswith("get_") or command in _NON_GET_READS

# Enough session state for delete_track to pass its last-track guard.
_RESPONSE = {"track_count": 2}


def _mcp_tools():
    return {
        name: fn
        for module in tools.TOOL_MODULES
        for name, fn in inspect.getmembers(module, inspect.isfunction)
        if fn.__module__ == module.__name__
        and list(inspect.signature(fn).parameters)[:1] == ["ctx"]
    }


def _call_args(name, tool):
    params = list(inspect.signature(tool).parameters.values())[1:]
    kwargs = {p.name: _PLACEHOLDERS.get(p.annotation, [])
              for p in params if p.default is inspect.Parameter.empty}
    kwargs.update(_TOOL_ARGS.get(name, {}))
    return kwargs


@pytest.fixture(scope="module")
def sent_by_tool():
    """Run every MCP tool against a recording connection."""
    mcp_tools = _mcp_tools()
    assert mcp_tools, "no MCP tools found; is @mcp.tool() a pass-through?"
    sent = {}
    try:
        for name, tool in sorted(mcp_tools.items()):
            if name in _UI_ONLY_TOOLS:
                continue
            plugin_discovery.invalidate_external_plugin_cache()
            conn = MagicMock()
            conn.send_command.return_value = dict(_RESPONSE)
            # The export tools only talk to Live on macOS. Their UI-scripting
            # preflight is stubbed: this module-scoped fixture runs before the
            # per-test guard that blocks osascript.
            with patch.object(connection, "get_ableton_connection", return_value=conn), \
                    patch.object(sys, "platform", "darwin"), \
                    patch.object(live_export.LiveExporter, "preflight", return_value=[]):
                tool(MagicMock(), **_call_args(name, tool))
            sent[name] = [c.args[0] for c in conn.send_command.call_args_list]
    finally:
        plugin_discovery.invalidate_external_plugin_cache()
    return sent


def _duplicates(values):
    return sorted({v for v in values if values.count(v) > 1})


def test_modifying_commands_match_main_thread_commands():
    mcp, remote = set(connection.MODIFYING_COMMANDS), set(MAIN_THREAD_COMMANDS)
    assert mcp == remote, (
        "MCP MODIFYING_COMMANDS and Remote Script MAIN_THREAD_COMMANDS disagree. "
        "Only in MCP: {0}. Only in Remote Script: {1}".format(
            sorted(mcp - remote), sorted(remote - mcp)))


def test_command_lists_have_no_duplicates():
    assert not _duplicates(connection.MODIFYING_COMMANDS)
    assert not _duplicates(MAIN_THREAD_COMMANDS)


def test_every_mcp_tool_sends_a_command(sent_by_tool):
    silent = sorted(name for name, commands in sent_by_tool.items() if not commands)
    assert not silent, (
        "These tools sent nothing, so their commands go unchecked; "
        "add arguments to _TOOL_ARGS: {0}".format(silent))


def test_every_write_command_the_mcp_sends_is_modifying(sent_by_tool):
    sent = set().union(*sent_by_tool.values())
    writes = {c for c in sent if not _is_read(c)}
    unclassified = sorted(writes - set(connection.MODIFYING_COMMANDS))
    assert not unclassified, (
        "MCP tools send write commands missing from MODIFYING_COMMANDS "
        "and MAIN_THREAD_COMMANDS: {0}".format(unclassified))


def test_no_read_command_the_mcp_sends_is_modifying(sent_by_tool):
    sent = set().union(*sent_by_tool.values())
    reads = {c for c in sent if _is_read(c)}
    misclassified = sorted(reads & set(connection.MODIFYING_COMMANDS))
    assert not misclassified, (
        "Read commands listed as modifying: {0}".format(misclassified))


def _commands_the_delete_module_sends():
    from MCP_Server import live_take_lane_delete as module
    from tests.unit.take_lane_fakes import (
        FakeSet,
        FakeTakeLaneUI,
        lane,
        midi_clip,
        standard_tracks,
    )

    tracks = standard_tracks()
    tracks[0]["lanes"] = [
        lane("Lane", [midi_clip("Take", 0, 4)]),
        lane("Lane", [midi_clip("Take", 0, 4)]),
        lane("Lane"),
    ]
    model = FakeSet(tracks=tracks)
    ui = FakeTakeLaneUI(model, device_view=False)
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    clip_reply = module.delete_take_lane_clip(
        "Test",
        1,
        1,
        driver=ui,
        live=model,
        armed_reader=lambda: [],
        sleep=sleep,
        clock=lambda: now[0],
    )
    assert clip_reply["ok"] is True, clip_reply
    lane_reply = module.delete_take_lane(
        "Test",
        3,
        driver=ui,
        live=model,
        armed_reader=lambda: [],
        sleep=sleep,
        clock=lambda: now[0],
    )
    assert lane_reply["ok"] is True, lane_reply
    return module, {name for name, _ in model.calls}


def test_every_command_a_tool_sends_is_in_its_tool_commands_entry(sent_by_tool):
    unlisted = {
        name: sorted(set(commands) - set(remote_script_compat.TOOL_COMMANDS.get(name, ()))
                     - {remote_script_compat.HANDSHAKE_COMMAND})
        for name, commands in sent_by_tool.items()
    }
    unlisted = {name: commands for name, commands in unlisted.items() if commands}
    assert not unlisted, (
        "Add these commands to the tools' remote_script_compat.TOOL_COMMANDS entries, "
        "so a Remote Script without them is reported: {0}".format(unlisted))


def test_delete_module_commands_are_in_the_take_lane_tools_entries():
    _, sent = _commands_the_delete_module_sends()
    for tool in ("delete_take_lane_clip", "delete_take_lane"):
        assert sent <= set(remote_script_compat.TOOL_COMMANDS[tool]), tool


def test_delete_module_commands_are_classified_truthfully():
    module, sent = _commands_the_delete_module_sends()
    writes = {c for c in sent if not _is_read(c)}
    assert writes == {module.RENAME_COMMAND}, writes
    assert writes <= set(connection.MODIFYING_COMMANDS)
    assert writes <= set(MAIN_THREAD_COMMANDS)
    reads = sent - writes
    assert {
        "list_tracks",
        "get_arrangement_info",
        "get_arrangement_clip_notes",
        "get_take_lanes",
        module.IDENTITY_COMMAND,
    } <= reads
    assert not reads & set(connection.MODIFYING_COMMANDS)
    assert not reads & set(MAIN_THREAD_COMMANDS)
