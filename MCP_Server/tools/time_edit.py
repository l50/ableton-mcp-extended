"""Time-edit tools: insert, delete, cut, paste and duplicate time on every track.

These run Live's own all-track commands (Create > Insert Silence, Edit > Delete
Time, Cut Time, Paste Time, Duplicate Time), which move clips, locators, tempo
and track automation together (see live_time_edit.py). They drive Live's menu
through macOS accessibility, so they run only when called, refuse before any
click when Live's UI is unsafe, and always reply with a JSON object, failures
included. They change the arrangement for good: there is no undo, confirmation
or dry run, so read the range back in the reply.
"""

import json
import logging
from collections.abc import Callable
from typing import Any

from mcp.server.fastmcp import Context

from MCP_Server import live_time_edit
from MCP_Server.app import mcp
from MCP_Server.tools.ui_state import armed_tracks_reader

logger = logging.getLogger(__name__)


def _run(action: str, edit: Callable[..., dict[str, Any]], *args: Any) -> str:
    try:
        return json.dumps(edit(*args, armed_reader=armed_tracks_reader))
    except Exception as e:
        logger.error("Error %s: %s", action, e)
        return json.dumps(
            {
                "ok": False,
                "arrangement_changed": "unknown",
                "error": f"Error {action}: {e}",
            }
        )


_REPLY = """
    macOS only. Sets the range through the Arrangement loop and Edit > Select
    Loop, reads the selection back from Live's accessibility tree, runs the menu
    item, and puts the loop and the playhead back. Positions are quarter-note
    beats from the song start (bar 1 = beat 0) on the sixteenth grid (multiples of
    0.25); Live limits how short a loop can be, and a range it does not accept is
    refused. Refuses, clicking nothing, in Key Map or MIDI Map mode, with a dialog
    open, or while Live is playing or recording (see get_ui_state).

    Returns JSON: {ok, tool, requested, arrangement_changed, range, menu, clips,
    locators, loop, playhead, selection, transport, unexpected, warnings, steps,
    not_reported, error?, state_left?}. clips and locators each hold before and
    after (every position read from Live), moved ({from, to, delta}), changed,
    removed, added and an unchanged count. loop gives the loop before, as Live
    left it after the edit (a loop brace Live moved with the edit), and as put
    back (restored_exactly). selection.cleared
    and transport.unchanged say the clean-up worked. A moved item that says
    ambiguous was paired by name and length with several look-alikes: read the
    full before and after lists. Tempo and track automation
    move with the edit but cannot be read through Live's Remote Script, so they
    are not reported (not_reported). ok is true only when the positions were read
    back, the loop was restored, no time selection remains and the transport is
    unchanged. When a step fails after the menu item was clicked, error says the
    arrangement was changed and state_left says what state Live was left in.
"""


def _tool(fn: Callable[..., str]) -> Callable[..., str]:
    """Register fn as an MCP tool whose description ends with the shared reply notes."""
    fn.__doc__ = (fn.__doc__ or "").rstrip() + "\n" + _REPLY
    return mcp.tool()(fn)


@_tool
def insert_time(ctx: Context, beat: float, beats: float) -> str:
    """Insert silence across all tracks (Create > Insert Silence).

    Everything at or after ``beat`` moves ``beats`` later: clips (one that
    straddles ``beat`` is split), locators, tempo and track automation.
    Permanent; there is no undo here.

    Parameters:
    - beat: Where to insert, in beats from the song start.
    - beats: How much silence to insert, in beats.
    """
    return _run("inserting time", live_time_edit.insert_time, beat, beats)


@_tool
def delete_time(ctx: Context, start_beat: float, length_beats: float) -> str:
    """Delete a range of time on all tracks and close the gap (Edit > Delete Time).

    Everything after the range moves ``length_beats`` earlier, everything
    before it stays; what lies inside is removed and what crosses an edge is
    cut. Permanent; there is no undo here.

    Parameters:
    - start_beat: Start of the range, in beats from the song start.
    - length_beats: Length of the range, in beats.
    """
    return _run("deleting time", live_time_edit.delete_time, start_beat, length_beats)


@_tool
def cut_time(ctx: Context, start_beat: float, length_beats: float) -> str:
    """Cut a range of time on all tracks into Live's clipboard (Edit > Cut Time).

    Like delete_time, but Live keeps the range so paste_time can put it back
    somewhere else. It uses Live's own clipboard, not the macOS pasteboard,
    and the clipboard holds one range at a time. Permanent; there is no undo here.

    Parameters:
    - start_beat: Start of the range, in beats from the song start.
    - length_beats: Length of the range, in beats.
    """
    return _run("cutting time", live_time_edit.cut_time, start_beat, length_beats)


@_tool
def paste_time(ctx: Context, beat: float) -> str:
    """Paste the time range in Live's clipboard at a beat, on all tracks (Edit > Paste Time).

    Everything at or after ``beat`` moves later by the pasted length, which is
    reported (pasted). The loop is not touched here, so a loop brace around
    ``beat`` is stretched by Live and the reply's loop shows it (before, end).
    Refuses when Live's clipboard holds no time range (cut
    or copy one first). The insert marker is placed at ``beat`` with the
    playhead and read back before pasting. Permanent; there is no undo here.

    Parameters:
    - beat: Where to paste, in beats from the song start.
    """
    return _run("pasting time", live_time_edit.paste_time, beat)


@_tool
def duplicate_time(ctx: Context, start_beat: float, length_beats: float) -> str:
    """Duplicate a range of time on all tracks into the time right after it (Edit > Duplicate Time).

    A copy of the range is inserted at its end and everything after moves
    ``length_beats`` later. Permanent; there is no undo here.

    Parameters:
    - start_beat: Start of the range, in beats from the song start.
    - length_beats: Length of the range, in beats.
    """
    return _run("duplicating time", live_time_edit.duplicate_time, start_beat, length_beats)
