"""Plug-in window capture: a PNG of the window of a VST, VST3 or AU plug-in device.

Live's API cannot open a plug-in window, so this opens or finds it through macOS
accessibility, captures that window by its window id with ``screencapture -l`` and puts
the window, the track selection and the frontmost application back (see
live_plugin_window.py). It runs only when called, refuses before any click when Live's UI
is unsafe, and always replies with a JSON object, failures included.
"""

import json
import logging

from mcp.server.fastmcp import Context

from MCP_Server import live_plugin_window
from MCP_Server.app import mcp
from MCP_Server.tools.ui_state import armed_tracks_reader

logger = logging.getLogger(__name__)


def capture_device_window(
    ctx: Context,
    track_index: int,
    device_index: int,
    output_path: str | None = None,
    leave_open: bool | None = None,
    while_playing: list[float] | None = None,
    overwrite: bool = False,
) -> str:
    """Capture the window of a plug-in device (VST, VST3 or AU) as a PNG.

    macOS only; needs Accessibility and Screen Recording permission for the app that
    runs this server. Live's API cannot open plug-in windows, so this selects the
    device's track, presses the device's window button, finds the new window in the
    window list and captures that one window by its window id (screencapture -l; never
    the screen or a region). It never picks a window because it is frontmost or by its
    position: the window must belong to Live and be tied to this device (the one window
    that appeared when its button was pressed, or an open window whose title names the
    device and its track; look-alike windows are told apart by closing and reopening the
    device's own window), otherwise it fails and writes no file. The file is checked to
    be a real PNG of a plausible size before it is returned.

    Parameters:
    - track_index: 0-based index of the track (as in get_track_info).
    - device_index: 0-based index of the device on that track. Must be a plug-in;
      Live's own devices and Max devices have no plug-in window.
    - output_path: Where to write the PNG (must end in .png, in an existing folder).
      Default: a new temporary folder of the tool's own. An existing file is never
      overwritten unless overwrite is true.
    - leave_open: true leaves the plug-in window open, false closes it, and left out
      puts it back as it was found (a window the tool opened is closed again, one that
      was already open stays open). A failed run always puts it back as found.
    - while_playing: [start_beat, end_beat, fps] captures a numbered sequence
      (name-0001.png, name-0002.png, ...) while Live plays: it requires the transport
      stopped and not recording, puts the playhead at start_beat, plays, captures
      frames, stops at end_beat, puts the playhead back and reads the transport back
      stopped. On any failure it still stops playback. Limits: at most {fps} frames
      per second, {frames} frames and {seconds} seconds of playback (from the tempo).
      It never arms a track or records. The reply gives the time each frame was
      actually taken, which is later than asked when the capture is slower than fps.
    - overwrite: allow replacing existing output files.

    Every input the tool sends goes to Live as an accessibility action (no mouse click,
    no key); the reply records them, the frontmost application and the pointer before
    and after, and puts the frontmost application back. Refuses, clicking nothing, in
    Key Map or MIDI Map mode, with a dialog open, or while Live is playing or recording
    (see get_ui_state). Permanent changes: none; the track selection and the window are
    put back and read back.

    Returns JSON: {ok, tool, path, title, size: {width_px, height_px}, window: {id,
    title, x, y, width, height, was_open, open_after, left}, device: {track_index,
    track, device_index, name, class_name, format}, matched_on, frames?, transport,
    selection: {before, after, restored}, frontmost: {before, after, restored,
    live_took_focus}, input: {sent, mouse_clicks, activated_back, pointer_before,
    pointer_after, pointer_unmoved}, warnings, steps, requested, error?, state_left?}.
    ok is true only when the PNG was written and checked and everything the tool changed
    was put back and read back.
    """
    try:
        return json.dumps(
            live_plugin_window.capture_device_window(
                track_index,
                device_index,
                output_path,
                leave_open,
                while_playing,
                overwrite,
                armed_reader=armed_tracks_reader,
            ),
            default=str,
        )
    except Exception as e:
        logger.error("Error capturing a plug-in window: %s", e)
        return json.dumps(
            {
                "ok": False,
                "tool": live_plugin_window.TOOL,
                "error": f"Error capturing a plug-in window: {e}",
            }
        )


capture_device_window.__doc__ = (
    (capture_device_window.__doc__ or "")
    .replace("{fps}", f"{live_plugin_window.MAX_FPS:g}")
    .replace("{frames}", f"{live_plugin_window.MAX_FRAMES:g}")
    .replace("{seconds}", f"{live_plugin_window.MAX_SECONDS:g}")
)
mcp.tool()(capture_device_window)
