"""Track Delay tools: read and set a track's Track Delay in milliseconds.

Track Delay is the mixer's per-track timing offset. These tools drive the
mixer's Track Delay field through macOS accessibility (see
live_track_delay.py), so they run only when called, refuse before any click
when Live's UI is unsafe, and always reply with a JSON object, failures
included.
"""

import json
import logging
from collections.abc import Callable
from typing import Any

from mcp.server.fastmcp import Context

from MCP_Server import live_track_delay
from MCP_Server.app import mcp
from MCP_Server.tools.ui_state import armed_tracks_reader

logger = logging.getLogger(__name__)


def _run(action: str, call: Callable[..., dict[str, Any]], *args: Any) -> str:
    try:
        return json.dumps(call(*args, armed_reader=armed_tracks_reader))
    except Exception as e:
        logger.error("Error %s: %s", action, e)
        return json.dumps({"ok": False, "error": f"Error {action}: {e}"})


_REPLY = """
    macOS only. Drives the mixer's Track Delay field through accessibility (Live's
    script API has no Track Delay). Refuses, clicking nothing, in Key Map or MIDI
    Map mode, with a dialog open, or while Live is playing or recording (see
    get_ui_state). The field is hidden until the mixer's Track Options section is
    on, and a track can show milliseconds or samples: whatever is changed to
    reach the field (the mixer, the section, the unit) is put back afterwards and
    read back, and so is keyboard focus. A sample count is never read as
    milliseconds. Returns and the master track are not addressed.

    Returns JSON: {ok, tool, track: {number, name}, delay_ms, shown_text,
    unit_shown, view: {before, changed, restored}, focus: {before, after,
    restored}, edit_field_open, selection_cleared, transport_unchanged, clean,
    warnings, steps, error?} and, for a write, requested_ms, delay_before_ms,
    changed and tolerance_ms. delay_ms is the value Live shows (to 32-bit float
    precision), shown_text its text (two decimals), never the value asked for.
    Track Delay is not applied to an individual-track export: to hear or measure
    it, render the Main output (export_audio with rendered_track "main").
"""


def _tool(fn: Callable[..., str]) -> Callable[..., str]:
    """Register fn as an MCP tool whose description ends with the shared reply notes."""
    fn.__doc__ = (fn.__doc__ or "").rstrip() + "\n" + _REPLY
    return mcp.tool()(fn)


@_tool
def get_track_delay(ctx: Context, track: int | str) -> str:
    """Read a track's Track Delay, in milliseconds, as Live's mixer shows it.

    Changes nothing in the Set.

    Parameters:
    - track: Track number (1-based, groups included) or track name (exact, any case).
    """
    return _run("reading Track Delay", live_track_delay.get_track_delay, track)


@_tool
def set_track_delay(ctx: Context, track: int | str, ms: float) -> str:
    """Set a track's Track Delay (a negative value plays the track earlier) and read it back.

    The value is typed into Live's Track Delay field and the field is read back:
    ok is true only when the value Live shows is the one asked for, to
    tolerance_ms. requested_ms is what you asked for, delay_ms what Live shows.

    Parameters:
    - track: Track number (1-based, groups included) or track name (exact, any case).
    - ms: Delay in milliseconds, negative to play earlier. Live accepts -1000 to 1000 and
      keeps the value as a 32-bit float; the tool refuses anything outside the range.
    """
    return _run("setting Track Delay", live_track_delay.set_track_delay, track, ms)
