"""Arrangement tools: song position, loop, cue points, clips and automation.

Positions are given as a 1-based bar (converted with the Set's current time
signature) or, when the bar is 0, as a 0-based beat. Cue-point tools also
accept a 0-based beat offset within *bar* when *bar* > 0.
"""

import json
from typing import Any

from mcp.server.fastmcp import Context

from MCP_Server import connection
from MCP_Server.conversions import (
    ALL_TRACKS,
    DEFAULT_TIME_SIGNATURE,
    arrangement_clip_target,
    bar_to_beat,
    beat_to_bar,
    optional_to_zero_based,
    to_zero_based,
    validate_track_indices,
)
from MCP_Server.tools.base import ableton_tool

ARRANGEMENT_TIP = "\nTip: use set_ableton_view(view='Arranger') to see changes in arrangement view."
# control_arrangement_view's track_index when no track is given.
NO_TRACK = 0


def _get_time_signature() -> tuple[int, int]:
    """Get the current time signature (numerator, denominator) from Live."""
    info = connection.get_ableton_connection().send_command("get_session_info")
    numerator, denominator = DEFAULT_TIME_SIGNATURE
    return info.get("signature_numerator", numerator), info.get(
        "signature_denominator", denominator
    )


def _convert_bar_to_beat(bar: int, beat: float = 0.0) -> float:
    """Convert a 1-based bar to beats, or return *beat* when bar is 0."""
    if bar > 0:
        num, denom = _get_time_signature()
        return bar_to_beat(bar, num, denom)
    return beat


def _bar_range(start: float, end: float, num: int, denom: int) -> str:
    return f"{beat_to_bar(start, num, denom)}-{beat_to_bar(end, num, denom)}"


def _num(value: float | None) -> str:
    """A beat or clip time printed exactly enough to edit with: 312.0 -> "312"."""
    if value is None:
        return "?"
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _yes_no(value: object) -> str:
    return "yes" if value else "no"


def _clip_beats(clip: dict) -> str:
    """One line of a clip's exact positions in beats and its loop state."""
    start, end = clip.get("start_time", 0), clip.get("end_time", 0)
    line = (
        f"beats {_num(start)}-{_num(end)} (length {_num(end - start)}) | "
        f"looping: {_yes_no(clip.get('looping'))}, "
        f"loop {_num(clip.get('loop_start'))}-{_num(clip.get('loop_end'))} | "
        f"markers {_num(clip.get('start_marker'))}-{_num(clip.get('end_marker'))} | "
        f"muted: {_yes_no(clip.get('muted'))}"
    )
    if clip.get("is_audio") and not clip.get("warping"):
        line += " (unwarped: loop and markers in seconds of the file)"
    return line


def _audio_source(clip: dict) -> str:
    """The audio file an arrangement clip plays and, if unwarped, which seconds of it."""
    if not clip.get("file_path"):
        return ""
    file_name = clip["file_path"].rsplit("/", 1)[-1]
    if clip.get("warping"):
        return f" [{file_name}, warped]"
    return (
        f" [{file_name}, unwarped, file {clip.get('loop_start', 0):.3f}-"
        f"{clip.get('loop_end', 0):.3f}s]"
    )


@ableton_tool("getting arrangement info")
def get_arrangement_info(ctx: Context, track_index: int = 0) -> str:
    """Get arrangement clips and transport state.

    Each clip is listed by bar, then on a second line with its exact beats:
    start, end and length in song beats, looping, loop start/end and start/end
    markers in clip time, and whether it is muted. The loop line gives the
    transport loop's bars, on/off, start beat and length in beats. Tracks
    currently overridden by a Session View clip are marked
    ``[OVERRIDDEN BY SESSION]``, and the header notes when Live's Back to
    Arrangement button is active.

    Parameters:
    - track_index: Track number (1-based). 0 = all tracks.
    """
    ableton = connection.get_ableton_connection()
    idx = optional_to_zero_based(track_index, "track_index")
    result = ableton.send_command(
        "get_arrangement_info", {"track_index": idx if idx is not None else ALL_TRACKS}
    )

    transport = result.get("transport", {})
    num = transport.get("signature_numerator", DEFAULT_TIME_SIGNATURE[0])
    denom = transport.get("signature_denominator", DEFAULT_TIME_SIGNATURE[1])

    lines = [
        "=== Arrangement Info ===",
        f"Tempo: {transport.get('tempo')} BPM | "
        f"Time Sig: {num}/{denom} | "
        f"Playing: {transport.get('is_playing')} | "
        f"Position: bar {beat_to_bar(transport.get('current_time', 0), num, denom)}",
    ]
    if transport.get("back_to_arranger"):
        lines.append("Back to Arrangement: active (Session view is overriding Arrangement)")
    if "loop_enabled" in transport:
        loop_start = transport.get("loop_start", 0)
        loop_length = transport.get("loop_length", 0)
        lines.append(
            f"Loop: bars {_bar_range(loop_start, loop_start + loop_length, num, denom)} | "
            f"{'on' if transport.get('loop_enabled') else 'off'} | "
            f"start beat {_num(loop_start)}, length {_num(loop_length)} beats"
        )

    for track in result.get("tracks", []):
        clips = track.get("arrangement_clips", [])
        kind = "MIDI" if track.get("is_midi") else "Audio"
        override = " [OVERRIDDEN BY SESSION]" if track.get("overridden_by_session") else ""
        lines.append(
            f"\nTrack {track['index'] + 1}: {track['name']} ({kind}) — {len(clips)} clip(s){override}"
        )
        for clip in clips:
            bars = _bar_range(clip.get("start_time", 0), clip.get("end_time", 0), num, denom)
            muted = " [MUTED]" if clip.get("muted") else ""
            lines.append(
                f'  {clip.get("index", 0) + 1}. "{clip.get("name", "")}" bars {bars}{muted}'
                f"{_audio_source(clip)}"
            )
            lines.append(f"     {_clip_beats(clip)}")

    return "\n".join(lines)


def _format_track_refs(rows: Any) -> list[dict[str, Any]]:
    """Convert Remote Script ``{"index": 0-based, "name": ...}`` rows to 1-based track_index."""
    formatted: list[dict[str, Any]] = []
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        idx = row.get("index")
        entry: dict[str, Any] = {}
        if isinstance(idx, int) and not isinstance(idx, bool):
            entry["track_index"] = idx + 1
        if "name" in row:
            entry["name"] = row["name"]
        formatted.append(entry)
    return formatted


@ableton_tool("returning to arrangement")
def back_to_arrangement(
    ctx: Context,
    track_indices: list[int] | None = None,
) -> str:
    """Stop playing Session clips, return tracks to the Arrangement, and read state back.

    Returns Arrangement playback control after Session View clips have overridden
    tracks (turning their Arrangement clips translucent/greyed out). Refuses an
    out-of-range index before changing anything. When ``track_indices`` is
    omitted (null), stops playing or triggered Session clips on all tracks and
    sets ``song.back_to_arranger = False`` (Live's global Back to Arrangement
    button). When ``track_indices`` is provided, stops playing or triggered
    Session clips and sets ``track.back_to_arranger = False`` only on those
    tracks so unselected tracks keep playing in Session View (Live keeps
    ``song.back_to_arranger`` true while any other track, return track, or
    master/tempo automation remains overridden; requires Live 12+ per-track
    ``back_to_arranger`` and refuses before changing anything on older Live
    versions). Reads the state back after Live commits it.

    Parameters:
    - track_indices: Optional list of 1-based session track numbers to return
      to the Arrangement. Omit (null) to return all tracks.

    Returns JSON: ``{ok, back_to_arranger, stopped_tracks, overridden_tracks}``,
    with 1-based ``track_index`` entries. When ``track_indices`` is omitted,
    ``ok`` is true when no tracks remain overridden and ``back_to_arranger`` is
    false; when ``track_indices`` is provided, ``ok`` is true when none of the
    targeted tracks remain overridden (``back_to_arranger`` is still reported as
    read back).
    """
    zero_based = validate_track_indices(
        track_indices,
        empty_hint="omit it to return all tracks to the arrangement",
    )
    params: dict[str, Any] = {}
    if zero_based is not None:
        params["track_indices"] = zero_based

    result = connection.get_ableton_connection().send_command("back_to_arrangement", params)
    back_to_arranger = bool(result.get("back_to_arranger", False))
    stopped_tracks = _format_track_refs(result.get("stopped_tracks"))
    overridden_tracks = _format_track_refs(result.get("overridden_tracks"))

    if zero_based is None:
        ok = not overridden_tracks and not back_to_arranger
    else:
        requested = {zi + 1 for zi in zero_based}
        ok = not any(t.get("track_index") in requested for t in overridden_tracks)
    payload = {
        "ok": ok,
        "back_to_arranger": back_to_arranger,
        "stopped_tracks": stopped_tracks,
        "overridden_tracks": overridden_tracks,
    }
    return json.dumps(payload, indent=2)


@ableton_tool("getting cue points")
def get_cue_points(ctx: Context) -> str:
    """List all cue points (locators) with bar positions."""
    result = connection.get_ableton_connection().send_command("get_cue_points")
    num, denom = _get_time_signature()

    cues = result.get("cue_points", [])
    if not cues:
        return "No cue points in this project."

    lines = ["=== Cue Points ==="]
    for cue in cues:
        bar = beat_to_bar(cue.get("time", 0), num, denom)
        lines.append(f'  "{cue.get("name", "")}" — bar {bar}')
    return "\n".join(lines)


@ableton_tool("setting song time")
def set_song_time(ctx: Context, bar: int = 0, beat: float = 0.0) -> str:
    """Jump playback to a position.

    Parameters:
    - bar: Bar number (1-based). Takes precedence over beat.
    - beat: Beat position (0-based).
    """
    ableton = connection.get_ableton_connection()
    time_val = _convert_bar_to_beat(bar, beat)
    ableton.send_command("set_song_time", {"time": time_val})
    num, denom = _get_time_signature()
    return f"Jumped to bar {beat_to_bar(time_val, num, denom)} (beat {time_val})"


def _loop_differences(result: dict) -> list[str]:
    """Where the loop Live reports differs from the one that was requested."""
    requested = result.get("requested")
    if not isinstance(requested, dict):
        return []
    wrong = []
    if bool(requested.get("enabled")) != bool(result.get("enabled")):
        wrong.append(f"loop {'on' if requested.get('enabled') else 'off'}")
    for key in ("start", "length"):
        want, got = requested.get(key), result.get(key)
        if want is not None and got is not None and abs(want - got) > 1e-6:
            wrong.append(f"{key} {_num(want)}")
    return wrong


@ableton_tool("setting arrangement loop")
def set_arrangement_loop(
    ctx: Context,
    enabled: bool = True,
    start_bar: int = 0,
    end_bar: int = 0,
    # Bare type with a None default, as for set_arrangement_clip_property:
    # None means "leave as it is", so a loop can start at beat 0.
    start_beat: float = None,
    length_beats: float = None,
) -> str:
    """Enable/disable arrangement loop and set region.

    The reply is the loop as Live shows it after the change, read back once
    Live has applied it.

    Parameters:
    - enabled: Whether loop is on.
    - start_bar: Loop start (1-based). Takes precedence over start_beat.
    - end_bar: Loop end (1-based). Used with start_bar to compute length.
    - start_beat: Loop start in beats (0 = the start of the song). Omit to keep it.
    - length_beats: Loop length in beats. Omit to keep it.
    """
    ableton = connection.get_ableton_connection()
    num, denom = _get_time_signature()

    params: dict[str, bool | float] = {"enabled": enabled}
    if start_bar > 0:
        params["start"] = bar_to_beat(start_bar, num, denom)
        if end_bar > start_bar:
            params["length"] = bar_to_beat(end_bar, num, denom) - params["start"]
    else:
        if start_beat is not None:
            if start_beat < 0:
                raise ValueError(f"start_beat must be >= 0, got {start_beat}")
            params["start"] = start_beat
        if length_beats is not None:
            if length_beats <= 0:
                raise ValueError(f"length_beats must be > 0, got {length_beats}")
            params["length"] = length_beats

    result = ableton.send_command("set_arrangement_loop", params)
    state = "enabled" if result.get("enabled") else "disabled"
    loop_start = result.get("start", 0)
    loop_length = result.get("length", 0)
    msg = (
        f"Loop {state}: bars {_bar_range(loop_start, loop_start + loop_length, num, denom)} "
        f"(start beat {_num(loop_start)}, length {_num(loop_length)} beats)"
    )
    wrong = _loop_differences(result)
    if wrong:
        msg += f"\nWarning: Live shows the loop above, but {', '.join(wrong)} was requested"
    return msg


@ableton_tool("jumping to cue point")
def jump_to_cue_point(ctx: Context, direction: str = "", name: str = "") -> str:
    """Jump to a cue point.

    Parameters:
    - direction: "next" or "prev"
    - name: Cue point name to jump to.
    """
    ableton = connection.get_ableton_connection()
    params = {}
    if direction:
        params["direction"] = direction
    if name:
        params["name"] = name
    result = ableton.send_command("jump_to_cue", params)
    return f"Jumped to cue point: {result}"


def _cue_position_to_beat(bar: int, beat: float, num: int, denom: int) -> float:
    """Resolve a cue position in beats: 1-based bar + 0-based beat offset, or absolute beat when bar is 0."""
    if bar < 0:
        raise ValueError(f"bar must be >= 0, got {bar}")
    if beat < 0:
        raise ValueError(f"beat must be >= 0, got {beat}")
    if bar > 0:
        return bar_to_beat(bar, num, denom) + beat
    return float(beat)


@ableton_tool("creating cue point")
def create_cue_point(ctx: Context, bar: int = 0, beat: float = 0.0, name: str = "") -> str:
    """Create a cue point (locator) at a position and verify it landed there.

    Moves the playhead, waits for Live to apply the new song time on a later
    tick before toggling the cue, re-reads Live's cue points to verify the
    position and name, and reports the actual bar and beat time. Fails if a
    cue point already exists there, if the playhead does not move to the
    requested beat, or if the cue or its name does not stick.

    Parameters:
    - bar: Bar number (1-based). When > 0, *beat* is added as a 0-based beat
      offset within that bar (e.g., bar=82, beat=2 in 4/4 is beat 326.0).
      When 0, *beat* is an absolute 0-based beat position in the song.
    - beat: 0-based beat offset within *bar* when bar > 0, or absolute 0-based
      beat position when bar is 0.
    - name: Optional name for the cue point.
    """
    ableton = connection.get_ableton_connection()
    num, denom = _get_time_signature()
    time_val = _cue_position_to_beat(bar, beat, num, denom)
    result = ableton.send_command("create_cue_point", {"time": time_val, "name": name})
    actual_time = float(result.get("time", time_val))
    actual_name = result.get("name", name)
    actual_bar = beat_to_bar(actual_time, num, denom)
    return f"Created cue point '{actual_name}' at bar {actual_bar} (time: {actual_time} beats)"


@ableton_tool("deleting cue point")
def delete_cue_point(ctx: Context, bar: int = 0, beat: float = 0.0) -> str:
    """Delete the cue point (locator) at a position and verify only it was removed.

    Refuses when no cue point exists at the requested position. Moves the
    playhead to that cue's exact beat, waits for Live to apply it on a later
    tick before toggling, re-reads Live's cue points to confirm only that cue
    was removed, and reports the deleted cue's bar and beat time.

    Parameters:
    - bar: Bar number (1-based). When > 0, *beat* is added as a 0-based beat
      offset within that bar (e.g., bar=82, beat=2 in 4/4 is beat 326.0).
      When 0, *beat* is an absolute 0-based beat position in the song.
    - beat: 0-based beat offset within *bar* when bar > 0, or absolute 0-based
      beat position when bar is 0.
    """
    ableton = connection.get_ableton_connection()
    num, denom = _get_time_signature()
    time_val = _cue_position_to_beat(bar, beat, num, denom)
    result = ableton.send_command("delete_cue_point", {"time": time_val})
    actual_time = float(result.get("time", time_val))
    actual_name = result.get("name", "")
    actual_bar = beat_to_bar(actual_time, num, denom)
    label = f" '{actual_name}'" if actual_name else ""
    return f"Deleted cue point{label} at bar {actual_bar} (time: {actual_time} beats)"


@ableton_tool("creating arrangement MIDI clip")
def create_arrangement_midi_clip(
    ctx: Context,
    track_index: int,
    start_bar: int = 0,
    end_bar: int = 0,
    start_beat: float = 0.0,
    length_beats: float = 4.0,
    name: str = "",
) -> str:
    """Create an empty MIDI clip in the arrangement.

    Parameters:
    - track_index: Track number (1-based).
    - start_bar: Start bar (1-based). Takes precedence over start_beat.
    - end_bar: End bar (1-based). Used with start_bar to compute length.
    - start_beat: Start position in beats.
    - length_beats: Clip length in beats.
    - name: Optional clip name.
    """
    ableton = connection.get_ableton_connection()
    num, denom = _get_time_signature()

    position, length = start_beat, length_beats
    if start_bar > 0:
        position = bar_to_beat(start_bar, num, denom)
        if end_bar > start_bar:
            length = bar_to_beat(end_bar, num, denom) - position

    ti = to_zero_based(track_index, "track_index")
    params = {"track_index": ti, "position": position, "length": length}
    if name:
        params["name"] = name
    result = ableton.send_command("create_arrangement_clip", params)

    msg = (
        f"Created MIDI clip on track {track_index} at "
        f"bar {beat_to_bar(position, num, denom)}, "
        f"length {length} beats"
    )
    if name:
        msg += f", named '{result.get('name', name)}'"
    overlapped = result.get("overlapped_clips", [])
    if overlapped:
        msg += f"\nWarning: overlapped existing clips: {', '.join(overlapped)}"
    return msg + ARRANGEMENT_TIP


@ableton_tool("creating arrangement audio clip")
def create_arrangement_audio_clip(
    ctx: Context,
    track_index: int,
    file_path: str,
    start_bar: int = 0,
    start_beat: float = 0.0,
) -> str:
    """Place an audio file as a clip in the arrangement.

    Parameters:
    - track_index: Track number (1-based).
    - file_path: Path to the audio file.
    - start_bar: Start bar (1-based).
    - start_beat: Start position in beats.
    """
    ableton = connection.get_ableton_connection()
    position = _convert_bar_to_beat(start_bar, start_beat)
    ti = to_zero_based(track_index, "track_index")
    ableton.send_command(
        "create_arrangement_audio_clip",
        {"track_index": ti, "position": position, "file_path": file_path},
    )
    return f"Created audio clip from '{file_path}' on track {track_index}" + ARRANGEMENT_TIP


@ableton_tool("duplicating clip to arrangement")
def duplicate_clip_to_arrangement(
    ctx: Context,
    track_index: int,
    clip_index: int,
    destination_bar: int = 0,
    destination_beat: float = 0.0,
) -> str:
    """Copy a session clip to the arrangement.

    Parameters:
    - track_index: Track number (1-based).
    - clip_index: Session clip slot (1-based).
    - destination_bar: Destination bar (1-based).
    - destination_beat: Destination beat.
    """
    ableton = connection.get_ableton_connection()
    dest = _convert_bar_to_beat(destination_bar, destination_beat)
    ti = to_zero_based(track_index, "track_index")
    ci = to_zero_based(clip_index, "clip_index")
    ableton.send_command(
        "duplicate_to_arrangement",
        {"track_index": ti, "clip_index": ci, "destination_time": dest},
    )
    return f"Duplicated session clip to arrangement on track {track_index}" + ARRANGEMENT_TIP


@ableton_tool("deleting arrangement clip")
def delete_arrangement_clip(
    ctx: Context,
    track_index: int,
    clip_index: int = 0,
    clip_name: str = "",
) -> str:
    """Delete an arrangement clip.

    Parameters:
    - track_index: Track number (1-based).
    - clip_index: Clip position in arrangement (1-based).
    - clip_name: Clip name (alternative to clip_index).
    """
    ableton = connection.get_ableton_connection()
    params: dict[str, int | str] = {"track_index": to_zero_based(track_index, "track_index")}
    if clip_name:
        params["clip_name"] = clip_name
    elif clip_index > 0:
        params["clip_index"] = to_zero_based(clip_index, "clip_index")
    else:
        return "Error: provide clip_index or clip_name"

    ableton.send_command("delete_arrangement_clip", params)
    ref = f"'{clip_name}'" if clip_name else f"#{clip_index}"
    return f"Deleted arrangement clip {ref} on track {track_index}" + ARRANGEMENT_TIP


def _overlap_warning(result: dict) -> str:
    overlapped = result.get("overlapped_clips", [])
    if not overlapped:
        return ""
    return (
        f"\nWarning: overlapped existing clips: {', '.join(overlapped)}"
        " (as with pasting, Live cuts out the part the new clip covers: a clip it lands"
        " inside is split around it)"
    )


def _audio_settings(result: dict) -> str:
    if not result.get("is_audio"):
        return ""
    warp = "warped" if result.get("warping") else "unwarped (plays at original speed)"
    return (
        f"\nAudio: {result.get('file_path')} | {warp} | gain {result.get('gain')} | "
        f"pitch {result.get('pitch_coarse')} st {result.get('pitch_fine')} ct"
    )


@ableton_tool("copying arrangement clip region")
def copy_arrangement_clip_region(
    ctx: Context,
    track_index: int,
    region_start_seconds: float,
    region_end_seconds: float,
    clip_index: int = 0,
    clip_name: str = "",
    destination_bar: int = 0,
    destination_beat: float = 0.0,
) -> str:
    """Copy part of an arrangement audio clip to a new position on the same track.

    The copy plays the source clip's own audio file (no new file is rendered)
    and keeps the source's name, warping, warp mode, gain and pitch, so an
    unwarped source still plays at its original speed.

    Parameters:
    - track_index: Track holding the source clip (1-based).
    - region_start_seconds: Region start, in seconds of the clip's audio file
      (0 = the file's first sample, not the clip's left edge).
    - region_end_seconds: Region end, in seconds of the clip's audio file.
    - clip_index: Source clip position in the arrangement (1-based).
    - clip_name: Source clip name (alternative to clip_index).
    - destination_bar: Destination bar (1-based). Takes precedence over destination_beat.
    - destination_beat: Destination position in beats (0-based).
    """
    ableton = connection.get_ableton_connection()
    params = {
        "track_index": to_zero_based(track_index, "track_index"),
        **arrangement_clip_target(clip_index, clip_name),
        "destination_time": _convert_bar_to_beat(destination_bar, destination_beat),
        "region_start": region_start_seconds,
        "region_end": region_end_seconds,
    }
    result = ableton.send_command("copy_arrangement_audio_region", params)
    num, denom = _get_time_signature()
    start = result.get("start_time", params["destination_time"])
    msg = (
        f"Copied {region_start_seconds}-{region_end_seconds}s of "
        f"'{result.get('source_clip', clip_name)}' on '{result.get('track')}' "
        f"to bar {beat_to_bar(start, num, denom)} (beat {start}), "
        f"length {result.get('length')} beats"
    )
    return msg + _audio_settings(result) + _overlap_warning(result) + ARRANGEMENT_TIP


@ableton_tool("moving arrangement clip")
def move_arrangement_clip(
    ctx: Context,
    track_index: int,
    clip_index: int = 0,
    clip_name: str = "",
    destination_bar: int = 0,
    destination_beat: float = 0.0,
) -> str:
    """Move an arrangement clip to a new position on the same track.

    Live has no move call, so the clip is duplicated to the new position, the
    copy is checked against the original (audio file, markers, warping, gain,
    pitch, and length unless it is unwarped audio), and only then is the
    original deleted.

    Parameters:
    - track_index: Track holding the clip (1-based).
    - clip_index: Clip position in the arrangement (1-based).
    - clip_name: Clip name (alternative to clip_index).
    - destination_bar: Destination bar (1-based). Takes precedence over destination_beat.
    - destination_beat: Destination position in beats (0-based).
    """
    ableton = connection.get_ableton_connection()
    params = {
        "track_index": to_zero_based(track_index, "track_index"),
        **arrangement_clip_target(clip_index, clip_name),
        "destination_time": _convert_bar_to_beat(destination_bar, destination_beat),
    }
    result = ableton.send_command("move_arrangement_clip", params)
    num, denom = _get_time_signature()
    start = result.get("start_time", params["destination_time"])
    old = result.get("moved_from", 0)
    msg = (
        f"Moved '{result.get('name') or '(unnamed)'}' on '{result.get('track')}' from bar "
        f"{beat_to_bar(old, num, denom)} (beat {old}) to "
        f"bar {beat_to_bar(start, num, denom)} (beat {start})"
    )
    return msg + _audio_settings(result) + _overlap_warning(result) + ARRANGEMENT_TIP


@ableton_tool("setting arrangement clip property")
def set_arrangement_clip_property(
    ctx: Context,
    track_index: int,
    clip_index: int = 1,
    clip_name: str = "",
    name: str = "",
    # These keep the bare type with a None default (not "X | None") because
    # that is the parameter schema MCP clients already see.
    muted: bool = None,
    color: int = None,
    looping: bool = None,
    loop_start: float = None,
    loop_end: float = None,
    gain: float = None,
    pitch_coarse: int = None,
    pitch_fine: float = None,
    warping: bool = None,
    warp_mode: int = None,
) -> str:
    """Set properties on an arrangement clip.

    Parameters:
    - track_index: Track number (1-based).
    - clip_index: Clip position (1-based).
    - clip_name: Clip name (alternative to clip_index).
    - name: New clip name.
    - muted: Mute state.
    - color: Color (0x00RRGGBB).
    - looping: Loop on/off.
    - loop_start: Loop start in beats.
    - loop_end: Loop end in beats.
    - gain: Audio gain (0.0-1.0).
    - pitch_coarse: Semitone pitch shift (-48 to 48).
    - pitch_fine: Fine pitch shift (-50 to 49 cents).
    - warping: Warp on/off.
    - warp_mode: Warp mode (0-6).
    """
    ableton = connection.get_ableton_connection()
    ti = to_zero_based(track_index, "track_index")
    target = arrangement_clip_target(clip_index, clip_name)

    # "name" goes last: renaming first would break name-based lookup
    # for the remaining properties.
    props = {
        "muted": muted,
        "color": color,
        "looping": looping,
        "loop_start": loop_start,
        "loop_end": loop_end,
        "gain": gain,
        "pitch_coarse": pitch_coarse,
        "pitch_fine": pitch_fine,
        "warping": warping,
        "warp_mode": warp_mode,
        "name": name,
    }

    changes = []
    changed_clip = None
    for prop_name, value in props.items():
        if value is None or value == "":
            continue
        result = ableton.send_command(
            "set_arrangement_clip_property",
            {"track_index": ti, **target, "property": prop_name, "value": value},
        )
        if not changed_clip and isinstance(result, dict):
            changed_clip = result.get("clip_name")
        changes.append(f"{prop_name}={value}")

    if not changes:
        return "No properties specified to change."

    label = changed_clip or clip_name
    ref = f"'{label}'" if label else f"clip {clip_index}"
    return f"Updated {ref} on track {track_index}: {', '.join(changes)}"


@ableton_tool("controlling arrangement view")
def control_arrangement_view(ctx: Context, action: str, track_index: int = 0) -> str:
    """Control the arrangement view.

    Zoom and scroll actions preserve track heights and take-lane visibility.
    zoom_in/zoom_out narrow/widen the visible time range. Live's API cannot
    scroll the visible Arrangement window: scroll_left/scroll_right move only
    the insertion point earlier/later in time.

    Parameters:
    - action: One of: zoom_in, zoom_out, scroll_left, scroll_right,
              follow_on, follow_off, collapse_track, expand_track.
    - track_index: Track number (1-based, for collapse/expand).
    """
    ableton = connection.get_ableton_connection()
    ti = optional_to_zero_based(track_index, "track_index")
    ableton.send_command(
        "control_arrangement_view",
        {"action": action, "track_index": ti if ti is not None else NO_TRACK},
    )
    return f"Arrangement view: {action} done"


@ableton_tool("managing clip automation")
def manage_clip_automation(
    ctx: Context,
    track_index: int,
    clip_index: int = 1,
    clip_name: str = "",
    action: str = "create",
    parameter_name: str = "volume",
) -> str:
    """Create or clear automation envelopes on arrangement clips.

    Parameters:
    - track_index: Track number (1-based).
    - clip_index: Clip position (1-based).
    - clip_name: Clip name (alternative to clip_index).
    - action: "create", "clear", or "clear_all".
    - parameter_name: Parameter to automate (e.g., "volume", "panning").
    """
    ableton = connection.get_ableton_connection()
    params = {
        "track_index": to_zero_based(track_index, "track_index"),
        **arrangement_clip_target(clip_index, clip_name),
        "action": action,
        "parameter_name": parameter_name,
    }
    result = ableton.send_command("manage_clip_automation", params)

    changed_clip = result.get("clip_name") if isinstance(result, dict) else None
    label = changed_clip or clip_name
    ref = f"clip '{label}'" if label else f"clip {clip_index}"
    if action == "clear_all":
        return f"Cleared all automation on {ref}, track {track_index}"
    return f"Automation {action}: {parameter_name} on {ref}, track {track_index}"


def _clip_ref(result: dict) -> str:
    clip = result.get("clip", {})
    return f"'{clip.get('name') or '(unnamed)'}' on '{result.get('track')}'"


def _clip_summary(clip: dict) -> str:
    index = clip.get("index")
    number = f"#{index + 1} " if isinstance(index, int) else ""
    return f'{number}"{clip.get("name", "")}" {_clip_beats(clip)}'


def _note_line(note: dict) -> str:
    song = note.get("song_time")
    where = f"song beat {_num(song)}" if song is not None else "not played"
    return (
        f"  pitch {note.get('pitch')} | start {_num(note.get('start_time'))} ({where}) | "
        f"duration {_num(note.get('duration'))} | velocity {_num(note.get('velocity'))} | "
        f"muted: {_yes_no(note.get('mute'))}"
    )


@ableton_tool("adding notes to arrangement clip")
def add_notes_to_arrangement_clip(
    ctx: Context, track_index: int, clip_index: int, notes: list[dict[str, int | float | bool]]
) -> str:
    """Add MIDI notes to an arrangement MIDI clip.

    Parameters:
    - track_index: Track number (1-based).
    - clip_index: Clip position in the arrangement (1-based).
    - notes: List of notes, each {"pitch", "start_time" (clip beats), "duration",
      "velocity", "mute"}.
    """
    ableton = connection.get_ableton_connection()
    result = ableton.send_command(
        "add_notes_to_arrangement_clip",
        {
            "track_index": to_zero_based(track_index, "track_index"),
            "clip_index": to_zero_based(clip_index, "clip_index"),
            "notes": notes,
        },
    )
    count = result.get("note_count", len(notes))
    return f"Added {count} note(s) to arrangement clip {clip_index} on track {track_index}"


# Bare types with None defaults below (not "X | None"), as for
# set_arrangement_clip_property: None means "not given".


@ableton_tool("reading arrangement clip notes")
def get_arrangement_clip_notes(
    ctx: Context,
    track_index: int,
    clip_index: int = 0,
    clip_name: str = "",
    start: float = None,
    end: float = None,
) -> str:
    """Read the notes of an arrangement MIDI clip.

    Each note shows its start in clip beats (the time add_notes_to_arrangement_clip
    uses) and the song beat where it first plays.

    Parameters:
    - track_index: Track number (1-based).
    - clip_index: Clip position in the arrangement (1-based).
    - clip_name: Clip name (alternative to clip_index).
    - start: Range start in clip beats. Default: the start of what the clip plays.
    - end: Range end in clip beats (exclusive). Default: the end of what the clip plays.
    """
    params = {
        "track_index": to_zero_based(track_index, "track_index"),
        **arrangement_clip_target(clip_index, clip_name),
        "start": start,
        "end": end,
    }
    result = connection.get_ableton_connection().send_command("get_arrangement_clip_notes", params)
    lines = [
        f"{result.get('note_count', 0)} note(s) in {_clip_ref(result)}, clip beats "
        f"{_num(result.get('range_start'))}-{_num(result.get('range_end'))}",
        f"Clip: {_clip_summary(result.get('clip', {}))}",
    ]
    lines += [_note_line(note) for note in result.get("notes", [])]
    return "\n".join(lines)


@ableton_tool("removing arrangement clip notes")
def remove_arrangement_clip_notes(
    ctx: Context,
    track_index: int,
    clip_index: int = 0,
    clip_name: str = "",
    start: float = None,
    end: float = None,
    pitch: int = None,
) -> str:
    """Remove the notes that start in a range of an arrangement MIDI clip.

    The clip itself stays, so a part can be replaced with
    add_notes_to_arrangement_clip without recreating the clip.

    Parameters:
    - track_index: Track number (1-based).
    - clip_index: Clip position in the arrangement (1-based).
    - clip_name: Clip name (alternative to clip_index).
    - start: Range start in clip beats. Default: the start of what the clip plays.
    - end: Range end in clip beats (exclusive). Default: the end of what the clip plays.
    - pitch: Only remove notes of this MIDI pitch. Default: every pitch.
    """
    params = {
        "track_index": to_zero_based(track_index, "track_index"),
        **arrangement_clip_target(clip_index, clip_name),
        "start": start,
        "end": end,
        "pitch": pitch,
    }
    result = connection.get_ableton_connection().send_command(
        "remove_arrangement_clip_notes", params
    )
    which = f"pitch {pitch} " if pitch is not None else ""
    return (
        f"Removed {result.get('removed', 0)} {which}note(s) starting in clip beats "
        f"{_num(result.get('range_start'))}-{_num(result.get('range_end'))} of "
        f"{_clip_ref(result)}; {result.get('remaining', 0)} note(s) remain in the clip"
    )


@ableton_tool("setting arrangement clip bounds")
def set_arrangement_clip_bounds(
    ctx: Context,
    track_index: int,
    clip_index: int = 0,
    clip_name: str = "",
    start_marker: float = None,
    end_marker: float = None,
) -> str:
    """Set an arrangement clip's start and/or end marker without changing its loop state.

    A looped clip keeps looping, loop start and loop end. An unlooped clip
    plays from start to end marker, so its length follows them. Markers are in
    clip time: beats, or seconds of the file for unwarped audio.

    Parameters:
    - track_index: Track number (1-based).
    - clip_index: Clip position in the arrangement (1-based).
    - clip_name: Clip name (alternative to clip_index).
    - start_marker: New start marker. Omit to keep it.
    - end_marker: New end marker. Omit to keep it.
    """
    params = {
        "track_index": to_zero_based(track_index, "track_index"),
        **arrangement_clip_target(clip_index, clip_name),
        "start_marker": start_marker,
        "end_marker": end_marker,
    }
    result = connection.get_ableton_connection().send_command("set_arrangement_clip_bounds", params)
    previous = result.get("previous", {})
    return (
        f"Set markers of {_clip_ref(result)} (were "
        f"{_num(previous.get('start_marker'))}-{_num(previous.get('end_marker'))})\n"
        f"Now: {_clip_summary(result.get('clip', {}))}" + ARRANGEMENT_TIP
    )


@ableton_tool("setting arrangement clip end")
def set_arrangement_clip_end(
    ctx: Context,
    track_index: int,
    end_beat: float,
    clip_index: int = 0,
    clip_name: str = "",
) -> str:
    """Move an arrangement clip's right edge to a song beat, keeping its loop state.

    Shortening cuts the clip at end_beat, as split_arrangement_clip does, and
    deletes the rest, so a looped clip keeps its loop. An unlooped clip can also
    be lengthened (its end marker moves); a looped clip cannot, since Live's API
    has no call for it.

    Parameters:
    - track_index: Track number (1-based).
    - end_beat: New end, in song beats (0-based).
    - clip_index: Clip position in the arrangement (1-based).
    - clip_name: Clip name (alternative to clip_index).
    """
    params = {
        "track_index": to_zero_based(track_index, "track_index"),
        **arrangement_clip_target(clip_index, clip_name),
        "end_beat": end_beat,
    }
    result = connection.get_ableton_connection().send_command("set_arrangement_clip_end", params)
    if result.get("method") == "unchanged":
        return f"{_clip_ref(result)} already ends at beat {_num(end_beat)}"
    return (
        f"Moved the end of {_clip_ref(result)} from beat "
        f"{_num(result.get('previous_end_time'))} to {_num(end_beat)}\n"
        f"Now: {_clip_summary(result.get('clip', {}))}" + ARRANGEMENT_TIP
    )


@ableton_tool("splitting arrangement clip")
def split_arrangement_clip(
    ctx: Context,
    track_index: int,
    beat: float,
    clip_index: int = 0,
    clip_name: str = "",
) -> str:
    """Split an arrangement clip (MIDI or audio) in two at a song beat.

    Live's API has no split call, so the right-hand piece is built from copies
    past the end of the track and placed at the beat, where it cuts the clip as
    pasting does. Both pieces are checked against the original (positions,
    loop state, audio settings, and for MIDI every note they play); if they
    differ, the original is put back from a backup copy.

    Parameters:
    - track_index: Track number (1-based).
    - beat: Split point, in song beats (0-based), inside the clip.
    - clip_index: Clip position in the arrangement (1-based).
    - clip_name: Clip name (alternative to clip_index).
    """
    params = {
        "track_index": to_zero_based(track_index, "track_index"),
        **arrangement_clip_target(clip_index, clip_name),
        "beat": beat,
    }
    result = connection.get_ableton_connection().send_command("split_arrangement_clip", params)
    original = result.get("original", {})
    return (
        f"Split '{result.get('left', {}).get('name') or '(unnamed)'}' on "
        f"'{result.get('track')}' (beats {_num(original.get('start_time'))}-"
        f"{_num(original.get('end_time'))}) at beat {_num(result.get('split_at', beat))}\n"
        f"Left: {_clip_summary(result.get('left', {}))}\n"
        f"Right: {_clip_summary(result.get('right', {}))}" + ARRANGEMENT_TIP
    )
