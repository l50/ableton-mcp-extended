"""How the MCP server handles a Remote Script that is older than it (issue #62).

A fake socket plays the Remote Script: it answers the commands of one version
of the script and replies "Unknown command" to the rest, the way every
version of the real script does. The server code under test is real, from
the socket layer to the MCP tools; nothing reaches Live.
"""

import json
import logging
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

if "MCP_Server.server" not in sys.modules:
    _mock_fastmcp = MagicMock()
    _mock_fastmcp.FastMCP.return_value.tool.return_value = lambda fn: fn
    sys.modules["mcp"] = MagicMock()
    sys.modules["mcp.server"] = MagicMock()
    sys.modules["mcp.server.fastmcp"] = _mock_fastmcp


class _StubControlSurface:
    def __init__(self, c_instance=None):
        pass

    def log_message(self, msg):
        pass


_cs_module = types.ModuleType("_Framework.ControlSurface")
_cs_module.ControlSurface = _StubControlSurface
sys.modules.setdefault("_Framework", types.ModuleType("_Framework"))
sys.modules.setdefault("_Framework.ControlSurface", _cs_module)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from AbletonMCP_Remote_Script import MAIN_THREAD_COMMANDS, READ_COMMANDS  # noqa: E402
from MCP_Server import (  # noqa: E402
    connection,
    install_remote_script,
    plugin_discovery,
    remote_script_compat,
    tools,
)
from MCP_Server.remote_script_compat import LEGACY_STEPS, TOOL_COMMANDS  # noqa: E402
from MCP_Server.tools import freeze, session, tracks, warp_markers  # noqa: E402

CURRENT = frozenset(READ_COMMANDS) | frozenset(MAIN_THREAD_COMMANDS)


def _legacy_until(probe):
    """Commands of the pre-handshake script whose newest step is marked by ``probe``."""
    commands = set()
    for marker, step in LEGACY_STEPS:
        commands |= set(step)
        if marker == probe:
            return frozenset(commands)
    raise AssertionError(probe)


# The script installed on 2026-12-05 11:22 in the issue: commit a41ffd0, the
# last one before select_track.
STALE_2026_12_05 = _legacy_until("get_cpu_load")


class _ScriptSocket:
    """Socket double that answers like a Remote Script handling ``commands``."""

    def __init__(self, commands, capabilities=None, errors=()):
        self.commands = set(commands)
        self.capabilities = capabilities
        self.errors = set(errors)
        self.sent = []
        self.pending = []
        self.closed = False
        self.dead = False

    def settimeout(self, value):
        pass

    def sendall(self, data):
        if not data or self.dead:
            return
        command = json.loads(data.decode("utf-8"))
        name = command["type"]
        self.sent.append(name)
        if name not in self.commands:
            reply = {"status": "error", "message": "Unknown command: " + name}
        elif name in self.errors:
            reply = {"status": "error", "message": "Track index out of range"}
        elif name == "get_capabilities":
            reply = {"status": "success", "result": self.capabilities}
        else:
            reply = {"status": "success", "result": {"track_count": 2}}
        self.pending.append(json.dumps(reply).encode("utf-8"))

    def recv(self, _size):
        return self.pending.pop(0) if self.pending else b""

    def close(self):
        self.closed = True


def _capabilities(commands, path="/Live/MIDI Remote Scripts/AbletonMCP/__init__.py"):
    return {"commands": sorted(commands), "script_path": path, "script_sha256": "abc"}


@pytest.fixture
def live(monkeypatch):
    """Point the server at a fake Remote Script; returns a function that installs one."""
    sockets = []

    def install(commands, capabilities=None, errors=()):
        if capabilities is None and "get_capabilities" in commands:
            capabilities = _capabilities(commands)
        sockets.append((commands, capabilities, errors))

    opened = []

    def create_connection(address, timeout=None):
        commands, capabilities, errors = sockets[-1]
        sock = _ScriptSocket(commands, capabilities, errors)
        opened.append(sock)
        return sock

    monkeypatch.setattr(connection.socket, "create_connection", create_connection)
    monkeypatch.setattr(connection.time, "sleep", lambda _s: None)
    connection._ableton_connection = None
    plugin_discovery.invalidate_external_plugin_cache()
    install.opened = opened
    yield install
    connection._ableton_connection = None
    plugin_discovery.invalidate_external_plugin_cache()


def _warnings(caplog):
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == remote_script_compat.__name__ and r.levelno == logging.WARNING
    ]


# ── the issue's acceptance, end to end ───────────────────────────────


def test_stale_script_warns_once_at_connect_naming_the_tools(live, caplog):
    live(STALE_2026_12_05)
    with caplog.at_level(logging.INFO):
        connection.get_ableton_connection()
        connection._drop_connection()
        connection.get_ableton_connection()

    warnings = _warnings(caplog)
    assert len(warnings) == 1, warnings
    text = warnings[0]
    assert text.startswith(
        "The AbletonMCP Remote Script Live loaded is older than this server needs: "
        "it predates get_capabilities. These tools will not work: "
    )
    for tool in ("freeze_tracks", "select_track", "get_clip_warp_markers", "add_warp_marker",
                 "duplicate_track", "load_set_track", "back_to_arrangement"):
        assert tool in text
    assert "may not work" not in text
    assert text.endswith(f"Run `python3 {remote_script_compat.INSTALLER_PATH}` and restart Live.")


@pytest.mark.parametrize(
    "tool, kwargs, action",
    [
        (tracks.select_track, {"track_index": 1}, "selecting track"),
        (warp_markers.get_clip_warp_markers, {"track_index": 1, "clip_index": 1},
         "reading clip warp markers"),
    ],
)
def test_stale_script_tools_give_the_needs_newer_script_message(live, tool, kwargs, action):
    live(STALE_2026_12_05)
    connection.get_ableton_connection()
    sock = live.opened[-1]
    sent_before = list(sock.sent)

    reply = tool(MagicMock(), **kwargs)

    name = tool.__name__
    assert reply.startswith(
        f"Error {action}: {name} needs a newer AbletonMCP Remote Script: the copy Live "
        f"loaded lacks {TOOL_COMMANDS[name][0]}. Run `python3 "
    ), reply
    assert reply.endswith("and restart Live.")
    assert "Unknown command" not in reply
    assert set(sock.sent[len(sent_before):]) <= set(sent_before), \
        "a refused tool sends only the handshake again"


def test_first_call_on_a_fresh_connection_names_the_tool(live):
    live(STALE_2026_12_05)
    reply = tracks.select_track(MagicMock(), track_index=1)
    assert "select_track needs a newer AbletonMCP Remote Script" in reply
    assert "Unknown command" not in reply


def test_current_script_raises_no_warning_and_tools_run(live, caplog):
    live(CURRENT)
    with caplog.at_level(logging.INFO):
        reply = tracks.select_track(MagicMock(), track_index=1)
    assert not _warnings(caplog)
    assert "needs a newer" not in reply
    assert "select_track" in live.opened[-1].sent


def test_script_lacking_a_command_it_reports_is_named(live, caplog):
    live(CURRENT - {"select_track"})
    with caplog.at_level(logging.INFO):
        connection.get_ableton_connection()
    (text,) = _warnings(caplog)
    assert "Remote Script Live loaded (/Live/MIDI Remote Scripts/AbletonMCP/__init__.py)" in text
    assert "predates" not in text
    assert "These tools will not work: freeze_tracks, select_track, unfreeze_tracks." in text
    assert text.endswith(f"Run `python3 {remote_script_compat.INSTALLER_PATH}` and restart Live.")


def test_probe_replies_are_not_logged_as_errors(live, caplog):
    live(STALE_2026_12_05)
    with caplog.at_level(logging.INFO):
        connection.get_ableton_connection()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "The Remote Script does not handle get_capabilities" in caplog.text


def _restart_live_with(live, commands):
    live(commands)
    for sock in live.opened:
        sock.dead = True


def test_refused_tool_runs_after_the_script_is_updated_and_live_restarts(live, caplog):
    live(STALE_2026_12_05)
    assert "needs a newer" in tracks.select_track(MagicMock(), track_index=1)
    _restart_live_with(live, CURRENT)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        reply = tracks.select_track(MagicMock(), track_index=1)
    assert "needs a newer" not in reply
    assert "select_track" in live.opened[-1].sent
    assert not _warnings(caplog)
    assert remote_script_compat.current_report().reports_commands


def test_refused_tool_runs_after_an_update_on_the_same_connection(live):
    live(STALE_2026_12_05)
    assert "needs a newer" in tracks.select_track(MagicMock(), track_index=1)
    sock = live.opened[-1]
    sock.commands = set(CURRENT)
    sock.capabilities = _capabilities(CURRENT)
    reply = tracks.select_track(MagicMock(), track_index=1)
    assert "needs a newer" not in reply
    assert sock.sent[-1] == "select_track"


def test_freeze_runs_after_the_script_is_updated_and_live_restarts(live):
    live(STALE_2026_12_05)
    connection.get_ableton_connection()
    stale = freeze.live_freeze.run([1], True, menu=MagicMock(), guard=lambda: None)
    assert stale["stopped"].startswith("freeze_tracks needs a newer AbletonMCP Remote Script")
    _restart_live_with(live, CURRENT)
    out = freeze.live_freeze.run([1], True, menu=MagicMock(), guard=lambda: None)
    assert "needs a newer" not in (out["stopped"] or "")
    assert "get_recording_status" in live.opened[-1].sent


def test_freeze_is_refused_up_front_on_a_stale_script(live):
    live(STALE_2026_12_05)
    connection.get_ableton_connection()
    out = freeze.live_freeze.run([1], True, menu=MagicMock(), guard=lambda: None)
    assert out["ok"] is False
    assert out["stopped"].startswith(
        "freeze_tracks needs a newer AbletonMCP Remote Script: the copy Live loaded lacks "
        "select_track, get_selected_track."
    )


def test_freeze_tool_names_itself_for_unknown_commands():
    seen = []

    def fake_run(*args, **kwargs):
        seen.append(remote_script_compat._current_tool.get())
        return {"ok": True}

    claim = object()
    with patch.object(freeze.live_ui_state, "claim_ui", return_value=claim), \
            patch.object(freeze.live_ui_state, "release_ui"), \
            patch.object(freeze.live_freeze, "run", fake_run):
        import asyncio

        asyncio.run(freeze._run(False, MagicMock(), [1], 10))
    assert seen == ["unfreeze_tracks"]


# ── pre-handshake scripts ────────────────────────────────────────────


@pytest.mark.parametrize(
    "probe, uncertain",
    [
        (None, set()),
        ("get_arrangement_info", set()),
        ("list_tracks", {"copy_arrangement_audio_region", "move_arrangement_clip",
                         "load_device_from_path"}),
        ("get_cpu_load", set()),
        ("get_selected_track", {"duplicate_track"}),
        ("get_set_tracks", {"comp_take_lane_region"}),
        ("get_clip_warp_markers", {"back_to_arrangement", "insert_take_lane",
                                   "create_take_lane_audio_clip"}),
    ],
)
def test_legacy_script_is_placed_in_history(live, probe, uncertain):
    commands = _legacy_until(probe) if probe else frozenset(LEGACY_STEPS[0][1])
    live(commands)
    connection.get_ableton_connection()
    report = remote_script_compat.current_report()
    assert report.reports_commands is False
    assert report.commands == commands
    assert report.uncertain == frozenset(uncertain)


def test_legacy_probes_send_only_read_commands(live):
    live(LEGACY_STEPS[0][1])
    connection.get_ableton_connection()
    sent = set(live.opened[-1].sent)
    probes = {p for p, _ in LEGACY_STEPS if p}
    assert probes <= sent
    assert not sent & set(MAIN_THREAD_COMMANDS)


def test_newest_legacy_script_only_may_lack_its_last_step(live, caplog):
    live(_legacy_until("get_clip_warp_markers")
         | {"back_to_arrangement", "insert_take_lane", "create_take_lane_audio_clip"})
    with caplog.at_level(logging.INFO):
        connection.get_ableton_connection()
    (text,) = _warnings(caplog)
    assert "These tools will not work: set_take_lane_clip_bounds." in text
    assert ("These may not work: back_to_arrangement, create_take_lane_audio_clip, "
            "insert_take_lane.") in text
    assert remote_script_compat.refusal("back_to_arrangement") is None
    assert "needs a newer" in remote_script_compat.refusal("set_take_lane_clip_bounds")


def test_probe_error_reply_counts_as_known_and_reopens_the_socket(live):
    live(STALE_2026_12_05, errors={"get_cpu_load"})
    conn = connection.get_ableton_connection()
    assert remote_script_compat.current_report().commands == STALE_2026_12_05
    assert conn.sock is not None


def test_uncertain_command_that_turns_out_missing_gets_the_stale_message(live):
    live(_legacy_until("get_selected_track"))
    connection.get_ableton_connection()
    assert remote_script_compat.refusal("duplicate_track") is None
    for _ in range(2):
        reply = tracks.duplicate_track(MagicMock(), track_index=1)
        assert "duplicate_track needs a newer AbletonMCP Remote Script" in reply


# ── the handshake never breaks connecting ────────────────────────────


def test_unexpected_capabilities_reply_only_logs(live, caplog):
    live(CURRENT, capabilities={"something": "else"})
    with caplog.at_level(logging.WARNING):
        conn = connection.get_ableton_connection()
    assert conn is connection._ableton_connection
    assert any("Could not check which commands" in r.getMessage() for r in caplog.records)
    assert remote_script_compat.current_report() is None


def test_check_on_a_socket_that_died_reads_the_script_now_running(live):
    live(_legacy_until("get_selected_track"))
    conn = connection.get_ableton_connection()
    live(LEGACY_STEPS[0][1])
    conn.sock.dead = True
    remote_script_compat.check(conn)
    report = remote_script_compat.current_report()
    assert report.commands == frozenset(LEGACY_STEPS[0][1])
    assert remote_script_compat.refusal("select_track")


def test_handshake_without_a_reply_is_raised():
    conn = MagicMock()
    lost = connection.AbletonError("Communication error with Ableton: closed")
    lost.__cause__ = connection.AbletonError("Connection closed before receiving any data")
    conn.send_command.side_effect = lost
    with pytest.raises(connection.AbletonError):
        remote_script_compat._ask(conn, "get_capabilities")
    assert conn.send_command.call_count == 1


# ── socket layer ─────────────────────────────────────────────────────


def test_unknown_command_reply_keeps_the_socket():
    sock = _ScriptSocket({"get_session_info"})
    conn = connection.AbletonConnection(host="localhost", port=1, sock=sock)
    with remote_script_compat.running_tool("select_track"), \
            pytest.raises(connection.StaleRemoteScriptError) as raised:
        conn.send_command("select_track", {"track_index": 0})
    assert str(raised.value).startswith("select_track needs a newer AbletonMCP Remote Script")
    assert conn.sock is sock


def test_unknown_command_outside_a_tool():
    sock = _ScriptSocket({"get_session_info"})
    conn = connection.AbletonConnection(host="localhost", port=1, sock=sock)
    with pytest.raises(connection.StaleRemoteScriptError, match="^This tool needs a newer"):
        conn.send_command("get_cpu_load")


def test_other_live_errors_are_unchanged():
    sock = _ScriptSocket({"get_track_info"}, errors={"get_track_info"})
    conn = connection.AbletonConnection(host="localhost", port=1, sock=sock)
    with pytest.raises(connection.AbletonError,
                       match="Communication error with Ableton: Track index out of range"):
        conn.send_command("get_track_info")
    assert conn.sock is None


# ── get_server_info ──────────────────────────────────────────────────


def test_get_server_info_reports_both_sides(live):
    live(STALE_2026_12_05)
    info = json.loads(session.get_server_info(MagicMock()))
    assert info["stale"] is True
    assert info["remote_script"]["reports_commands"] is False
    assert info["remote_script"]["path"] is None
    assert info["remote_script"]["matches_server_copy"] is None
    assert "select_track" in info["tools_not_working"]
    assert info["tools_may_not_work"] == []
    assert info["update_command"] == f"python3 {remote_script_compat.INSTALLER_PATH}"
    assert info["server"]["repository"] == install_remote_script.REPO_ROOT
    assert len(info["server"]["remote_script_sha256"]) == 64
    assert info["warning"].startswith("The AbletonMCP Remote Script Live loaded is older")


def test_get_server_info_with_the_same_script(live):
    with open(install_remote_script.SOURCE, "rb") as f:
        import hashlib

        digest = hashlib.sha256(f.read()).hexdigest()
    capabilities = dict(_capabilities(CURRENT, path=install_remote_script.SOURCE),
                        script_sha256=digest)
    live(CURRENT, capabilities=capabilities)
    info = json.loads(session.get_server_info(MagicMock()))
    assert info["stale"] is False
    assert info["remote_script"]["matches_server_copy"] is True
    assert info["remote_script"]["command_count"] == len(CURRENT)
    assert info["tools_not_working"] == [] and info["warning"] is None


def test_server_info_without_the_repository_script(monkeypatch):
    monkeypatch.setattr(install_remote_script, "SOURCE", "/nonexistent/__init__.py")
    report = remote_script_compat.ScriptReport(True, CURRENT, sha256="abc")
    assert remote_script_compat.server_info(report)["remote_script"]["matches_server_copy"] is None


def test_nothing_known_before_the_first_connection():
    assert remote_script_compat.missing_commands("select_track") == ([], [])
    assert remote_script_compat.refusal("select_track") is None
    assert remote_script_compat.note_unknown_command("x").startswith("This tool needs")


# ── TOOL_COMMANDS and LEGACY_STEPS stay true to the code ─────────────


def _registered_tools():
    import inspect

    return {
        name
        for module in tools.TOOL_MODULES
        for name, fn in inspect.getmembers(module, inspect.isfunction)
        if fn.__module__ == module.__name__
        and list(inspect.signature(fn).parameters)[:1] == ["ctx"]
    }


def test_every_tool_has_a_tool_commands_entry():
    registered = _registered_tools()
    assert registered == set(TOOL_COMMANDS), (
        "Add new MCP tools to remote_script_compat.TOOL_COMMANDS with the Remote Script "
        "commands they need. Missing: {0}. Stale: {1}".format(
            sorted(registered - set(TOOL_COMMANDS)), sorted(set(TOOL_COMMANDS) - registered)))


def test_tool_commands_are_commands_the_remote_script_handles():
    listed = {c for commands in TOOL_COMMANDS.values() for c in commands}
    assert listed <= CURRENT, sorted(listed - CURRENT)


def test_legacy_history_is_consistent_with_the_current_script():
    commands = [c for _, step in LEGACY_STEPS for c in step]
    assert len(commands) == len(set(commands))
    assert remote_script_compat.HANDSHAKE_COMMAND not in commands
    assert set(commands) - CURRENT == {"load_instrument_or_effect"}
    for probe, step in LEGACY_STEPS:
        if probe:
            assert probe in step
            assert probe in READ_COMMANDS and probe not in MAIN_THREAD_COMMANDS
    assert LEGACY_STEPS[0][0] is None
