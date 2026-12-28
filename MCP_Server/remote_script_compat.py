"""Which tools the Remote Script loaded in Live supports, and what to do if it is stale.

The Remote Script is a copy of ``AbletonMCP_Remote_Script/__init__.py`` that
someone installed into Live by hand, so it can be older than this server. At
connect time the server asks it for ``get_capabilities``: the commands it
handles. Every tool is mapped to the commands it needs (TOOL_COMMANDS), so the
server can log one warning naming the tools that will not work, refuse those
tools up front, and give one message for all of them. There is no version
number to bump: the script reports its own command list, and unit tests tie
that list and TOOL_COMMANDS to the code.

A script older than ``get_capabilities`` answers it with "Unknown command".
Those scripts are a closed set (the repository history before the handshake),
so LEGACY_STEPS records once which commands each of them added. Sending a few
read commands, which change nothing in Live, places such a script in that
history.
"""

import contextlib
import contextvars
import hashlib
import logging
import os
import shlex
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from MCP_Server import install_remote_script

logger = logging.getLogger(__name__)

HANDSHAKE_COMMAND = "get_capabilities"
UNKNOWN_COMMAND_PREFIX = "Unknown command: "

INSTALLER_PATH = os.path.abspath(install_remote_script.__file__)

# The Remote Script commands each MCP tool needs in order to work. Tools that
# only drive Live's UI map to the commands their safety checks send. Kept in
# step with the code by tests/unit/test_remote_script_compat.py: every
# registered tool has an entry, every command a tool sends is listed for it,
# and every command listed here is one the Remote Script handles.
TOOL_COMMANDS: dict[str, tuple[str, ...]] = {
    "add_notes_to_arrangement_clip": ("add_notes_to_arrangement_clip",),
    "add_notes_to_clip": ("add_notes_to_clip",),
    "add_warp_marker": ("add_warp_marker",),
    "back_to_arrangement": ("back_to_arrangement",),
    "capture_device_window": (
        "get_recording_status",
        "get_track_info",
        "list_tracks",
        "get_session_info",
        "get_arrangement_info",
        "set_song_time",
        "start_playback",
        "stop_playback",
    ),
    "clear_selection": ("get_recording_status",),
    "comp_take_lane_region": ("comp_take_lane_region",),
    "control_arrangement_view": ("control_arrangement_view",),
    "copy_arrangement_clip_region": ("get_session_info", "copy_arrangement_audio_region"),
    "create_arrangement_audio_clip": ("create_arrangement_audio_clip",),
    "create_arrangement_midi_clip": ("get_session_info", "create_arrangement_clip"),
    "create_clip": ("create_clip",),
    "create_cue_point": ("get_session_info", "create_cue_point"),
    "create_midi_track": ("create_midi_track",),
    "create_take_lane_audio_clip": ("create_take_lane_audio_clip",),
    "set_take_lane_clip_bounds": ("set_take_lane_clip_bounds",),
    "cut_time": ("get_recording_status", "get_arrangement_info", "get_cue_points", "set_song_time"),
    "delete_arrangement_clip": ("delete_arrangement_clip",),
    "delete_cue_point": ("get_session_info", "delete_cue_point"),
    "delete_device": ("delete_device",),
    "delete_take_lane": (
        "get_recording_status",
        "list_tracks",
        "get_arrangement_info",
        "get_arrangement_clip_notes",
        "get_take_lanes",
        "get_detail_clip_identity",
        "set_take_lane_name",
    ),
    "delete_take_lane_clip": (
        "get_recording_status",
        "list_tracks",
        "get_arrangement_info",
        "get_arrangement_clip_notes",
        "get_take_lanes",
        "get_detail_clip_identity",
        "set_take_lane_name",
    ),
    "delete_time": (
        "get_recording_status",
        "get_arrangement_info",
        "get_cue_points",
        "set_song_time",
    ),
    "delete_track": ("get_session_info", "delete_track"),
    "disable_device": ("set_device_enabled",),
    "duplicate_clip_to_arrangement": ("duplicate_to_arrangement",),
    "duplicate_time": (
        "get_recording_status",
        "get_arrangement_info",
        "get_cue_points",
        "set_arrangement_loop",
        "set_song_time",
    ),
    "duplicate_track": ("duplicate_track", "get_take_lanes"),
    "enable_device": ("set_device_enabled",),
    "export_audio": ("get_recording_status", "get_arrangement_info", "list_tracks"),
    "export_video": ("get_recording_status", "get_arrangement_info", "list_tracks"),
    "fire_clip": ("fire_clip",),
    "freeze_tracks": (
        "get_recording_status",
        "list_tracks",
        "get_track_info",
        "select_track",
        "get_selected_track",
    ),
    "get_arrangement_clip_notes": ("get_arrangement_clip_notes",),
    "get_arrangement_info": ("get_arrangement_info",),
    "get_browser_items_at_path": ("get_browser_items_at_path",),
    "get_browser_tree": ("get_browser_tree",),
    "get_chain_info": ("get_chain_info",),
    "get_clip_warp_markers": ("get_clip_warp_markers",),
    "get_cpu_load": ("get_cpu_load",),
    "get_cue_points": ("get_session_info", "get_cue_points"),
    "get_device_parameters": ("get_device_parameters",),
    "get_drum_pad_info": ("get_drum_pad_info",),
    "get_output_meters": ("get_output_meters",),
    "get_recording_status": ("get_recording_status",),
    # Answered by the server itself; it works with any Remote Script.
    "get_server_info": (),
    "get_session_info": ("get_session_info",),
    "get_track_automation": (
        "get_session_info",
        "get_arrangement_info",
        "get_automation_parameter",
        "sample_automation",
    ),
    "get_track_delay": ("get_recording_status", "list_tracks"),
    "get_track_deletion_status": ("get_session_info",),
    "get_track_info": ("get_track_info",),
    "get_track_routing_options": ("get_track_routing_options",),
    "get_track_volume": ("get_track_volume",),
    # It also reports the selected track, and says so when it cannot.
    "get_ui_state": ("get_recording_status",),
    "insert_take_lane": ("insert_take_lane",),
    "insert_time": (
        "get_recording_status",
        "get_arrangement_info",
        "get_cue_points",
        "set_song_time",
    ),
    "jump_to_cue_point": ("jump_to_cue",),
    "list_external_plugins": ("get_browser_items_at_path",),
    "list_set_tracks": ("get_recording_status", "get_set_tracks"),
    "list_take_lanes": ("get_take_lanes",),
    "list_tracks": ("list_tracks",),
    "load_device_from_path": ("load_device_from_path",),
    "load_drum_kit": ("get_browser_items_at_path", "load_browser_item"),
    "load_external_plugin": ("get_browser_items_at_path", "load_browser_item"),
    "load_instrument_or_effect": ("load_browser_item",),
    "load_set_track": (
        "get_recording_status",
        "load_set_track",
        "get_session_info",
        "list_tracks",
        "get_track_info",
        "get_arrangement_info",
        "create_midi_track",
        "set_track_name",
        "delete_track",
    ),
    "manage_clip_automation": ("manage_clip_automation",),
    "move_arrangement_clip": ("get_session_info", "move_arrangement_clip"),
    "move_warp_marker": ("move_warp_marker",),
    "navigate_device_preset": ("navigate_preset",),
    "paste_time": (
        "get_recording_status",
        "get_arrangement_info",
        "get_cue_points",
        "set_song_time",
    ),
    "remove_arrangement_clip_notes": ("remove_arrangement_clip_notes",),
    "remove_warp_marker": ("remove_warp_marker",),
    "save_set": ("get_recording_status",),
    "save_set_as": ("get_recording_status",),
    "select_track": ("select_track",),
    "set_ableton_view": ("set_view",),
    "set_arrangement_clip_bounds": ("set_arrangement_clip_bounds",),
    "set_arrangement_clip_end": ("set_arrangement_clip_end",),
    "set_arrangement_clip_property": ("set_arrangement_clip_property",),
    "set_arrangement_loop": ("get_session_info", "set_arrangement_loop"),
    "set_clip_name": ("set_clip_name",),
    "set_device_parameter": ("get_device_parameters", "set_device_parameter"),
    "set_song_time": ("get_session_info", "set_song_time"),
    "set_tempo": ("set_tempo",),
    "set_track_arm": ("set_track_arm",),
    "set_track_automation": (
        "get_recording_status",
        "get_session_info",
        "get_arrangement_info",
        "get_automation_parameter",
        "sample_automation",
        "set_song_time",
    ),
    "set_track_delay": ("get_recording_status", "list_tracks"),
    "set_track_input": ("set_track_input",),
    "set_track_monitoring": ("set_track_monitoring",),
    "set_track_mute": ("set_track_mute",),
    "set_track_name": ("set_track_name",),
    "set_track_panning": ("set_track_panning",),
    "set_track_solo": ("set_track_solo",),
    "set_track_volume": ("set_track_volume",),
    "set_tracks_state": ("set_tracks_state",),
    "split_arrangement_clip": ("split_arrangement_clip",),
    "start_playback": ("start_playback",),
    "stop_clip": ("stop_clip",),
    "stop_playback": ("stop_playback",),
    "unfreeze_tracks": (
        "get_recording_status",
        "list_tracks",
        "get_track_info",
        "select_track",
        "get_selected_track",
    ),
}

# The Remote Script's history before get_capabilities, oldest first, frozen:
# no script added after this list can lack get_capabilities. Each step is the
# commands one change added, with the read command (if any) that shows a
# script has that change. Probes are read commands only, never commands that
# change Live, and any reply but "Unknown command" means the script has them.
LEGACY_STEPS: tuple[tuple[str | None, tuple[str, ...]], ...] = (
    (
        None,
        (
            "get_session_info",
            "get_track_info",
            "create_midi_track",
            "set_track_name",
            "create_clip",
            "add_notes_to_clip",
            "set_clip_name",
            "set_tempo",
            "fire_clip",
            "stop_clip",
            "start_playback",
            "stop_playback",
            "load_browser_item",
            "load_instrument_or_effect",
            "get_browser_item",
            "get_browser_categories",
            "get_browser_items",
            "get_browser_tree",
            "get_browser_items_at_path",
        ),
    ),
    (
        "get_arrangement_info",
        (
            "get_arrangement_info",
            "get_cue_points",
            "set_song_time",
            "set_arrangement_loop",
            "jump_to_cue",
            "create_cue_point",
            "delete_cue_point",
            "create_arrangement_clip",
            "create_arrangement_audio_clip",
            "duplicate_to_arrangement",
            "delete_arrangement_clip",
            "set_arrangement_clip_property",
            "set_view",
            "control_arrangement_view",
            "manage_clip_automation",
            "add_notes_to_arrangement_clip",
        ),
    ),
    (
        "get_device_parameters",
        (
            "get_device_parameters",
            "get_chain_info",
            "get_drum_pad_info",
            "set_device_parameter",
            "set_device_enabled",
            "delete_device",
            "navigate_preset",
        ),
    ),
    (
        "get_track_volume",
        ("get_track_volume", "delete_track", "set_track_volume", "set_track_panning"),
    ),
    (
        "list_tracks",
        (
            "list_tracks",
            "get_recording_status",
            "get_track_routing_options",
            "set_track_mute",
            "set_track_solo",
            "set_track_arm",
            "set_track_input",
            "set_track_monitoring",
            "set_tracks_state",
        ),
    ),
    (None, ("copy_arrangement_audio_region", "move_arrangement_clip")),
    (None, ("load_device_from_path",)),
    (
        "get_arrangement_clip_notes",
        (
            "get_arrangement_clip_notes",
            "remove_arrangement_clip_notes",
            "set_arrangement_clip_bounds",
            "set_arrangement_clip_end",
            "split_arrangement_clip",
        ),
    ),
    ("get_take_lanes", ("get_take_lanes",)),
    ("get_automation_parameter", ("get_automation_parameter", "sample_automation")),
    ("get_detail_clip_identity", ("get_detail_clip_identity", "set_take_lane_name")),
    ("get_cpu_load", ("get_cpu_load", "get_output_meters")),
    ("get_selected_track", ("get_selected_track", "select_track")),
    (None, ("duplicate_track",)),
    ("get_set_tracks", ("get_set_tracks", "load_set_track")),
    (None, ("comp_take_lane_region",)),
    (
        "get_clip_warp_markers",
        ("get_clip_warp_markers", "add_warp_marker", "move_warp_marker", "remove_warp_marker"),
    ),
    (None, ("back_to_arrangement",)),
    (None, ("insert_take_lane", "create_take_lane_audio_clip")),
    (None, ("set_take_lane_clip_bounds",)),
)

# Probe parameters that keep each read small; anything else gets none.
_PROBE_PARAMS: dict[str, dict[str, Any]] = {"get_arrangement_info": {"track_index": 0}}


@dataclass(frozen=True)
class ScriptReport:
    """What the server knows about the Remote Script Live loaded."""

    reports_commands: bool
    commands: frozenset[str]
    # Commands a pre-handshake script may or may not have.
    uncertain: frozenset[str] = field(default_factory=frozenset)
    path: str | None = None
    sha256: str | None = None


_report: ScriptReport | None = None
_last_warning: str | None = None
_current_tool: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "ableton_mcp_current_tool", default=None
)


def reset() -> None:
    """Forget the last report and warning (used by tests)."""
    global _report, _last_warning
    _report = None
    _last_warning = None


def current_report() -> ScriptReport | None:
    """The report from the latest handshake, if any."""
    return _report


@contextlib.contextmanager
def running_tool(name: str) -> Iterator[None]:
    """Name the tool that is running, for stale-script messages."""
    token = _current_tool.set(name)
    try:
        yield
    finally:
        _current_tool.reset(token)


def update_command() -> str:
    """The shell command that installs this checkout's Remote Script."""
    return f"python3 {shlex.quote(INSTALLER_PATH)}"


def stale_message(tool: str | None, missing: Iterable[str]) -> str:
    """The one message every tool gives when the Remote Script is too old for it."""
    return (
        f"{tool or 'This tool'} needs a newer AbletonMCP Remote Script: the copy Live "
        f"loaded lacks {', '.join(missing)}. Run `{update_command()}` and restart Live."
    )


def is_unknown_command(message: Any, command: str) -> bool:
    """Whether a Remote Script error reply means it does not know ``command``."""
    return message == UNKNOWN_COMMAND_PREFIX + command


def note_unknown_command(command: str) -> str:
    """Record that the loaded script lacks ``command``; return the tool's message."""
    global _report
    if _report is not None:
        _report = replace(
            _report,
            commands=_report.commands - {command},
            uncertain=_report.uncertain - {command},
        )
    return stale_message(_current_tool.get(), [command])


def missing_commands(tool: str, report: ScriptReport | None = None) -> tuple[list[str], list[str]]:
    """Commands ``tool`` needs that the script lacks, and ones it may lack."""
    report = report if report is not None else _report
    if report is None:
        return [], []
    needed = TOOL_COMMANDS.get(tool, ())
    maybe = [c for c in needed if c in report.uncertain]
    missing = [c for c in needed if c not in report.commands and c not in report.uncertain]
    return missing, maybe


def refusal(tool: str, conn: Any = None) -> str | None:
    """The stale-script message for ``tool``, if the loaded script cannot run it.

    A refusal is only given after a fresh handshake confirms it, so a tool
    retried after the script is updated and Live restarted runs normally.
    """
    if not missing_commands(tool)[0]:
        return None
    from MCP_Server import connection

    connection.check_remote_script(conn or connection.get_ableton_connection())
    missing, _ = missing_commands(tool)
    return stale_message(tool, missing) if missing else None


def tools_affected(report: ScriptReport) -> tuple[list[str], list[str]]:
    """Tools that will not work, and tools that may not, with this script."""
    broken, doubtful = [], []
    for tool in sorted(TOOL_COMMANDS):
        missing, maybe = missing_commands(tool, report)
        if missing:
            broken.append(tool)
        elif maybe:
            doubtful.append(tool)
    return broken, doubtful


def warning_text(report: ScriptReport) -> str | None:
    """One line for the log when the script is older than this server needs."""
    broken, doubtful = tools_affected(report)
    if not broken and not doubtful and report.reports_commands:
        return None
    where = f" ({report.path})" if report.path else ""
    parts = [f"The AbletonMCP Remote Script Live loaded{where} is older than this server needs"]
    if not report.reports_commands:
        parts[0] += f": it predates {HANDSHAKE_COMMAND}"
    parts[0] += "."
    if broken:
        parts.append(f"These tools will not work: {', '.join(broken)}.")
    if doubtful:
        parts.append(f"These may not work: {', '.join(doubtful)}.")
    parts.append(f"Run `{update_command()}` and restart Live.")
    return " ".join(parts)


def _ask(conn: Any, command: str, params: dict[str, Any] | None = None) -> tuple[bool, Any]:
    """Send a read command; return (known, result). A Live error reply still means known.

    A failure with no reply from the script (a dropped socket) is raised.
    """
    from MCP_Server.connection import AbletonError, LiveCommandError, StaleRemoteScriptError

    try:
        return True, conn.send_command(command, params or {})
    except StaleRemoteScriptError:
        return False, None
    except AbletonError as e:
        if isinstance(e, LiveCommandError) or isinstance(e.__cause__, LiveCommandError):
            return True, None
        raise


def _legacy_report(conn: Any) -> ScriptReport:
    """Place a pre-handshake script in LEGACY_STEPS with read probes."""
    markers = [i for i, (probe, _) in enumerate(LEGACY_STEPS) if probe]
    found = 0
    for index in reversed(markers):
        probe = LEGACY_STEPS[index][0]
        known, _ = _ask(conn, probe, _PROBE_PARAMS.get(probe))
        if known:
            found = index
            break
    later = [i for i in markers if i > found]
    next_marker = later[0] if later else len(LEGACY_STEPS)
    has = {c for _, cmds in LEGACY_STEPS[: found + 1] for c in cmds}
    maybe = {c for _, cmds in LEGACY_STEPS[found + 1 : next_marker] for c in cmds}
    return ScriptReport(reports_commands=False, commands=frozenset(has), uncertain=frozenset(maybe))


def _read_report(conn: Any) -> ScriptReport:
    known, result = _ask(conn, HANDSHAKE_COMMAND)
    if known:
        commands = result.get("commands") if isinstance(result, dict) else None
        if not isinstance(commands, list):
            raise ValueError(f"unexpected {HANDSHAKE_COMMAND} reply: {result!r}")
        report = ScriptReport(
            reports_commands=True,
            commands=frozenset(str(c) for c in commands),
            path=result.get("script_path") or None,
            sha256=result.get("script_sha256") or None,
        )
    else:
        report = _legacy_report(conn)
    return report


def check(conn: Any) -> ScriptReport:
    """Ask the loaded script what it handles; log one warning if it is stale.

    A socket that died with an earlier Live is dropped by the first attempt,
    so the handshake is tried once more on a fresh one.
    """
    global _report, _last_warning
    from MCP_Server.connection import AbletonError

    try:
        report = _read_report(conn)
    except AbletonError:
        report = _read_report(conn)
    if getattr(conn, "sock", True) is None:
        # A probe's error reply dropped the socket; reopen it for the caller.
        conn.connect()
    _report = report
    text = warning_text(report)
    if text is None:
        logger.info("The AbletonMCP Remote Script Live loaded supports every tool")
    elif text != _last_warning:
        logger.warning(text)
    _last_warning = text
    return report


def _repo_script_sha256() -> str | None:
    try:
        with open(install_remote_script.SOURCE, "rb") as source:
            return hashlib.sha256(source.read()).hexdigest()
    except OSError:
        return None


def server_info(report: ScriptReport) -> dict[str, Any]:
    """Both sides of the handshake, for the get_server_info tool."""
    broken, doubtful = tools_affected(report)
    server_sha = _repo_script_sha256()
    return {
        "server": {
            "repository": install_remote_script.REPO_ROOT,
            "remote_script_sha256": server_sha,
        },
        "remote_script": {
            "reports_commands": report.reports_commands,
            "path": report.path,
            "sha256": report.sha256,
            "matches_server_copy": (
                None if not report.sha256 or not server_sha else report.sha256 == server_sha
            ),
            "command_count": len(report.commands),
        },
        "stale": bool(broken or doubtful or not report.reports_commands),
        "tools_not_working": broken,
        "tools_may_not_work": doubtful,
        "update_command": update_command(),
        "warning": warning_text(report),
    }
