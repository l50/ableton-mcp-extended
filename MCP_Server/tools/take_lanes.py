"""Take lane tools: list a track's take lanes, delete a take-lane clip or an empty lane.

Listing goes through the Remote Script and changes nothing. Deleting drives Live's
own UI (see live_take_lane_delete.py), because Live's script API cannot delete a take
lane and ``Track.delete_clip`` removes a main-lane clip when given a take-lane clip.
The delete tools reply with a JSON object, failures included.
"""

import json
import logging
from collections.abc import Callable
from typing import Any

from mcp.server.fastmcp import Context

from MCP_Server import connection, live_take_lane_delete
from MCP_Server.app import mcp
from MCP_Server.conversions import to_zero_based
from MCP_Server.tools.base import ableton_tool
from MCP_Server.tools.ui_state import armed_tracks_reader

logger = logging.getLogger(__name__)


def _index(value: int, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be a 1-based integer")
    return to_zero_based(value, field)


def _reply_indices(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: item + 1
            if key in ("track_index", "lane_index", "clip_index")
            else _reply_indices(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_reply_indices(item) for item in value]
    return value


def _send(command: str, params: dict[str, int]) -> str:
    result = connection.get_ableton_connection().send_command(command, params)
    return json.dumps(_reply_indices(result))


@ableton_tool("listing take lanes")
def list_take_lanes(ctx: Context, track_index: int) -> str:
    """List a track's take lanes, including empty lanes and each lane's clips.

    Track, lane and clip indices are 1-based. Each clip has name, start and
    end (absolute quarter-note beats), and file (audio path, null for MIDI).
    The main arrangement lane is excluded. Re-list after deleting material:
    lane and clip indices shift when items are removed.
    """
    return _send("get_take_lanes", {"track_index": _index(track_index, "track_index")})


def _run(action: str, call: Callable[..., dict[str, Any]], *args: Any) -> str:
    try:
        return json.dumps(call(*args, armed_reader=armed_tracks_reader))
    except Exception as e:
        logger.error("Error %s: %s", action, e)
        return json.dumps({"ok": False, "error": f"Error {action}: {e}"})


_DELETE_REPLY = """
    macOS only. Live's script API cannot delete a take lane's contents, so this drives Live's
    own UI through accessibility. It refuses, touching nothing, in Key Map or MIDI Map mode,
    with a dialog open, or while Live is playing or recording (see get_ui_state), and a
    request the listing shows to be wrong (an index out of range, a lane that still has clips)
    is refused before the UI is touched.
    The item is selected in Live and the selection is read back; the delete is sent only when
    that selection is exactly the one take-lane clip or lane asked for, never a main-lane clip,
    another lane's clip, a time range or the track. Afterwards the whole Set is read again: every
    track's main lane must be equal in full, every other take lane unchanged, and the target
    track's take lanes must differ by exactly the one item. Anything else is undone with Live's
    Undo, read back, and reported as a failure. The take-lane view, the selection and keyboard
    focus are put back as found.

    Same-named lanes and unnamed clips: Live describes a selection by names, which cannot tell
    two lanes called "Lane" or a clip that reads "Untitled" apart from others. A clip is proven
    by object identity too (the Remote Script's get_detail_clip_identity names the track, take
    lane and clip that is selected), so a clip of a lane that shares its name, or a clip with no
    name, is deleted only when that is exactly the requested clip. An empty lane that shares its
    name is given a unique temporary name for the moment of its deletion (read back in the
    listing and in the lane headers, then proven in the selection), and its original name is put
    back on every path that does not end with the lane deleted. After a successful delete,
    one Edit > Undo step brings the lane back under that temporary name and a second step
    puts its own name back. These two proofs need the newer
    Remote Script: with the older one, such requests are refused, touching nothing, and the
    message says so.

    Returns JSON: {ok, tool, track: {number, name}, lane: {number, name}, clip?, lane_position,
    identity_available, selection_read_back (with identity for a clip), selection_identity?,
    temp_name? {temp, original, restored, note}, delete_sent, take_lanes_before,
    take_lanes_after, main_lane_unchanged, other_tracks_unchanged, undo?, view,
    item_selection, focus, selection_cleared, transport_unchanged, clean, warnings, steps,
    error?}. Lane and clip numbers are 1-based and
    shift after a delete: list_take_lanes again before the next one. take_lanes_after is what
    Live shows, never what was asked for.
"""


def _tool(fn: Callable[..., str]) -> Callable[..., str]:
    """Register fn as an MCP tool whose description ends with the shared reply notes."""
    fn.__doc__ = (fn.__doc__ or "").rstrip() + "\n" + _DELETE_REPLY
    return mcp.tool()(fn)


@_tool
def delete_take_lane_clip(ctx: Context, track: int | str, lane: int, clip: int) -> str:
    """Delete one clip of a take lane, leaving the main lane and every other clip alone.

    Parameters:
    - track: Track number (1-based, groups included) or track name (exact, any case).
    - lane: Take lane number, 1-based, as list_take_lanes numbers them.
    - clip: Clip number within that lane, 1-based, as list_take_lanes numbers them.
    """
    return _run(
        "deleting a take-lane clip", live_take_lane_delete.delete_take_lane_clip, track, lane, clip
    )


@_tool
def delete_take_lane(ctx: Context, track: int | str, lane: int) -> str:
    """Delete one EMPTY take lane (a lane that still has clips is refused).

    Parameters:
    - track: Track number (1-based, groups included) or track name (exact, any case).
    - lane: Take lane number, 1-based, as list_take_lanes numbers them.
    """
    return _run("deleting a take lane", live_take_lane_delete.delete_take_lane, track, lane)
