"""Take lane tools: list a track's take lanes, insert a lane, place an audio file's
window in a lane, comp a region onto the main lane, and delete a take-lane clip or an
empty lane.

Listing, insertion, audio placement and comping go through the Remote Script; listing
changes nothing. Deleting drives Live's own UI (see live_take_lane_delete.py), because
Live's script API cannot delete a take lane and ``Track.delete_clip`` removes a main-lane
clip when given a take-lane clip.
The delete tools reply with a JSON object, failures included.
"""

import json
import logging
import math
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


def _send(command: str, params: dict[str, Any]) -> str:
    result = connection.get_ableton_connection().send_command(command, params)
    return json.dumps(_reply_indices(result))


@ableton_tool("listing take lanes")
def list_take_lanes(ctx: Context, track_index: int) -> str:
    """List a track's take lanes, including empty lanes and each lane's clips.

    Track, lane and clip indices are 1-based. Each clip has name, start and
    end (absolute quarter-note beats), start_marker and end_marker (the part
    of the clip's source that plays, in beats, or seconds for unwarped
    audio), warping (null for MIDI) and file (the clip's own audio path,
    null for MIDI). The main arrangement lane is excluded. Re-list after
    deleting material: lane and clip indices shift when items are removed.
    """
    return _send("get_take_lanes", {"track_index": _index(track_index, "track_index")})


def _beats(value: float, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{field} must be a number of beats")
    return float(value)


@ableton_tool("comping a take-lane region")
def comp_take_lane_region(
    ctx: Context,
    track_index: int,
    lane_index: int,
    start_time: float,
    end_time: float,
    shift_beats: float = 0.0,
) -> str:
    """Copy a time range of one take lane onto the main lane, as Live's comping does.

    The take lane is left as it was. Each take-lane clip the range touches
    is copied, narrowed to its part of the range. The copy is a new clip made
    from the take's own audio file (or with its notes), as Live's comping
    does, given the take's warping, warp mode, gain and pitch; it must come
    out with the take's warp markers. Nothing is rendered. Live's
    duplicate call is not used: given a take-lane clip it copies main-lane
    clips instead. On the main lane, clips inside the range are
    replaced, and clips across its edges are trimmed to the parts outside it,
    not deleted. Where the lane has no clip inside the range, the main lane
    is left empty there. The copies and backups of the main-lane clips are
    built and checked past the end of the track before the main lane changes;
    if the result reads back wrong, the main lane is put back as it was.

    Parameters:
    - track_index: Track number (1-based).
    - lane_index: Take lane number (1-based), as list_take_lanes numbers them.
    - start_time: Range start, in song beats (quarter notes from the song start).
    - end_time: Range end, in song beats; must be after start_time.
    - shift_beats: Beats to move the copied range on the main lane (default 0:
      the main lane gets the take at the same time it was recorded).

    Refused before anything changes: an index out of range, an empty or
    inverted range, a range in which the lane has no clip, a range that would
    land outside the song, a looped take-lane clip whose loop repeats, and any
    comp while Live is recording in the Arrangement. Live may be playing.

    Returns JSON: {track_index, track, lane_index, lane, start_time, end_time,
    shift_beats, destination_start, destination_end, clips, clip?, replaced,
    trimmed, take_lanes_unchanged}. clips holds each new main-lane clip
    (clip_index on the main lane, start_time, end_time, start_marker,
    end_marker, file_path, warping, ...) with its source take-lane clip;
    clip repeats it when there is exactly one. replaced lists the main-lane
    clips removed; trimmed lists those cut back, with the beats each kept.
    """
    params = {
        "track_index": _index(track_index, "track_index"),
        "lane_index": _index(lane_index, "lane_index"),
        "start_time": _beats(start_time, "start_time"),
        "end_time": _beats(end_time, "end_time"),
        "shift_beats": _beats(shift_beats, "shift_beats"),
    }
    if params["start_time"] < 0:
        raise ValueError("start_time must not be negative")
    if params["end_time"] <= params["start_time"]:
        raise ValueError("end_time must be after start_time")
    return _send("comp_take_lane_region", params)


@ableton_tool("inserting a take lane")
def insert_take_lane(ctx: Context, track_index: int) -> str:
    """Insert one empty take lane on an audio or MIDI track through the Live API.

    track_index is 1-based. Returns track_index, the new lane_index (1-based),
    and lane_count. A bad index is refused before insertion.
    Live's API has no take-lane delete; use delete_take_lane for an empty lane.
    """
    return _send("insert_take_lane", {"track_index": _index(track_index, "track_index")})


@ableton_tool("creating a take-lane audio clip")
def create_take_lane_audio_clip(
    ctx: Context,
    track_index: int,
    lane_index: int,
    file_path: str,
    position: float,
    start_marker: float,
    end_marker: float,
    name: str,
) -> str:
    """Place audio from a file on an existing take lane through the Live API.

    Track and lane indices are 1-based, as list_take_lanes reports them.
    file_path must exist on the machine running Live. position is the song
    beat where the window's start (start_marker) lands, not the file's start.
    For example, position=16, start_marker=4, end_marker=8 places that window
    at beat 16. Markers are in beats for warped audio, seconds for unwarped audio,
    following the imported file's warp state. end_marker must be after
    start_marker. Looping is disabled and the loop range is set before markers.
    The position, markers and name are read back after Live applies them.

    Returns JSON: {track_index, lane_index, clip}, where clip has the same
    fields as list_take_lanes (clip_index, start, end, start_marker,
    end_marker, warping, name, file). Invalid indices, a missing file, a MIDI
    track, an inverted marker window, or a lane with a clip ending after
    position (the imported file first spans its full length and would
    overwrite it) are refused before creation. If Live fails after creation,
    the error leaves the clip in place for inspection with list_take_lanes;
    the API cannot safely delete a take-lane clip.
    """
    params = {
        "track_index": _index(track_index, "track_index"),
        "lane_index": _index(lane_index, "lane_index"),
        "file_path": file_path,
        "position": _beats(position, "position"),
        "start_marker": _beats(start_marker, "start_marker"),
        "end_marker": _beats(end_marker, "end_marker"),
        "name": name,
    }
    if params["position"] < 0:
        raise ValueError("position must not be negative")
    if params["start_marker"] < 0 or params["end_marker"] <= params["start_marker"]:
        raise ValueError(
            "start_marker must be nonnegative and end_marker must be after start_marker"
        )
    return _send("create_take_lane_audio_clip", params)


@ableton_tool("setting take-lane clip bounds")
def set_take_lane_clip_bounds(
    ctx: Context,
    track_index: int,
    lane_index: int,
    clip_index: int,
    start_marker: float | None = None,
    end_marker: float | None = None,
) -> str:
    """Change an existing take-lane clip's source window in place.

    All indices are 1-based, as list_take_lanes reports them. Supply either
    marker or both, in beats for MIDI and warped audio, seconds for unwarped
    audio. The clip's left edge stays at the same song beat. A looped clip
    keeps its looping and loop range; an unlooped clip's length follows its
    window. Returns {track_index, lane_index, clip, previous}, with clip in
    list_take_lanes format and previous holding the old markers and loop range.

    Bad indices, no markers, a nonfinite or inverted window, a negative audio
    start, Arrangement recording, and a longer window that would overlap the
    next clip are refused before any change. A new window that shares nothing
    with the old one makes the clip briefly span both, so it is refused if that
    span would overlap the next clip: go there in overlapping steps. For
    unwarped audio, added seconds are checked at Live's fastest tempo. Markers,
    left edge and all other clips in the lane are read back; a failed edit
    restores the old window and reports an error.
    """
    params = {
        "track_index": _index(track_index, "track_index"),
        "lane_index": _index(lane_index, "lane_index"),
        "clip_index": _index(clip_index, "clip_index"),
    }
    for key, value in (("start_marker", start_marker), ("end_marker", end_marker)):
        if value is not None:
            params[key] = _beats(value, key)
    if start_marker is None and end_marker is None:
        raise ValueError("Give start_marker, end_marker or both")
    if start_marker is not None and end_marker is not None and end_marker <= start_marker:
        raise ValueError("end_marker must be after start_marker")
    return _send("set_take_lane_clip_bounds", params)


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
