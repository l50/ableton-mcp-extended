"""Track tools: info, creation, naming, selection, mixer volume/panning and deletion."""

import json
from typing import Any

from mcp.server.fastmcp import Context

from MCP_Server import connection, live_take_lane_delete, live_ui_state
from MCP_Server.conversions import to_zero_based
from MCP_Server.tools.base import ableton_tool
from MCP_Server.tools.recording import one_based_track_indices
from MCP_Server.tools.ui_state import armed_tracks_reader

# Live's fader taper, measured from Live 12's own readout: (normalized volume, dB).
# Above 0.4 the taper is linear at 40 dB per unit; below it curves down to -inf.
FADER_TAPER = (
    (0.05, -57.2),
    (0.1, -48.6),
    (0.15, -41.0),
    (0.2, -34.4),
    (0.25, -28.8),
    (0.3, -24.2),
    (0.35, -20.6),
    (0.4, -18.0),
    (1.0, 6.0),
)
# Pan values closer to zero than this are reported as "center".
PAN_CENTER_TOLERANCE = 0.01


def _format_db(volume: float, display: str | None = None) -> str:
    """Return the fader level in dB as Live shows it.

    *display* is Live's own readout for the fader (from the Remote Script); it
    is used verbatim when present. Otherwise fall back to Live's measured fader
    taper: 0.85 is 0 dB and 1.0 is +6 dB. Below the first measured point only an
    upper bound is reported.
    """
    if display:
        return display.strip()
    if volume <= 0:
        return "-inf dB"
    if volume < FADER_TAPER[0][0]:
        return f"< {FADER_TAPER[0][1]:+.1f} dB"
    volume = min(volume, 1.0)
    for (v0, db0), (v1, db1) in zip(FADER_TAPER, FADER_TAPER[1:], strict=False):
        if volume <= v1:
            return f"{db0 + (volume - v0) / (v1 - v0) * (db1 - db0):+.1f} dB"
    return f"{FADER_TAPER[-1][1]:+.1f} dB"


def _format_pan(pan: float) -> str:
    if abs(pan) < PAN_CENTER_TOLERANCE:
        return "center"
    return f"{abs(pan):.2f} {'L' if pan < 0 else 'R'}"


def _format_track_label(entry: dict[str, Any]) -> str:
    """Format a linked_changes entry's track label with 1-based numbering."""
    ref = entry.get("track") or {}
    name = entry.get("track_name") or ref.get("name") or "?"
    if "index" in ref and isinstance(ref["index"], int) and not isinstance(ref["index"], bool):
        return f"Track {ref['index'] + 1} '{name}'"
    if "return_track" in ref:
        return f"Return {ref['return_track']} '{name}'"
    if ref.get("master"):
        return f"Master '{name}'"
    return f"Track '{name}'"


def _format_linked_volume_changes(linked: list[dict[str, Any]]) -> str:
    lines = [f"linked_changes ({len(linked)} tracks):"]
    for entry in linked:
        label = _format_track_label(entry)
        before = float(entry["before"])
        after = float(entry["after"])
        before_db = _format_db(before, entry.get("before_display"))
        after_db = _format_db(after, entry.get("after_display"))
        lines.append(f"  - {label}: {before:.4f} ({before_db}) -> {after:.4f} ({after_db})")
    return "\n".join(lines)


def _format_linked_panning_changes(linked: list[dict[str, Any]]) -> str:
    lines = [f"linked_changes ({len(linked)} tracks):"]
    for entry in linked:
        label = _format_track_label(entry)
        before = float(entry["before"])
        after = float(entry["after"])
        lines.append(
            f"  - {label}: {before:.4f} ({_format_pan(before)}) -> {after:.4f} ({_format_pan(after)})"
        )
    return "\n".join(lines)


def _find_track_by_name(
    ableton: connection.AbletonConnection, name: str, track_count: int
) -> int | None:
    """Return the 0-based index of the first track named *name* (any case)."""
    for index in range(track_count):
        track = ableton.send_command("get_track_info", {"track_index": index})
        if track.get("name", "").lower() == name.lower():
            return index
    return None


@ableton_tool("getting track info")
def get_track_info(ctx: Context, track_index: int, include_clip_slots: bool = True) -> str:
    """
    Get detailed information about a specific track in Ableton.

    Besides name, mixer state, clip slots and devices, the reply includes
    input/output routing, monitoring, can_be_armed, implicit_arm, group and
    fold state (is_foldable, fold_state, is_grouped, group_track with its
    1-based track_index), is_visible, muted_via_solo, is_frozen, can_be_frozen, color,
    arrangement_clip_count, take_lane_count (null where Live lacks it), and
    overridden_by_session (true when a Session View clip is overriding the
    track's Arrangement playback).

    Parameters:
    - track_index: Track number (1-based).
    - include_clip_slots: False leaves out the session clip slots.
    """
    ableton = connection.get_ableton_connection()
    ti = to_zero_based(track_index, "track_index")
    result = ableton.send_command(
        "get_track_info",
        {"track_index": ti, "include_clip_slots": bool(include_clip_slots)},
    )
    group = result.get("group_track") if isinstance(result, dict) else None
    if isinstance(group, dict) and isinstance(group.get("index"), int):
        result["group_track"] = {"track_index": group["index"] + 1, "name": group.get("name")}
    return json.dumps(result, indent=2)


@ableton_tool("creating MIDI track")
def create_midi_track(ctx: Context, index: int = -1) -> str:
    """
    Create a new MIDI track in the Ableton session.

    Parameters:
    - index: 1-based position to insert the track at (1 = first track, -1 = end of list).
    """
    if isinstance(index, bool) or not isinstance(index, int):
        raise ValueError(f"index must be a 1-based integer or -1, got {index!r}")
    wire_index = -1 if index == -1 else to_zero_based(index, "index")
    result = connection.get_ableton_connection().send_command(
        "create_midi_track", {"index": wire_index}
    )
    return f"Created new MIDI track: {result.get('name', 'unknown')}"


@ableton_tool("setting track name")
def set_track_name(ctx: Context, track_index: int, name: str) -> str:
    """
    Set the name of a track.

    Parameters:
    - track_index: Track number (1-based).
    - name: The new name for the track.
    """
    ableton = connection.get_ableton_connection()
    ti = to_zero_based(track_index, "track_index")
    result = ableton.send_command("set_track_name", {"track_index": ti, "name": name})
    return f"Renamed track to: {result.get('name', name)}"


@ableton_tool("duplicating track")
def duplicate_track(
    ctx: Context,
    track_index: int,
    name: str | None = None,
    clear_clips: bool = False,
    clear_take_lanes: bool = False,
) -> str:
    """Duplicate a session track immediately after the source and return its 1-based index.

    Optionally rename the copy, delete its arrangement clips and/or remove its take
    lanes. The copy is unarmed, unsoloed and unmuted. Group tracks are unsupported.
    Duplicating and clearing clips work while Live plays. Removing take lanes uses the
    guarded macOS accessibility workflow: when Live's UI is not safe to drive (playing,
    recording, Key Map or MIDI Map mode, an open dialog, no accessibility permission)
    nothing is duplicated. A take-lane deletion can still fail after the copy has been
    created; the reply then identifies the copy and reports the failure. Session clips
    are retained.
    """
    if isinstance(track_index, bool) or not isinstance(track_index, int):
        raise ValueError("track_index must be a 1-based integer")
    ti = to_zero_based(track_index, "track_index")
    live = connection.get_ableton_connection()
    if clear_take_lanes:
        try:
            live_ui_state.require_safe_to_drive(None, armed_tracks_reader)
        except live_ui_state.UnsafeUIState as e:
            return json.dumps(
                {
                    "ok": False,
                    "error": "Live's UI is not safe to drive, so no copy "
                    "was made: " + "; ".join(e.reasons),
                }
            )
    result = live.send_command(
        "duplicate_track",
        {
            "track_index": ti,
            "name": name,
            "clear_clips": clear_clips,
        },
    )
    new_index = result["track_index"] + 1
    if clear_take_lanes:
        try:
            while True:
                lanes = live.send_command("get_take_lanes", {"track_index": new_index - 1})[
                    "take_lanes"
                ]
                if not lanes:
                    break
                if lanes[0]["clips"]:
                    reply = live_take_lane_delete.delete_take_lane_clip(
                        new_index, 1, 1, live=live, armed_reader=armed_tracks_reader
                    )
                else:
                    reply = live_take_lane_delete.delete_take_lane(
                        new_index, 1, live=live, armed_reader=armed_tracks_reader
                    )
                if not reply.get("ok"):
                    raise RuntimeError(reply.get("error", str(reply)))
        except Exception as e:
            return json.dumps(
                {
                    "ok": False,
                    "track_index": new_index,
                    "error": f"Copy created, but clearing take lanes failed: {e}",
                }
            )
    return json.dumps({"ok": True, "track_index": new_index, "name": result.get("name")})


@ableton_tool("selecting track")
def select_track(ctx: Context, track_index: int) -> str:
    """Select a track in Ableton Live and read the selection back.

    Sets ``song.view.selected_track`` directly, with no undo step and no change
    to any track's device chain. Refuses an out-of-range index without changing
    the current selection.

    Parameters:
    - track_index: Track number (1-based, groups included).

    Returns JSON: {ok, selected_track: {index, name}} with the 1-based track
    index read back from Live.
    """
    if isinstance(track_index, bool) or not isinstance(track_index, int):
        raise ValueError(f"track_index must be a 1-based integer, got {track_index!r}")
    ti = to_zero_based(track_index, "track_index")
    ableton = connection.get_ableton_connection()
    result = ableton.send_command("select_track", {"track_index": ti})
    selected = result.get("selected_track") if isinstance(result, dict) else None
    track = one_based_track_indices(selected) if isinstance(selected, dict) else None
    if not isinstance(track, dict) or track.get("index") != track_index:
        raise RuntimeError(f"Live did not confirm track {track_index} as selected (got {track!r})")
    return json.dumps({"ok": True, "selected_track": track})


@ableton_tool("getting track volume")
def get_track_volume(ctx: Context, track_index: int) -> str:
    """Get the current fader volume and panning for a track.

    Returns the raw normalized value, its min/max range, and the panning.
    Volume 0.85 = 0 dB unity gain, 1.0 = +6 dB. The dB shown is Live's own
    fader readout. Use this before set_track_volume to
    understand the current state.

    Parameters:
    - track_index: Track number (1-based). Return tracks come after session tracks.
    """
    ableton = connection.get_ableton_connection()
    ti = to_zero_based(track_index, "track_index")
    result = ableton.send_command("get_track_volume", {"track_index": ti})
    vol = result.get("volume", 0)
    pan = result.get("panning", 0)
    name = result.get("track_name", "?")
    vol_min = result.get("volume_min", 0)
    vol_max = result.get("volume_max", 1)
    return (
        f"Track '{name}':\n"
        f"  Volume: {vol:.4f} (range {vol_min:.2f}–{vol_max:.2f}) ≈ {_format_db(vol, result.get('volume_display'))}\n"
        f"  Panning: {pan:.4f} ({_format_pan(pan)})\n"
        f"  Unity gain (0 dB) = 0.85, top of fader (+6 dB) = 1.0"
    )


@ableton_tool("setting track volume")
def set_track_volume(
    ctx: Context,
    track_index: int,
    volume: float,
    allow_linked: bool = False,
) -> str:
    """Set the mixer fader volume for a track directly.

    This controls the actual track fader, not any device parameter.

    Live links mixer changes across every track in a multi-track selection.
    By default (allow_linked=False), if the target track is part of a
    multi-track selection or writing it moves any other track, the call fails
    with a multi-selection error and leaves every fader unchanged. Pass
    allow_linked=True to apply the linked write and append a linked_changes
    list naming every track whose volume changed with before/after dB. When
    only the target track changes, the reply is unchanged.

    Volume scale (normalized):
      0.0   = silence
      0.85  = 0 dB (unity gain, Ableton's default fader position)
      1.0   = maximum (~+6 dB)

    Parameters:
    - track_index: Track number (1-based). Return tracks come after session tracks.
    - volume: Normalized volume 0.0–1.0. Use 0.85 for unity (0 dB).
    - allow_linked: If True, permit moving other tracks selected with the target
      and list every changed track with before/after dB.
    """
    ableton = connection.get_ableton_connection()
    ti = to_zero_based(track_index, "track_index")
    params: dict[str, Any] = {"track_index": ti, "volume": volume}
    if allow_linked:
        params["allow_linked"] = True
    result = ableton.send_command("set_track_volume", params)
    name = result.get("track_name", "?")
    vol = result.get("volume", volume)
    reply = f"Set '{name}' fader to {vol:.4f} (≈ {_format_db(vol, result.get('volume_display'))})"
    linked = result.get("linked_changes")
    if linked:
        return reply + "\n" + _format_linked_volume_changes(linked)
    return reply


@ableton_tool("setting track panning")
def set_track_panning(
    ctx: Context,
    track_index: int,
    panning: float,
    allow_linked: bool = False,
) -> str:
    """Set the mixer panning for a track.

    Live links mixer changes across every track in a multi-track selection.
    By default (allow_linked=False), if the target track is part of a
    multi-track selection or writing it moves any other track, the call fails
    with a multi-selection error and leaves every track unchanged. Pass
    allow_linked=True to apply the linked write and append a linked_changes
    list naming every track whose panning changed with before/after values.
    When only the target track changes, the reply is unchanged.

    Parameters:
    - track_index: Track number (1-based).
    - panning: -1.0 = full left, 0.0 = center, +1.0 = full right.
    - allow_linked: If True, permit moving other tracks selected with the target
      and list every changed track with before/after panning.
    """
    ableton = connection.get_ableton_connection()
    ti = to_zero_based(track_index, "track_index")
    params: dict[str, Any] = {"track_index": ti, "panning": panning}
    if allow_linked:
        params["allow_linked"] = True
    result = ableton.send_command("set_track_panning", params)
    name = result.get("track_name", "?")
    pan = result.get("panning", panning)
    reply = f"Set '{name}' panning to {pan:.4f} ({_format_pan(pan)})"
    linked = result.get("linked_changes")
    if linked:
        return reply + "\n" + _format_linked_panning_changes(linked)
    return reply


@ableton_tool("checking track deletion status")
def get_track_deletion_status(ctx: Context) -> str:
    """Check whether session tracks can be deleted right now.

    Returns a quick safety summary so agents can avoid attempting deletes
    when Ableton's minimum-track constraint would block them.
    """
    info = connection.get_ableton_connection().send_command("get_session_info")
    track_count = info.get("track_count", 0)
    if track_count <= 1:
        return (
            "Track deletion blocked: 1 session track remaining. "
            "Ableton requires at least one session track. "
            "Create a new track before deleting."
        )
    return (
        f"Track deletion available: {track_count} session tracks currently exist. "
        f"You can delete up to {track_count - 1} more track(s) before hitting Ableton's "
        "minimum-track limit."
    )


@ableton_tool("deleting track")
def delete_track(
    ctx: Context,
    track_index: int = 0,
    track_name: str = "",
) -> str:
    """Delete a track from the Ableton session.

    Parameters:
    - track_index: Track number (1-based). Use 0 to resolve by name instead.
    - track_name: Track name (alternative to track_index). If both are given, track_index takes priority.
    """
    ableton = connection.get_ableton_connection()
    track_count = ableton.send_command("get_session_info").get("track_count", 0)

    # Ableton requires at least one session track.
    if track_count <= 1:
        return (
            "Error: Cannot delete the last remaining session track. "
            "Ableton must always have at least one track. "
            "Create a new track before deleting."
        )

    if track_index > 0:
        ti = to_zero_based(track_index, "track_index")
    elif not track_name:
        return "Error: provide either track_index (1-based) or track_name."
    else:
        ti = _find_track_by_name(ableton, track_name, track_count)
        if ti is None:
            return f"Error: No track named '{track_name}' found."

    result = ableton.send_command("delete_track", {"track_index": ti})
    return "Deleted track '{}'. {} tracks remaining.".format(
        result.get("deleted_track", "unknown"),
        result.get("remaining_tracks", "?"),
    )
