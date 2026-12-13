"""Capture the window of a plug-in device (VST, VST3 or AU) as a PNG.

Several plug-ins show their state only in their own window. Live's API cannot open a
plug-in window and does not list it, so this is a macOS helper: it opens or finds the
window through accessibility (the device's own window button in the Device View, found
through the JXA driver of live_export.py), finds the window's id in the window list, and
captures that window, and only that window, with ``screencapture -l <window id>``.

Which window is "the right one". A window is never chosen because it is frontmost or
because of where it is. The window belongs to Live's process (the window list is filtered
by Live's pid, so another app's window with the same title is never a candidate) and it
is tied to the requested device in one of two ways, both reported in ``matched_on``:

- it is the one new window that appeared when this device's window button was pressed
  (and no other window appeared), or
- it is already open and its title names both the device and its track; when look-alike
  titles make that ambiguous (the same plug-in on two tracks) the device's own button is
  pressed to close the window, the one window that went away is this device's, and the
  button is pressed again to reopen it.

Anything else fails plainly, with no file written.

Order of the tool:

1. Check the arguments and the output path; read the device from Live (a plug-in?).
2. Refuse, clicking nothing, unless the UI is safe to drive (live_ui_state).
3. Record the frontmost application, the pointer and the track selection.
4. Select the device's track (the wrench of a device is in the selected track's Device
   View), find or open the window and tie it to the device.
5. Capture it by window id and check the file is a real PNG before returning it.
6. Optionally (``while_playing``) capture a numbered sequence while Live plays.
7. Put everything back: the window open or closed as asked, the track selection, the
   frontmost application; read each back. This runs after a failure too.

Every input the tool sends goes to Live (accessibility actions on Live's own elements,
never a mouse click and never a key); the reply records them, the frontmost application
and the pointer before and after.

Nothing here imports the ``mcp`` package.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from typing import Any

from MCP_Server import live_ui_state
from MCP_Server.conversions import to_zero_based
from MCP_Server.live_export import LIVE_BUNDLE_ID

TOOL = "capture_device_window"

# Limits of while_playing, stated in the tool description.
MAX_FPS = 10.0
MAX_FRAMES = 60
MAX_SECONDS = 30.0

PLUGIN_FORMATS = {"PluginDevice": "VST", "AuPluginDevice": "AU"}

DEFAULT_TIMEOUT = 5.0
DEFAULT_INTERVAL = 0.2
DEFAULT_RENDER_DELAY = 0.6
CAPTURE_TIMEOUT = 20.0
TEMP_PREFIX = "ableton-plugin-window-"
# A real plug-in window is never smaller than this or larger than a few screens.
MIN_WIDTH, MIN_HEIGHT, MAX_SIDE = 64, 32, 10000
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"
POSITION_TOLERANCE = 0.05

# Driver ops that send input to Live (as accessibility actions, not mouse or keys).
LIVE_INPUT_OPS = ("pw_select_track", "pw_press_device_button", "menu", "stop_transport")

# Live names the selected track in the Arrangement Editor's title.
_SELECTED_TRACK = re.compile(r"selected on (.+?)(?:, Armed)?, Track (\d+) of (\d+)$")


class PluginWindowError(Exception):
    """A step failed; the message is reported verbatim."""


# ── the capture command ──────────────────────────────────────────


class ScreenCapturer:
    """Captures one window by its id with ``screencapture`` (never a screen or a region)."""

    def __init__(self, runner: Callable[..., Any] | None = None, timeout: float = CAPTURE_TIMEOUT):
        self.runner = runner or subprocess.run
        self.timeout = timeout

    def capture(self, window_id: Any, path: str) -> None:
        if isinstance(window_id, bool) or not isinstance(window_id, int) or window_id <= 0:
            raise PluginWindowError(
                f"a window id must be a positive whole number (got {window_id!r})"
            )
        # -l: this window only. -o: without its shadow. -x: no sound. -t png: the format.
        argv = ["screencapture", f"-l{window_id}", "-o", "-x", "-t", "png", path]
        try:
            done = self.runner(argv, capture_output=True, text=True, timeout=self.timeout)
        except FileNotFoundError:
            raise PluginWindowError(
                "screencapture not found: capturing a window needs macOS"
            ) from None
        except subprocess.TimeoutExpired:
            raise PluginWindowError(
                f"screencapture timed out after {self.timeout:g}s capturing window {window_id}"
            ) from None
        if done.returncode != 0:
            detail = (done.stderr or "").strip() or f"exit status {done.returncode}"
            raise PluginWindowError(f"screencapture could not capture window {window_id}: {detail}")
        if not os.path.exists(path):
            raise PluginWindowError(f"screencapture wrote no file for window {window_id}")


def validate_png(path: str) -> tuple[int, int]:
    """The size in pixels of a real PNG file; raises PluginWindowError for anything else."""
    if not os.path.exists(path):
        raise PluginWindowError("there is no file")
    with open(path, "rb") as f:
        data = f.read()
    if not data:
        raise PluginWindowError("the file is empty")
    if not data.startswith(PNG_SIGNATURE) or data[12:16] != b"IHDR" or len(data) < 33:
        raise PluginWindowError("the file is not a PNG image")
    if not data.endswith(PNG_END):
        raise PluginWindowError("the PNG is truncated (it has no end marker)")
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if width < MIN_WIDTH or height < MIN_HEIGHT:
        raise PluginWindowError(
            f"the PNG is implausibly small for a plug-in window ({width}x{height})"
        )
    if width > MAX_SIDE or height > MAX_SIDE:
        raise PluginWindowError(f"the PNG is implausibly large for a window ({width}x{height})")
    return width, height


# ── arguments ────────────────────────────────────────────────────


def _index(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be a 1-based integer (got {value!r})")
    return to_zero_based(value, name)


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number (got {value!r})")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number (got {value!r})")
    return number


def validate_while_playing(spec: Any) -> tuple[float, float, float]:
    """(start_beat, end_beat, fps) with the rate cap applied; the frame cap needs the tempo."""
    if isinstance(spec, (str, bytes)) or not isinstance(spec, Sequence) or len(spec) != 3:
        raise ValueError("while_playing must be [start_beat, end_beat, fps]")
    start = _number(spec[0], "start_beat")
    end = _number(spec[1], "end_beat")
    fps = _number(spec[2], "fps")
    if start < 0:
        raise ValueError(f"start_beat must be >= 0 (got {start:g})")
    if end <= start:
        raise ValueError(f"end_beat must be after start_beat (got {start:g} to {end:g})")
    if not 0 < fps <= MAX_FPS:
        raise ValueError(f"fps must be above 0 and at most {MAX_FPS:g} (got {fps:g})")
    return start, end, fps


def frame_plan(start: float, end: float, fps: float, tempo: float) -> tuple[float, int]:
    """(seconds, frames) of a run at ``tempo``; raises ValueError over the caps."""
    seconds = (end - start) * 60.0 / tempo
    frames = int(math.floor(seconds * fps + 1e-9)) + 1
    if seconds > MAX_SECONDS:
        raise ValueError(
            f"{end - start:g} beats at {tempo:g} bpm is {seconds:.1f} s of playback; "
            f"the limit is {MAX_SECONDS:g} s"
        )
    if frames > MAX_FRAMES:
        raise ValueError(
            f"{seconds:.1f} s at {fps:g} fps is {frames} frames; the limit is {MAX_FRAMES} frames"
        )
    return seconds, frames


def _check_output_path(path: Any, overwrite: bool) -> str:
    if not isinstance(path, str) or not path.strip():
        raise ValueError("output_path must be a path ending in .png")
    full = os.path.abspath(os.path.expanduser(path))
    if not full.lower().endswith(".png"):
        raise ValueError(f"output_path must end in .png (got {path!r})")
    folder = os.path.dirname(full)
    if not os.path.isdir(folder):
        raise ValueError(f"the folder {folder!r} does not exist (it is not created)")
    if os.path.isdir(full):
        raise ValueError(f"{full!r} is a folder")
    if os.path.lexists(full) and not overwrite:
        raise ValueError(
            f"{full!r} already exists; it is never overwritten unless overwrite=true is passed"
        )
    return full


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower() or "x"


def _same_pos(a: Any, b: Any) -> bool:
    return abs(float(a) - float(b)) <= POSITION_TOLERANCE


# ── the run ──────────────────────────────────────────────────────


class _RecordingDriver:
    """Wraps the JXA driver and records every op that sends input to Live."""

    def __init__(self, driver: Any):
        self.driver = driver
        self.sent: list[dict[str, Any]] = []
        self.activations: list[dict[str, Any]] = []
        self.bundle = getattr(driver, "bundle_id", LIVE_BUNDLE_ID)

    def call(self, op: str, **params: Any) -> dict[str, Any]:
        if op in LIVE_INPUT_OPS:
            self.sent.append({"op": op, "target_bundle": self.bundle})
        return self.driver.call(op, **params)


class _Run:
    def __init__(
        self,
        track_index: int,
        device_index: int,
        output_path: str | None,
        leave_open: bool | None,
        while_playing: tuple[float, float, float] | None,
        overwrite: bool,
        deps: dict[str, Any],
    ):
        self.track_index = track_index
        self.device_index = device_index
        self.output_path = output_path
        self.leave_open = leave_open
        self.playing_spec = while_playing
        self.overwrite = overwrite
        self.live = deps.get("live") or _default_live()
        self.driver = _RecordingDriver(deps.get("driver") or live_ui_state._default_driver())
        self.capturer = deps.get("capturer") or ScreenCapturer()
        self.armed_reader = deps.get("armed_reader")
        self.sleep = deps.get("sleep", time.sleep)
        self.monotonic = deps.get("monotonic", time.monotonic)
        self.timeout = deps.get("timeout", DEFAULT_TIMEOUT)
        self.interval = deps.get("interval", DEFAULT_INTERVAL)
        self.render_delay = deps.get("render_delay", DEFAULT_RENDER_DELAY)
        self.temp_root = deps.get("temp_root") or tempfile.gettempdir()
        self.result: dict[str, Any] = {"ok": False, "tool": TOOL, "steps": [], "warnings": []}
        # what was found
        self.device: dict[str, Any] = {}
        self.track_name = ""
        self.track_names: list[str] = []
        self.selected_before_index: int | None = None
        self.live_pid: int | None = None
        self.main_title = ""
        self.front_before: dict[str, Any] | None = None
        self.pointer_before: dict[str, Any] | None = None
        self.selected_before: list[str] = []
        self.transport_before: dict[str, Any] = {}
        self.tempo = 120.0
        self.plan_seconds = 0.0
        self.plan_frames = 0
        self.playhead_before = 0.0
        # what the run did
        self.selection_changed = False
        self.window_touched = False
        self.was_open: bool | None = None
        self.window: dict[str, Any] | None = None
        self.ids_before: set[int] = set()
        self.live_took_focus = False
        self.playback_attempted = False
        self.temp_dir: str | None = None
        self.partials: list[str] = []
        self.frames: list[dict[str, Any]] = []
        self.problems: list[str] = []

    # -- helpers

    def _step(self, what: str, **detail: Any) -> None:
        self.result["steps"].append({"step": what, **detail})

    def _call(self, op: str, **params: Any) -> dict[str, Any]:
        reply = self.driver.call(op, **params)
        if not reply.get("ok", True):
            raise PluginWindowError(f"{op}: {reply.get('error') or 'failed'}")
        return reply

    def _wait_until(self, predicate: Callable[[], Any]) -> Any:
        deadline = self.monotonic() + self.timeout
        while True:
            value = predicate()
            if value:
                return value
            if self.monotonic() >= deadline:
                return value
            self.sleep(self.interval)

    def _live_windows(self) -> list[dict[str, Any]]:
        """Live's own plug-in-candidate windows: Live's pid, not the set window."""
        reply = self._call("pw_windows")
        pid = reply.get("live_pid", self.live_pid)
        return [
            w
            for w in reply.get("cg") or []
            if w.get("pid") == pid
            and w.get("name") != self.main_title
            and (w.get("w") or 0) >= MIN_WIDTH
            and (w.get("h") or 0) >= MIN_HEIGHT
        ]

    # -- reading

    def read_device(self) -> None:
        info = self.live.send_command(
            "get_track_info", {"track_index": self.track_index, "include_clip_slots": False}
        )
        self.track_name = str(info.get("name") or "")
        devices = info.get("devices") or []
        if self.device_index >= len(devices):
            raise PluginWindowError(
                f"track {self.track_index + 1} ('{self.track_name}') has no device "
                f"{self.device_index + 1} (it has {len(devices)})"
            )
        device = devices[self.device_index]
        class_name = str(device.get("class_name") or "")
        self.device = {
            "track_index": self.track_index + 1,
            "track": self.track_name,
            "device_index": self.device_index + 1,
            "name": str(device.get("name") or ""),
            "class_name": class_name,
            "format": PLUGIN_FORMATS.get(class_name),
        }
        if class_name not in PLUGIN_FORMATS:
            raise PluginWindowError(
                f"device {self.device_index + 1} on track '{self.track_name}' "
                f"('{self.device['name']}', {class_name or 'unknown class'}) is not a plug-in: "
                "only VST, VST3 and AU plug-ins have a plug-in window"
            )
        tracks = (
            self.live.send_command(
                "list_tracks", {"include_returns": False, "include_master": False}
            )
            or {}
        ).get("tracks") or []
        self.track_names = [str(t.get("name") or "") for t in tracks]
        self.result["device"] = self.device

    def read_tempo(self) -> None:
        if self.playing_spec is None:
            return
        info = self.live.send_command("get_session_info") or {}
        tempo = float(info.get("tempo") or 0)
        if not tempo > 0:
            raise PluginWindowError("could not read Live's tempo")
        self.tempo = tempo
        start, end, fps = self.playing_spec
        try:
            self.plan_seconds, self.plan_frames = frame_plan(start, end, fps, tempo)
        except ValueError as e:
            raise PluginWindowError(str(e)) from None

    def _transport_read(self) -> dict[str, Any]:
        info = self.live.send_command("get_arrangement_info", {"track_index": self.track_index})
        return info.get("transport") or {}

    # -- steps

    def record_environment(self) -> None:
        env = self._call("pw_env")
        self.front_before = env.get("frontmost")
        self.pointer_before = env.get("pointer")
        self.live_pid = env.get("live_pid")
        self.selected_before_index = self._selected_index()
        self.selected_before = [self._track_label(self.selected_before_index)]
        self.result["selection"] = {"before": list(self.selected_before)}
        self.ids_before = {w["id"] for w in self._live_windows()}

    def _track_label(self, index: int | None) -> str:
        if index is None:
            return "(unknown)"
        return self.track_names[index] if index < len(self.track_names) else f"track {index + 1}"

    def _selected_index(self) -> int:
        """The 0-based index of the one selected track, from the Arrangement Editor's title."""
        title = str(self._call("arrangement_editor").get("name") or "")
        found = _SELECTED_TRACK.search(title)
        if not found:
            raise PluginWindowError(
                "cannot tell which single track is selected in Live, so the selection could not be "
                f"put back (Live's Arrangement says: '{title}'); select one track and try again"
            )
        index = int(found.group(2)) - 1
        if index >= len(self.track_names) or self.track_names[index] != found.group(1):
            raise PluginWindowError(
                f"Live says track {index + 1} '{found.group(1)}' is selected but the song's track "
                f"{index + 1} is '{self._track_label(index)}'; the selection cannot be read reliably"
            )
        return index

    def _await_selected(self, index: int) -> int | None:
        """The selected track once it is ``index`` (Live updates its title a moment later)."""
        seen: list[int | None] = [None]

        def check() -> bool:
            try:
                seen[0] = self._selected_index()
            except PluginWindowError:
                return False
            return seen[0] == index

        self._wait_until(check)
        return seen[0]

    def select_track(self) -> None:
        if self.selected_before_index == self.track_index:
            return
        self.selection_changed = True
        self._call("pw_select_track", index=self.track_index)
        now = self._await_selected(self.track_index)
        if now != self.track_index:
            raise PluginWindowError(
                f"could not select track {self.track_index + 1} '{self.track_name}' "
                f"(Live shows '{self._track_label(now)}' selected)"
            )
        self._step("select track", track=self.track_name)

    def _button(self) -> dict[str, Any]:
        reply = self._call(
            "pw_device_button", device_index=self.device_index, device_name=self.device["name"]
        )
        if not reply.get("found"):
            raise PluginWindowError(
                f"the window button of device '{self.device['name']}' was not found in Live's Device "
                f"View for track '{self.track_name}' (is the Device View showing?)"
            )
        return reply

    def _press(self) -> bool | None:
        self.window_touched = True
        reply = self._call(
            "pw_press_device_button",
            device_index=self.device_index,
            device_name=self.device["name"],
        )
        return reply.get("state")

    def open_or_find(self) -> None:
        state = self._button().get("state")
        if state is None:
            raise PluginWindowError("could not read whether the device's plug-in window is open")
        self.was_open = bool(state)
        if self.was_open:
            self._identify_open()
        else:
            self._open_and_identify()

    def _titles(self) -> list[str]:
        # Live titles a plug-in window "<device name>/<track name>".
        return [f"{self.device['name']}/{self.track_name}"]

    def _identify_open(self) -> None:
        windows = self._live_windows()
        by_title = [w for w in windows if w.get("name") in self._titles()]
        if len(by_title) == 1:
            self.window = by_title[0]
            self.result["matched_on"] = [
                f"the window is already open and its title '{self.window['name']}' names the "
                "device and its track"
            ]
            return
        before = {w["id"] for w in windows}
        if self._press() is not False:
            raise PluginWindowError(
                f"cannot tell which window is the plug-in window of '{self.device['name']}' on track "
                f"'{self.track_name}': the window titles do not tell it apart and pressing the "
                "device's window button did not close its window"
            )
        gone = self._wait_until(lambda: before - {w["id"] for w in self._live_windows()})
        if len(gone) != 1:
            raise PluginWindowError(
                f"cannot tell which window is the plug-in window of '{self.device['name']}' on track "
                f"'{self.track_name}': closing it closed {len(gone)} windows, not one"
            )
        self._step("closed the found window to tell it from look-alikes", window=sorted(gone))
        known = {w["id"] for w in self._live_windows()}
        self._press()
        self.window = self._appear(known)
        self.result["matched_on"] = [
            "closing and reopening this device's window: the one window that closed "
            f"(id {next(iter(gone))}) was this device's, and the one that opened is id "
            f"{self.window['id']}"
        ]

    def _open_and_identify(self) -> None:
        known = {w["id"] for w in self._live_windows()}
        self._press()
        self.window = self._appear(known)
        self.result["matched_on"] = [
            f"the window appeared when this device's window button was pressed (id "
            f"{self.window['id']}) and no other window appeared"
        ]

    def _appear(self, known: set[int]) -> dict[str, Any]:
        """The one new window of Live after the device's button was pressed."""
        fresh: list[dict[str, Any]] = []

        def look() -> list[dict[str, Any]]:
            nonlocal fresh
            fresh = [w for w in self._live_windows() if w["id"] not in known]
            return fresh

        self._wait_until(look)
        if not fresh:
            raise PluginWindowError(
                f"the plug-in window of '{self.device['name']}' did not open: its button was pressed "
                f"and no new window appeared within {self.timeout:g} s"
            )
        if len(fresh) > 1:
            raise PluginWindowError(
                f"cannot tell which window is the plug-in window of '{self.device['name']}': "
                f"{len(fresh)} new windows appeared when its button was pressed "
                f"({', '.join(str(w.get('name')) for w in fresh)})"
            )
        return fresh[0]

    def settle(self) -> None:
        """Let the window finish drawing: same id and size on two reads, plus a short delay."""
        assert self.window is not None
        wid = self.window["id"]
        last: tuple[Any, ...] | None = None

        def stable() -> bool:
            nonlocal last
            current = next((w for w in self._live_windows() if w["id"] == wid), None)
            if current is None:
                raise PluginWindowError(
                    f"the plug-in window (id {wid}) went away before it was captured"
                )
            self.window = current
            key = (current.get("w"), current.get("h"), current.get("name"))
            done = key == last
            last = key
            return done

        self._wait_until(stable)
        if self.render_delay:
            self.sleep(self.render_delay)
        current = next((w for w in self._live_windows() if w["id"] == wid), None)
        if current is None:
            raise PluginWindowError(
                f"the plug-in window (id {wid}) went away before it was captured"
            )
        self.window = current

    # -- capturing

    def _destination(self) -> str:
        if self.output_path:
            return self.output_path
        self.temp_dir = tempfile.mkdtemp(prefix=TEMP_PREFIX, dir=self.temp_root)
        name = f"{_slug(self.track_name)}-{_slug(self.device['name'])}.png"
        return os.path.join(self.temp_dir, name)

    def _frame_path(self, destination: str, number: int | None) -> str:
        if number is None:
            return destination
        stem, ext = os.path.splitext(destination)
        return f"{stem}-{number:04d}{ext}"

    def _grab(self, final: str) -> tuple[int, int]:
        """Capture the window to ``final`` (never over an existing file) and check the PNG."""
        assert self.window is not None
        # screencapture only writes a file that ends in an image extension and is not a dot file.
        stem, ext = os.path.splitext(os.path.basename(final))
        partial = os.path.join(os.path.dirname(final), f"{stem}.part{ext or '.png'}")
        self.partials.append(partial)
        try:
            self.capturer.capture(self.window["id"], partial)
            try:
                size = validate_png(partial)
            except PluginWindowError as e:
                raise PluginWindowError(
                    f"the capture is not a usable PNG ({e}); nothing was kept"
                ) from None
            if self.overwrite:
                os.replace(partial, final)
            else:
                try:
                    os.link(partial, final)
                except FileExistsError:
                    raise PluginWindowError(
                        f"{final!r} appeared meanwhile; it is not overwritten"
                    ) from None
                os.unlink(partial)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(partial)
        return size

    def capture_one(self) -> None:
        assert self.window is not None
        destination = self._destination()
        width, height = self._grab(destination)
        self.result["path"] = destination
        self.result["size"] = {"width_px": width, "height_px": height}
        self._describe_window()

    def _describe_window(self) -> None:
        assert self.window is not None
        w = self.window
        self.result["title"] = w.get("name") or ""
        self.result["window"] = {
            "id": w["id"],
            "title": w.get("name") or "",
            "x": w.get("x"),
            "y": w.get("y"),
            "width": w.get("w"),
            "height": w.get("h"),
        }

    # -- while_playing

    def capture_sequence(self) -> None:
        assert self.window is not None and self.playing_spec is not None
        start, end, fps = self.playing_spec
        destination = self._destination()
        frames_wanted = self.plan_frames
        for number in range(1, frames_wanted + 1):
            path = self._frame_path(destination, number)
            if os.path.lexists(path) and not self.overwrite:
                raise PluginWindowError(
                    f"{path!r} already exists; it is never overwritten unless overwrite=true is passed"
                )
        self._describe_window()
        self.result["requested"] = {"start_beat": start, "end_beat": end, "fps": fps}
        self.playhead_before = float(self._transport_read().get("current_time", 0.0))
        self.result.setdefault("transport", {})["playhead_before"] = self.playhead_before
        self.playback_attempted = True
        set_time = self.live.send_command("set_song_time", {"time": start})
        if abs(float(set_time.get("time", start)) - start) > POSITION_TOLERANCE:
            raise PluginWindowError(f"Live did not move the playhead to beat {start:g}")
        self.live.send_command("start_playback")
        t0 = self.monotonic()
        self._step("playback started", from_beat=start)
        for number in range(1, frames_wanted + 1):
            requested = (number - 1) / fps
            while self.monotonic() - t0 < requested:
                self.sleep(max(0.001, min(self.interval, requested - (self.monotonic() - t0))))
            taken = self.monotonic() - t0
            path = self._frame_path(destination, number)
            width, height = self._grab(path)
            transport = self._transport_read()
            playhead = float(transport.get("current_time", 0.0))
            self.frames.append(
                {
                    "frame": number,
                    "path": path,
                    "requested_seconds": round(requested, 4),
                    "seconds": round(taken, 4),
                    "playhead_beat": round(playhead, 4),
                    "width_px": width,
                    "height_px": height,
                }
            )
            self.result["frames"] = self.frames
            self.result["path"] = self.frames[0]["path"]
            self.result["size"] = {"width_px": width, "height_px": height}
            if playhead >= end - 1e-6 or not transport.get("is_playing", True):
                break
        if len(self.frames) > 1:
            span = self.frames[-1]["seconds"] - self.frames[0]["seconds"]
            self.result["achieved_fps"] = (
                round((len(self.frames) - 1) / span, 3) if span > 0 else None
            )

    def stop_playback(self) -> None:
        """Stop what the tool started, read it back, put the playhead back."""
        transport = self.result.setdefault("transport", {})
        stopped = False
        try:
            self.live.send_command("stop_playback")
        except Exception as e:
            self.problems.append(f"stop_playback failed: {e}")
        try:
            stopped = not self._transport_read().get("is_playing")
        except Exception as e:
            self.problems.append(f"could not read the transport after stopping: {e}")
        if not stopped:
            try:
                self.driver.call("stop_transport")
                self._step("stopped with the Stop button")
                stopped = not self._transport_read().get("is_playing")
            except Exception as e:
                self.problems.append(f"the Stop button failed: {e}")
        transport["stopped"] = stopped
        transport["playing_after"] = not stopped
        if stopped:
            try:
                self.live.send_command("set_song_time", {"time": self.playhead_before})
                after = float(self._transport_read().get("current_time", 0.0))
                transport["playhead_after"] = after
                transport["playhead_restored"] = _same_pos(after, self.playhead_before)
                if not transport["playhead_restored"]:
                    self.problems.append(
                        f"the playhead is at beat {after:g}, not back at {self.playhead_before:g}"
                    )
            except Exception as e:
                transport["playhead_restored"] = False
                self.problems.append(f"could not put the playhead back: {e}")
        else:
            self.problems.append("STILL PLAYING: Live is still playing and could not be stopped")

    # -- putting things back

    def restore_window(self, failed: bool) -> None:
        if self.was_open is None:
            return
        target = self.was_open if failed or self.leave_open is None else bool(self.leave_open)
        try:
            state = self._button().get("state")
            if state != target:
                self._press()
                self._wait_until(lambda: self._button().get("state") == target)
                state = self._button().get("state")
            open_after = None if state is None else bool(state)
        except Exception as e:
            self.problems.append(f"could not read or restore the plug-in window: {e}")
            open_after = None
        window = self.result.setdefault("window", {})
        window["was_open"] = self.was_open
        window["open_after"] = open_after
        window["left"] = None if open_after is None else ("open" if open_after else "closed")
        if open_after is not None and open_after != target:
            word = "still open" if open_after else "not open"
            self.problems.append(
                f"the plug-in window is {word} but should have been left "
                f"{'open' if target else 'closed'}"
            )

    def restore_selection(self) -> None:
        selection = self.result.setdefault("selection", {"before": list(self.selected_before)})
        if self.selected_before_index is None:
            return
        try:
            if self.selection_changed:
                self._call("pw_select_track", index=self.selected_before_index)
            now = self._await_selected(self.selected_before_index)
            after = [self._track_label(now if now is not None else self._selected_index())]
        except Exception as e:
            after = None
            self.problems.append(f"could not put the track selection back: {e}")
        selection["after"] = after
        selection["restored"] = after == self.selected_before
        if after is not None and after != self.selected_before:
            self.problems.append(
                f"the track selection is {after}, not back to {self.selected_before}"
            )

    def restore_frontmost(self) -> None:
        front = self.result.setdefault("frontmost", {"before": self.front_before})
        if self.front_before is None:
            return
        activated = None
        try:
            now = self._call("pw_env")
            self.live_took_focus = bool(
                now.get("frontmost", {}).get("bundle") == LIVE_BUNDLE_ID
                and self.front_before.get("bundle") != LIVE_BUNDLE_ID
            )
            if (now.get("frontmost") or {}).get("pid") != self.front_before.get("pid"):
                self._call(
                    "pw_activate",
                    pid=self.front_before.get("pid"),
                    bundle=self.front_before.get("bundle"),
                )
                activated = self.front_before.get("name")
                self.driver.activations.append(
                    {"bundle": self.front_before.get("bundle"), "name": activated}
                )
            after = self._call("pw_env")
        except Exception as e:
            after = {}
            self.problems.append(f"could not read or restore the frontmost application: {e}")
        front["after"] = after.get("frontmost")
        front["restored"] = (after.get("frontmost") or {}).get("pid") == self.front_before.get(
            "pid"
        )
        front["live_took_focus"] = self.live_took_focus
        if not front["restored"]:
            self.problems.append(
                f"the frontmost application is {(after.get('frontmost') or {}).get('name')}, "
                f"not back to {self.front_before.get('name')}"
            )
        self.result["input"] = {
            "sent": list(self.driver.sent),
            "mouse_clicks": 0,
            "activated_back": activated,
            "pointer_before": self.pointer_before,
            "pointer_after": after.get("pointer"),
            "pointer_unmoved": after.get("pointer") == self.pointer_before,
        }
        if not self.result["input"]["pointer_unmoved"]:
            self.result["warnings"].append(
                "the pointer is not where it was before the run; the tool sends no mouse input, so "
                "something else moved it"
            )

    def read_transport_after(self) -> None:
        transport = self.result.setdefault("transport", {})
        transport["before"] = self.transport_before
        try:
            state = live_ui_state.read_ui_state(self.driver, self.armed_reader)
            after = live_ui_state.transport_snapshot(state)
            changes = live_ui_state.compare_transport(self.transport_before, after)
            transport["after"] = after
            transport["unchanged"] = not changes
            if changes:
                self.problems.append("the transport changed: " + "; ".join(changes))
        except Exception as e:
            transport["unchanged"] = None
            self.problems.append(f"could not read the transport afterwards: {e}")

    def cleanup_files(self, failed: bool) -> None:
        for partial in self.partials:
            with contextlib.suppress(OSError):
                os.unlink(partial)
        if self.temp_dir and failed and not self.frames:
            with contextlib.suppress(OSError):
                os.rmdir(self.temp_dir)

    # -- the whole run

    def state_left(self) -> str:
        return "; ".join(self.problems)

    def run(self) -> dict[str, Any]:
        result = self.result
        error: str | None = None
        touched = False
        try:
            self.read_device()
            self.read_tempo()
            state = live_ui_state.require_safe_to_drive(self.driver, self.armed_reader)
            self.transport_before = live_ui_state.transport_snapshot(state)
            self.main_title = (state.get("set") or {}).get("window_title") or ""
            self.record_environment()
            touched = True
            self.select_track()
            self.open_or_find()
            self.settle()
            if self.playing_spec is not None:
                self.capture_sequence()
            else:
                self.capture_one()
        except live_ui_state.UnsafeUIState as e:
            return {
                "ok": False,
                "tool": TOOL,
                "error": "Live's UI is not safe to drive, so nothing was clicked: "
                + "; ".join(e.reasons),
                "unsafe_reasons": list(e.reasons),
                "nothing_was_changed": "Live was not touched",
            }
        except PluginWindowError as e:
            error = str(e)
        except Exception as e:
            error = f"{type(e).__name__}: {e}" if not str(e) else str(e)
        if not touched:
            return {
                "ok": False,
                "tool": TOOL,
                "error": error,
                "nothing_was_changed": "Live was not touched",
            }
        failed = error is not None
        try:
            if self.playback_attempted:
                self.stop_playback()
            self.restore_window(failed)
            self.restore_selection()
            self.restore_frontmost()
            self.read_transport_after()
        finally:
            self.cleanup_files(failed)
        if failed and self.playback_attempted and result.get("transport", {}).get("stopped"):
            error += "; playback was stopped and the playhead put back"
        if self.problems:
            error = (error + "; " if error else "") + "; ".join(self.problems)
            result["state_left"] = self.state_left()
        if error:
            result["error"] = error
        result["ok"] = error is None
        return result


def _default_live() -> Any:
    from MCP_Server import connection

    return connection.get_ableton_connection()


def _invalid(error: Exception) -> dict[str, Any]:
    return {
        "ok": False,
        "tool": TOOL,
        "error": str(error),
        "nothing_was_changed": "Live was not touched",
    }


def capture_device_window(
    track_index: Any,
    device_index: Any,
    output_path: Any = None,
    leave_open: Any = None,
    while_playing: Any = None,
    overwrite: Any = False,
    **deps: Any,
) -> dict[str, Any]:
    """Capture a plug-in device's window to a PNG; see the module docstring."""
    try:
        track = _index(track_index, "track_index")
        device = _index(device_index, "device_index")
        if leave_open is not None and not isinstance(leave_open, bool):
            raise ValueError(f"leave_open must be true, false or left out (got {leave_open!r})")
        if not isinstance(overwrite, bool):
            raise ValueError(f"overwrite must be true or false (got {overwrite!r})")
        spec = None if while_playing is None else validate_while_playing(while_playing)
        path = None if output_path is None else _check_output_path(output_path, overwrite)
    except ValueError as e:
        return _invalid(e)
    run = _Run(track, device, path, leave_open, spec, overwrite, deps)
    try:
        reply = run.run()
    except Exception as e:  # a lost socket before anything was touched
        return {
            "ok": False,
            "tool": TOOL,
            "error": str(e),
            "nothing_was_changed": "Live was not touched",
        }
    reply["requested"] = reply.get("requested") or {}
    reply["requested"].update(
        {
            "track_index": track + 1,
            "device_index": device + 1,
            "output_path": path,
            "leave_open": leave_open,
        }
    )
    return reply
