"""Warp marker tools for warped arrangement audio clips."""

import json
import math
from typing import Any

from mcp.server.fastmcp import Context

from MCP_Server import connection
from MCP_Server.conversions import to_zero_based
from MCP_Server.tools.base import ableton_tool


def _validate_index(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be a 1-based integer")
    return to_zero_based(value, field)


def _validate_finite_float(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{field} must be a finite number")
    return num


def _format_reply(result: dict[str, Any], track_index: int, clip_index: int) -> str:
    payload = dict(result)
    raw_track = payload.get("track_index")
    payload["track_index"] = (
        raw_track + 1
        if isinstance(raw_track, int) and not isinstance(raw_track, bool)
        else track_index
    )
    raw_clip = payload.get("clip_index")
    payload["clip_index"] = (
        raw_clip + 1 if isinstance(raw_clip, int) and not isinstance(raw_clip, bool) else clip_index
    )
    return json.dumps(payload)


@ableton_tool("reading clip warp markers")
def get_clip_warp_markers(ctx: Context, track_index: int, clip_index: int) -> str:
    """Read the warp markers of a warped arrangement audio clip.

    Refuses non-audio clips, unwarped clips, and out-of-range track or clip
    indices before touching Live's state.

    Parameters:
    - track_index: Session track number (1-based).
    - clip_index: Arrangement clip position on the track (1-based).

    Returns JSON with ``track_index``, ``track_name``, ``clip_index``,
    ``clip_name``, and ``warp_markers`` (a list of ``{beat_time, sample_time}``
    objects sorted by ``beat_time``, where ``beat_time`` is in clip beats and
    ``sample_time`` is in seconds of the audio file).
    """
    ti = _validate_index(track_index, "track_index")
    ci = _validate_index(clip_index, "clip_index")
    result = connection.get_ableton_connection().send_command(
        "get_clip_warp_markers",
        {"track_index": ti, "clip_index": ci},
    )
    return _format_reply(result, track_index, clip_index)


@ableton_tool("adding warp marker")
def add_warp_marker(
    ctx: Context,
    track_index: int,
    clip_index: int,
    beat_time: float,
    sample_time: float | None = None,
) -> str:
    """Add a warp marker to a warped arrangement audio clip and read markers back.

    When ``sample_time`` is omitted (null), the marker is placed using the
    clip's current beat-to-sample mapping at ``beat_time`` without shifting
    playback timing. Refuses non-audio clips, unwarped clips, out-of-range
    indices, duplicate beat times, and negative or out-of-order sample times
    before changing anything.

    Parameters:
    - track_index: Session track number (1-based).
    - clip_index: Arrangement clip position on the track (1-based).
    - beat_time: Clip beat time where the marker should be added.
    - sample_time: Optional audio-file time in seconds. Omit to use the clip's
      current mapping at ``beat_time``.

    Returns JSON with ``track_index``, ``track_name``, ``clip_index``,
    ``clip_name``, ``added`` (``{beat_time, sample_time}``), ``before``, and
    ``after`` marker lists read back from Live.
    """
    ti = _validate_index(track_index, "track_index")
    ci = _validate_index(clip_index, "clip_index")
    bt = _validate_finite_float(beat_time, "beat_time")
    params: dict[str, Any] = {
        "track_index": ti,
        "clip_index": ci,
        "beat_time": bt,
    }
    if sample_time is not None:
        st = _validate_finite_float(sample_time, "sample_time")
        if st < 0.0:
            raise ValueError(f"sample_time must be >= 0, got {sample_time}")
        params["sample_time"] = st

    result = connection.get_ableton_connection().send_command("add_warp_marker", params)
    return _format_reply(result, track_index, clip_index)


@ableton_tool("moving warp marker")
def move_warp_marker(
    ctx: Context,
    track_index: int,
    clip_index: int,
    beat_time: float,
    beat_time_distance: float,
) -> str:
    """Move an existing warp marker on a warped arrangement audio clip and read markers back.

    Shifts the marker currently at ``beat_time`` by ``beat_time_distance``
    beats while keeping its ``sample_time`` pinned to the same audio transient.
    Refuses non-audio clips, unwarped clips, out-of-range indices, missing
    markers, and moves that would cross or reach a neighbouring marker before
    changing anything.

    Parameters:
    - track_index: Session track number (1-based).
    - clip_index: Arrangement clip position on the track (1-based).
    - beat_time: Current clip beat time of the warp marker to move.
    - beat_time_distance: Relative beat offset to move the marker (positive
      moves later, negative moves earlier).

    Returns JSON with ``track_index``, ``track_name``, ``clip_index``,
    ``clip_name``, ``moved`` (``{from_beat_time, to_beat_time,
    beat_time_distance, sample_time}``), ``before``, and ``after`` marker lists
    read back from Live.
    """
    ti = _validate_index(track_index, "track_index")
    ci = _validate_index(clip_index, "clip_index")
    bt = _validate_finite_float(beat_time, "beat_time")
    dist = _validate_finite_float(beat_time_distance, "beat_time_distance")
    result = connection.get_ableton_connection().send_command(
        "move_warp_marker",
        {
            "track_index": ti,
            "clip_index": ci,
            "beat_time": bt,
            "beat_time_distance": dist,
        },
    )
    return _format_reply(result, track_index, clip_index)


@ableton_tool("removing warp marker")
def remove_warp_marker(
    ctx: Context,
    track_index: int,
    clip_index: int,
    beat_time: float,
) -> str:
    """Remove an existing warp marker from a warped arrangement audio clip and read markers back.

    Refuses non-audio clips, unwarped clips, out-of-range indices, and beat
    times with no matching warp marker before changing anything.

    Parameters:
    - track_index: Session track number (1-based).
    - clip_index: Arrangement clip position on the track (1-based).
    - beat_time: Clip beat time of the warp marker to remove.

    Returns JSON with ``track_index``, ``track_name``, ``clip_index``,
    ``clip_name``, ``removed`` (``{beat_time, sample_time}``), ``before``, and
    ``after`` marker lists read back from Live.
    """
    ti = _validate_index(track_index, "track_index")
    ci = _validate_index(clip_index, "clip_index")
    bt = _validate_finite_float(beat_time, "beat_time")
    result = connection.get_ableton_connection().send_command(
        "remove_warp_marker",
        {
            "track_index": ti,
            "clip_index": ci,
            "beat_time": bt,
        },
    )
    return _format_reply(result, track_index, clip_index)
