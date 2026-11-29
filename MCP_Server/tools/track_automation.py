"""Arrangement (track) automation tools: write breakpoints and read them back, song tempo included.

Live's script API cannot reach arrangement envelopes, so writing drives Live's
own keyboard editing of automation through macOS accessibility (see
live_track_automation.py). Reading values at given beats needs no UI: with the
transport stopped a parameter follows its automation as the playhead moves.
Both tools always reply with a JSON object, failures included.
"""

import json
import logging

from mcp.server.fastmcp import Context

from MCP_Server import live_track_automation
from MCP_Server.app import mcp
from MCP_Server.tools.ui_state import armed_tracks_reader

logger = logging.getLogger(__name__)


def _failure(tool: str, action: str, error: Exception) -> str:
    logger.error("Error %s: %s", action, error)
    return json.dumps(
        {
            "ok": False,
            "tool": tool,
            "automation_changed": "unknown",
            "error": f"Error {action}: {error}",
        }
    )


@mcp.tool()
def set_track_automation(
    ctx: Context,
    track: int | str,
    parameter: str,
    points: list[list[float | str]],
    clear_range: list[float] | None = None,
) -> str:
    """Write arrangement (track) automation breakpoints at exact beats, song tempo included.

    Parameters:
    - track: track number (1-based) or exact track name; "song" for the song tempo.
    - parameter: "volume", "panning", "send A" (letter or 1-based number),
      "<device>/<parameter>" (device name or 1-based number on the track, then
      the parameter's name), or "tempo" with track "song".
    - points: [[beat, value], ...]. Beats are quarter-note beats from the song
      start (bar 1 = beat 0), one point per beat. Values are in the units Live
      shows for the parameter: dB for volume and sends, BPM for tempo, panning
      -50 (50L) to 50 (50R), a device parameter as its own display (Hz, %, ...).
      Silence: give "-inf" (or any dB value at or below -70). Live's value
      field refuses "-inf", so the tool types -70, which Live stores as the
      fader's minimum and shows as "-inf dB"; the read-back checks that.
    - clear_range: optional [start_beat, end_beat]. Before writing, every
      breakpoint of this parameter from start to end (both included) is
      deleted; other parameters and breakpoints outside the range are not
      touched. Without it, existing breakpoints between the new points stay.
      Where a clip on the track starts or ends Live's navigation also stops;
      nothing is deleted there (the reply marks it clip_edge and warns).

    macOS only, and Live's UI is driven (keyboard and accessibility, no mouse
    clicks): Automation Mode is turned on, the parameter's lane is chosen with
    its control's context menu > Show Automation (for tempo, the Tempo field's;
    for a device parameter the track's volume lane is shown and stepped through
    the track's parameters with Shift+Option+Down until Live names the
    parameter, so a name two parameters on the track share is refused), each
    breakpoint is created at the insert marker
    with Enter and its value typed into Live's value field. Refuses, touching
    nothing, in Key Map or MIDI Map mode, with a dialog open, while playing or
    recording, or when the parameter's automation is overridden (see
    get_ui_state). Takes some seconds per breakpoint. Nothing is saved.

    The reply never echoes the request as the result: breakpoints are listed
    again from Live after writing (exact times from the playhead, values from
    the label Live shows next to each selected breakpoint) and the envelope is
    sampled at each requested beat through the Remote Script (for the song
    tempo the samples are reported but not compared, because Live reports the
    tempo a little ahead of the playhead on a slope). ok is
    true only when every requested point reads back within tolerance (0.05
    display units, 0.0001 beats), no breakpoint is left inside clear_range, and
    Live is put back: Automation Mode and the Main track's fold as they were,
    the playhead where it was, no time selection or breakpoint selection, the
    transport unchanged. The lane left showing in a track's automation view is
    the written parameter.

    Returns JSON: {ok, tool, requested, parameter: {track, device, name, range,
    automation_state}, cleared?: {range, removed: [...]}, breakpoints: [{beat,
    value, display, played}], samples: [{beat, value, display, raw}], tolerance,
    automation_changed, state_restored, selection, transport, steps, warnings,
    error?}.
    """
    try:
        return json.dumps(
            live_track_automation.set_track_automation(
                track, parameter, points, clear_range, armed_reader=armed_tracks_reader
            )
        )
    except Exception as e:
        return _failure("set_track_automation", "writing automation", e)


@mcp.tool()
def get_track_automation(
    ctx: Context,
    track: int | str,
    parameter: str,
    beats: list[float] | None = None,
    start_beat: float | None = None,
    end_beat: float | None = None,
) -> str:
    """Read a parameter's arrangement (track) automation, song tempo included.

    Parameters:
    - track, parameter: as for set_track_automation ("song" and "tempo" for
      the song tempo).
    - beats: the beats to read values at. Uses only Live's Remote Script: with
      the transport stopped the playhead is moved to each beat, the value the
      envelope plays there is read, and the playhead is put back. No UI is
      touched. On a tempo slope Live reports the tempo a little ahead of the
      playhead (about an eighth of a beat), so tempo values there run ahead.
    - start_beat, end_beat: instead of beats, list the breakpoints from start
      to end (both included). Live's API cannot list breakpoints, so this
      drives Live's keyboard automation navigation (Option+Right from
      breakpoint to breakpoint; macOS only, same refusals and clean-up as
      set_track_automation); each breakpoint's time is read from Live where
      the playhead lands and its value from the label Live shows next to the
      selected breakpoint (played: what the parameter plays there). Live's
      navigation also stops where a clip on the track starts or ends; such an
      entry is marked clip_edge: true and may not be a breakpoint (Live then
      shows the envelope's value there).

    Values are in display units: value is the number Live shows (dB, BPM, ...;
    "-inf" for silence), display is Live's own text, raw is Live's internal
    value. Refuses while Live is playing, and when the parameter's automation
    is overridden (Live then plays a manual value, not the envelope).

    Returns JSON: {ok, tool, parameter: {track, device, name, range,
    automation_state}, samples: [{beat, value, display, raw}] or breakpoints:
    [{beat, value, display, played}], playhead?, state_restored?, warnings?, error?}.
    """
    try:
        return json.dumps(
            live_track_automation.get_track_automation(
                track,
                parameter,
                beats=beats,
                start_beat=start_beat,
                end_beat=end_beat,
                armed_reader=armed_tracks_reader,
            )
        )
    except Exception as e:
        return _failure("get_track_automation", "reading automation", e)
