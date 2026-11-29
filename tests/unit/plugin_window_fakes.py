"""Stand-ins for Live's plug-in windows, its Remote Script socket and the screen.

``PluginWorld`` holds what Live and macOS hold: tracks with devices, which track is
selected, the plug-in windows that are open, the frontmost application, the pointer, the
transport and a clock. ``FakePluginUI`` answers the JXA driver's ``pw_*`` ops (and the
ui_state op the guard reads) from it, ``FakeLive`` answers the socket, and
``FakeCapturer`` stands in for ``screencapture``: it writes a PNG, or a broken one, for a
window id that exists. Nothing here starts a process or reaches a screen.
"""

import os
import struct
import zlib

from tests.unit.ui_fakes import FakeUI

LIVE = {"name": "Live", "bundle": "com.ableton.live", "pid": 777}
TERMINAL = {"name": "Terminal", "bundle": "com.apple.Terminal", "pid": 501}
VST = "PluginDevice"
AU = "AuPluginDevice"


def png_bytes(width=480, height=320, kind="good"):
    """A PNG (or a deliberately broken one) of the given size."""

    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = b"\x89PNG\r\n\x1a\n"
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    rows = b"".join(b"\x00" + bytes((x * 7 + y) % 251 for x in range(width * 3)) for y in range(height))
    idat = chunk(b"IDAT", zlib.compress(rows))
    iend = chunk(b"IEND", b"")
    whole = header + ihdr + idat + iend
    if kind == "good":
        return whole
    if kind == "empty":
        return b""
    if kind == "truncated":
        return whole[: len(whole) // 2]
    if kind == "not_png":
        return b"GIF89a" + b"\x00" * 400
    if kind == "tiny":
        return png_bytes(1, 1)
    raise ValueError(kind)


class Device:
    def __init__(self, name, class_name=VST):
        self.name = name
        self.class_name = class_name


class PluginWorld:
    def __init__(self, tracks=None, selected=(0,), title_style="device_track", front=None,
                 playhead=0.0, tempo=120.0):
        self.tracks = tracks or [
            ("Guitar", [Device("Amp Sim", VST)]),
            ("Bass", [Device("Bass Synth", AU), Device("Reverb", "Reverb")]),
            ("Keys", [Device("Amp Sim", VST)]),
        ]
        self.selected = list(selected)
        self.armed = {0}
        self.title_style = title_style          # "device_track" or "device" (look-alike titles)
        self.windows = []                       # {id, title, track, device, pid, x, y, w, h}
        self.foreign = []                       # windows of other apps, never to be picked
        self.next_id = 4000
        self.front = dict(front or TERMINAL)
        self.pointer = {"x": 640.0, "y": 400.0}
        self.live_steals_front = True
        self.open_fails = False                 # the button is pressed and no window appears
        self.opens_two = False                  # one press opens two windows
        self.close_fails = False                # a window stays open after its button is pressed
        self.restore_front_fails = False
        self.select_fails = False
        self.pointer_moves = False
        self.playing = False
        self.recording = False
        self.playhead = playhead
        self.tempo = tempo
        self.now = 0.0
        self.capture_seconds = 0.05
        self.arm_calls = []

    # -- structure
    def title_for(self, track, device):
        name = self.tracks[track][1][device].name
        if self.title_style == "device":
            return name
        return f"{name}/{self.tracks[track][0]}"

    def window_for(self, track, device):
        return next((w for w in self.windows if (w["track"], w["device"]) == (track, device)), None)

    def open_window(self, track, device):
        for _ in range(2 if self.opens_two else 1):
            self.next_id += 1
            self.windows.append({
                "id": self.next_id, "title": self.title_for(track, device), "track": track,
                "device": device, "pid": LIVE["pid"], "x": 100 + 30 * len(self.windows),
                "y": 120, "w": 480, "h": 320})

    def close_window(self, track, device):
        self.windows = [w for w in self.windows if (w["track"], w["device"]) != (track, device)]

    def open_pairs(self):
        return sorted({(w["track"], w["device"]) for w in self.windows})

    def track_names(self):
        return [name for name, _ in self.tracks]


class FakePluginUI(FakeUI):
    """The JXA driver's ui_state op and the pw_* ops, acting on a PluginWorld."""

    INPUT_OPS = ("pw_select_track", "pw_press_device_button", "pw_close_window", "pw_activate",
                 "menu", "stop_transport")

    def __init__(self, world, **state):
        super().__init__(**state)
        self.world = world

    def inputs(self):
        return [c for c in self.calls if c["op"] in self.INPUT_OPS]

    def op_ui_state(self):
        self.playing = self.world.playing
        self.recording = self.world.recording
        return super().op_ui_state()

    # -- environment
    def op_pw_env(self):
        w = self.world
        return {"ok": True, "frontmost": dict(w.front), "pointer": dict(w.pointer),
                "live_pid": LIVE["pid"]}

    def op_pw_activate(self, pid, bundle=None):
        w = self.world
        if not w.restore_front_fails:
            w.front = dict(TERMINAL if pid == TERMINAL["pid"] else LIVE)
        return {"ok": True, "frontmost": dict(w.front)}

    def op_pw_windows(self):
        w = self.world
        cg = [{"id": x["id"], "pid": x["pid"], "name": x["title"], "x": x["x"], "y": x["y"],
               "w": x["w"], "h": x["h"], "layer": 0, "onscreen": True} for x in w.windows]
        cg += [dict(x, pid=999) for x in w.foreign]
        cg.append({"id": 12, "pid": LIVE["pid"], "name": "Song", "x": 0, "y": 25, "w": 1440,
                   "h": 875, "layer": 0, "onscreen": True})
        ax = [{"name": x["title"], "subrole": "AXFloatingWindow", "main": False, "x": x["x"],
               "y": x["y"], "w": x["w"], "h": x["h"]} for x in w.windows]
        ax.append({"name": "Song", "subrole": "AXStandardWindow", "main": True, "x": 0, "y": 25,
                   "w": 1440, "h": 875})
        return {"ok": True, "live_pid": LIVE["pid"], "cg": cg, "ax": ax}

    # -- tracks
    def op_arrangement_editor(self):
        w = self.world
        if len(w.selected) != 1:
            title = f"Timeline, 34, selected on {len(w.selected)} Tracks"
        else:
            i = w.selected[0]
            armed = ", Armed" if i in w.armed else ""
            title = f"Timeline, 34, selected on {w.tracks[i][0]}{armed}, Track {i + 1} of {len(w.tracks)}"
        return {"ok": True, "name": title, "value": title}

    def op_pw_select_track(self, index):
        w = self.world
        if w.select_fails:
            return {"ok": True, "pressed": f"track row {index}"}
        w.selected = [index]
        if w.live_steals_front:
            w.front = dict(LIVE)
        return {"ok": True, "pressed": f"track row {index}"}

    # -- device buttons
    def _device(self, device_index, device_name):
        w = self.world
        if len(w.selected) != 1:
            return None
        devices = w.tracks[w.selected[0]][1]
        if device_index >= len(devices) or devices[device_index].name != device_name:
            return None
        return w.selected[0], device_index

    def op_pw_device_button(self, device_index, device_name):
        found = self._device(device_index, device_name)
        if found is None:
            return {"ok": True, "found": False}
        return {"ok": True, "found": True, "name": device_name,
                "state": self.world.window_for(*found) is not None}

    def op_pw_press_device_button(self, device_index, device_name):
        w = self.world
        found = self._device(device_index, device_name)
        if found is None:
            return {"ok": False, "error": "the device's window button was not found"}
        if w.window_for(*found) is not None:
            if not w.close_fails:
                w.close_window(*found)
        elif not w.open_fails:
            w.open_window(*found)
        if w.live_steals_front:
            w.front = dict(LIVE)
        if w.pointer_moves:
            w.pointer = {"x": 12.0, "y": 34.0}
        return {"ok": True, "pressed": True,
                "state": w.window_for(*found) is not None}


class FakeLive:
    """The Remote Script socket: reads of tracks and transport, and the playback commands."""

    def __init__(self, world, fail=(), stop_fails=False, on_start=None):
        self.world = world
        self.fail = set(fail)
        self.stop_fails = stop_fails
        self.on_start = on_start
        self.calls = []

    def commands(self):
        return [c[0] for c in self.calls]

    def send_command(self, name, params=None):
        params = params or {}
        self.calls.append((name, dict(params)))
        if name in self.fail:
            raise ConnectionError(f"Not connected to Ableton ({name})")
        w = self.world
        if name == "get_track_info":
            name_, devices = w.tracks[params["track_index"]]
            return {"index": params["track_index"], "name": name_,
                    "devices": [{"index": i, "name": d.name, "class_name": d.class_name,
                                 "type": "instrument"} for i, d in enumerate(devices)]}
        if name == "list_tracks":
            return {"tracks": [{"index": i, "name": n} for i, n in enumerate(w.track_names())]}
        if name == "get_arrangement_info":
            return {"transport": {"is_playing": w.playing, "current_time": w.playhead,
                                  "loop_enabled": False, "loop_start": 0.0, "loop_length": 4.0,
                                  "song_length": 64.0, "signature_numerator": 4,
                                  "signature_denominator": 4},
                    "tracks": []}
        if name == "get_session_info":
            return {"tempo": w.tempo, "signature_numerator": 4, "signature_denominator": 4}
        if name == "get_recording_status":
            return {"armed_tracks": [], "transport": {"is_playing": w.playing}}
        if name == "set_song_time":
            w.playhead = params["time"]
            return {"time": w.playhead}
        if name == "start_playback":
            w.playing = True
            if self.on_start:
                self.on_start()
            return {"playing": True}
        if name == "stop_playback":
            if not self.stop_fails:
                w.playing = False
            return {"playing": w.playing}
        if name in ("set_track_arm", "set_tracks_state"):
            w.arm_calls.append((name, params))
            return {}
        raise AssertionError(f"unexpected Remote Script command {name}")


class FakeCapturer:
    """Stands in for screencapture: writes a PNG for a window id that exists."""

    def __init__(self, world, kind="good", fail_on=(), width=480, height=320):
        self.world = world
        self.kind = kind
        self.fail_on = set(fail_on)            # 1-based capture numbers that fail
        self.size = (width, height)
        self.calls = []
        self.clock = None

    def capture(self, window_id, path):
        self.calls.append((window_id, path))
        self.clock.advance(self.world.capture_seconds)
        if len(self.calls) in self.fail_on:
            raise RuntimeError("screencapture could not create an image from the window")
        known = {w["id"] for w in self.world.windows} | {x["id"] for x in self.world.foreign}
        if window_id not in known:
            raise RuntimeError(f"no window with id {window_id}")
        with open(path, "wb") as f:
            f.write(png_bytes(*self.size, kind=self.kind))


class FakeClock:
    """sleep and monotonic on the world's clock; playback advances the playhead."""

    def __init__(self, world):
        self.world = world

    def sleep(self, seconds):
        self.advance(seconds)

    def advance(self, seconds):
        w = self.world
        w.now += seconds
        if w.playing:
            w.playhead += seconds * w.tempo / 60.0

    def monotonic(self):
        return self.world.now


def deps(world, ui=None, live=None, capturer=None, tmp_dir=None, **over):
    """The injectable dependencies of capture_device_window, all fakes of one world."""
    ui = ui or FakePluginUI(world)
    live = live or FakeLive(world)
    capturer = capturer or FakeCapturer(world)
    clock = FakeClock(world)
    base = {"driver": ui, "live": live, "capturer": capturer, "sleep": clock.sleep,
            "monotonic": clock.monotonic, "armed_reader": lambda: [], "timeout": 2.0,
            "interval": 0.1}
    if tmp_dir is not None:
        base["temp_root"] = str(tmp_dir)
    base.update(over)
    capturer.clock = clock
    return base


def names_in(directory):
    return sorted(os.listdir(directory))
