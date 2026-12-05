"""Metering and CPU-load tools: track output meters and Live's process usage."""

import json
import math
from typing import Any

from mcp.server.fastmcp import Context

from MCP_Server import connection
from MCP_Server.conversions import to_zero_based
from MCP_Server.tools.base import ableton_tool

METER_MIN_DURATION_MS = 1
METER_MAX_DURATION_MS = 5000

# Live 12's track output meters (output_meter_left, output_meter_right,
# output_meter_level) map [-70 dBFS, +6 dBFS] linearly onto [0.0, 1.0]
# (0.0 = silence / at or below -70 dBFS, ~0.92105 = 0 dBFS, 1.0 = +6 dBFS),
# verified against sine-wave test tones in Live 12.4.16.
METER_FLOOR_DB = -70.0
METER_CEILING_DB = 6.0
METER_SPAN_DB = METER_CEILING_DB - METER_FLOOR_DB


def raw_meter_to_db(value: float) -> float | None:
    """Convert Live's raw 0.0-1.0 output meter value to dBFS.

    Returns ``None`` when the meter is at 0.0 (silence / at or below -70 dBFS).
    """
    raw = float(value)
    if raw <= 0.0:
        return None
    clamped = min(raw, 1.0)
    return round(METER_FLOOR_DB + clamped * METER_SPAN_DB, 2)


def _validate_duration_ms(duration_ms: Any) -> float:
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, (int, float)):
        raise ValueError("duration_ms must be a number")
    value = float(duration_ms)
    if not math.isfinite(value):
        raise ValueError("duration_ms must be a finite number")
    if value < METER_MIN_DURATION_MS or value > METER_MAX_DURATION_MS:
        raise ValueError(
            f"duration_ms must be between {METER_MIN_DURATION_MS} and "
            f"{METER_MAX_DURATION_MS} (got {duration_ms})"
        )
    return value


def _validate_track_indices(track_indices: Any) -> list[int] | None:
    if track_indices is None:
        return None
    if not isinstance(track_indices, (list, tuple)):
        raise ValueError("track_indices must be a list of 1-based track numbers or null")
    if not track_indices:
        raise ValueError("track_indices must not be empty; omit it to sample all tracks")
    seen: set[int] = set()
    zero_based: list[int] = []
    for idx in track_indices:
        if isinstance(idx, bool) or not isinstance(idx, int):
            raise ValueError("track_indices entries must be 1-based integers")
        zi = to_zero_based(idx, "track_indices")
        if zi not in seen:
            seen.add(zi)
            zero_based.append(zi)
    return zero_based


def _format_meter_stats(stats: dict[str, Any]) -> dict[str, Any]:
    left = float(stats.get("left", 0.0))
    right = float(stats.get("right", 0.0))
    level = float(stats.get("level", 0.0))
    return {
        "left": round(left, 6),
        "right": round(right, 6),
        "level": round(level, 6),
        "left_db": raw_meter_to_db(left),
        "right_db": raw_meter_to_db(right),
        "level_db": raw_meter_to_db(level),
    }


def _format_track_meter(row: dict[str, Any], *, is_session_track: bool = False) -> dict[str, Any]:
    formatted: dict[str, Any] = {}
    if is_session_track:
        idx = row.get("index")
        if isinstance(idx, int) and not isinstance(idx, bool):
            formatted["track_index"] = idx + 1
    if "return_track" in row:
        formatted["return_track"] = row["return_track"]
    formatted["name"] = row.get("name", "")
    if "kind" in row:
        formatted["kind"] = row["kind"]
    formatted["has_audio_output"] = bool(row.get("has_audio_output", True))
    formatted["peak"] = _format_meter_stats(row.get("peak") or {})
    formatted["average"] = _format_meter_stats(row.get("average") or {})
    return formatted


@ableton_tool("reading output meters")
def get_output_meters(
    ctx: Context,
    track_indices: list[int] | None = None,
    duration_ms: int = 500,
) -> str:
    """Sample track output meters over a window and return peak and average levels.

    Reads Live's ``output_meter_left``, ``output_meter_right`` and ``output_meter_level``
    across scheduled Remote Script ticks (never blocking Live's main thread for the
    window). Works whether the transport is stopped or playing, so live input,
    monitoring or plug-in noise shows up even while stopped.

    Parameters:
    - track_indices: Optional list of 1-based session track numbers to sample.
      Omit (null) to sample every session track and return track. The Main track
      is always included.
    - duration_ms: Sampling window length in milliseconds (1 to 5000, default 500).

    Returns JSON with ``duration_ms``, ``elapsed_ms``, ``sample_count``, ``is_playing``,
    ``tracks``, ``return_tracks`` and ``main``. Each entry reports ``peak`` and
    ``average`` with Live's raw 0.0-1.0 values (``left``, ``right``, ``level``) and
    their dBFS equivalents (``left_db``, ``right_db``, ``level_db``; ``null`` when
    silent at 0.0). ``left`` and ``right`` track the live channel meters; ``level``
    is Live's combined ``output_meter_level`` (which holds recent peaks briefly
    after playback stops). Tracks without audio output (for example empty MIDI
    tracks) report ``has_audio_output: false`` and 0.0 levels.
    """
    duration_val = _validate_duration_ms(duration_ms)
    zero_based = _validate_track_indices(track_indices)

    params: dict[str, Any] = {"duration_ms": duration_val}
    if zero_based is not None:
        params["track_indices"] = zero_based

    result = connection.get_ableton_connection().send_command("get_output_meters", params)
    tracks = [
        _format_track_meter(row, is_session_track=True)
        for row in (result.get("tracks") or [])
        if isinstance(row, dict)
    ]
    return_tracks = [
        _format_track_meter(row)
        for row in (result.get("return_tracks") or [])
        if isinstance(row, dict)
    ]
    raw_main = result.get("main")
    main = _format_track_meter(raw_main) if isinstance(raw_main, dict) else None

    payload = {
        "duration_ms": result.get("duration_ms", duration_val),
        "elapsed_ms": result.get("elapsed_ms", 0.0),
        "sample_count": result.get("sample_count", 0),
        "is_playing": bool(result.get("is_playing", False)),
        "tracks": tracks,
        "return_tracks": return_tracks,
        "main": main,
    }
    return json.dumps(payload, indent=2)


@ableton_tool("reading CPU load")
def get_cpu_load(ctx: Context) -> str:
    """Read Ableton Live's current audio CPU load.

    Returns JSON with ``average_process_usage`` and ``peak_process_usage`` from
    Live's Application object (the same percentage scale shown by Live's CPU meter;
    values above 100 indicate audio overload). Useful for checking CPU impact before
    and after freezing a track or toggling a heavy plug-in.
    """
    result = connection.get_ableton_connection().send_command("get_cpu_load")
    payload = {
        "average_process_usage": float(result.get("average_process_usage", 0.0)),
        "peak_process_usage": float(result.get("peak_process_usage", 0.0)),
    }
    return json.dumps(payload, indent=2)
